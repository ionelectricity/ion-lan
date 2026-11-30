package ionlan

// The iON Smart Relay, ported from the Python package's relay.py: four monitored
// circuits whose relays switch in relay groups.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	// defaultCommandTimeout bounds a command's wait; the relay itself gives up
	// after 10 s.
	defaultCommandTimeout = 10 * time.Second
	// modeChangeGap is the pause the relay needs between a mode change and a
	// switch command.
	modeChangeGap = 3 * time.Second
	// relayMinInterval: the relay refreshes its measurements every 3 s, so
	// polling it more often brings nothing new.
	relayMinInterval = 3 * time.Second
	// groupMapMaxAge is how long the group map is kept before it is read again,
	// unless the groups change.
	groupMapMaxAge = 60 * time.Second
	// confirmInterval is the pause between checks while waiting for the relays or
	// a mode.
	confirmInterval = time.Second
	why3s           = "the relay refreshes its data every 3 s"
)

var whyLocked = map[RelayMode]string{
	RelayModeFault:        "a protection tripped",
	RelayModeLocalControl: "it was switched by hand on the panel",
}

// SmartRelay is an iON Smart Relay on the local network.
//
// The relay measures four channels. Their relays switch in relay groups: each
// channel is in one group, the channels of a group switch together, and each
// group has a mode (see [RelayMode]). Commands address groups; measurements come
// per channel.
//
// A SmartRelay is safe for use by several goroutines. It sends one request at a
// time, and carries out one command (a switch or a mode change) at a time.
type SmartRelay struct {
	t              *transport
	logger         Logger
	commandTimeout time.Duration
	commands       chan struct{} // one command at a time: holding its only slot is having the turn

	state         sync.Mutex
	groupMap      []int     // the group of each channel, nil until read
	groupMapAt    time.Time // when it was read
	modeChangedAt time.Time // when the last mode change was sent; zero before the first

	// Settings the tests shorten.
	confirmInterval  time.Duration
	modeChangeGap    time.Duration
	groupMapMaxAge   time.Duration
	minInterval      time.Duration
	recordRetryDelay time.Duration // before trying an unreadable event record again
}

// NewSmartRelay returns a client for the relay at address: its IP address, such
// as "192.168.1.50", optionally with a port or a scheme
// ("https://192.168.1.50:8443"). Its mDNS name works too, but mDNS isn't
// reliable on every network.
//
// Nothing is sent yet: the first request finds out whether the relay uses HTTPS,
// unless o.Scheme or the address says. An error comes back only for settings
// that can't be right, such as an address with a path or a CA certificate that
// isn't PEM.
func NewSmartRelay(address string, o Options) (*SmartRelay, error) {
	if o.CommandTimeout < 0 {
		return nil, newError(ErrInvalidArgument, "CommandTimeout must be positive, not %v", o.CommandTimeout)
	}
	t, err := newTransport(address, o)
	if err != nil {
		return nil, err
	}
	timeout := o.CommandTimeout
	if timeout == 0 {
		timeout = defaultCommandTimeout
	}
	return &SmartRelay{
		t: t, logger: o.Logger, commandTimeout: timeout, commands: make(chan struct{}, 1),
		confirmInterval: confirmInterval, modeChangeGap: modeChangeGap, groupMapMaxAge: groupMapMaxAge,
		minInterval: relayMinInterval, recordRetryDelay: 200 * time.Millisecond,
	}, nil
}

// Host returns the relay's address, without scheme or port.
func (r *SmartRelay) Host() string { return r.t.host }

// URL returns the relay's base URL, such as "https://192.168.1.50:443". Until
// the first request has found out whether the relay uses HTTPS, it is only the
// address.
func (r *SmartRelay) URL() string { return r.t.url() }

// Close closes the connection to the relay, if one is open. The relay can still
// be used: the next request opens a new connection. It returns nil.
func (r *SmartRelay) Close() error {
	r.t.close()
	return nil
}

// Info returns the relay's serial number, firmware versions, network interfaces
// and clock.
func (r *SmartRelay) Info(ctx context.Context) (RelayInfo, error) {
	device, err := r.t.request(ctx, reqDeviceInfo)
	if err != nil {
		return RelayInfo{}, err
	}
	page, err := r.t.request(ctx, reqInfoPage)
	if err != nil {
		return RelayInfo{}, err
	}
	return relayInfo(device, page)
}

// Read returns the live measurements of the four channels, and the state and
// mode of each relay group.
//
// The relay refreshes its measurements every 3 seconds, so reading more often
// returns the same values.
func (r *SmartRelay) Read(ctx context.Context) (RelayReading, error) {
	page, err := r.t.request(ctx, reqLivePage)
	if err != nil {
		return RelayReading{}, err
	}
	groups, relays, modes, err := r.groupState(ctx)
	if err != nil {
		return RelayReading{}, err
	}
	return relayReading(page, groups, relays, modes)
}

// ReadGroups returns the relay groups that exist, with their state and mode,
// without the measurements: quicker than Read.
func (r *SmartRelay) ReadGroups(ctx context.Context) ([]RelayGroup, error) {
	groups, relays, modes, err := r.groupState(ctx)
	if err != nil {
		return nil, err
	}
	return relayGroups(groups, relays, modes)
}

// ReadHarmonics returns the spectrum of each channel's voltage and current: the
// DC component and harmonics 1 to 50, as magnitudes on the relay's own scale
// (see [ChannelHarmonics]).
func (r *SmartRelay) ReadHarmonics(ctx context.Context) (RelayHarmonics, error) {
	page, err := r.t.request(ctx, reqHarmonicsPage)
	if err != nil {
		return RelayHarmonics{}, err
	}
	return relayHarmonics(page)
}

// channelGroups is the group of each channel. The map changes only when an
// installer regroups the channels, so it is kept, and read again every minute
// or when the groups change (refresh).
func (r *SmartRelay) channelGroups(ctx context.Context, refresh bool) ([]int, error) {
	r.state.Lock()
	cached, at := r.groupMap, r.groupMapAt
	r.state.Unlock()
	if !refresh && cached != nil && time.Since(at) < r.groupMapMaxAge {
		return cached, nil
	}
	read := time.Now()
	answer, err := r.t.request(ctx, reqGroupMap)
	if err != nil {
		if !refresh && cached != nil && (errors.Is(err, ErrDeviceBusy) || errors.Is(err, ErrNoData)) {
			// The relay reads the map from its measuring chip, which can be busy: keep
			// the one it gave before, and ask again on the next reading.
			r.debug("kept the group map, which couldn't be read again", "host", r.Host(), "error", err)
			return cached, nil
		}
		return nil, err
	}
	fresh, err := groupMap(answer)
	if err != nil {
		return nil, err
	}
	r.state.Lock()
	r.groupMap, r.groupMapAt = fresh, read
	r.state.Unlock()
	return fresh, nil
}

// groupState is the group map, the relays' states and the groups' modes.
func (r *SmartRelay) groupState(ctx context.Context) (groups []int, relays, modes any, err error) {
	if groups, err = r.channelGroups(ctx, false); err != nil {
		return nil, nil, nil, err
	}
	if relays, err = r.t.request(ctx, reqRelays); err != nil {
		return nil, nil, nil, err
	}
	if modes, err = r.t.request(ctx, reqModes); err != nil {
		return nil, nil, nil, err
	}
	if answersAgree(groups, relays, modes) {
		return groups, relays, modes, nil
	}
	// Regrouped since the map was read: read it again, then the relays and modes
	// with the new map, so the three agree.
	if groups, err = r.channelGroups(ctx, true); err != nil {
		return nil, nil, nil, err
	}
	if relays, err = r.t.request(ctx, reqRelays); err != nil {
		return nil, nil, nil, err
	}
	if modes, err = r.t.request(ctx, reqModes); err != nil {
		return nil, nil, nil, err
	}
	return groups, relays, modes, nil
}

// TurnOn switches relay groups on (1 to 4; none for every group), and waits
// until the relay reports them on. It returns a reading taken then.
//
// The errors, as kinds:
//   - ErrGroup: a group that doesn't exist. Nothing is sent.
//   - ErrRelayLocked: a group is locked (a protection trip, or a switch on the
//     panel). Nothing is sent. Release it with
//     SetMode(ctx, RelayModeManualOverride, group).
//   - ErrRelayMode: a group's mode doesn't take switch commands (its schedule or
//     demand management drives it). Nothing is sent. Use
//     SetMode(ctx, RelayModeManualOverride, group) first.
//   - ErrCommandTimeout: the relays didn't move in time. The relay keeps the
//     command and may still carry it out.
//
// With no groups, TurnOn switches every group, so TurnOn(ctx, chosen...)
// switches every group when chosen is empty: check a list you built before
// passing it.
//
// The wait is Options.CommandTimeout, or less when ctx's deadline comes first;
// then the ErrCommandTimeout error also matches context.DeadlineExceeded. A
// command sent while another one is still moving a group the other way waits
// for that one to finish first, within the same time.
func (r *SmartRelay) TurnOn(ctx context.Context, groups ...int) (RelayReading, error) {
	return r.turn(ctx, true, groups)
}

// TurnOff switches relay groups off (1 to 4; none for every group), and waits
// until the relay reports them off. It returns a reading taken then. See
// TurnOn.
func (r *SmartRelay) TurnOff(ctx context.Context, groups ...int) (RelayReading, error) {
	return r.turn(ctx, false, groups)
}

// Switch switches several groups at once, some on and some off:
// Switch(ctx, map[int]bool{1: true, 2: false}). It waits until the relay reports
// every change, and returns a reading taken then. See TurnOn. An empty map is an
// ErrGroup error.
func (r *SmartRelay) Switch(ctx context.Context, states map[int]bool) (RelayReading, error) {
	if len(states) == 0 {
		return RelayReading{}, newError(ErrGroup, "give the groups to switch and their states, such as map[int]bool{1: true, 2: false}")
	}
	given := make([]int, 0, len(states))
	for g := range states {
		given = append(given, g)
	}
	sort.Ints(given)
	numbers, err := groupNumbers(given)
	if err != nil {
		return RelayReading{}, err
	}
	targets := make([]target, len(numbers))
	for i, n := range numbers {
		targets[i] = target{n, states[n]}
	}
	return r.switchGroups(ctx, func(current []RelayGroup) ([]target, error) {
		if _, err := existing(current, numbers); err != nil {
			return nil, err
		}
		return targets, nil
	})
}

// SetMode chooses what drives relay groups (1 to 4; none for every group): their
// schedule, switch commands (manual override) or demand management. It waits
// until every group has the mode, and returns a reading taken then. When they
// all have it already, nothing is sent.
//
// A group on its schedule or under demand management ignores TurnOn, TurnOff and
// Switch, so put it in manual override first:
//
//	if _, err := relay.SetMode(ctx, ionlan.RelayModeManualOverride, 2); err != nil {
//		return err
//	}
//	_, err := relay.TurnOn(ctx, 2)
//
// The relay needs 3 seconds between a mode change and a switch command, so the
// switch methods wait for the rest of them. RelayModeManualOverride also
// releases a locked group (a protection trip, or a switch on the panel), and is
// the only mode a locked group takes. RelayModeManaged counts as reached with
// any cause.
//
// The errors, as kinds: ErrInvalidArgument for a mode SetMode can't choose (see
// CommandableModes); ErrGroup for a group that doesn't exist; ErrRelayLocked for
// a locked group and a mode other than RelayModeManualOverride; ErrRelayMode
// when the relay refused the change, with its reason (another mode change still
// under way, for example); ErrCommandTimeout when a group didn't get there in
// time (see TurnOn).
func (r *SmartRelay) SetMode(ctx context.Context, mode RelayMode, groups ...int) (RelayReading, error) {
	if !mode.Commandable() {
		names := make([]string, 0, 3)
		for _, m := range CommandableModes() {
			names = append(names, string(m))
		}
		reportedOnly := ""
		if _, known := knownModes[string(mode)]; known {
			reportedOnly = " (the relay only reports it)"
		}
		return RelayReading{}, newError(ErrInvalidArgument, "SetMode takes %s, not %q%s", strings.Join(names, ", "), string(mode), reportedOnly)
	}
	numbers, err := groupNumbers(groups)
	if err != nil {
		return RelayReading{}, err
	}
	if err := r.lock(ctx); err != nil {
		return RelayReading{}, err
	}
	defer r.unlock()
	current, err := r.ReadGroups(ctx)
	if err != nil {
		return RelayReading{}, err
	}
	chosen, err := existing(current, numbers)
	if err != nil {
		return RelayReading{}, err
	}
	var locked []RelayGroup
	var todo []int
	for _, g := range chosen {
		if g.Locked() {
			locked = append(locked, g)
		}
		if g.Mode != mode || g.ModePending != "" {
			todo = append(todo, g.Group)
		}
	}
	if len(locked) > 0 && mode != RelayModeManualOverride {
		return RelayReading{}, lockedError(locked)
	}
	if len(todo) == 0 {
		return r.Read(ctx) // nothing to change, so no pause before the next switch command
	}
	wanted := map[int]RelayMode{}
	for _, g := range todo {
		wanted[g] = mode
	}
	answer, err := r.t.request(ctx, reqSetModes(wanted))
	if err != nil {
		if reason, ok := refusal(err); ok {
			return RelayReading{}, newError(ErrRelayMode, "the relay refused the mode %s for %s: %s", mode, names(todo), reason).withGroups(todo)
		}
		return RelayReading{}, err
	}
	r.state.Lock()
	r.modeChangedAt = time.Now()
	r.state.Unlock()
	if err := r.confirmModes(ctx, todo, mode, answer, r.newWait(ctx)); err != nil {
		return RelayReading{}, err
	}
	return r.Read(ctx)
}

// lock waits for the command before, if any, so commands and their
// confirmations don't interleave.
func (r *SmartRelay) lock(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	select {
	case r.commands <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (r *SmartRelay) unlock() { <-r.commands }

type target struct {
	group int
	on    bool
}

func (r *SmartRelay) turn(ctx context.Context, on bool, groups []int) (RelayReading, error) {
	numbers, err := groupNumbers(groups)
	if err != nil {
		return RelayReading{}, err
	}
	return r.switchGroups(ctx, func(current []RelayGroup) ([]target, error) {
		chosen, err := existing(current, numbers)
		if err != nil {
			return nil, err
		}
		targets := make([]target, len(chosen))
		for i, g := range chosen {
			targets[i] = target{g.Group, on}
		}
		return targets, nil
	})
}

// switchGroups checks the groups pick chooses from the current ones, sends the
// switch command and waits until the relay reports it carried it out.
func (r *SmartRelay) switchGroups(ctx context.Context, pick func([]RelayGroup) ([]target, error)) (RelayReading, error) {
	if err := r.lock(ctx); err != nil {
		return RelayReading{}, err
	}
	defer r.unlock()
	current, err := r.ReadGroups(ctx)
	if err != nil {
		return RelayReading{}, err
	}
	targets, err := pick(current)
	if err != nil {
		return RelayReading{}, err
	}
	chosen := make([]RelayGroup, len(targets))
	for i, t := range targets {
		if chosen[i], err = pickGroup(current, t.group); err != nil {
			return RelayReading{}, err
		}
	}
	var locked, changing, refused []RelayGroup
	for _, g := range chosen {
		switch {
		case g.Locked():
			locked = append(locked, g)
		case g.ModePending != "":
			changing = append(changing, g)
		case !g.Switchable():
			refused = append(refused, g)
		}
	}
	if len(locked) > 0 {
		return RelayReading{}, lockedError(locked)
	}
	if len(changing) > 0 {
		listed := make([]string, len(changing))
		for i, g := range changing {
			listed[i] = fmt.Sprintf("group %d (to %s)", g.Group, g.ModePending)
		}
		return RelayReading{}, newError(ErrRelayMode,
			"a mode change is still under way for %s, so the relay can't take a switch command for it yet; wait for SetMode to return, or until ModePending is empty",
			join(listed)).withGroups(numbersOf(changing))
	}
	if len(refused) > 0 {
		pronoun := "it"
		if len(refused) > 1 {
			pronoun = "them"
		}
		return RelayReading{}, newError(ErrRelayMode,
			"the relay would ignore a switch command for %s: it switches only groups in manual override; put %s in manual override first: %s",
			listing(refused), pronoun, release(numbersOf(refused))).withGroups(numbersOf(refused))
	}
	w := r.newWait(ctx)
	var opposite []int
	for i, g := range chosen {
		if g.Pending != nil && *g.Pending != targets[i].on {
			opposite = append(opposite, g.Group)
		}
	}
	if len(opposite) > 0 {
		// The relay answers a command for relays already in that state with "done",
		// and leaves an earlier command for the other state in force: wait for that
		// one first.
		if err := r.waitForPending(ctx, opposite, w); err != nil {
			return RelayReading{}, err
		}
	}
	r.state.Lock()
	changedAt := r.modeChangedAt
	r.state.Unlock()
	if !changedAt.IsZero() { // the relay's rule: a pause after a mode change
		if err := sleep(ctx, time.Until(changedAt.Add(r.modeChangeGap))); err != nil {
			return RelayReading{}, err
		}
	}
	states := map[int]bool{}
	for _, t := range targets {
		states[t.group] = t.on
	}
	answer, err := r.t.request(ctx, reqSwitch(states))
	if err != nil {
		return RelayReading{}, err
	}
	if err := r.confirmSwitch(ctx, targets, answer, w); err != nil {
		return RelayReading{}, err
	}
	return r.Read(ctx)
}

// commandWait is how long a command waits for the relay: CommandTimeout, or
// until ctx's deadline when that comes first.
type commandWait struct {
	deadline  time.Time
	timeout   time.Duration
	byContext bool
}

func (r *SmartRelay) newWait(ctx context.Context) commandWait {
	w := commandWait{deadline: time.Now().Add(r.commandTimeout), timeout: r.commandTimeout}
	if d, ok := ctx.Deadline(); ok && d.Before(w.deadline) {
		w.deadline, w.byContext = d, true
	}
	return w
}

// over reports whether a check an interval from now would come after the
// deadline.
func (w commandWait) over(interval time.Duration) bool {
	return time.Now().Add(interval).After(w.deadline)
}

func (w commandWait) within() string {
	if w.byContext {
		return "before the context's deadline"
	}
	return "within " + seconds(w.timeout)
}

func (w commandWait) after() string {
	if w.byContext {
		return "at the context's deadline"
	}
	return "after " + seconds(w.timeout)
}

// timedOut is an ErrCommandTimeout error for groups; it also matches
// context.DeadlineExceeded when ctx's deadline set the wait.
func (w commandWait) timedOut(groups []int, format string, args ...any) error {
	e := newError(ErrCommandTimeout, format, args...).withGroups(groups)
	if w.byContext {
		e.withCause(context.DeadlineExceeded)
	}
	return e
}

// ended is the error of a wait that err cut short: the command's timeout error
// (from timedOut) when ctx's deadline passed, else err itself.
func (w commandWait) ended(ctx context.Context, err error, timedOut func() error) error {
	if w.byContext && errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return timedOut()
	}
	return err
}

// waitForPending waits until no command is pending for groups.
func (r *SmartRelay) waitForPending(ctx context.Context, groups []int, w commandWait) error {
	busy := groups
	timedOut := func() error {
		return w.timedOut(busy, "%s still had another switch command under way %s, so nothing was sent; Read shows the groups' states", names(busy), w.after())
	}
	for {
		if err := sleep(ctx, r.confirmInterval); err != nil {
			return w.ended(ctx, err, timedOut)
		}
		answer, err := r.t.request(ctx, reqRelays)
		if err != nil {
			return w.ended(ctx, err, timedOut)
		}
		_, desired, err := relayStates(answer)
		if err != nil {
			return err
		}
		busy = nil
		for _, g := range groups {
			if desired[g] != nil {
				busy = append(busy, g)
			}
		}
		if len(busy) == 0 {
			return nil
		}
		if w.over(r.confirmInterval) {
			return timedOut()
		}
	}
}

// confirmSwitch checks the relays' states until every group reports its target
// and no command is pending, or the time is up.
func (r *SmartRelay) confirmSwitch(ctx context.Context, targets []target, answer any, w commandWait) error {
	for {
		reported, desired, err := relayStates(answer)
		if err != nil {
			return err
		}
		var waiting []int
		directions := map[bool]bool{}
		for _, t := range targets {
			if on, ok := reported[t.group]; !ok || on != t.on || desired[t.group] != nil {
				waiting = append(waiting, t.group)
				directions[t.on] = true
			}
		}
		if len(waiting) == 0 {
			return nil
		}
		timedOut := func() error {
			how := ""
			if len(directions) == 1 {
				how = " off"
				if directions[true] {
					how = " on"
				}
			}
			return w.timedOut(waiting,
				"%s didn't switch%s %s; the relay keeps the command and may still carry it out (Read shows the groups' states); a protection trip or a switch on the panel can keep relays from switching",
				names(waiting), how, w.within())
		}
		if w.over(r.confirmInterval) {
			return timedOut()
		}
		if err := sleep(ctx, r.confirmInterval); err != nil {
			return w.ended(ctx, err, timedOut)
		}
		if answer, err = r.t.request(ctx, reqRelays); err != nil {
			return w.ended(ctx, err, timedOut)
		}
	}
}

// confirmModes checks the groups' modes until each has the mode, with no change
// under way.
func (r *SmartRelay) confirmModes(ctx context.Context, todo []int, wanted RelayMode, answer any, w commandWait) error {
	for {
		modes, err := groupModes(answer)
		if err != nil {
			return err
		}
		var waiting []int
		for _, g := range todo {
			if m, ok := modes[g]; !ok || m.mode != wanted || m.pending != "" {
				waiting = append(waiting, g)
			}
		}
		if len(waiting) == 0 {
			return nil
		}
		timedOut := func() error {
			return w.timedOut(waiting, "%s didn't reach the mode %s %s; Read shows the groups' modes", names(waiting), wanted, w.within())
		}
		if w.over(r.confirmInterval) {
			return timedOut()
		}
		if err := sleep(ctx, r.confirmInterval); err != nil {
			return w.ended(ctx, err, timedOut)
		}
		if answer, err = r.t.request(ctx, reqModes); err != nil {
			return w.ended(ctx, err, timedOut)
		}
	}
}

// The relay's firmware doesn't offer these over the LAN yet (firmware issue
// #104 asks for them, marked UNPLANNED); until it does, they return
// ErrNotSupported.

func notSupported() error {
	return newError(ErrNotSupported, "the relay's firmware doesn't offer this over the local network yet")
}

// UploadHTTPSCertificate gives the relay its own HTTPS certificate and key
// (PEM), and optionally the CA it should trust for client certificates. Not
// available yet: it returns an ErrNotSupported error.
func (r *SmartRelay) UploadHTTPSCertificate(ctx context.Context, cert, key, ca []byte) error {
	return notSupported()
}

// HTTPSCertificate returns what the relay's HTTPS certificate is (subject,
// issuer, validity). Not available yet: it returns an ErrNotSupported error.
func (r *SmartRelay) HTTPSCertificate(ctx context.Context) (json.RawMessage, error) {
	return nil, notSupported()
}

// ResetHTTPSCertificate puts back the relay's factory HTTPS certificate. Not
// available yet: it returns an ErrNotSupported error.
func (r *SmartRelay) ResetHTTPSCertificate(ctx context.Context) error { return notSupported() }

// UploadMQTTCertificate gives the relay a client certificate and key (PEM) for
// an MQTT broker of your own (MQTTS), and optionally the broker's CA. Not
// available yet: it returns an ErrNotSupported error.
func (r *SmartRelay) UploadMQTTCertificate(ctx context.Context, cert, key, ca []byte) error {
	return notSupported()
}

func (r *SmartRelay) warn(msg string, args ...any) {
	if r.logger != nil {
		r.logger.Warn(msg, args...)
	}
}

func (r *SmartRelay) debug(msg string, args ...any) {
	if r.logger != nil {
		r.logger.Debug(msg, args...)
	}
}

// groupNumbers are the groups as given, without repeats, or an ErrGroup error
// for a number that can't be a group.
func groupNumbers(groups []int) ([]int, error) {
	var numbers []int
	seen := map[int]bool{}
	for _, g := range groups {
		if g < 1 || g > maxGroup {
			return nil, newError(ErrGroup, "there is no group %d: groups are numbered 1 to 4", g)
		}
		if !seen[g] {
			seen[g] = true
			numbers = append(numbers, g)
		}
	}
	return numbers, nil
}

// existing are the groups asked for (all of them when none are), or an ErrGroup
// error for one that doesn't exist.
func existing(current []RelayGroup, numbers []int) ([]RelayGroup, error) {
	if len(numbers) == 0 {
		return append([]RelayGroup(nil), current...), nil
	}
	chosen := make([]RelayGroup, len(numbers))
	for i, n := range numbers {
		g, err := pickGroup(current, n)
		if err != nil {
			return nil, err
		}
		chosen[i] = g
	}
	return chosen, nil
}

func lockedError(locked []RelayGroup) error {
	reasons := make([]string, len(locked))
	for i, g := range locked {
		why, ok := whyLocked[g.Mode]
		if !ok {
			why = "the relay holds it"
		}
		reasons[i] = fmt.Sprintf("group %d is locked because %s (%s)", g.Group, why, g.modeName())
	}
	numbers := numbersOf(locked)
	return newError(ErrRelayLocked, "%s; a locked group takes no command until it is released with %s, which puts it in manual override",
		join(reasons), release(numbers)).withGroups(numbers)
}

// release is the call that releases groups, or that lets them take switch
// commands.
func release(numbers []int) string {
	return "SetMode(ctx, ionlan.RelayModeManualOverride, " + numbersText(numbers) + ")"
}

func numbersOf(groups []RelayGroup) []int {
	numbers := make([]int, len(groups))
	for i, g := range groups {
		numbers[i] = g.Group
	}
	return numbers
}

// numbersText is "1, 3".
func numbersText(numbers []int) string {
	parts := make([]string, len(numbers))
	for i, n := range numbers {
		parts[i] = fmt.Sprint(n)
	}
	return strings.Join(parts, ", ")
}

// names is "group 2" or "groups 1, 3".
func names(numbers []int) string {
	if len(numbers) == 1 {
		return "group " + numbersText(numbers)
	}
	return "groups " + numbersText(numbers)
}

// join is "a", "a and b", "a, b and c".
func join(items []string) string {
	if len(items) <= 1 {
		return strings.Join(items, "")
	}
	return strings.Join(items[:len(items)-1], ", ") + " and " + items[len(items)-1]
}

// listing is "group 2 (fault_overvoltage) and group 3 (local_control)".
func listing(groups []RelayGroup) string {
	parts := make([]string, len(groups))
	for i, g := range groups {
		parts[i] = fmt.Sprintf("group %d (%s)", g.Group, g.modeName())
	}
	return join(parts)
}
