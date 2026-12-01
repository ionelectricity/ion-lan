/**
 * What API v4 returns, as plain read-only objects.
 *
 * Units are SI, with energy in watt-hours: V, A, W, VA, var, Wh, Hz and
 * seconds. Power factor and harmonic distortion are plain ratios. Times are
 * `Date` objects. Channels, relay groups, phases and tariffs are numbered from
 * 1, as on the devices.
 *
 * A value the device didn't send, or sent in a form this library can't read,
 * is null. What this library doesn't decode, because its meaning or unit isn't
 * confirmed (cloud/docs/device-data.md marks it unverified), stays in a `raw`
 * object, exactly as API v4 sent it. The Python package returns the same
 * values, with snake_case names.
 */

/** The two kinds of device API v4 serves, as they appear in its URLs. */
export const DeviceType = { HANBLUE: 'hanblue', SMART_RELAY: 'smart-relay' } as const;
export type DeviceType = (typeof DeviceType)[keyof typeof DeviceType];

/**
 * What drives a relay group, as the relay's shadow reports it (relayMode).
 * Commands can set four of them: SCHEDULE, MANUAL_OVERRIDE, MANAGED and UNLOCK.
 *
 * - MANUAL_OVERRIDE: the group follows on and off commands.
 * - SCHEDULE: the relay switches the group from its schedule.
 * - SCHEDULE_OVERRIDE: a command on top of the schedule, until the schedule's
 *   next event (only in firmware built with timetable overrides).
 * - MANAGED: the relay's demand-side management drives the group.
 * - TIMETABLE: the measuring board's own timetable; it takes no command from the cloud.
 * - LOCAL_CONTROL: switched by hand on the device; locked.
 * - FAULT: tripped by a protection; locked.
 * - UNLOCK: released after an unlock, until a mode is set.
 * - OTHER: a mode this version doesn't know; the group's rawMode has its name.
 */
export const GroupMode = {
  MANUAL_OVERRIDE: 'manual_override',
  SCHEDULE: 'schedule',
  SCHEDULE_OVERRIDE: 'schedule_override',
  MANAGED: 'managed',
  TIMETABLE: 'timetable',
  LOCAL_CONTROL: 'local_control',
  FAULT: 'fault',
  UNLOCK: 'unlock',
  OTHER: 'other',
} as const;
export type GroupMode = (typeof GroupMode)[keyof typeof GroupMode];

/** The modes a command can set. */
export type CommandMode = 'schedule' | 'manual_override' | 'managed' | 'unlock';

/**
 * What drives a channel's relay, from the mode byte in relay telemetry:
 * MANAGED (demand-side management), TIMETABLE (the measuring board's own
 * timetable), EXTERNAL (the relay's main processor, which follows the cloud,
 * the app and its schedule), UNLOCK, LOCAL_CONTROL, FAULT, or OTHER (a value
 * with no known meaning).
 */
export const ChannelMode = {
  MANAGED: 'managed',
  TIMETABLE: 'timetable',
  EXTERNAL: 'external',
  UNLOCK: 'unlock',
  LOCAL_CONTROL: 'local_control',
  FAULT: 'fault',
  OTHER: 'other',
} as const;
export type ChannelMode = (typeof ChannelMode)[keyof typeof ChannelMode];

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

/** JSON values kept as the API sent them. */
export type Raw = Readonly<Record<string, unknown>>;

/** One channel of a relay telemetry message. */
export interface ChannelReading {
  /** 1 to 4. */
  readonly channel: number;
  /** When the channel was sampled. */
  readonly time: Date | null;
  /** Whether the channel's relay is closed (power flows). */
  readonly relayOn: boolean | null;
  /** What drives the relay, from the relay mode byte. */
  readonly mode: ChannelMode | null;
  /** Why, when mode is managed or fault: the cause as the relay spells it in its
   * modes, such as "overvoltage" or "demandcontrol". */
  readonly cause: string | null;
  /** V RMS. */
  readonly voltage: number | null;
  /** A RMS. */
  readonly current: number | null;
  /** W. ion-lan reads it as negative while the circuit exports; for the cloud
   * data the sign convention is unverified. */
  readonly activePower: number | null;
  /** VA. */
  readonly apparentPower: number | null;
  /** -1 to 1. */
  readonly powerFactor: number | null;
  /** Hz. */
  readonly frequency: number | null;
  /** Wh, the relay's import counter. */
  readonly energyImported: number | null;
  /** Wh, the relay's export counter. */
  readonly energyExported: number | null;
  /** Total harmonic distortion of the voltage, as a ratio (0.025 is 2.5 %). */
  readonly voltageThd: number | null;
  /** Total harmonic distortion of the current, as a ratio. */
  readonly currentThd: number | null;
  /** The channel's other keys, not decoded because their meaning or unit is
   * unverified: flag, pap, pam, phase, vsgh1, vsgh2n, isgh1, isgh2n, vh1_real,
   * vh1_imag, ih1_real and ih1_imag. */
  readonly raw: Raw;
}

/** One telemetry message of an iON Smart Relay: the latest sample of each
 * channel, sent once a minute while the relay is connected. The cloud data
 * doesn't say whether a relay is the four-channel or the three-phase variant,
 * so there are no totals: on a three-phase relay channel 4 measures the neutral. */
export interface RelayReading {
  /** The relay's thing name, such as "HB4-59D9D8". */
  readonly deviceId: string;
  /** When the relay sampled channel 1, to the second. */
  readonly time: Date;
  /** The channels in the message, in order (the relay sends all four). */
  readonly channels: readonly ChannelReading[];
  /** The message's other keys, not decoded. */
  readonly raw: Raw;
}

/** One phase of a meter reading. */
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

/** The meter's energy counters for one tariff, in Wh. */
export interface TariffReading {
  readonly tariff: number;
  readonly energyImported: number | null;
  readonly energyExported: number | null;
}

/** One telemetry message of a HANblue Central: a reading of the electricity
 * meter it is plugged into. Each value can be null. */
export interface MeterReading {
  /** The central's thing name (its Wi-Fi MAC address, 12 hex digits). */
  readonly deviceId: string;
  /** The meter's clock. The central reads it as UTC; whether meters keep UTC
   * or local time is unverified. */
  readonly time: Date;
  /** The meter's disconnect control: true when it lets power through. */
  readonly supplyOn: boolean | null;
  /** W, the whole installation; negative while exporting. */
  readonly activePower: number | null;
  /** VA. */
  readonly apparentPower: number | null;
  /** var (never negative: the central computes it from W and VA). */
  readonly reactivePower: number | null;
  /** A. */
  readonly current: number | null;
  /** 0 to 1. */
  readonly powerFactor: number | null;
  /** Wh, the meter's import counter. */
  readonly energyImported: number | null;
  /** Wh, the meter's export counter. */
  readonly energyExported: number | null;
  /** The phases the meter reports, in order. */
  readonly phases: readonly PhaseReading[];
  /** The tariff in force, numbered from 1. */
  readonly activeTariff: number | null;
  /** The counters of each tariff the meter reports. */
  readonly tariffs: readonly TariffReading[];
  /** Keys not decoded, such as the reactive energy counters, whose unit is unverified. */
  readonly raw: Raw;
}

/** A relay group's state in a relay change. */
export interface GroupState {
  /** 1 to 4. The message calls these groups; whether they are groups or
   * channels is unverified. */
  readonly group: number;
  /** True when the relay was closed. */
  readonly on: boolean | null;
  /** The mode as the relay logged it, such as "manual_override". */
  readonly mode: string | null;
}

/** A group whose relay switched. */
export interface GroupChange {
  readonly group: number;
  readonly on: boolean;
}

/** Relays switched, for any reason: a command, a schedule or a protection. */
export interface RelayChanged {
  readonly type: 'relay_changed';
  readonly deviceId: string;
  /** The record's number in the relay's system event log. */
  readonly index: number | null;
  /** When the relay logged it, to the second. */
  readonly time: Date;
  /** Each group's state before. */
  readonly before: readonly GroupState[];
  /** Each group's state after. */
  readonly after: readonly GroupState[];
  /** The groups whose relay switched, with their new state. */
  readonly changes: readonly GroupChange[];
  readonly raw: Raw;
}

/** A system event other than a relay change: power-up or clock change. */
export interface DeviceEvent {
  readonly type: 'device_event';
  readonly deviceId: string;
  readonly index: number | null;
  readonly time: Date;
  readonly kind: DeviceEventKind;
  /** The event type as the relay names it, such as "POWERUP". */
  readonly rawType: string;
  /** The message's other keys, such as `state`, whose meaning is unverified. */
  readonly raw: Raw;
}

/** A voltage event on one channel, from the relay's power-quality log. */
export interface PowerQualityEvent {
  readonly type: 'power_quality_event';
  readonly deviceId: string;
  /** The record's number in the power-quality log. */
  readonly index: number | null;
  /** When the relay logged it, to the second. */
  readonly time: Date;
  /** 1 to 4. */
  readonly channel: number;
  readonly kind: PowerQualityKind;
  /** The event type as the relay names it, such as "DIP". */
  readonly rawType: string;
  /** Seconds. */
  readonly duration: number | null;
  /** V. The residual voltage of a dip or an interruption, the peak of a swell,
   * the largest change of a rapid voltage change. */
  readonly voltage: number | null;
  /** The record's other keys, such as `dvss`, whose unit is unverified. */
  readonly raw: Raw;
}

/** An event message this library doesn't decode, such as any HANblue event. */
export interface RawEvent {
  readonly type: 'raw_event';
  readonly deviceId: string;
  readonly time: Date;
  /** The message's keys other than the id and the time. */
  readonly raw: Raw;
}

/** What events() yields. Tell them apart by `type`. */
export type RelayEvent = RelayChanged | DeviceEvent | PowerQualityEvent | RawEvent;

/** One relay group of an iON Smart Relay. The relay switches the channels of a
 * group together. */
export interface RelayGroup {
  /** 1 to 4. */
  readonly group: number;
  readonly mode: GroupMode;
  /** The mode as the relay reports it, such as "fault_overvoltage". */
  readonly rawMode: string;
  /** The cause in managed_<cause> and fault_<cause> modes, such as "overvoltage". */
  readonly cause: string | null;
  /** Whether the group's relay is closed, as the relay last reported it. */
  readonly on: boolean | null;
  /** True in fault and local_control modes, which take only an unlock. */
  readonly locked: boolean;
  /** The channels in the group. */
  readonly channels: readonly number[];
  /** The group's limits (relayConfig), exactly as reported: integers in the
   * units of cloud/docs/device-data.md section 2.5. */
  readonly config: Raw;
}

/** The relay groups of an iON Smart Relay, from its relays shadow. The relay
 * reports them when it connects and after each change it makes for a command,
 * so they can lag behind changes it makes by itself, such as a protection trip. */
export interface RelayGroups {
  readonly deviceId: string;
  /** The groups in the shadow, in order. The relay reports the groups that have channels. */
  readonly groups: readonly RelayGroup[];
  /** The group of each channel: channelGroups[0] is channel 1's group, or null
   * when the shadow doesn't say. */
  readonly channelGroups: readonly (number | null)[];
  /** The shadow's other keys. */
  readonly raw: Raw;
}

/** Which timetable a relay runs, and how the last upload through the cloud went. */
export interface TimetableStatus {
  /** "ACTIVE", "NO_TIMETABLE_ACTIVE" or "NO_DATA" (the relay has never reported). */
  readonly status: string;
  readonly deviceId: string;
  /** The file the relay runs, when ACTIVE. */
  readonly activeFilename: string | null;
  /** A link to that file, valid for an hour, when it came through the cloud. */
  readonly downloadUrl: string | null;
  /** The relay's report on the last upload, as it sent it: otaId, status
   * ("downloading", "succeeded" or "failed") and, after a failure, error. */
  readonly lastUpload: Raw | null;
}

/** What API v4 did with an uploaded timetable. */
export interface TimetableUpload {
  /** "SENT" (stored and sent to the relay) or "STORED" (only stored). */
  readonly status: string;
  readonly deviceId: string;
  readonly fileName: string;
  /** The number of rules in the file. */
  readonly entries: number;
  /** The upload's id, which lastUpload reports, when SENT. */
  readonly otaId: string | null;
}
