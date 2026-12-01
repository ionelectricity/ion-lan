package ionlan

// Device answers to results: pure functions without I/O, ported from the Python
// package's _decode.py. The fixtures in the repository's fixtures/ folder pin
// down what each one returns, so the three packages decode every answer alike.

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strings"
	"time"
	"unicode"
)

const (
	channelCount = 4
	maxGroup     = 4
	spectrumLen  = 51 // the DC component, then harmonics 1 to 50
	// latestMs bounds times: later values are not clock readings (3000-01-01).
	latestMs = 32503680000000
)

var (
	knownModes = map[string]RelayMode{
		"schedule": RelayModeSchedule, "manual_override": RelayModeManualOverride, "managed": RelayModeManaged,
		"schedule_override": RelayModeScheduleOverride, "local_control": RelayModeLocalControl,
		"timetable": RelayModeTimetable, "fault": RelayModeFault, "unknown": RelayModeUnknown,
	}
	// Modes the relay names with a cause: "fault_overvoltage".
	causedModes   = []RelayMode{RelayModeManaged, RelayModeFault}
	interfaceName = map[string]string{"eth": "ethernet", "wifi": "wifi"}
	deviceEvents  = map[string]DeviceEventKind{
		"POWERUP": DeviceEventKindPowerUp, "TIMECHANGED": DeviceEventKindClockChanged,
		"SYNCHRONIZED": DeviceEventKindClockSynchronized,
	}
	pqEvents = map[string]PowerQualityKind{
		"INTERRUPT": PowerQualityKindInterruption, "DIP": PowerQualityKindDip,
		"SWELL": PowerQualityKindSwell, "RVC": PowerQualityKindRapidVoltageChange,
	}
)

func isStale(state any) bool { s, ok := state.(string); return ok && (s == "old" || s == "very_old") }

// fromMs is a time from milliseconds since 1970.
func fromMs(ms int64) (time.Time, error) {
	if ms <= -latestMs || ms >= latestMs {
		return time.Time{}, newError(ErrDevice, "the device sent a time out of range: %d ms", ms)
	}
	return time.UnixMilli(ms).UTC(), nil
}

func asMap(v any) (map[string]any, bool) { m, ok := v.(map[string]any); return m, ok && m != nil }

// mapping is v when it is a JSON object, else an empty one.
func mapping(v any) map[string]any {
	if m, ok := asMap(v); ok {
		return m
	}
	return map[string]any{}
}

func isNumber(v any) bool { f, ok := v.(float64); return ok && !math.IsNaN(f) }

func number(data map[string]any, key, where string) (float64, error) {
	v, ok := data[key].(float64)
	if !ok || math.IsNaN(v) {
		return 0, newError(ErrDevice, "the device's %s has no number for %q", where, key)
	}
	return v, nil
}

func integer(data map[string]any, key, where string) (int64, error) {
	v, err := number(data, key, where)
	if err != nil {
		return 0, err
	}
	if v != math.Trunc(v) || math.Abs(v) >= 1<<63 {
		return 0, newError(ErrDevice, "the device's %s has %v for %q, not a whole number", where, v, key)
	}
	return int64(v), nil
}

func scaled(data map[string]any, key string, divisor float64) *float64 {
	v, ok := data[key].(float64)
	if !ok || math.IsNaN(v) {
		return nil
	}
	r := v / divisor
	return &r
}

// hexBytes decodes hex text as Python's bytes.fromhex does (ASCII whitespace
// between the digits is allowed); anything else gives no bytes.
func hexBytes(v any) []byte {
	s, ok := v.(string)
	if !ok {
		return nil
	}
	s = strings.Map(func(r rune) rune {
		if r == ' ' || r == '\t' || r == '\n' || r == '\r' || r == '\v' || r == '\f' {
			return -1
		}
		return r
	}, s)
	b, err := hex.DecodeString(s)
	if err != nil {
		return nil
	}
	return b
}

// isoLayouts are the forms of ISO 8601 a device may write; a time without an
// offset is in UTC.
var isoLayouts = []string{
	"2006-01-02T15:04:05.999999999Z07:00", "2006-01-02T15:04Z07:00",
	"2006-01-02T15:04:05.999999999", "2006-01-02T15:04", "2006-01-02T15",
	"2006-01-02 15:04:05.999999999Z07:00", "2006-01-02 15:04:05.999999999", "2006-01-02 15:04",
	"2006-01-02",
}

// isoParse is a time the device wrote as ISO 8601, or nil if it isn't one.
func isoParse(v any) *time.Time {
	s, ok := v.(string)
	if !ok {
		return nil
	}
	for _, layout := range isoLayouts {
		if t, err := time.Parse(layout, s); err == nil {
			t = t.UTC()
			return &t
		}
	}
	return nil
}

func text(data map[string]any, key string) string {
	s, _ := data[key].(string)
	return strings.TrimFunc(s, unicode.IsSpace)
}

// version is a version string, or "" for what the relay says before it has read
// the measuring chip ("unknown").
func version(data map[string]any, key string) string {
	t := text(data, key)
	if strings.EqualFold(t, "unknown") {
		return ""
	}
	return t
}

// parseAnswer is the JSON value a device answered, or the error its answer
// means. The relay answers 202 to a command it has still to carry out, 503
// while it starts, and 400 or 409 to a command it can't take; those errors
// carry a reason: {"error": "group_3 has no channels"}.
func parseAnswer(status int, body []byte, path string) (any, error) {
	var data any
	valid := true
	if len(bytes.TrimSpace(body)) > 0 {
		if json.Unmarshal(body, &data) != nil {
			data, valid = nil, false
		}
	}
	if status == 200 || status == 202 {
		if !valid || data == nil {
			return nil, newError(ErrDevice, "the device's answer to %s is not valid JSON", path)
		}
		return data, nil
	}
	if status == 401 {
		return nil, newError(ErrAuthentication, "the device refused the request: wrong or missing passcode")
	}
	var reason any
	if m, ok := asMap(data); ok {
		reason = m["error"]
	}
	var code any
	if m, ok := asMap(reason); ok {
		code = m["code"]
	}
	switch {
	case code == "BUSY":
		return nil, newError(ErrDeviceBusy, "the device is busy with another request")
	case code == "NO_DATA":
		return nil, newError(ErrNoData, "the device has no data for this request")
	case status == 503:
		return nil, newError(ErrDeviceNotReady, "the relay is still starting: it hasn't read its relays yet")
	case status >= 300 && status < 400:
		return nil, newError(ErrDevice, "the device redirected %s: it doesn't seem to be the kind of device this client is for", path)
	case status == 404 || status == 405:
		return nil, newError(ErrDevice, "the device doesn't support %s; its firmware may not match this package", path)
	}
	var message any = reason // the relay's group routes give their reason as a string
	if m, ok := asMap(reason); ok {
		message = m["message"]
	}
	reported, _ := message.(string)
	failure := newError(ErrDevice, "the device answered %s with an error (HTTP status %d)", path, status)
	if reported != "" {
		failure = newError(ErrDevice, "the device answered %s with an error: %s", path, reported)
	}
	failure.status, failure.reported = status, reported
	failure.code, _ = code.(string)
	return nil, failure
}

func relayInfo(deviceInfo, pageInfo any) (RelayInfo, error) {
	device, ok := asMap(deviceInfo)
	if !ok {
		return RelayInfo{}, newError(ErrDevice, "the device's info doesn't look like an iON Smart Relay's")
	}
	page, ok := asMap(pageInfo)
	if !ok {
		return RelayInfo{}, newError(ErrDevice, "the device's info page doesn't look like an iON Smart Relay's")
	}
	interfaces := []string{}
	if list, ok := device["interfaces"].([]any); ok {
		for _, i := range list {
			if name, ok := i.(string); ok {
				if known, ok := interfaceName[name]; ok {
					name = known
				}
				interfaces = append(interfaces, name)
			}
		}
	}
	controller := version(device, "ctrlVersion")
	if controller == "" {
		controller = text(page, "versao")
	}
	if controller == "" {
		controller = text(mapping(page["_meta"]), "fwVersion")
	}
	return RelayInfo{
		SerialNumber:      text(page, "serial_number"),
		FirmwareVersion:   version(device, "fwVersion"),
		ControllerVersion: controller,
		Interfaces:        interfaces,
		PasscodeRequired:  device["authEnabled"] == true,
		Clock:             isoParse(page["clock"]),
	}, nil
}

// numberOf is 1 to 4 from "group_1" or "channel_4" (with prefix "group_" or
// "channel_"), else 0.
func numberOf(key any, prefix string) int {
	s, ok := key.(string)
	if !ok || !strings.HasPrefix(s, prefix) {
		return 0
	}
	digits := s[len(prefix):]
	if len(digits) != 1 || digits[0] < '1' || digits[0] > '0'+maxGroup {
		return 0
	}
	return int(digits[0] - '0')
}

// groupMap is the group of each channel, from the relay's group map:
// {"channel_1": "group_1", ...}.
func groupMap(answer any) ([]int, error) {
	m, ok := asMap(answer)
	if !ok {
		return nil, newError(ErrDevice, "the relay's group map is not an object")
	}
	groups := make([]int, channelCount)
	for ch := 1; ch <= channelCount; ch++ {
		value := m[fmt.Sprintf("channel_%d", ch)]
		g := numberOf(value, "group_")
		if g == 0 {
			return nil, newError(ErrDevice, "the relay's group map has no valid group for channel %d: %s", ch, pyRepr(value))
		}
		groups[ch-1] = g
	}
	return groups, nil
}

// byGroup is {"group_1": value, ...} as {1: value, ...}, leaving out keys that
// aren't groups.
func byGroup(answer any, what string) (map[int]any, error) {
	m, ok := asMap(answer)
	if !ok {
		return nil, newError(ErrDevice, "the relay's %s are not an object", what)
	}
	found := map[int]any{}
	for key, value := range m {
		if n := numberOf(key, "group_"); n != 0 {
			found[n] = value
		}
	}
	return found, nil
}

// relayStates are the reported and the desired state of each group, from the
// relays' answer: {"desired": {"group_1": null}, "reported": {"group_1": true}}.
func relayStates(relays any) (map[int]bool, map[int]*bool, error) {
	m, ok := asMap(relays)
	if !ok {
		return nil, nil, newError(ErrDevice, "the relay's states are not an object")
	}
	reportedRaw, err := byGroup(m["reported"], "reported states")
	if err != nil {
		return nil, nil, err
	}
	desiredValue := m["desired"]
	if !truthy(desiredValue) { // null: no command pending
		desiredValue = map[string]any{}
	}
	desiredRaw, err := byGroup(desiredValue, "desired states")
	if err != nil {
		return nil, nil, err
	}
	reported := map[int]bool{}
	for _, g := range sortedKeys(reportedRaw) {
		on, ok := reportedRaw[g].(bool)
		if !ok {
			return nil, nil, newError(ErrDevice, "the relay reports %s for group %d, not true or false", pyRepr(reportedRaw[g]), g)
		}
		reported[g] = on
	}
	desired := map[int]*bool{}
	for g, v := range desiredRaw {
		if on, ok := v.(bool); ok {
			desired[g] = &on
		} else {
			desired[g] = nil
		}
	}
	return reported, desired, nil
}

// parseMode is a mode as the relay names it, such as "fault_overvoltage", as a
// mode and its cause. A name this package doesn't know reads as
// RelayModeUnknown.
func parseMode(name any) (RelayMode, string) {
	s, ok := name.(string)
	if !ok {
		return RelayModeUnknown, ""
	}
	if mode, ok := knownModes[s]; ok {
		return mode, ""
	}
	for _, caused := range causedModes {
		prefix := string(caused) + "_"
		if strings.HasPrefix(s, prefix) && len(s) > len(prefix) {
			return caused, s[len(prefix):]
		}
	}
	return RelayModeUnknown, ""
}

type groupMode struct {
	mode    RelayMode
	cause   string
	pending RelayMode // "" when no change is under way
}

// groupModes are each group's mode, its cause and the mode a change is on its
// way to, from the modes' answer:
// {"group_1": {"reported": "managed_demandcontrol", "desired": null}}.
func groupModes(modes any) (map[int]groupMode, error) {
	raw, err := byGroup(modes, "modes")
	if err != nil {
		return nil, err
	}
	found := map[int]groupMode{}
	for g, status := range raw {
		s := mapping(status)
		mode, cause := parseMode(s["reported"])
		var pending RelayMode
		if desired, present := s["desired"]; present && desired != nil {
			pending, _ = parseMode(desired)
		}
		found[g] = groupMode{mode, cause, pending}
	}
	return found, nil
}

// relayGroups are the relay's groups, from the group of each channel
// (groupMap), the relays' answer and the modes' answer. Read one after the
// other, they can disagree while an installer regroups the channels: then only
// the groups the map and the relays' answer share are given.
func relayGroups(groups []int, relays, modes any) ([]RelayGroup, error) {
	reported, desired, err := relayStates(relays)
	if err != nil {
		return nil, err
	}
	known, err := groupModes(modes)
	if err != nil {
		return nil, err
	}
	result := []RelayGroup{}
	for _, g := range distinctSorted(groups) {
		on, ok := reported[g]
		if !ok {
			continue
		}
		m, ok := known[g]
		if !ok {
			m = groupMode{mode: RelayModeUnknown}
		}
		var channels []int
		for i, cg := range groups {
			if cg == g {
				channels = append(channels, i+1)
			}
		}
		result = append(result, RelayGroup{
			Group: g, Channels: channels, On: on, Pending: desired[g],
			Mode: m.mode, ModeCause: m.cause, ModePending: m.pending,
		})
	}
	return result, nil
}

// answersAgree reports whether the relays' and the modes' answers name the
// groups of the map. They don't after an installer regroups the channels, until
// the map is read again.
func answersAgree(groups []int, relays, modes any) bool {
	existing := map[int]bool{}
	for _, g := range groups {
		existing[g] = true
	}
	reported, err := byGroup(mapping(relays)["reported"], "reported states")
	if err != nil {
		return true // an answer the decoding will refuse anyway
	}
	named, err := byGroup(modes, "modes")
	if err != nil {
		return true
	}
	return sameKeys(reported, existing) && sameKeys(named, existing)
}

func channelReading(n int, data any, group int) (ChannelReading, error) {
	row, ok := asMap(data)
	if !ok {
		return ChannelReading{}, newError(ErrDevice, "the device's reading of channel %d is not an object", n)
	}
	where := fmt.Sprintf("reading of channel %d", n)
	relay, err := integer(row, "relay", where)
	if err != nil {
		return ChannelReading{}, err
	}
	c := ChannelReading{
		Channel: n, Group: group,
		// Bit 0 is the relay (1 = closed); bits 1 to 7 carry the measuring chip's mode and its cause.
		RelayOn: relay&1 == 1,
	}
	for _, f := range []struct {
		key string
		dst *float64
	}{
		{"vrms", &c.Voltage}, {"irms", &c.Current}, {"pactive", &c.ActivePower}, {"papparent", &c.ApparentPower},
		{"pfactor", &c.PowerFactor}, {"freq", &c.Frequency}, {"eap", &c.EnergyImported},
		{"eam", &c.EnergyExported}, {"vthds", &c.VoltageTHD}, {"ithds", &c.CurrentTHD},
	} {
		if *f.dst, err = number(row, f.key, where); err != nil {
			return ChannelReading{}, err
		}
	}
	return c, nil
}

// relayReading is a reading, from the live-data page, the group of each
// channel (groupMap), the relays' answer and the modes' answer.
func relayReading(page any, groups []int, relays, modes any) (RelayReading, error) {
	p, _ := asMap(page)
	rows, ok := p["m_data"].([]any)
	if !ok || len(rows) < channelCount {
		return RelayReading{}, newError(ErrDevice, "the device's live data doesn't have four channels")
	}
	r := RelayReading{Stale: isStale(mapping(p["_meta"])["dataState"]), Channels: make([]ChannelReading, channelCount)}
	for n := 0; n < channelCount; n++ {
		c, err := channelReading(n+1, rows[n], groups[n])
		if err != nil {
			return RelayReading{}, err
		}
		r.Channels[n] = c
		r.ActivePower += c.ActivePower
		r.EnergyImported += c.EnergyImported
		r.EnergyExported += c.EnergyExported
	}
	ms, err := integer(mapping(rows[0]), "time", "reading of channel 1")
	if err != nil {
		return RelayReading{}, err
	}
	if r.Time, err = fromMs(ms); err != nil {
		return RelayReading{}, err
	}
	if r.Groups, err = relayGroups(groups, relays, modes); err != nil {
		return RelayReading{}, err
	}
	return r, nil
}

func spectrum(page map[string]any, key, where string) ([]float64, error) {
	list, ok := page[key].([]any)
	bad := newError(ErrDevice, "the device's %s isn't a list of %d numbers", where, spectrumLen)
	if !ok || len(list) != spectrumLen {
		return nil, bad
	}
	out := make([]float64, spectrumLen)
	for i, v := range list {
		f, ok := v.(float64)
		if !ok || math.IsNaN(f) {
			return nil, bad
		}
		// The relay keeps each value as an unsigned 16-bit number but prints it as a
		// signed one, so a value of 1 or more arrives 2 too low, as a negative number.
		if f < 0 {
			f += 2
		}
		out[i] = f
	}
	return out, nil
}

func relayHarmonics(page any) (RelayHarmonics, error) {
	p, ok := asMap(page)
	if !ok {
		return RelayHarmonics{}, newError(ErrDevice, "the device's harmonics are not an object")
	}
	h := RelayHarmonics{Stale: isStale(mapping(p["_meta"])["dataState"])}
	for n := 0; n < channelCount; n++ {
		v, err := spectrum(p, fmt.Sprintf("fft_v%d", n), fmt.Sprintf("voltage spectrum of channel %d", n+1))
		if err != nil {
			return RelayHarmonics{}, err
		}
		c, err := spectrum(p, fmt.Sprintf("fft_i%d", n), fmt.Sprintf("current spectrum of channel %d", n+1))
		if err != nil {
			return RelayHarmonics{}, err
		}
		h.Channels = append(h.Channels, ChannelHarmonics{Channel: n + 1, Voltage: v, Current: c})
	}
	return h, nil
}

// clockBytes is a clock as the system log stores it, in UTC: year (2 bytes,
// big-endian), month, day, weekday, hour, minute, second.
func clockBytes(raw []byte) *time.Time {
	if len(raw) < 8 {
		return nil
	}
	year := int(binary.BigEndian.Uint16(raw[0:2]))
	month, day, hour, minute, second := int(raw[2]), int(raw[3]), int(raw[5]), int(raw[6]), int(raw[7])
	if year < 1 || year > 9999 || month < 1 || month > 12 || hour > 23 || minute > 59 || second > 59 {
		return nil
	}
	if day < 1 || day > time.Date(year, time.Month(month)+1, 0, 0, 0, 0, 0, time.UTC).Day() {
		return nil
	}
	t := time.Date(year, time.Month(month), day, hour, minute, second, 0, time.UTC)
	return &t
}

// msBytes is a time as the system log stores it: milliseconds since 1970,
// little-endian.
func msBytes(raw []byte) *time.Time {
	if len(raw) < 8 {
		return nil
	}
	ms := binary.LittleEndian.Uint64(raw[:8])
	if ms == 0 || ms >= latestMs {
		return nil
	}
	t := time.UnixMilli(int64(ms)).UTC()
	return &t
}

// relayBits are the four relay codes of a relay change: bit 0 set means on.
func relayBits(raw []byte) []bool {
	if len(raw) < channelCount {
		return nil
	}
	out := make([]bool, channelCount)
	for i := range out {
		out[i] = raw[i]&1 == 1
	}
	return out
}

func eventRecord(answer any, key string) (map[string]any, error) {
	r, ok := asMap(mapping(answer)[key])
	if !ok {
		return nil, newError(ErrDevice, "the device's event record has no %q", key)
	}
	return r, nil
}

// systemEvent is an event from the system log: a relay change, a power-up or a
// clock change.
func systemEvent(answer any) (RelayEvent, error) {
	data, err := eventRecord(answer, "logevents")
	if err != nil {
		return nil, err
	}
	index, err := integer(data, "index", "event record")
	if err != nil {
		return nil, err
	}
	ms, err := integer(data, "utc", "event record")
	if err != nil {
		return nil, err
	}
	at, err := fromMs(ms)
	if err != nil {
		return nil, err
	}
	header := EventHeader{Log: EventLogSystem, Index: int(index), Time: at}
	rawType := text(data, "type")
	old, fresh := hexBytes(data["oldvalue"]), hexBytes(data["newvalue"])
	if rawType == "RELAYCHANGED" {
		before, after := relayBits(old), relayBits(fresh)
		if before != nil && after != nil {
			changes := []RelayChange{}
			for i, on := range after {
				if on != before[i] {
					changes = append(changes, RelayChange{Channel: i + 1, On: on})
				}
			}
			return &RelayChanged{EventHeader: header, Before: before, After: after, Changes: changes}, nil
		}
	}
	kind, known := deviceEvents[rawType]
	if !known {
		kind = DeviceEventKindOther
	}
	e := &DeviceEvent{EventHeader: header, Kind: kind, RawType: rawType}
	if known { // the values of other events have no known layout
		e.ClockBefore, e.ClockAfter = clockBytes(old), msBytes(fresh)
	}
	return e, nil
}

// powerQualityEvent is an event from the power-quality log.
func powerQualityEvent(answer any) (RelayEvent, error) {
	data, err := eventRecord(answer, "logevepqi")
	if err != nil {
		return nil, err
	}
	const where = "power-quality record"
	ms, err := integer(data, "utc", where)
	if err != nil {
		return nil, err
	}
	at, err := fromMs(ms)
	if err != nil {
		return nil, err
	}
	durationMs, err := integer(data, "duration", where)
	if err != nil {
		return nil, err
	}
	rawType := text(data, "type")
	index, err := integer(data, "index", where)
	if err != nil {
		return nil, err
	}
	channel, err := integer(data, "channel", where)
	if err != nil {
		return nil, err
	}
	voltage, err := number(data, "value", where)
	if err != nil {
		return nil, err
	}
	change, err := number(data, "dvss", where)
	if err != nil {
		return nil, err
	}
	kind, ok := pqEvents[rawType]
	if !ok {
		kind = PowerQualityKindOther
	}
	duration := time.Duration(durationMs) * time.Millisecond
	return &PowerQualityEvent{
		EventHeader: EventHeader{Log: EventLogPowerQuality, Index: int(index), Time: at},
		Start:       at.Add(-duration),
		Channel:     int(channel) + 1, // the log counts channels from 0
		Kind:        kind, RawType: rawType, Duration: duration, Voltage: voltage, SteadyStateChange: change,
	}, nil
}

// relayEvent is an event record from either log: "EVENTS" or "EVEPQI".
func relayEvent(log string, answer any) (RelayEvent, error) {
	switch log {
	case systemLog:
		return systemEvent(answer)
	case powerQualityLog:
		return powerQualityEvent(answer)
	}
	return nil, newError(ErrInvalidArgument, "unknown event log %q", log)
}

func hanblueInfo(cloudStatus any) (HANblueInfo, error) {
	s, ok := asMap(cloudStatus)
	if !ok {
		return HANblueInfo{}, newError(ErrDevice, "the device's cloud status is not an object")
	}
	info := HANblueInfo{DeviceID: text(s, "thing_name"), CloudConnected: s["mqtt_connected"] == true}
	// Seconds between meter reads, at least 10.
	if interval, ok := s["publish_frequency"].(float64); ok && interval > 0 {
		info.ReadInterval = time.Duration(math.Round(interval * float64(time.Second))) // rounded, so it encodes back to the same seconds
	}
	return info, nil
}

// meterReading is a meter reading, from the HANblue's snapshot. The snapshot
// uses Matter's units: mV, mA, mW, mVA, mvar, mWh, mvarh, mHz, and power factor
// in 1/10000.
func meterReading(snapshot any) (MeterReading, error) {
	s, ok := asMap(snapshot)
	if !ok {
		return MeterReading{}, newError(ErrDevice, "the device's meter reading is not an object")
	}
	total, phases, tariffs := mapping(s["total"]), mapping(s["phases"]), mapping(s["tariffs"])
	m := MeterReading{Phases: []PhaseReading{}, Tariffs: []TariffReading{}}
	for n := 1; n <= 3; n++ {
		raw, present := phases[fmt.Sprintf("l%d", n)]
		if !present {
			continue
		}
		p := mapping(raw)
		m.Phases = append(m.Phases, PhaseReading{
			Phase:       n,
			Voltage:     scaled(p, "voltage", 1000),       // mV
			Current:     scaled(p, "activeCurrent", 1000), // mA
			ActivePower: scaled(p, "activePower", 1000),   // mW
			PowerFactor: scaled(p, "powerFactor", 10000),  // 1/10000
		})
	}
	for n := 1; n <= 6; n++ {
		t, ok := asMap(tariffs[fmt.Sprintf("t%d", n)])
		if !ok {
			continue
		}
		m.Tariffs = append(m.Tariffs, TariffReading{
			Tariff: n, EnergyImported: scaled(t, "imported", 1000), EnergyExported: scaled(t, "exported", 1000), // mWh
		})
	}
	if len(total) == 0 && len(m.Phases) == 0 && len(m.Tariffs) == 0 {
		return MeterReading{}, newError(ErrNoData, "the HANblue has no meter reading yet")
	}
	if seconds, ok := s["time"].(float64); ok && seconds > 0 {
		at, err := fromMs(int64(math.RoundToEven(seconds * 1000))) // Python's round()
		if err != nil {
			return MeterReading{}, err
		}
		m.Time = &at
	}
	if on, ok := mapping(s["dcp"])["onOff"].(bool); ok {
		m.SupplyOn = &on
	}
	m.ActivePower = scaled(total, "activePower", 1000)
	m.ReactivePower = scaled(total, "reactivePower", 1000)
	m.ApparentPower = scaled(total, "apparentPower", 1000)
	m.Current = scaled(total, "activeCurrent", 1000)
	m.PowerFactor = scaled(total, "powerFactor", 10000)
	m.Frequency = scaled(total, "frequency", 1000)
	m.NeutralCurrent = scaled(total, "neutralCurrent", 1000)
	m.EnergyImported = scaled(total, "cumulativeEnergyImported", 1000)
	m.EnergyExported = scaled(total, "cumulativeEnergyExported", 1000)
	m.ReactiveEnergyImported = scaled(total, "reactiveEnergyImported", 1000)
	m.ReactiveEnergyExported = scaled(total, "reactiveEnergyExported", 1000)
	if tariff, ok := tariffs["activeTariff"].(float64); ok && math.Abs(tariff) < 1<<53 {
		n := int(tariff)
		m.ActiveTariff = &n
	}
	return m, nil
}

// --- helpers

// truthy is Python's truth value of a JSON value.
func truthy(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case float64:
		return x != 0
	case string:
		return x != ""
	case []any:
		return len(x) > 0
	case map[string]any:
		return len(x) > 0
	}
	return true
}

// pyRepr writes a JSON value roughly as Python's repr() would, for messages.
func pyRepr(v any) string {
	switch x := v.(type) {
	case nil:
		return "None"
	case bool:
		if x {
			return "True"
		}
		return "False"
	case string:
		return "'" + x + "'"
	}
	b, err := json.Marshal(v)
	if err != nil {
		return fmt.Sprint(v)
	}
	return string(b)
}

func sortedKeys[V any](m map[int]V) []int {
	keys := make([]int, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Ints(keys)
	return keys
}

func distinctSorted(values []int) []int {
	seen := map[int]bool{}
	var out []int
	for _, v := range values {
		if !seen[v] {
			seen[v] = true
			out = append(out, v)
		}
	}
	sort.Ints(out)
	return out
}

func sameKeys[V any](a map[int]V, b map[int]bool) bool {
	if len(a) != len(b) {
		return false
	}
	for k := range a {
		if !b[k] {
			return false
		}
	}
	return true
}
