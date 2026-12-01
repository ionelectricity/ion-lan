/**
 * What the devices report, as plain read-only objects.
 *
 * Units are SI, with energy in watt-hours: V, A, W, VA, var, Wh, varh, Hz and
 * seconds. Power factor and harmonic distortion are plain ratios. Times are
 * `Date` objects. Channels, relay groups, phases and tariffs are numbered from
 * 1, as on the device. The Python package returns the same values, with
 * snake_case names.
 */

const MODES = {
  SCHEDULE: 'schedule',
  MANUAL_OVERRIDE: 'manual_override',
  MANAGED: 'managed',
  SCHEDULE_OVERRIDE: 'schedule_override',
  LOCAL_CONTROL: 'local_control',
  TIMETABLE: 'timetable',
  FAULT: 'fault',
  UNKNOWN: 'unknown',
} as const;

/**
 * What drives a relay group. The values are the names the relay uses.
 *
 * Modes setMode() can choose (`RelayMode.COMMANDABLE`): SCHEDULE (the relay's
 * schedule switches the group), MANUAL_OVERRIDE (switch commands switch the
 * group; choosing it also releases a locked group) and MANAGED (the relay's
 * demand management switches the group, within the limits it was given;
 * `modeCause` says why, when it acts).
 *
 * Modes the relay only reports: SCHEDULE_OVERRIDE (a switch command on top of
 * the schedule, until the schedule's next event; only on firmware built for it),
 * TIMETABLE (the measuring chip's own timetable), LOCAL_CONTROL (someone
 * switched the group by hand on the panel; locked), FAULT (a protection
 * tripped, `modeCause` says which; locked) and UNKNOWN (a mode this library
 * doesn't know, or no channel to read).
 */
export type RelayMode = (typeof MODES)[keyof typeof MODES];

export const RelayMode: typeof MODES & { readonly COMMANDABLE: readonly RelayMode[] } = Object.freeze({
  ...MODES,
  COMMANDABLE: Object.freeze([MODES.SCHEDULE, MODES.MANUAL_OVERRIDE, MODES.MANAGED] as RelayMode[]),
});

/** The relay keeps two event logs: system events and power-quality events. */
export const EventLog = { SYSTEM: 'system', POWER_QUALITY: 'power_quality' } as const;
export type EventLog = (typeof EventLog)[keyof typeof EventLog];

export const DeviceEventKind = {
  POWER_UP: 'power_up',
  CLOCK_CHANGED: 'clock_changed',
  CLOCK_SYNCHRONIZED: 'clock_synchronized',
  OTHER: 'other',
} as const;
export type DeviceEventKind = (typeof DeviceEventKind)[keyof typeof DeviceEventKind];

/** Voltage events, named as in IEC 61000-4-30. */
export const PowerQualityKind = {
  INTERRUPTION: 'interruption',
  DIP: 'dip',
  SWELL: 'swell',
  RAPID_VOLTAGE_CHANGE: 'rapid_voltage_change',
  OTHER: 'other',
} as const;
export type PowerQualityKind = (typeof PowerQualityKind)[keyof typeof PowerQualityKind];

/** What a relay says about itself. */
export interface RelayInfo {
  /** As printed on the device. */
  readonly serialNumber: string;
  /** Version of the firmware that runs the network side (the LAN API), or "" if
   * the relay doesn't say. */
  readonly firmwareVersion: string;
  /** Version of the measuring chip's firmware. */
  readonly controllerVersion: string;
  /** Network interfaces the firmware supports: "ethernet", "wifi". */
  readonly interfaces: readonly string[];
  /** Whether requests need the device's passcode. */
  readonly passcodeRequired: boolean;
  /** The device's clock when it answered, or null if it isn't set. */
  readonly clock: Date | null;
}

/** One channel of a relay reading. */
export interface ChannelReading {
  /** 1 to 4. */
  readonly channel: number;
  /** The relay group the channel is in, 1 to 4. */
  readonly group: number;
  /** Whether the channel's relay is closed (power flows). */
  readonly relayOn: boolean;
  /** V RMS. */
  readonly voltage: number;
  /** A RMS. */
  readonly current: number;
  /** W, negative while the circuit exports (a solar inverter, say). */
  readonly activePower: number;
  /** VA. */
  readonly apparentPower: number;
  /** -1 to 1, negative while exporting. */
  readonly powerFactor: number;
  /** Hz. */
  readonly frequency: number;
  /** Wh, the device's import counter. */
  readonly energyImported: number;
  /** Wh, the device's export counter. */
  readonly energyExported: number;
  /** Total harmonic distortion of the voltage, as a ratio (0.03 is 3 %). */
  readonly voltageThd: number;
  /** Total harmonic distortion of the current, as a ratio. */
  readonly currentThd: number;
}

/**
 * A relay group: channels whose relays switch together, with one mode. Each
 * channel is in one group, and a group exists while a channel is in it. An
 * installer sets the groups up; as the relay leaves the factory, each channel
 * is a group of its own.
 */
export interface RelayGroup {
  /** 1 to 4. */
  readonly group: number;
  /** The channels in the group, in order. */
  readonly channels: readonly number[];
  /** Whether the group's relays are on (closed), as the relay reports them. */
  readonly on: boolean;
  /** The state a switch command is still moving the relays to, or null when no
   * command is under way. */
  readonly pending: boolean | null;
  /** What drives the group (see RelayMode). */
  readonly mode: RelayMode;
  /** Why demand management acted or a protection tripped, as the relay names it
   * ("demandcontrol", "overvoltage", ...); null otherwise. */
  readonly modeCause: string | null;
  /** The mode a mode change is still on its way to, or null. */
  readonly modePending: RelayMode | null;
  /** The group takes no command until it is released (FAULT, LOCAL_CONTROL). */
  readonly locked: boolean;
  /** The group takes switch commands (MANUAL_OVERRIDE, SCHEDULE_OVERRIDE). */
  readonly switchable: boolean;
}

/** A relay's live measurements and the state of its relay groups. The device
 * refreshes its measurements every 3 seconds. */
export interface RelayReading {
  /** When the device measured. */
  readonly time: Date;
  /** True when the measurements are more than 30 seconds old, which points
   * to a fault inside the device. */
  readonly stale: boolean;
  /** The four channels, in order: `channels[0]` is channel 1. */
  readonly channels: readonly ChannelReading[];
  /** The relay groups that exist, in order. */
  readonly groups: readonly RelayGroup[];
  /** W, the sum over the four channels. */
  readonly activePower: number;
  /** Wh, summed the same way. */
  readonly energyImported: number;
  /** Wh, summed the same way. */
  readonly energyExported: number;
  /** The reading of channel `n` (1 to 4). Throws ChannelError for another number. */
  channel(n: number): ChannelReading;
  /** Relay group `n`. Throws GroupError if the group has no channels. */
  group(n: number): RelayGroup;
}

/** The spectrum of one channel's voltage and current. Each is 51 numbers:
 * index 0 is the DC component and index n the nth harmonic, so index 1 is the
 * fundamental. They are magnitudes on the relay's own scale, from 0 to 1, as
 * the relay reports them. Divide by index 1 to get each harmonic as a share of
 * the fundamental. */
export interface ChannelHarmonics {
  /** 1 to 4. */
  readonly channel: number;
  /** The voltage's spectrum. */
  readonly voltage: readonly number[];
  /** The current's spectrum. */
  readonly current: readonly number[];
}

/** The harmonics of each channel, from the relay's latest spectrum. */
export interface RelayHarmonics {
  /** True when the relay's measurements are more than 30 seconds old, which
   * points to a fault inside the device. */
  readonly stale: boolean;
  /** The four channels, in order: `channels[0]` is channel 1. */
  readonly channels: readonly ChannelHarmonics[];
}

/** A position in the relay's two event logs: the index of the next record to
 * read from each. Save it (it's plain JSON) to resume events() where you left off. */
export interface EventCursor {
  readonly system: number;
  readonly powerQuality: number;
}

/** One channel's relay switching. */
export interface RelayChange {
  readonly channel: number;
  readonly on: boolean;
}

/** One or more relays switched, for any reason: a command, the timetable or the
 * device's protection. */
export interface RelayChanged {
  readonly type: 'relay_changed';
  readonly log: 'system';
  /** The record's number in the system event log. */
  readonly index: number;
  /** When the relays switched. */
  readonly time: Date;
  /** Each channel's relay before (true is on). */
  readonly before: readonly boolean[];
  /** Each channel's relay after. */
  readonly after: readonly boolean[];
  /** The channels that switched, with their new state. */
  readonly changes: readonly RelayChange[];
  /** Where events() resumes after this event. Only on events from events(). */
  readonly cursor?: EventCursor;
}

/** A system event other than a relay change: power-up or clock change. */
export interface DeviceEvent {
  readonly type: 'device_event';
  readonly log: 'system';
  readonly index: number;
  readonly time: Date;
  readonly kind: DeviceEventKind;
  /** The event type as the device names it. */
  readonly rawType: string;
  /** The device clock before the event, if the device logged it. */
  readonly clockBefore: Date | null;
  /** The device clock after the event, if the device logged it. */
  readonly clockAfter: Date | null;
  readonly cursor?: EventCursor;
}

/** A voltage event on one channel, from the power-quality log. */
export interface PowerQualityEvent {
  readonly type: 'power_quality_event';
  readonly log: 'power_quality';
  readonly index: number;
  /** When the event ended and the device logged it. */
  readonly time: Date;
  /** When it started (time minus duration). */
  readonly start: Date;
  /** 1 to 4. */
  readonly channel: number;
  readonly kind: PowerQualityKind;
  readonly rawType: string;
  /** Seconds. */
  readonly duration: number;
  /** V. The residual voltage of a dip or an interruption, the peak of a swell,
   * the largest change of a rapid voltage change. */
  readonly voltage: number;
  /** V, the difference between the steady voltages before and after the event. */
  readonly steadyStateChange: number;
  readonly cursor?: EventCursor;
}

/** What events() yields. Tell them apart by `type`. */
export type RelayEvent = RelayChanged | DeviceEvent | PowerQualityEvent;

/** One phase of a meter reading. null means the meter didn't report it. */
export interface PhaseReading {
  /** 1 to 3 (L1 to L3). */
  readonly phase: number;
  /** V. */
  readonly voltage: number | null;
  /** A. */
  readonly current: number | null;
  /** W, negative while exporting. */
  readonly activePower: number | null;
  /** 0 to 1. */
  readonly powerFactor: number | null;
}

/** The energy counters of one tariff (rate), in Wh. */
export interface TariffReading {
  readonly tariff: number;
  readonly energyImported: number | null;
  readonly energyExported: number | null;
}

/** What a HANblue says about itself. */
export interface HANblueInfo {
  /** The device's ID in the iON cloud (usually its MAC address). */
  readonly deviceId: string;
  /** Whether it is connected to the iON cloud right now. */
  readonly cloudConnected: boolean;
  /** Seconds between meter readings, or null if it didn't say. */
  readonly readInterval: number | null;
}

/** A reading of the electricity meter the HANblue is plugged into. Each value
 * is null when the meter doesn't report it. */
export interface MeterReading {
  /** The meter's clock when it was read, or null if it isn't set. */
  readonly time: Date | null;
  /** Whether the meter's own breaker lets power through. */
  readonly supplyOn: boolean | null;
  /** W, the whole installation; negative while exporting. */
  readonly activePower: number | null;
  /** var. */
  readonly reactivePower: number | null;
  /** VA. */
  readonly apparentPower: number | null;
  /** A, summed over the phases. */
  readonly current: number | null;
  /** 0 to 1. */
  readonly powerFactor: number | null;
  /** Hz. */
  readonly frequency: number | null;
  /** A. */
  readonly neutralCurrent: number | null;
  /** Wh, the meter's import counter over all tariffs. */
  readonly energyImported: number | null;
  /** Wh. */
  readonly energyExported: number | null;
  /** varh. */
  readonly reactiveEnergyImported: number | null;
  /** varh. */
  readonly reactiveEnergyExported: number | null;
  /** The phases the meter reports, in order. */
  readonly phases: readonly PhaseReading[];
  /** The tariff (rate) in force, numbered from 1. */
  readonly activeTariff: number | null;
  /** The energy counters of each tariff the meter reports. */
  readonly tariffs: readonly TariffReading[];
}
