package ionlan

// SmartRelay against the simulator: readings, relay groups, modes, switching and
// its rules. The Python package's tests/test_relay.py has the same cases.

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

// sent is what the relay's commands were, as method, path and JSON body.
func sent(t *testing.T, sim *simtest.Sim) []string {
	t.Helper()
	var out []string
	for _, c := range sim.Commands(t) {
		body, _ := json.Marshal(c.Body)
		out = append(out, c.Method+" "+c.Path+" "+string(body))
	}
	return out
}

func relayStatesOf(r RelayReading) []bool {
	states := make([]bool, len(r.Channels))
	for i, c := range r.Channels {
		states[i] = c.RelayOn
	}
	return states
}

func TestInfoAndReading(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	info := must[RelayInfo](t)(relay.Info(ctx))
	if info.SerialNumber != "SIM00001" || info.FirmwareVersion != "2.3.0" || info.ControllerVersion != "1.4.2" {
		t.Errorf("info %+v", info)
	}
	if !reflect.DeepEqual(info.Interfaces, []string{"ethernet", "wifi"}) || info.Clock == nil || info.PasscodeRequired {
		t.Errorf("info %+v", info)
	}
	reading := must[RelayReading](t)(relay.Read(ctx))
	if got := relayStatesOf(reading); !reflect.DeepEqual(got, []bool{true, true, false, false}) {
		t.Errorf("relays %v", got)
	}
	for i, c := range reading.Channels {
		if c.Channel != i+1 || c.Group != i+1 {
			t.Errorf("channel %+v", c)
		}
	}
	for i, g := range reading.Groups {
		want := RelayGroup{Group: i + 1, Channels: []int{i + 1}, On: i < 2, Mode: RelayModeSchedule}
		if !reflect.DeepEqual(g, want) {
			t.Errorf("group %+v, expected %+v", g, want)
		}
	}
	if len(reading.Groups) != 4 {
		t.Fatalf("%d groups", len(reading.Groups))
	}
	if c := must[ChannelReading](t)(reading.Channel(2)); c.ActivePower >= 0 {
		t.Errorf("channel 2 should export: %v W", c.ActivePower) // the simulated inverter
	}
	sum := 0.0
	for _, c := range reading.Channels {
		sum += c.ActivePower
	}
	if math.Abs(reading.ActivePower-sum) > 1e-9 || reading.Stale {
		t.Errorf("total %v, sum %v, stale %v", reading.ActivePower, sum, reading.Stale)
	}
	if groups := must[[]RelayGroup](t)(relay.ReadGroups(ctx)); !reflect.DeepEqual(groups, reading.Groups) {
		t.Errorf("ReadGroups %+v, Read %+v", groups, reading.Groups)
	}
	if relay.URL() != "http://"+sim.Address() || relay.Host() != "127.0.0.1" {
		t.Errorf("host %q, URL %q", relay.Host(), relay.URL())
	}
}

func TestHarmonics(t *testing.T) {
	ctx := testContext(t)
	relay := connect(t, relaySim(t, simtest.Options{}), Options{})
	harmonics := must[RelayHarmonics](t)(relay.ReadHarmonics(ctx))
	reading := must[RelayReading](t)(relay.Read(ctx))
	if harmonics.Stale || len(harmonics.Channels) != 4 {
		t.Fatalf("%+v", harmonics)
	}
	for i, c := range harmonics.Channels {
		if c.Channel != i+1 || len(c.Voltage) != 51 || len(c.Current) != 51 {
			t.Fatalf("channel %d: %+v", i+1, c)
		}
		if c.Voltage[0] != 0 || !(0.3 < c.Voltage[1] && c.Voltage[1] < 0.4) || !(0 < c.Voltage[3] && c.Voltage[3] < c.Voltage[1]) {
			t.Errorf("channel %d: DC %v, fundamental %v, third %v", c.Channel, c.Voltage[0], c.Voltage[1], c.Voltage[3])
		}
		carries := false
		for _, v := range append(append([]float64(nil), c.Voltage...), c.Current...) {
			if v < 0 || v >= 1 {
				t.Errorf("channel %d: %v out of range", c.Channel, v)
			}
		}
		for _, v := range c.Current {
			carries = carries || v != 0
		}
		if carries != (c.Channel <= 2) { // channels 3 and 4 carry no current
			t.Errorf("channel %d: current spectrum %v", c.Channel, c.Current)
		}
	}
	// The simulated spectrum carries the live page's total harmonic distortion.
	first := must[ChannelHarmonics](t)(harmonics.Channel(1)).Voltage
	squares := 0.0
	for _, v := range first[2:] {
		squares += v * v
	}
	if thd := math.Sqrt(squares) / first[1]; math.Abs(thd-reading.Channels[0].VoltageTHD) > 0.002 {
		t.Errorf("THD %v from the spectrum, %v from the reading", thd, reading.Channels[0].VoltageTHD)
	}
	_, err := harmonics.Channel(5)
	wantError(t, err, ErrChannel, "there is no channel 5")
	var encoded struct {
		Channels []struct {
			Voltage []float64 `json:"voltage"`
		} `json:"channels"`
	}
	if err := json.Unmarshal(must[[]byte](t)(json.Marshal(harmonics)), &encoded); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(encoded.Channels[0].Voltage, first) {
		t.Error("the JSON's spectrum differs")
	}
}

func TestSwitchingAGroupOnItsScheduleSendsNothing(t *testing.T) {
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	_, err := relay.TurnOn(testContext(t), 3)
	e := wantError(t, err, ErrRelayMode, "group 3 (schedule)", "SetMode(ctx, ionlan.RelayModeManualOverride, 3)")
	if e.Kind() != ErrRelayMode || !sameInts(e.Groups, []int{3}) {
		t.Errorf("kind %v, groups %v", e.Kind(), e.Groups)
	}
	if commands := sent(t, sim); len(commands) != 0 {
		t.Errorf("sent %v", commands)
	}
}

func TestManualOverrideThenSwitchWithThePauseBetween(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	reading := must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 3))
	if g := must[RelayGroup](t)(reading.Group(3)); g.Mode != RelayModeManualOverride || !g.Switchable() {
		t.Errorf("group 3 %+v", g)
	}
	if g := must[RelayGroup](t)(reading.Group(4)); g.Mode != RelayModeSchedule {
		t.Errorf("group 4 %+v", g) // untouched
	}
	started := time.Now()
	reading = must[RelayReading](t)(relay.TurnOn(ctx, 3))
	if elapsed := time.Since(started); elapsed < gap*9/10 {
		t.Errorf("switched %v after the mode change", elapsed)
	}
	g := must[RelayGroup](t)(reading.Group(3))
	if !reading.Channels[2].RelayOn || !g.On || g.Pending != nil || reading.Channels[3].RelayOn {
		t.Errorf("reading %+v", reading)
	}
	want := []string{
		`PATCH /api/relays/modes {"group_3":"manual_override"}`,
		`PATCH /api/relays {"desired":{"group_3":true}}`,
	}
	if got := sent(t, sim); !reflect.DeepEqual(got, want) {
		t.Errorf("sent %v", got)
	}
	if commands := sim.Commands(t); commands[1].At-commands[0].At < gap.Seconds()*0.9 {
		t.Errorf("the relay got the switch command %.3f s after the mode change", commands[1].At-commands[0].At)
	}
}

func TestAGroupSwitchesAllItsChannels(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{Groups: []int{1, 1, 1, 2}})
	relay := connect(t, sim, Options{})
	reading := must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride)) // every group
	if len(reading.Groups) != 2 || !sameInts(reading.Groups[0].Channels, []int{1, 2, 3}) || reading.Groups[1].Group != 2 {
		t.Fatalf("groups %+v", reading.Groups)
	}
	reading = must[RelayReading](t)(relay.TurnOff(ctx, 1))
	if got := relayStatesOf(reading); !reflect.DeepEqual(got, []bool{false, false, false, false}) {
		t.Errorf("relays %v", got)
	}
	reading = must[RelayReading](t)(relay.TurnOn(ctx)) // every group
	if got := relayStatesOf(reading); !reflect.DeepEqual(got, []bool{true, true, true, true}) {
		t.Errorf("relays %v", got)
	}
	if got := sent(t, sim); got[len(got)-1] != `PATCH /api/relays {"desired":{"group_1":true,"group_2":true}}` {
		t.Errorf("sent %v", got)
	}
	_, err := relay.TurnOn(ctx, 3)
	wantError(t, err, ErrGroup, "group 3 has no channels")
}

func TestMixedSwitchAndNoPauseWithoutAModeChange(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	relay.modeChangeGap = time.Second // long, so a pause where none is due shows
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride))
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride)) // already in manual override: nothing sent
	if got := sent(t, sim); len(got) != 1 {
		t.Fatalf("sent %v", got)
	}
	reading := must[RelayReading](t)(relay.Switch(ctx, map[int]bool{3: true, 1: false}))
	if got := relayStatesOf(reading); !reflect.DeepEqual(got, []bool{false, true, true, false}) {
		t.Errorf("relays %v", got)
	}
	if got := sent(t, sim); got[1] != `PATCH /api/relays {"desired":{"group_1":false,"group_3":true}}` {
		t.Errorf("sent %v", got)
	}
	started := time.Now()
	must[RelayReading](t)(relay.TurnOff(ctx, 3)) // long after the mode change, so the command goes out at once
	if elapsed := time.Since(started); elapsed > 800*time.Millisecond {
		t.Errorf("switching took %v", elapsed)
	}
}

func TestRelayThatDoesNotSwitch(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{CommandTimeout: 500 * time.Millisecond})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 2))
	sim.Control(t, map[string]any{"stuck": []int{2}}) // the measuring chip ignores every command for group 2
	_, err := relay.TurnOff(ctx, 2)
	e := wantError(t, err, ErrCommandTimeout, "group 2 didn't switch off within 0.5 s")
	if !sameInts(e.Groups, []int{2}) || errors.Is(err, context.DeadlineExceeded) {
		t.Errorf("groups %v, error %v", e.Groups, err)
	}

	// A context's deadline shortens the wait.
	short, cancel := context.WithTimeout(ctx, 400*time.Millisecond)
	defer cancel()
	started := time.Now()
	_, err = relay.TurnOff(short, 2)
	wantError(t, err, ErrCommandTimeout, "group 2 didn't switch off before the context's deadline")
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Errorf("%v doesn't match context.DeadlineExceeded", err)
	}
	if elapsed := time.Since(started); elapsed > 450*time.Millisecond {
		t.Errorf("waited %v", elapsed)
	}

	// The relay keeps the command, so one the other way waits for it first.
	short, cancel = context.WithTimeout(ctx, 300*time.Millisecond)
	defer cancel()
	_, err = relay.TurnOn(short, 2)
	wantError(t, err, ErrCommandTimeout, "group 2 still had another switch command under way at the context's deadline, so nothing was sent")

	// A cancelled context ends the wait with its own error.
	cancelled, cancelNow := context.WithCancel(ctx)
	time.AfterFunc(300*time.Millisecond, cancelNow)
	_, err = relay.TurnOff(cancelled, 2)
	if !errors.Is(err, context.Canceled) || errors.Is(err, ErrCommandTimeout) {
		t.Errorf("%v, expected context.Canceled", err)
	}
}

func TestBackToTheSchedule(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 1))
	sim.Control(t, map[string]any{"timetable": map[string]bool{"1": false}}) // the schedule now wants group 1 off
	if reading := must[RelayReading](t)(relay.Read(ctx)); !reading.Channels[0].RelayOn {
		t.Error("manual override should ignore the schedule")
	}
	reading := must[RelayReading](t)(relay.SetMode(ctx, RelayModeSchedule, 1))
	if g := must[RelayGroup](t)(reading.Group(1)); g.Mode != RelayModeSchedule {
		t.Errorf("group 1 %+v", g)
	}
	time.Sleep(400 * time.Millisecond)
	if g := must[RelayGroup](t)(must[RelayReading](t)(relay.Read(ctx)).Group(1)); g.On {
		t.Errorf("group 1 %+v", g)
	}
}

func TestDemandManagementAndItsTransition(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	started := time.Now()
	reading := must[RelayReading](t)(relay.SetMode(ctx, RelayModeManaged, 2)) // settles once the measuring chip takes it
	if elapsed := time.Since(started); elapsed < 150*time.Millisecond {
		t.Errorf("settled after %v", elapsed)
	}
	if g := must[RelayGroup](t)(reading.Group(2)); g.Mode != RelayModeManaged || g.ModePending != "" {
		t.Errorf("group 2 %+v", g)
	}
	sim.Control(t, map[string]any{"chip_mode": map[string]string{"2": "managed_demandcontrol"}})
	g := must[RelayGroup](t)(must[RelayReading](t)(relay.Read(ctx)).Group(2))
	if g.Mode != RelayModeManaged || g.ModeCause != "demandcontrol" || g.Switchable() {
		t.Errorf("group 2 %+v", g)
	}
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManaged, 2)) // managed with a cause counts: nothing sent
	if got := sent(t, sim); len(got) != 1 {
		t.Errorf("sent %v", got)
	}
	_, err := relay.TurnOff(ctx, 2)
	wantError(t, err, ErrRelayMode, "group 2 (managed_demandcontrol)")
}

func TestAModeChangeThatDoesNotSettle(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{CommandTimeout: 500 * time.Millisecond})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 1))
	sim.Control(t, map[string]any{"stuck": []int{1}})
	_, err := relay.SetMode(ctx, RelayModeManaged, 1)
	wantError(t, err, ErrCommandTimeout, "group 1 didn't reach the mode managed within 0.5 s")
	// Still in manual override, but on its way to managed: no switch command until it gets there.
	_, err = relay.TurnOn(ctx, 1)
	wantError(t, err, ErrRelayMode, "still under way for group 1 (to managed)")
	// The relay still has the change on its way, so another mode is refused, with its reason.
	_, err = relay.SetMode(ctx, RelayModeManualOverride, 1)
	e := wantError(t, err, ErrRelayMode, "pending transition to 'managed'")
	if e.Kind() != ErrRelayMode || !sameInts(e.Groups, []int{1}) {
		t.Errorf("kind %v, groups %v", e.Kind(), e.Groups)
	}
}

func TestASwitchWaitsForACommandTheOtherWay(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 1))                             // group 1 is on
	sim.Send(t, "PATCH", "/api/relays", map[string]any{"desired": map[string]bool{"group_1": false}}) // another app switches it off
	reading := must[RelayReading](t)(relay.TurnOn(ctx, 1))                                            // waits for that, then switches it on again
	if g := must[RelayGroup](t)(reading.Group(1)); !g.On {
		t.Errorf("group 1 %+v", g)
	}
	time.Sleep(400 * time.Millisecond)
	if g := must[RelayGroup](t)(must[RelayReading](t)(relay.Read(ctx)).Group(1)); !g.On {
		t.Errorf("group 1 %+v", g) // and on it stays
	}
}

func TestSettingsAreCheckedBeforeAnythingIsSent(t *testing.T) {
	sim := relaySim(t, simtest.Options{})
	for _, o := range []Options{
		{CommandTimeout: -time.Second}, {Timeout: -time.Second}, {Scheme: "ftp"}, {Port: 70000},
		{CACertPEM: []byte("not PEM")}, {CACertPEM: []byte("x"), InsecureSkipVerify: true},
	} {
		if _, err := NewSmartRelay(sim.Address(), o); err == nil {
			t.Errorf("%+v: no error", o)
		}
	}
	if requests := sim.Requests(t); len(requests) != 0 {
		t.Errorf("requests %v", requests)
	}
}

func TestAGroupMapThatCannotBeReadAgain(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	relay.t.busyDelay = 10 * time.Millisecond
	must[[]RelayGroup](t)(relay.ReadGroups(ctx)) // reads the map and keeps it
	relay.groupMapMaxAge = 0                     // every reading asks for the map again
	sim.Control(t, map[string]any{"busy": 4})    // the map's request and its three retries are refused
	if groups := must[[]RelayGroup](t)(relay.ReadGroups(ctx)); len(groups) != 4 {
		t.Errorf("groups %+v", groups) // with the map it had
	}
	if n := sim.Requests(t)["GET /api/relays/groups"]; n != 5 {
		t.Errorf("the map was asked for %d times", n)
	}
	fresh := connect(t, sim, Options{}) // without a map to fall back on, the error comes through
	fresh.t.busyDelay = 10 * time.Millisecond
	sim.Control(t, map[string]any{"busy": 4})
	_, err := fresh.ReadGroups(ctx)
	wantError(t, err, ErrDeviceBusy)
}

func TestLockedGroupsAndTheirRelease(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{Groups: []int{1, 1, 2, 2}})
	relay := connect(t, sim, Options{})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride))
	sim.Control(t, map[string]any{"fault": map[string]string{"2": "overvoltage"}, "local_control": map[string]bool{"1": true}})
	reading := must[RelayReading](t)(relay.Read(ctx))
	if g := must[RelayGroup](t)(reading.Group(2)); g.Mode != RelayModeFault || g.ModeCause != "overvoltage" || g.On {
		t.Errorf("group 2 %+v", g)
	}
	if g := must[RelayGroup](t)(reading.Group(1)); g.Mode != RelayModeLocalControl || !g.Locked() {
		t.Errorf("group 1 %+v", g)
	}
	before := len(sent(t, sim))
	_, err := relay.TurnOn(ctx, 2)
	e := wantError(t, err, ErrRelayLocked, "a protection tripped", "SetMode(ctx, ionlan.RelayModeManualOverride, 2)")
	if !sameInts(e.Groups, []int{2}) || !errors.Is(err, ErrRelayMode) {
		t.Errorf("groups %v", e.Groups)
	}
	_, err = relay.SetMode(ctx, RelayModeSchedule, 1)
	wantError(t, err, ErrRelayLocked, "switched by hand on the panel")
	if after := len(sent(t, sim)); after != before {
		t.Errorf("sent %d commands", after-before)
	}
	reading = must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 2)) // the release
	if g := must[RelayGroup](t)(reading.Group(2)); g.Mode != RelayModeManualOverride || g.Locked() || g.On {
		t.Errorf("group 2 %+v", g) // released as it was
	}
	if g := must[RelayGroup](t)(must[RelayReading](t)(relay.TurnOn(ctx, 2)).Group(2)); !g.On {
		t.Errorf("group 2 %+v", g)
	}
	if got := sent(t, sim); got[len(got)-2] != `PATCH /api/relays/modes {"group_2":"manual_override"}` {
		t.Errorf("sent %v", got)
	}
}

func TestAScheduleOverrideTakesSwitchCommands(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{TimetableOverrides: true})
	relay := connect(t, sim, Options{})
	sim.Send(t, "PATCH", "/api/relays", map[string]any{"desired": map[string]bool{"group_1": false}}) // from another app
	time.Sleep(400 * time.Millisecond)
	g := must[RelayGroup](t)(must[RelayReading](t)(relay.Read(ctx)).Group(1))
	if g.Mode != RelayModeScheduleOverride || g.On || !g.Switchable() {
		t.Errorf("group 1 %+v", g)
	}
	if g := must[RelayGroup](t)(must[RelayReading](t)(relay.TurnOn(ctx, 1)).Group(1)); !g.On {
		t.Errorf("group 1 %+v", g)
	}
}

func TestGroupsChangedByAnInstaller(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	if reading := must[RelayReading](t)(relay.Read(ctx)); len(reading.Groups) != 4 {
		t.Fatalf("groups %+v", reading.Groups)
	}
	sim.Control(t, map[string]any{"groups": []int{1, 1, 2, 2}})
	reading := must[RelayReading](t)(relay.Read(ctx)) // the relay's answers name other groups, so the map is read again
	if len(reading.Groups) != 2 || !sameInts(reading.Groups[0].Channels, []int{1, 2}) || !sameInts(reading.Groups[1].Channels, []int{3, 4}) {
		t.Errorf("groups %+v", reading.Groups)
	}
	for i, c := range reading.Channels {
		if c.Group != []int{1, 1, 2, 2}[i] {
			t.Errorf("channel %+v", c)
		}
	}
}

func TestARelayThatIsStarting(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{NotReady: 250 * time.Millisecond})
	relay := connect(t, sim, Options{})
	if reading := must[RelayReading](t)(relay.Read(ctx)); len(reading.Groups) != 4 {
		t.Errorf("groups %+v", reading.Groups) // asked again until it answers
	}
	sim.Control(t, map[string]any{"not_ready": 30})
	_, err := relay.ReadGroups(ctx)
	wantError(t, err, ErrDeviceNotReady, "still starting")
	wantError(t, err, ErrDeviceBusy)
}

func TestTheOldCommandRoutesAreNeverUsed(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride))
	must[RelayReading](t)(relay.TurnOn(ctx))
	must[RelayReading](t)(relay.TurnOff(ctx, 1))
	must[RelayInfo](t)(relay.Info(ctx))
	requests := sim.Requests(t)
	for route := range requests {
		if strings.Contains(route, "Comand") || route == "POST /api/relays" {
			t.Errorf("used %s", route)
		}
	}
	if requests["PATCH /api/relays"] != 2 || requests["PATCH /api/relays/modes"] != 1 {
		t.Errorf("requests %v", requests)
	}
}

func TestBadArguments(t *testing.T) {
	ctx := testContext(t)
	sim := relaySim(t, simtest.Options{})
	relay := connect(t, sim, Options{})
	for _, group := range []int{0, 5, -1} {
		_, err := relay.TurnOn(ctx, group)
		wantError(t, err, ErrGroup, "groups are numbered 1 to 4")
		wantError(t, err, ErrInvalidArgument)
		_, err = relay.Switch(ctx, map[int]bool{1: true, group: false})
		wantError(t, err, ErrGroup)
		_, err = relay.SetMode(ctx, RelayModeManaged, group)
		wantError(t, err, ErrGroup)
	}
	_, err := relay.Switch(ctx, map[int]bool{})
	wantError(t, err, ErrGroup, "give the groups to switch")
	for _, mode := range []RelayMode{"automatic", RelayModeFault, RelayModeTimetable, "unlock", ""} {
		_, err := relay.SetMode(ctx, mode, 1)
		wantError(t, err, ErrInvalidArgument, "SetMode takes schedule, manual_override, managed")
	}
	_, err = relay.SetMode(ctx, RelayModeFault, 1)
	wantError(t, err, ErrInvalidArgument, "(the relay only reports it)")
	if commands := sent(t, sim); len(commands) != 0 {
		t.Errorf("sent %v", commands)
	}
}

func TestWhatTheFirmwareDoesNotOfferYet(t *testing.T) {
	ctx := testContext(t)
	relay := connect(t, relaySim(t, simtest.Options{}), Options{})
	_, err := relay.HTTPSCertificate(ctx)
	devices, discovered := Discover(ctx)
	for _, err := range []error{
		relay.UploadHTTPSCertificate(ctx, []byte("cert"), []byte("key"), nil),
		err,
		relay.ResetHTTPSCertificate(ctx),
		relay.UploadMQTTCertificate(ctx, []byte("cert"), []byte("key"), []byte("ca")),
		discovered,
	} {
		wantError(t, err, ErrNotSupported, "doesn't offer this over the local network yet")
	}
	if devices != nil {
		t.Errorf("devices %v", devices)
	}
}

func TestADeviceThatIsNotARelay(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Device: "hanblue"})
	relay := connect(t, sim, Options{})
	_, err := relay.Info(testContext(t))
	wantError(t, err, ErrDevice, "redirected")
}

func TestAnEndedContext(t *testing.T) {
	relay := connect(t, relaySim(t, simtest.Options{}), Options{})
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := relay.Read(ctx); !errors.Is(err, context.Canceled) {
		t.Errorf("Read: %v", err)
	}
	if _, err := relay.TurnOn(ctx, 1); !errors.Is(err, context.Canceled) {
		t.Errorf("TurnOn: %v", err)
	}
}
