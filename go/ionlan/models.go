package ionlan

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// What the clients return. The JSON of each result (encoding/json) has the keys
// of the Python package's to_dict(): snake_case, times as ISO 8601 text in UTC
// with milliseconds, fixed-set values as their strings, durations in seconds.
// The repository's docs/data-model.md describes every field.

// RelayMode is what drives a relay group. Its values are the relay's own names.
type RelayMode string

// The modes. SetMode chooses the first three (CommandableModes); the relay only
// reports the others. A mode this package doesn't know reads as
// RelayModeUnknown.
const (
	// RelayModeSchedule: the relay's schedule drives the group. It ignores switch
	// commands.
	RelayModeSchedule RelayMode = "schedule"
	// RelayModeManualOverride: switch commands drive the group. Choosing it also
	// releases a locked group.
	RelayModeManualOverride RelayMode = "manual_override"
	// RelayModeManaged: the relay's demand management drives the group, within
	// its limits; RelayGroup.ModeCause says why it acted.
	RelayModeManaged RelayMode = "managed"
	// RelayModeScheduleOverride: a switch command on top of the schedule, until
	// the schedule's next event (on firmware built for it). Takes switch
	// commands.
	RelayModeScheduleOverride RelayMode = "schedule_override"
	// RelayModeLocalControl: switched by hand on the panel. Locked.
	RelayModeLocalControl RelayMode = "local_control"
	// RelayModeTimetable: the measuring chip's own timetable.
	RelayModeTimetable RelayMode = "timetable"
	// RelayModeFault: a protection tripped; RelayGroup.ModeCause says which.
	// Locked.
	RelayModeFault RelayMode = "fault"
	// RelayModeUnknown: a mode this package doesn't know. Such a group takes no
	// switch command.
	RelayModeUnknown RelayMode = "unknown"
)

// CommandableModes returns the modes SetMode can choose: RelayModeSchedule,
// RelayModeManualOverride and RelayModeManaged.
func CommandableModes() []RelayMode {
	return []RelayMode{RelayModeSchedule, RelayModeManualOverride, RelayModeManaged}
}

// Commandable reports whether SetMode can choose the mode.
func (m RelayMode) Commandable() bool {
	return m == RelayModeSchedule || m == RelayModeManualOverride || m == RelayModeManaged
}

// Locked reports whether a group in this mode takes no command until it is
// released: RelayModeFault and RelayModeLocalControl.
func (m RelayMode) Locked() bool { return m == RelayModeFault || m == RelayModeLocalControl }

// Switchable reports whether the switch methods can switch a group in this mode:
// RelayModeManualOverride and RelayModeScheduleOverride.
func (m RelayMode) Switchable() bool {
	return m == RelayModeManualOverride || m == RelayModeScheduleOverride
}

// EventLog is one of the relay's two event logs.
type EventLog string

// The logs.
const (
	// EventLogSystem holds relay changes, power-ups and clock changes.
	EventLogSystem EventLog = "system"
	// EventLogPowerQuality holds voltage events.
	EventLogPowerQuality EventLog = "power_quality"
)

// DeviceEventKind is what a DeviceEvent says happened.
type DeviceEventKind string

// The kinds. DeviceEventKindOther stands for a kind this package doesn't know;
// DeviceEvent.RawType then holds the relay's own name for it.
const (
	DeviceEventKindPowerUp           DeviceEventKind = "power_up"
	DeviceEventKindClockChanged      DeviceEventKind = "clock_changed"
	DeviceEventKindClockSynchronized DeviceEventKind = "clock_synchronized"
	DeviceEventKindOther             DeviceEventKind = "other"
)

// PowerQualityKind is the kind of a voltage event, named as in IEC 61000-4-30.
type PowerQualityKind string

// The kinds. PowerQualityKindOther stands for a kind this package doesn't know;
// PowerQualityEvent.RawType then holds the relay's own name for it.
const (
	PowerQualityKindInterruption       PowerQualityKind = "interruption"
	PowerQualityKindDip                PowerQualityKind = "dip"
	PowerQualityKindSwell              PowerQualityKind = "swell"
	PowerQualityKindRapidVoltageChange PowerQualityKind = "rapid_voltage_change"
	PowerQualityKindOther              PowerQualityKind = "other"
)

// EventType tells the three kinds of relay event apart, as their JSON "type".
type EventType string

// The event types.
const (
	EventTypeRelayChanged      EventType = "relay_changed"
	EventTypeDeviceEvent       EventType = "device_event"
	EventTypePowerQualityEvent EventType = "power_quality_event"
)

// isoTime writes a time as the other packages do: ISO 8601 in UTC with
// milliseconds (truncated, as Python's isoformat() does).
func isoTime(t time.Time) string { return t.UTC().Format("2006-01-02T15:04:05.000Z") }

func isoTimeOrNil(t *time.Time) *string {
	if t == nil {
		return nil
	}
	s := isoTime(*t)
	return &s
}

// RelayInfo is what SmartRelay.Info returns.
type RelayInfo struct {
	// SerialNumber is as printed on the device.
	SerialNumber string `json:"serial_number"`
	// FirmwareVersion is the version of the firmware that runs the LAN API; empty
	// when the relay doesn't say.
	FirmwareVersion string `json:"firmware_version"`
	// ControllerVersion is the version of the measuring chip's firmware.
	ControllerVersion string `json:"controller_version"`
	// Interfaces are the network interfaces the firmware supports: "ethernet",
	// "wifi".
	Interfaces []string `json:"interfaces"`
	// PasscodeRequired is whether requests need the passcode.
	PasscodeRequired bool `json:"passcode_required"`
	// Clock is the relay's clock when it answered; nil when it isn't set.
	Clock *time.Time `json:"clock"`
}

// MarshalJSON writes the clock as the other packages do.
func (i RelayInfo) MarshalJSON() ([]byte, error) {
	type plain RelayInfo
	return json.Marshal(struct {
		plain
		Clock *string `json:"clock"`
	}{plain(i), isoTimeOrNil(i.Clock)})
}

// ChannelReading is one of a RelayReading's four channels. Values are in SI
// units; active power and power factor are negative while the circuit exports.
type ChannelReading struct {
	// Channel is 1 to 4.
	Channel int `json:"channel"`
	// Group is the relay group the channel is in.
	Group int `json:"group"`
	// RelayOn is whether the channel's relay is closed, so power flows.
	RelayOn bool `json:"relay_on"`
	// Voltage is the RMS voltage, V.
	Voltage float64 `json:"voltage"`
	// Current is the RMS current, A.
	Current float64 `json:"current"`
	// ActivePower is in W, negative while exporting.
	ActivePower float64 `json:"active_power"`
	// ApparentPower is in VA.
	ApparentPower float64 `json:"apparent_power"`
	// PowerFactor is -1 to 1, negative while exporting.
	PowerFactor float64 `json:"power_factor"`
	// Frequency is in Hz.
	Frequency float64 `json:"frequency"`
	// EnergyImported is the channel's import counter, Wh.
	EnergyImported float64 `json:"energy_imported"`
	// EnergyExported is the channel's export counter, Wh.
	EnergyExported float64 `json:"energy_exported"`
	// VoltageTHD is the total harmonic distortion of the voltage, as a ratio:
	// 0.03 is 3 %.
	VoltageTHD float64 `json:"voltage_thd"`
	// CurrentTHD is the total harmonic distortion of the current, as a ratio.
	CurrentTHD float64 `json:"current_thd"`
}

// RelayGroup is one of a reading's relay groups. The channels of a group switch
// together, and the group has one mode.
type RelayGroup struct {
	// Group is 1 to 4.
	Group int `json:"group"`
	// Channels are the channels in the group, in order.
	Channels []int `json:"channels"`
	// On is whether the group's relays are on, as the relay reports them.
	On bool `json:"on"`
	// Pending is the state a switch command is still moving the relays to; nil
	// when no command is under way.
	Pending *bool `json:"pending"`
	// Mode is what drives the group.
	Mode RelayMode `json:"mode"`
	// ModeCause is why demand management acted or a protection tripped, such as
	// "demandcontrol" or "overvoltage", as the relay words it; "" otherwise.
	ModeCause string `json:"mode_cause"`
	// ModePending is the mode a mode change is still on its way to; "" when none
	// is.
	ModePending RelayMode `json:"mode_pending"`
}

// Locked reports whether the group takes no command until
// SetMode(ctx, RelayModeManualOverride, group) releases it: true for
// RelayModeFault and RelayModeLocalControl.
func (g RelayGroup) Locked() bool { return g.Mode.Locked() }

// Switchable reports whether the switch methods can switch the group: true for
// RelayModeManualOverride and RelayModeScheduleOverride.
func (g RelayGroup) Switchable() bool { return g.Mode.Switchable() }

// MarshalJSON writes the group as the other packages do: an empty cause or
// pending mode as null, and Locked and Switchable as fields.
func (g RelayGroup) MarshalJSON() ([]byte, error) {
	type plain RelayGroup
	var cause, pending *string
	if g.ModeCause != "" {
		cause = &g.ModeCause
	}
	if g.ModePending != "" {
		s := string(g.ModePending)
		pending = &s
	}
	channels := g.Channels
	if channels == nil {
		channels = []int{}
	}
	return json.Marshal(struct {
		plain
		Channels    []int   `json:"channels"`
		ModeCause   *string `json:"mode_cause"`
		ModePending *string `json:"mode_pending"`
		Locked      bool    `json:"locked"`
		Switchable  bool    `json:"switchable"`
	}{plain(g), channels, cause, pending, g.Locked(), g.Switchable()})
}

// modeName is the mode as the relay names it, with its cause: "fault_overvoltage".
func (g RelayGroup) modeName() string {
	if g.ModeCause != "" {
		return string(g.Mode) + "_" + g.ModeCause
	}
	return string(g.Mode)
}

// RelayReading is what SmartRelay.Read and Watch return, and what the switch
// methods and SetMode return once the relay reports the change. The relay
// refreshes its measurements every 3 seconds.
type RelayReading struct {
	// Time is when the relay measured.
	Time time.Time `json:"time"`
	// Stale is true when the measurements are more than 30 seconds old, which
	// points to a fault inside the relay.
	Stale bool `json:"stale"`
	// Channels are the four channels, in order: the first is channel 1.
	Channels []ChannelReading `json:"channels"`
	// Groups are the relay groups that exist, in order of their numbers.
	Groups []RelayGroup `json:"groups"`
	// ActivePower is the sum over the four channels, W.
	ActivePower float64 `json:"active_power"`
	// EnergyImported is summed the same way, Wh.
	EnergyImported float64 `json:"energy_imported"`
	// EnergyExported is summed the same way, Wh.
	EnergyExported float64 `json:"energy_exported"`
}

// MarshalJSON writes the time as the other packages do.
func (r RelayReading) MarshalJSON() ([]byte, error) {
	type plain RelayReading
	return json.Marshal(struct {
		plain
		Time string `json:"time"`
	}{plain(r), isoTime(r.Time)})
}

// Channel returns the reading of channel number (1 to 4), or an ErrChannel
// error.
func (r RelayReading) Channel(number int) (ChannelReading, error) {
	if number < 1 || number > len(r.Channels) {
		return ChannelReading{}, noChannel(number, len(r.Channels))
	}
	return r.Channels[number-1], nil
}

// Group returns relay group number, or an ErrGroup error when the group has no
// channels.
func (r RelayReading) Group(number int) (RelayGroup, error) { return pickGroup(r.Groups, number) }

func noChannel(number, count int) *Error {
	return newError(ErrChannel, "there is no channel %d: channels are numbered 1 to %d", number, count)
}

func pickGroup(groups []RelayGroup, number int) (RelayGroup, error) {
	for _, g := range groups {
		if g.Group == number {
			return g, nil
		}
	}
	existing := make([]string, len(groups))
	for i, g := range groups {
		existing[i] = fmt.Sprint(g.Group)
	}
	list := strings.Join(existing, ", ")
	if list == "" {
		list = "none"
	}
	if number >= 1 && number <= maxGroup {
		return RelayGroup{}, newError(ErrGroup, "group %d has no channels, so it doesn't exist; the relay's groups: %s", number, list)
	}
	return RelayGroup{}, newError(ErrGroup, "there is no group %d: groups are numbered 1 to 4; the relay's groups: %s", number, list)
}

// ChannelHarmonics is the spectrum of one channel's voltage and current.
//
// Each holds 51 numbers: index 0 is the DC component and index n harmonic n, so
// index 1 is the fundamental. They are magnitudes on the relay's own scale,
// from 0 to 1, as the relay reports them. Divide by index 1 to get each
// harmonic as a share of the fundamental.
type ChannelHarmonics struct {
	// Channel is 1 to 4.
	Channel int `json:"channel"`
	// Voltage is the voltage's spectrum.
	Voltage []float64 `json:"voltage"`
	// Current is the current's spectrum.
	Current []float64 `json:"current"`
}

// RelayHarmonics is what SmartRelay.ReadHarmonics returns.
type RelayHarmonics struct {
	// Stale is true when the relay's measurements are more than 30 seconds old,
	// which points to a fault inside the relay.
	Stale bool `json:"stale"`
	// Channels are the four channels, in order.
	Channels []ChannelHarmonics `json:"channels"`
}

// Channel returns the harmonics of channel number (1 to 4), or an ErrChannel
// error.
func (h RelayHarmonics) Channel(number int) (ChannelHarmonics, error) {
	if number < 1 || number > len(h.Channels) {
		return ChannelHarmonics{}, noChannel(number, len(h.Channels))
	}
	return h.Channels[number-1], nil
}

// EventCursor is a position in the relay's two event logs: the next record to
// read from each. Save an event's cursor (encoding/json writes it as the Python
// package does) and pass it back to SmartRelay.Events to resume after a
// restart. A cursor of zeros starts with the oldest records the relay keeps.
type EventCursor struct {
	// System is the next record of the system log.
	System int `json:"system"`
	// PowerQuality is the next record of the power-quality log.
	PowerQuality int `json:"power_quality"`
}

// EventHeader holds what every relay event has.
type EventHeader struct {
	// Log is the log the record came from: EventLogPowerQuality for a
	// PowerQualityEvent, EventLogSystem for the others.
	Log EventLog `json:"log"`
	// Index is the record's number in that log.
	Index int `json:"index"`
	// Time is when it happened. For a power-quality event: when the event ended
	// and the relay logged it.
	Time time.Time `json:"time"`
	// Cursor is where SmartRelay.Events resumes after this event; nil on an
	// event that didn't come from Events.
	Cursor *EventCursor `json:"cursor,omitempty"`
}

// Header returns the fields every event has.
func (h EventHeader) Header() EventHeader { return h }

// RelayEvent is an event from the relay's logs: a *RelayChanged, a
// *DeviceEvent or a *PowerQualityEvent. Tell them apart with a type switch or
// Type(). A minor release may add types of event: skip the ones you don't
// know.
type RelayEvent interface {
	// Type is the event's JSON "type".
	Type() EventType
	// Header returns the fields every event has.
	Header() EventHeader
	withCursor(EventCursor) RelayEvent
}

// RelayChange is one channel's relay switching.
type RelayChange struct {
	// Channel is 1 to 4.
	Channel int `json:"channel"`
	// On is the channel's new state.
	On bool `json:"on"`
}

// RelayChanged says relays switched, for whatever reason: a command, the
// schedule, demand management or a protection. The relay logs the change per
// channel, so a group's switch shows as each of its channels switching.
type RelayChanged struct {
	EventHeader
	// Before is each channel's relay before the change: true is on.
	Before []bool `json:"before"`
	// After is each channel's relay after the change.
	After []bool `json:"after"`
	// Changes are the channels that switched.
	Changes []RelayChange `json:"changes"`
}

// Type returns EventTypeRelayChanged.
func (*RelayChanged) Type() EventType { return EventTypeRelayChanged }

func (e *RelayChanged) withCursor(c EventCursor) RelayEvent {
	copied := *e
	copied.Cursor = &c
	return &copied
}

// MarshalJSON writes the event as the other packages do.
func (e *RelayChanged) MarshalJSON() ([]byte, error) {
	type plain RelayChanged
	changes := e.Changes
	if changes == nil {
		changes = []RelayChange{}
	}
	return json.Marshal(struct {
		Type EventType `json:"type"`
		plain
		Time    string        `json:"time"`
		Changes []RelayChange `json:"changes"`
	}{EventTypeRelayChanged, plain(*e), isoTime(e.Time), changes})
}

// DeviceEvent says the relay powered up, or its clock was set or synchronised.
type DeviceEvent struct {
	EventHeader
	// Kind is what happened.
	Kind DeviceEventKind `json:"kind"`
	// RawType is the event's type as the relay names it.
	RawType string `json:"raw_type"`
	// ClockBefore is the relay's clock before the event, if the relay logged it.
	ClockBefore *time.Time `json:"clock_before"`
	// ClockAfter is the relay's clock after the event, if the relay logged it.
	ClockAfter *time.Time `json:"clock_after"`
}

// Type returns EventTypeDeviceEvent.
func (*DeviceEvent) Type() EventType { return EventTypeDeviceEvent }

func (e *DeviceEvent) withCursor(c EventCursor) RelayEvent {
	copied := *e
	copied.Cursor = &c
	return &copied
}

// MarshalJSON writes the event as the other packages do.
func (e *DeviceEvent) MarshalJSON() ([]byte, error) {
	type plain DeviceEvent
	return json.Marshal(struct {
		Type EventType `json:"type"`
		plain
		Time        string  `json:"time"`
		ClockBefore *string `json:"clock_before"`
		ClockAfter  *string `json:"clock_after"`
	}{EventTypeDeviceEvent, plain(*e), isoTime(e.Time), isoTimeOrNil(e.ClockBefore), isoTimeOrNil(e.ClockAfter)})
}

// PowerQualityEvent is a voltage event on one channel.
type PowerQualityEvent struct {
	EventHeader
	// Start is when the event started: Time minus Duration.
	Start time.Time `json:"start"`
	// Channel is 1 to 4.
	Channel int `json:"channel"`
	// Kind is what happened.
	Kind PowerQualityKind `json:"kind"`
	// RawType is the event's type as the relay names it.
	RawType string `json:"raw_type"`
	// Duration is how long the event lasted. Its JSON is in seconds.
	Duration time.Duration `json:"duration"`
	// Voltage is the residual voltage of a dip or an interruption, the peak of a
	// swell, the largest change of a rapid voltage change, V.
	Voltage float64 `json:"voltage"`
	// SteadyStateChange is the difference between the steady voltages before and
	// after the event, V.
	SteadyStateChange float64 `json:"steady_state_change"`
}

// Type returns EventTypePowerQualityEvent.
func (*PowerQualityEvent) Type() EventType { return EventTypePowerQualityEvent }

func (e *PowerQualityEvent) withCursor(c EventCursor) RelayEvent {
	copied := *e
	copied.Cursor = &c
	return &copied
}

// MarshalJSON writes the event as the other packages do, with the duration in
// seconds.
func (e *PowerQualityEvent) MarshalJSON() ([]byte, error) {
	type plain PowerQualityEvent
	return json.Marshal(struct {
		Type EventType `json:"type"`
		plain
		Time     string  `json:"time"`
		Start    string  `json:"start"`
		Duration float64 `json:"duration"`
	}{EventTypePowerQualityEvent, plain(*e), isoTime(e.Time), isoTime(e.Start), jsonSeconds(e.Duration)})
}

// jsonSeconds is d in seconds, as the Python package writes it. One division,
// as Python's duration_ms / 1000: Duration.Seconds() adds the fraction to the
// whole seconds, and that sum can end in another last digit (1.118 s would be
// 1.1179999999999999).
func jsonSeconds(d time.Duration) float64 { return float64(d) / float64(time.Second) }

// HANblueInfo is what HANblue.Info returns.
type HANblueInfo struct {
	// DeviceID is the HANblue's ID in the iON cloud, usually its MAC address.
	DeviceID string `json:"device_id"`
	// CloudConnected is whether it is connected to the iON cloud right now.
	CloudConnected bool `json:"cloud_connected"`
	// ReadInterval is how often the HANblue reads the meter; 0 if it doesn't say.
	// Its JSON is in seconds, or null.
	ReadInterval time.Duration `json:"read_interval"`
}

// MarshalJSON writes the read interval as the other packages do.
func (i HANblueInfo) MarshalJSON() ([]byte, error) {
	type plain HANblueInfo
	var interval *float64
	if i.ReadInterval > 0 {
		s := jsonSeconds(i.ReadInterval)
		interval = &s
	}
	return json.Marshal(struct {
		plain
		ReadInterval *float64 `json:"read_interval"`
	}{plain(i), interval})
}

// MeterReading is what HANblue.Read and Watch return: what the meter reported
// when the HANblue last read it. A field is nil when the meter doesn't report
// it.
type MeterReading struct {
	// Time is the meter's own clock when it was read; nil when it isn't set.
	Time *time.Time `json:"time"`
	// SupplyOn is whether the meter's own breaker lets power through.
	SupplyOn *bool `json:"supply_on"`
	// ActivePower is for the whole installation, W, negative while exporting.
	ActivePower *float64 `json:"active_power"`
	// ReactivePower is in var.
	ReactivePower *float64 `json:"reactive_power"`
	// ApparentPower is in VA.
	ApparentPower *float64 `json:"apparent_power"`
	// Current is summed over the phases, A.
	Current *float64 `json:"current"`
	// PowerFactor is 0 to 1.
	PowerFactor *float64 `json:"power_factor"`
	// Frequency is in Hz.
	Frequency *float64 `json:"frequency"`
	// NeutralCurrent is in A.
	NeutralCurrent *float64 `json:"neutral_current"`
	// EnergyImported is the meter's import counter over all tariffs, Wh.
	EnergyImported *float64 `json:"energy_imported"`
	// EnergyExported is the meter's export counter over all tariffs, Wh.
	EnergyExported *float64 `json:"energy_exported"`
	// ReactiveEnergyImported is in varh.
	ReactiveEnergyImported *float64 `json:"reactive_energy_imported"`
	// ReactiveEnergyExported is in varh.
	ReactiveEnergyExported *float64 `json:"reactive_energy_exported"`
	// Phases are the phases the meter reports, in order.
	Phases []PhaseReading `json:"phases"`
	// ActiveTariff is the tariff (rate) in force, numbered from 1.
	ActiveTariff *int `json:"active_tariff"`
	// Tariffs are the counters of each tariff the meter reports.
	Tariffs []TariffReading `json:"tariffs"`
}

// MarshalJSON writes the time as the other packages do.
func (m MeterReading) MarshalJSON() ([]byte, error) {
	type plain MeterReading
	phases, tariffs := m.Phases, m.Tariffs
	if phases == nil {
		phases = []PhaseReading{}
	}
	if tariffs == nil {
		tariffs = []TariffReading{}
	}
	return json.Marshal(struct {
		plain
		Time    *string         `json:"time"`
		Phases  []PhaseReading  `json:"phases"`
		Tariffs []TariffReading `json:"tariffs"`
	}{plain(m), isoTimeOrNil(m.Time), phases, tariffs})
}

// PhaseReading is one phase of a MeterReading.
type PhaseReading struct {
	// Phase is 1 to 3: L1 to L3.
	Phase int `json:"phase"`
	// Voltage is in V.
	Voltage *float64 `json:"voltage"`
	// Current is in A.
	Current *float64 `json:"current"`
	// ActivePower is in W, negative while exporting.
	ActivePower *float64 `json:"active_power"`
	// PowerFactor is 0 to 1.
	PowerFactor *float64 `json:"power_factor"`
}

// TariffReading is one tariff's counters in a MeterReading.
type TariffReading struct {
	// Tariff is numbered from 1.
	Tariff int `json:"tariff"`
	// EnergyImported is this tariff's import counter, Wh.
	EnergyImported *float64 `json:"energy_imported"`
	// EnergyExported is this tariff's export counter, Wh.
	EnergyExported *float64 `json:"energy_exported"`
}
