/**
 * API v4 items to models: pure functions without I/O.
 *
 * Each function takes an item as API v4 returns it: the device's message as it
 * was stored, with `time` renamed `timestamp` and turned into ISO 8601 text at
 * every depth. They also take the device's own message (with `time` in Unix
 * seconds or milliseconds). The units are those of cloud/docs/device-data.md,
 * which cites the firmware for each; what it marks unverified stays raw.
 *
 * The fixtures in cloud/fixtures pin down what each function returns; the
 * Python package decodes the same fixtures the same way.
 */

import { ApiError } from './errors';
import type {
  ChannelMode,
  ChannelReading,
  DeviceEventKind,
  GroupChange,
  GroupMode,
  GroupState,
  MeterReading,
  PhaseReading,
  PowerQualityEvent,
  PowerQualityKind,
  RawEvent,
  RelayChanged,
  RelayEvent,
  RelayGroup,
  RelayGroups,
  RelayReading,
  TariffReading,
} from './models';

type Obj = Record<string, unknown>;

const MS_ABOVE = 20000000000; // API v4's rule: a time above this many seconds (the year 2603) is in milliseconds
const ISO =
  /^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(?:[.,](\d+))?(?:([Zz])|([+-])(\d{2}):?(\d{2}))?$/;
const CHANNEL = /^channel_([1-9][0-9]*)$/;
const GROUP = /^group_([1-4])$/;
const PHASE = /^l([1-3])$/;
const TARIFF = /^t([1-9])$/;
const TIME_KEYS = ['timestamp', 'time'];

// The relay mode byte (device-data.md 2.2): bits 3 to 1 are the mode, bits 7 to 4 the cause.
const CHANNEL_MODES = new Map<number, ChannelMode>([
  [0, 'managed'],
  [2, 'timetable'],
  [4, 'external'],
  [5, 'unlock'],
  [6, 'local_control'],
  [7, 'fault'],
]);
const CAUSES = new Map<number, string>([
  [0x10, 'energycredit'],
  [0x20, 'demandcontrol'],
  [0x30, 'highfrequency'],
  [0x40, 'lowfrequency'],
  [0x50, 'highve'],
  [0x60, 'lowve'],
  [0x70, 'overvoltage'],
  [0x80, 'undervoltage'],
  [0x90, 'currentuserlimit'],
  [0xa0, 'apparentpoweruserlimit'],
  [0xb0, 'maxcurrent'],
  [0xc0, 'maxapparentpower'],
  [0xd0, 'maxtemperature'],
]);
const GROUP_MODES: ReadonlySet<string> = new Set([
  'manual_override',
  'schedule',
  'schedule_override',
  'managed',
  'timetable',
  'local_control',
  'fault',
  'unlock',
]);
const DEVICE_EVENTS = new Map<string, DeviceEventKind>([
  ['POWERUP', 'power_up'],
  ['TIMECHANGED', 'clock_changed'],
  ['SYNCHRONIZED', 'clock_synchronized'],
]);
const PQ_EVENTS = new Map<string, PowerQualityKind>([
  ['INT', 'interruption'],
  ['INTERRUPT', 'interruption'],
  ['DIP', 'dip'],
  ['SWELL', 'swell'],
  ['RVC', 'rapid_voltage_change'],
]);

export function isObject(value: unknown): value is Obj {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function mapping(value: unknown): Obj {
  return isObject(value) ? value : {};
}

function isNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function copy<T>(value: T): T {
  return structuredClone(value);
}

/** A Date for a UTC calendar time, or null when the fields don't name one
 * (as Python's datetime refuses them). */
function utc(year: number, month: number, day: number, hour: number, minute: number, second: number, ms: number): Date | null {
  if (year < 1 || month < 1 || month > 12 || day < 1 || hour > 23 || minute > 59 || second > 59) return null;
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  date.setUTCHours(hour, minute, second, ms);
  return date.getUTCMonth() === month - 1 && date.getUTCDate() === day ? date : null;
}

function inRange(date: Date): Date | null {
  const year = date.getUTCFullYear();
  return Number.isNaN(date.getTime()) || year < 1 || year > 9999 ? null : date;
}

/** A time from API v4 (ISO 8601 text) or from a device (Unix seconds, or
 * milliseconds above 2e10), to the millisecond, or null when it isn't one.
 * Digits beyond the millisecond are cut off. */
export function parseTime(value: unknown): Date | null {
  if (isNumber(value)) {
    const ms = Math.floor((value > MS_ABOVE ? value : value * 1000) + 0.5); // rounded half up, as in Python
    return inRange(new Date(ms));
  }
  if (typeof value !== 'string') return null;
  const match = ISO.exec(value.trim());
  if (!match) return null;
  const [year, month, day, hour, minute, second] = match.slice(1, 7).map(Number) as [
    number,
    number,
    number,
    number,
    number,
    number,
  ];
  const fraction = match[7] ?? '';
  const ms = fraction ? Number(fraction.slice(0, 3).padEnd(3, '0')) : 0;
  let offsetMinutes = 0;
  if (match[9]) offsetMinutes = (Number(match[10]) * 60 + Number(match[11])) * (match[9] === '+' ? 1 : -1);
  const date = utc(year, month, day, hour, minute, second, ms);
  return date === null ? null : inRange(new Date(date.getTime() - offsetMinutes * 60000));
}

/** Whether ISO 8601 text says its time zone (Z or an offset). */
export function hasZone(text: string): boolean {
  const match = ISO.exec(text.trim());
  return Boolean(match && (match[8] || match[9]));
}

function rowTime(item: Obj, what: string): Date {
  for (const key of TIME_KEYS) {
    if (key in item) {
      const time = parseTime(item[key]);
      if (time !== null) return time;
    }
  }
  throw new ApiError(`API v4 sent ${what} without a readable time.`);
}

function itemOf(item: unknown, what: string): Obj {
  if (!isObject(item)) throw new ApiError(`API v4 sent ${what} that isn't a JSON object.`);
  return item;
}

function deviceIdOf(item: Obj): string {
  return typeof item.id === 'string' ? item.id : '';
}

/** Takes values out of a JSON object; what it doesn't take ends up in rest(). */
class Reader {
  private readonly taken = new Set<string>();

  constructor(private readonly data: Obj) {}

  number(key: string, scale = 1): number | null {
    const value = this.data[key];
    if (!isNumber(value)) return null;
    this.taken.add(key);
    return scale === 1 ? value : value / scale;
  }

  integer(key: string): number | null {
    const value = this.data[key];
    if (!isNumber(value) || !Number.isInteger(value)) return null;
    this.taken.add(key);
    return value;
  }

  boolean(key: string): boolean | null {
    const value = this.data[key];
    if (typeof value !== 'boolean') return null;
    this.taken.add(key);
    return value;
  }

  text(key: string): string | null {
    const value = this.data[key];
    if (typeof value !== 'string') return null;
    this.taken.add(key);
    return value;
  }

  time(key: string): Date | null {
    const value = parseTime(this.data[key]);
    if (value !== null) this.taken.add(key);
    return value;
  }

  untake(key: string): void {
    this.taken.delete(key);
  }

  skip(...keys: string[]): void {
    for (const key of keys) this.taken.add(key);
  }

  rest(): Obj {
    return Object.fromEntries(Object.entries(this.data).filter(([key]) => !this.taken.has(key)));
  }
}

// ---------------------------------------------------------------------------
// Relay telemetry (device-data.md 2.1 and 2.2)
// ---------------------------------------------------------------------------

function relayByte(reader: Reader): [boolean | null, ChannelMode | null, string | null] {
  const value = reader.integer('relay');
  if (value === null || value < 0 || value > 255) {
    if (value !== null) reader.untake('relay');
    return [null, null, null];
  }
  const mode = CHANNEL_MODES.get((value >> 1) & 0x07) ?? 'other';
  const cause = mode === 'managed' || mode === 'fault' ? (CAUSES.get(value & 0xf0) ?? null) : null;
  return [(value & 1) === 1, mode, cause];
}

function relayChannel(channel: number, data: Obj): ChannelReading {
  const reader = new Reader(data);
  const time = reader.time('timestamp') ?? reader.time('time');
  const [relayOn, mode, cause] = relayByte(reader);
  return {
    channel,
    time,
    relayOn,
    mode,
    cause,
    voltage: reader.number('vrms'),
    current: reader.number('irms'),
    activePower: reader.number('pactive'),
    apparentPower: reader.number('papparent'),
    powerFactor: reader.number('pfactor'),
    frequency: reader.number('freq'),
    energyImported: reader.number('eap'),
    energyExported: reader.number('eam'),
    voltageThd: reader.number('vthds'),
    currentThd: reader.number('ithds'),
    raw: copy(reader.rest()),
  };
}

/** A relay telemetry item: one message, the latest sample of each channel. */
export function decodeRelayReading(item: unknown): RelayReading {
  const data = itemOf(item, 'a relay telemetry item');
  const time = rowTime(data, 'a relay telemetry item');
  const channels: ChannelReading[] = [];
  const rest: Obj = {};
  for (const [key, value] of Object.entries(data)) {
    const match = CHANNEL.exec(key);
    if (match && isObject(value)) channels.push(relayChannel(Number(match[1]), value));
    else if (!['id', 'timestamp', 'time'].includes(key)) rest[key] = value;
  }
  channels.sort((a, b) => a.channel - b.channel);
  return { deviceId: deviceIdOf(data), time, channels, raw: copy(rest) };
}

// ---------------------------------------------------------------------------
// HANblue Central telemetry (device-data.md 3.1): mW, mVA, mvar, mA, mV, mWh, 1/10000
// ---------------------------------------------------------------------------

/** A HANblue Central telemetry item: one reading of the meter. */
export function decodeMeterReading(item: unknown): MeterReading {
  const data = itemOf(item, 'a HANblue telemetry item');
  const time = rowTime(data, 'a HANblue telemetry item');
  const dcp = new Reader(mapping(data.dcp));
  const supplyOn = dcp.boolean('onOff');
  const total = new Reader(mapping(data.total));
  const activePower = total.number('activePower', 1000);
  const apparentPower = total.number('apparentPower', 1000);
  const reactivePower = total.number('reactivePower', 1000);
  const current = total.number('activeCurrent', 1000);
  const powerFactor = total.number('powerFactor', 10000);
  const energyImported = total.number('cumulativeEnergyImported', 1000);
  const energyExported = total.number('cumulativeEnergyExported', 1000);

  const phases: PhaseReading[] = [];
  const phasesRest: Obj = {};
  for (const [key, value] of Object.entries(mapping(data.phases))) {
    const match = PHASE.exec(key);
    if (!match || !isObject(value)) {
      phasesRest[key] = value;
      continue;
    }
    const phase = new Reader(value);
    phases.push({
      phase: Number(match[1]),
      voltage: phase.number('voltage', 1000),
      current: phase.number('activeCurrent', 1000),
      activePower: phase.number('activePower', 1000),
      powerFactor: phase.number('powerFactor', 10000),
    });
    const left = phase.rest();
    if (Object.keys(left).length) phasesRest[key] = left;
  }
  phases.sort((a, b) => a.phase - b.phase);

  const tariffsData = new Reader(mapping(data.tariffs));
  const activeTariff = tariffsData.integer('activeTariff');
  const tariffs: TariffReading[] = [];
  const tariffsRest: Obj = {};
  for (const [key, value] of Object.entries(tariffsData.rest())) {
    const match = TARIFF.exec(key);
    if (!match || !isObject(value)) {
      tariffsRest[key] = value;
      continue;
    }
    const tariff = new Reader(value);
    tariffs.push({
      tariff: Number(match[1]),
      energyImported: tariff.number('imported', 1000),
      energyExported: tariff.number('exported', 1000),
    });
    const left = tariff.rest();
    if (Object.keys(left).length) tariffsRest[key] = left;
  }
  tariffs.sort((a, b) => a.tariff - b.tariff);

  const raw: Obj = {};
  for (const [key, value] of Object.entries(data)) {
    if (['id', 'timestamp', 'time'].includes(key)) continue;
    let left: unknown = value;
    if (key === 'dcp' && isObject(value)) left = dcp.rest();
    else if (key === 'total' && isObject(value)) left = total.rest();
    else if (key === 'phases' && isObject(value)) left = phasesRest;
    else if (key === 'tariffs' && isObject(value)) left = tariffsRest;
    if (!(isObject(left) && Object.keys(left).length === 0)) raw[key] = left;
  }
  return {
    deviceId: deviceIdOf(data),
    time,
    supplyOn,
    activePower,
    apparentPower,
    reactivePower,
    current,
    powerFactor,
    energyImported,
    energyExported,
    phases,
    activeTariff,
    tariffs,
    raw: copy(raw),
  };
}

// ---------------------------------------------------------------------------
// Relay events (device-data.md 2.3)
// ---------------------------------------------------------------------------

function groupState(group: number, data: unknown): GroupState {
  const reader = new Reader(mapping(data));
  return { group, on: reader.boolean('state'), mode: reader.text('mode') };
}

function relayChanged(data: Obj, time: Date): RelayChanged {
  const before: GroupState[] = [];
  const after: GroupState[] = [];
  const rest: Obj = {};
  for (const [key, value] of Object.entries(data)) {
    const match = GROUP.exec(key);
    if (match && isObject(value)) {
      before.push(groupState(Number(match[1]), value.old));
      after.push(groupState(Number(match[1]), value.new));
    } else if (!['id', 'timestamp', 'time', 'index', 'type'].includes(key)) {
      rest[key] = value;
    }
  }
  before.sort((a, b) => a.group - b.group);
  after.sort((a, b) => a.group - b.group);
  const changes: GroupChange[] = [];
  after.forEach((now, i) => {
    const old = before[i];
    if (old && typeof now.on === 'boolean' && typeof old.on === 'boolean' && now.on !== old.on) {
      changes.push({ group: now.group, on: now.on });
    }
  });
  return {
    type: 'relay_changed',
    deviceId: deviceIdOf(data),
    index: new Reader(data).integer('index'),
    time,
    before,
    after,
    changes,
    raw: copy(rest),
  };
}

function powerQuality(data: Obj, time: Date): PowerQualityEvent[] {
  const channels = Object.entries(data)
    .filter(([key, value]) => CHANNEL.test(key) && Array.isArray(value))
    .map(([key, value]) => [Number((CHANNEL.exec(key) as RegExpExecArray)[1]), value as unknown[]] as const)
    .sort((a, b) => a[0] - b[0]);
  const events: PowerQualityEvent[] = [];
  for (const [channel, records] of channels) {
    for (const record of records) {
      if (!isObject(record)) continue;
      const reader = new Reader(record);
      const rawType = reader.text('type') ?? '';
      const durationMs = reader.number('duration');
      events.push({
        type: 'power_quality_event',
        deviceId: deviceIdOf(data),
        index: reader.integer('index'),
        time,
        channel,
        kind: PQ_EVENTS.get(rawType) ?? 'other',
        rawType,
        duration: durationMs === null ? null : durationMs / 1000,
        voltage: reader.number('value'),
        raw: copy(reader.rest()),
      });
    }
  }
  return events;
}

/** An event item as it came, without decoding (HANblue events, unknown messages). */
export function decodeRawEvent(item: unknown): RawEvent {
  const data = itemOf(item, 'an event item');
  const raw = Object.fromEntries(Object.entries(data).filter(([key]) => !['id', 'timestamp', 'time'].includes(key)));
  return { type: 'raw_event', deviceId: deviceIdOf(data), time: rowTime(data, 'an event item'), raw: copy(raw) };
}

/** The events in a relay event item. A system event message holds one event;
 * a power-quality message holds every record the relay logged in that second,
 * on any channel, so it gives one event for each, in the order of the message. */
export function decodeRelayEvents(item: unknown): RelayEvent[] {
  const data = itemOf(item, 'a relay event item');
  const time = rowTime(data, 'a relay event item');
  const rawType = data.type;
  if (typeof rawType === 'string' && rawType) {
    if (rawType === 'RELAYCHANGED') return [relayChanged(data, time)];
    const reader = new Reader(data);
    reader.skip('id', 'timestamp', 'time', 'type');
    const index = reader.integer('index');
    return [
      {
        type: 'device_event',
        deviceId: deviceIdOf(data),
        index,
        time,
        kind: DEVICE_EVENTS.get(rawType) ?? 'other',
        rawType,
        raw: copy(reader.rest()),
      },
    ];
  }
  const events = powerQuality(data, time);
  return events.length ? events : [decodeRawEvent(data)];
}

// ---------------------------------------------------------------------------
// The relays shadow (device-data.md 2.4)
// ---------------------------------------------------------------------------

/** A reported relayMode: the mode, and the cause of managed_<cause> or fault_<cause>. */
export function groupMode(rawMode: string): [GroupMode, string | null] {
  if (GROUP_MODES.has(rawMode)) return [rawMode as GroupMode, null];
  for (const mode of ['managed', 'fault'] as const) {
    const prefix = `${mode}_`;
    if (rawMode.startsWith(prefix) && rawMode.length > prefix.length) return [mode, rawMode.slice(prefix.length)];
  }
  return ['other', null];
}

/** The relay groups, from the relays shadow's reported state. */
export function decodeRelayGroups(reported: unknown, deviceId = ''): RelayGroups {
  const data = itemOf(reported, 'a relays shadow');
  const map = mapping(data.groups);
  const channelGroups: (number | null)[] = [1, 2, 3, 4].map((channel) => {
    const value = map[`channel_${channel}`];
    const match = typeof value === 'string' ? GROUP.exec(value) : null;
    return match ? Number(match[1]) : null;
  });
  const groups: RelayGroup[] = [];
  const rest: Obj = {};
  for (const [key, value] of Object.entries(data)) {
    const match = GROUP.exec(key);
    if (match && isObject(value)) {
      const group = Number(match[1]);
      const rawMode = typeof value.relayMode === 'string' ? value.relayMode : '';
      const [mode, cause] = groupMode(rawMode);
      groups.push({
        group,
        mode,
        rawMode,
        cause,
        on: typeof value.relayState === 'boolean' ? value.relayState : null,
        locked: mode === 'fault' || mode === 'local_control',
        channels: channelGroups.flatMap((g, i) => (g === group ? [i + 1] : [])),
        config: copy(mapping(value.relayConfig)),
      });
    } else if (key !== 'groups') {
      rest[key] = value;
    }
  }
  groups.sort((a, b) => a.group - b.group);
  return { deviceId, groups, channelGroups, raw: copy(rest) };
}
