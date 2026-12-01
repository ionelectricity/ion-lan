/**
 * Device answers to models: pure functions without I/O. Private.
 *
 * The fixtures in the repository's fixtures/ folder pin down what each function
 * returns; the Python package decodes the same fixtures the same way.
 */

import {
  AuthenticationError,
  ChannelError,
  DeviceBusyError,
  DeviceError,
  DeviceNotReadyError,
  GroupError,
  NoDataError,
} from './errors';
import { RelayMode } from './models';
import type {
  ChannelReading,
  DeviceEvent,
  DeviceEventKind,
  HANblueInfo,
  MeterReading,
  PhaseReading,
  PowerQualityEvent,
  PowerQualityKind,
  RelayChanged,
  RelayEvent,
  RelayGroup,
  RelayHarmonics,
  RelayInfo,
  RelayReading,
  TariffReading,
} from './models';

type Obj = Record<string, unknown>;

export const CHANNELS = 4;
const SPECTRUM = 51; // the DC component, then harmonics 1 to 50
export const SYSTEM_LOG = 'EVENTS';
export const POWER_QUALITY_LOG = 'EVEPQI';
const LATEST_MS = 32503680000000; // 3000-01-01: later values are not clock readings

const MODES = new Map<string, RelayMode>(
  Object.entries(RelayMode)
    .filter(([key]) => key !== 'COMMANDABLE')
    .map(([, value]) => [value as RelayMode, value as RelayMode]),
);
const CAUSED: readonly RelayMode[] = [RelayMode.MANAGED, RelayMode.FAULT]; // named with a cause: "fault_overvoltage"
const LOCKED = new Set<RelayMode>([RelayMode.FAULT, RelayMode.LOCAL_CONTROL]);
const SWITCHABLE = new Set<RelayMode>([RelayMode.MANUAL_OVERRIDE, RelayMode.SCHEDULE_OVERRIDE]);
const INTERFACES = new Map([
  ['eth', 'ethernet'],
  ['wifi', 'wifi'],
]);
const STALE = new Set(['old', 'very_old']);
const DEVICE_EVENTS = new Map<string, DeviceEventKind>([
  ['POWERUP', 'power_up'],
  ['TIMECHANGED', 'clock_changed'],
  ['SYNCHRONIZED', 'clock_synchronized'],
]);
const PQ_EVENTS = new Map<string, PowerQualityKind>([
  ['INTERRUPT', 'interruption'],
  ['DIP', 'dip'],
  ['SWELL', 'swell'],
  ['RVC', 'rapid_voltage_change'],
]);

/** A time from milliseconds since 1970. */
export function fromMs(ms: number): Date {
  if (!(ms > -LATEST_MS && ms < LATEST_MS)) {
    throw new DeviceError(`The device sent a time out of range: ${ms} ms.`);
  }
  return new Date(ms);
}

export function isObject(value: unknown): value is Obj {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function mapping(value: unknown): Obj {
  return isObject(value) ? value : {};
}

function isNumber(value: unknown): value is number {
  return typeof value === 'number' && !Number.isNaN(value);
}

function number(data: Obj, key: string, where: string): number {
  const value = data[key];
  if (!isNumber(value)) throw new DeviceError(`The device's ${where} has no number for '${key}'.`);
  return value;
}

function integer(data: Obj, key: string, where: string): number {
  const value = number(data, key, where);
  if (!Number.isInteger(value)) {
    throw new DeviceError(`The device's ${where} has ${value} for '${key}', not a whole number.`);
  }
  return value;
}

function scaled(data: Obj, key: string, divisor: number): number | null {
  const value = data[key];
  return isNumber(value) ? value / divisor : null;
}

function hex(value: unknown): Buffer {
  return typeof value === 'string' && /^(?:[0-9a-fA-F]{2})*$/.test(value)
    ? Buffer.from(value, 'hex')
    : Buffer.alloc(0);
}

function text(data: Obj, key: string): string {
  const value = data[key];
  return typeof value === 'string' ? value.trim() : '';
}

const ISO = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/i;

/** A time the device wrote as ISO 8601, or null if it isn't a real time. Without
 * a time zone, it is UTC. */
function iso(value: unknown): Date | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  const match = ISO.exec(trimmed);
  if (!match) return null;
  const time = new Date(match[1] ? trimmed : `${trimmed}Z`);
  return Number.isNaN(time.getTime()) ? null : time;
}

/**
 * The JSON value a device answered, or the error its answer means. The relay
 * answers 202 to a command it has still to carry out, 503 while it starts, and
 * 400 or 409 to a command it can't take; those errors carry a reason,
 * `{"error": "group_3 has no channels"}`.
 */
export function parseAnswer(status: number, body: string, path = 'the request'): unknown {
  let data: unknown = null;
  let valid = true;
  if (body.trim()) {
    try {
      data = JSON.parse(body);
    } catch {
      valid = false;
    }
  }
  if (status === 200 || status === 202) {
    if (!valid || data === null) throw new DeviceError(`The device's answer to ${path} is not valid JSON.`);
    return data;
  }
  if (status === 401) throw new AuthenticationError('The device refused the request: wrong or missing passcode.');
  const error = isObject(data) ? data.error : undefined;
  const code = isObject(error) && typeof error.code === 'string' ? error.code : null;
  if (code === 'BUSY') throw new DeviceBusyError('The device is busy with another request.');
  if (code === 'NO_DATA') throw new NoDataError('The device has no data for this request.');
  if (status === 503) throw new DeviceNotReadyError("The relay is still starting: it hasn't read its relays yet.");
  if (status >= 300 && status < 400) {
    throw new DeviceError(
      `The device redirected ${path}: it doesn't seem to be the kind of device this client is for.`,
    );
  }
  if (status === 404 || status === 405) {
    throw new DeviceError(`The device doesn't support ${path}. Its firmware may not match this library.`);
  }
  const given = isObject(error) ? error.message : error; // the relay's group routes give a string
  const message = typeof given === 'string' && given ? given : null;
  const detail = message ? `: ${message}` : ` (HTTP status ${status})`;
  const failure = new DeviceError(`The device answered ${path} with an error${detail}.`);
  failure.reported = { code, message };
  failure.status = status;
  throw failure;
}

function version(data: Obj, key: string): string {
  const value = text(data, key);
  return value.toLowerCase() === 'unknown' ? '' : value; // what the relay says before it has read the chip
}

/** The relay's identity, from its device-info answer and its info page. */
export function relayInfo(deviceInfo: unknown, pageInfo: unknown): RelayInfo {
  if (!isObject(deviceInfo)) throw new DeviceError("The device's info doesn't look like an iON Smart Relay's.");
  if (!isObject(pageInfo)) throw new DeviceError("The device's info page doesn't look like an iON Smart Relay's.");
  const listed = deviceInfo.interfaces;
  const interfaces = Array.isArray(listed) ? listed.filter((i): i is string => typeof i === 'string') : [];
  const controller = version(deviceInfo, 'ctrlVersion') || text(pageInfo, 'versao');
  return {
    serialNumber: text(pageInfo, 'serial_number'),
    firmwareVersion: version(deviceInfo, 'fwVersion'),
    controllerVersion: controller || text(mapping(pageInfo._meta), 'fwVersion'),
    interfaces: interfaces.map((i) => INTERFACES.get(i) ?? i),
    passcodeRequired: deviceInfo.authEnabled === true,
    clock: iso(pageInfo.clock),
  };
}

/** 1 to 4 from "group_1" or "channel_4" (with prefix "group_" or "channel_"), else null. */
function numberOf(key: unknown, prefix: string): number | null {
  if (typeof key !== 'string' || !key.startsWith(prefix)) return null;
  const digits = key.slice(prefix.length);
  return /^[1-4]$/.test(digits) ? Number(digits) : null;
}

/** The group of each channel, from the relay's group map: {"channel_1": "group_1", ...}. */
export function groupMap(answer: unknown): number[] {
  if (!isObject(answer)) throw new DeviceError("The relay's group map is not an object.");
  return [1, 2, 3, 4].map((channel) => {
    const value = answer[`channel_${channel}`];
    const group = numberOf(value, 'group_');
    if (group === null) {
      throw new DeviceError(`The relay's group map has no valid group for channel ${channel}: ${JSON.stringify(value)}.`);
    }
    return group;
  });
}

/** {"group_1": value, ...} as a Map from 1 to value, leaving out keys that aren't groups. */
function byGroup(answer: unknown, what: string): Map<number, unknown> {
  if (!isObject(answer)) throw new DeviceError(`The relay's ${what} are not an object.`);
  const found = new Map<number, unknown>();
  for (const [key, value] of Object.entries(answer)) {
    const n = numberOf(key, 'group_');
    if (n !== null) found.set(n, value);
  }
  return found;
}

/** The reported and the desired state of each group, from the relays' answer:
 * {"desired": {"group_1": null}, "reported": {"group_1": true}}. */
export function relayStates(relays: unknown): { reported: Map<number, boolean>; desired: Map<number, boolean | null> } {
  if (!isObject(relays)) throw new DeviceError("The relay's states are not an object.");
  const reported = new Map<number, boolean>();
  for (const [group, value] of byGroup(relays.reported, 'reported states')) {
    if (typeof value !== 'boolean') {
      throw new DeviceError(`The relay reports ${JSON.stringify(value)} for group ${group}, not true or false.`);
    }
    reported.set(group, value);
  }
  const desired = new Map<number, boolean | null>();
  for (const [group, value] of byGroup(relays.desired ?? {}, 'desired states')) {
    desired.set(group, typeof value === 'boolean' ? value : null);
  }
  return { reported, desired };
}

/** A mode as the relay names it, such as "fault_overvoltage", as a mode and its
 * cause. A name this library doesn't know reads as unknown. */
export function parseMode(name: unknown): [RelayMode, string | null] {
  if (typeof name !== 'string') return [RelayMode.UNKNOWN, null];
  const mode = MODES.get(name);
  if (mode !== undefined) return [mode, null];
  for (const caused of CAUSED) {
    const prefix = `${caused}_`;
    if (name.startsWith(prefix) && name.length > prefix.length) return [caused, name.slice(prefix.length)];
  }
  return [RelayMode.UNKNOWN, null];
}

/** Each group's mode, its cause and the mode a change is on its way to, from the
 * modes' answer: {"group_1": {"reported": "managed_demandcontrol", "desired": null}}. */
export function groupModes(modes: unknown): Map<number, [RelayMode, string | null, RelayMode | null]> {
  const found = new Map<number, [RelayMode, string | null, RelayMode | null]>();
  for (const [group, status] of byGroup(modes, 'modes')) {
    const data = mapping(status);
    const [mode, cause] = parseMode(data.reported);
    const pending = data.desired === null || data.desired === undefined ? null : parseMode(data.desired)[0];
    found.set(group, [mode, cause, pending]);
  }
  return found;
}

/** Whether the relays' and the modes' answers name the groups of the map. They
 * don't after an installer regroups the channels, until the map is read again. */
export function answersAgree(groups: readonly number[], relays: unknown, modes: unknown): boolean {
  const existing = [...new Set(groups)].sort((a, b) => a - b).join(',');
  try {
    const reported = [...byGroup(mapping(relays).reported, 'reported states').keys()].sort((a, b) => a - b).join(',');
    const moded = [...byGroup(modes, 'modes').keys()].sort((a, b) => a - b).join(',');
    return reported === existing && moded === existing;
  } catch (error) {
    if (error instanceof DeviceError) return true; // an answer the decoding will refuse anyway
    throw error;
  }
}

/** The relay's groups, from the group of each channel (groupMap()), the relays'
 * answer and the modes' answer. Read one after the other, they can disagree
 * while an installer regroups the channels: then only the groups the map and
 * the relays' answer share are given. */
export function relayGroups(groups: readonly number[], relays: unknown, modes: unknown): RelayGroup[] {
  const { reported, desired } = relayStates(relays);
  const known = groupModes(modes);
  const result: RelayGroup[] = [];
  for (const group of [...new Set(groups)].sort((a, b) => a - b)) {
    const on = reported.get(group);
    if (on === undefined) continue;
    const [mode, modeCause, modePending] = known.get(group) ?? [RelayMode.UNKNOWN, null, null];
    result.push({
      group,
      channels: groups.flatMap((g, i) => (g === group ? [i + 1] : [])),
      on,
      pending: desired.get(group) ?? null,
      mode,
      modeCause,
      modePending,
      locked: LOCKED.has(mode),
      switchable: SWITCHABLE.has(mode),
    });
  }
  return result;
}

/** The group numbered `n`, or GroupError naming the groups that exist. */
export function pickGroup(groups: readonly RelayGroup[], n: unknown): RelayGroup {
  const found = typeof n === 'number' ? groups.find((g) => g.group === n) : undefined;
  if (found !== undefined) return found;
  const existing = groups.map((g) => g.group).join(', ') || 'none';
  if (typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= 4) {
    throw new GroupError(`Group ${n} has no channels, so it doesn't exist. The relay's groups: ${existing}.`);
  }
  throw new GroupError(
    `There is no group ${JSON.stringify(n)}: groups are numbered 1 to 4. The relay's groups: ${existing}.`,
  );
}

/** @internal channel(n) of a list of four. */
export function pickChannel<T>(channels: readonly T[], n: unknown): T {
  if (typeof n !== 'number' || !Number.isInteger(n) || n < 1 || n > channels.length) {
    throw new ChannelError(
      `There is no channel ${JSON.stringify(n)}: channels are numbered 1 to ${channels.length}.`,
    );
  }
  return channels[n - 1] as T;
}

function channel(n: number, data: unknown, group: number): ChannelReading {
  if (!isObject(data)) throw new DeviceError(`The device's reading of channel ${n} is not an object.`);
  const where = `reading of channel ${n}`;
  return {
    channel: n,
    group,
    // Bit 0 is the relay (1 = closed); bits 1 to 7 carry the measuring chip's mode and its cause.
    relayOn: (integer(data, 'relay', where) & 1) === 1,
    voltage: number(data, 'vrms', where),
    current: number(data, 'irms', where),
    activePower: number(data, 'pactive', where),
    apparentPower: number(data, 'papparent', where),
    powerFactor: number(data, 'pfactor', where),
    frequency: number(data, 'freq', where),
    energyImported: number(data, 'eap', where),
    energyExported: number(data, 'eam', where),
    voltageThd: number(data, 'vthds', where),
    currentThd: number(data, 'ithds', where),
  };
}

function sum(values: number[]): number {
  return values.reduce((total, v) => total + v, 0);
}

/** A relay reading, from the live-data page, the group of each channel
 * (groupMap()), the relays' answer and the modes' answer. */
export function relayReading(page: unknown, groups: readonly number[], relays: unknown, modes: unknown): RelayReading {
  const rows = isObject(page) ? page.m_data : undefined;
  if (!Array.isArray(rows) || rows.length < CHANNELS) {
    throw new DeviceError("The device's live data doesn't have four channels.");
  }
  const meta = mapping((page as Obj)._meta);
  const channels = [0, 1, 2, 3].map((i) => channel(i + 1, rows[i], groups[i] as number));
  const relayGroupList = relayGroups(groups, relays, modes);
  const reading = {
    time: fromMs(integer(rows[0] as Obj, 'time', 'reading of channel 1')),
    stale: typeof meta.dataState === 'string' && STALE.has(meta.dataState),
    channels,
    groups: relayGroupList,
    activePower: sum(channels.map((c) => c.activePower)),
    energyImported: sum(channels.map((c) => c.energyImported)),
    energyExported: sum(channels.map((c) => c.energyExported)),
  };
  // Methods, not fields: left out of JSON.stringify() and of a spread.
  Object.defineProperties(reading, {
    channel: { value: (n: number) => pickChannel(channels, n) },
    group: { value: (n: number) => pickGroup(relayGroupList, n) },
  });
  return reading as unknown as RelayReading;
}

function spectrum(page: Obj, key: string, where: string): number[] {
  const values = page[key];
  if (!Array.isArray(values) || values.length !== SPECTRUM || !values.every((v) => isNumber(v))) {
    throw new DeviceError(`The device's ${where} isn't a list of ${SPECTRUM} numbers.`);
  }
  // The relay keeps each value as an unsigned 16-bit number but prints it as a signed one,
  // so a value of 1 or more arrives 2 too low, as a negative number.
  return (values as number[]).map((v) => (v < 0 ? v + 2 : v));
}

/** The harmonics of each channel, from the spectrum page. */
export function relayHarmonics(page: unknown): RelayHarmonics {
  if (!isObject(page)) throw new DeviceError("The device's harmonics are not an object.");
  const channels = [0, 1, 2, 3].map((i) => ({
    channel: i + 1,
    voltage: spectrum(page, `fft_v${i}`, `voltage spectrum of channel ${i + 1}`),
    current: spectrum(page, `fft_i${i}`, `current spectrum of channel ${i + 1}`),
  }));
  const meta = mapping(page._meta);
  return { stale: typeof meta.dataState === 'string' && STALE.has(meta.dataState), channels };
}

function daysInMonth(year: number, month: number): number {
  const date = new Date(0);
  date.setUTCFullYear(year, month, 0); // day 0 of the next month: the last day of this one
  return date.getUTCDate();
}

/** A clock as the system log stores it, in UTC: year (2 bytes), month, day,
 * weekday, hour, minute, second. */
function clockBytes(raw: Buffer): Date | null {
  if (raw.length < 8) return null;
  const year = raw.readUInt16BE(0);
  const [month, day, hour, minute, second] = [raw[2]!, raw[3]!, raw[5]!, raw[6]!, raw[7]!];
  const valid =
    year >= 1 &&
    month >= 1 &&
    month <= 12 &&
    day >= 1 &&
    day <= daysInMonth(year, month) &&
    hour <= 23 &&
    minute <= 59 &&
    second <= 59;
  if (!valid) return null;
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  date.setUTCHours(hour, minute, second, 0);
  return date;
}

/** A time as the system log stores it: milliseconds since 1970, little-endian. */
function msBytes(raw: Buffer): Date | null {
  if (raw.length < 8) return null;
  const ms = raw.readBigUInt64LE(0);
  return ms > 0n && ms < BigInt(LATEST_MS) ? fromMs(Number(ms)) : null;
}

/** The four relay codes of a relay change: bit 0 set means on. */
function relays(raw: Buffer): boolean[] | null {
  return raw.length >= CHANNELS ? [0, 1, 2, 3].map((i) => (raw[i]! & 1) === 1) : null;
}

function record(answer: unknown, key: string): Obj {
  const found = isObject(answer) ? answer[key] : undefined;
  if (!isObject(found)) throw new DeviceError(`The device's event record has no '${key}'.`);
  return found;
}

/** An event from the system log: a relay change, a power-up or a clock change. */
export function systemEvent(answer: unknown): RelayChanged | DeviceEvent {
  const data = record(answer, 'logevents');
  const index = integer(data, 'index', 'event record');
  const time = fromMs(integer(data, 'utc', 'event record'));
  const rawType = text(data, 'type');
  const oldValue = hex(data.oldvalue);
  const newValue = hex(data.newvalue);
  if (rawType === 'RELAYCHANGED') {
    const before = relays(oldValue);
    const after = relays(newValue);
    if (before && after) {
      const changes = after.flatMap((on, i) => (on !== before[i] ? [{ channel: i + 1, on }] : []));
      return { type: 'relay_changed', log: 'system', index, time, before, after, changes };
    }
  }
  const kind = DEVICE_EVENTS.get(rawType) ?? 'other';
  const known = kind !== 'other'; // the values of other events have no known layout
  return {
    type: 'device_event',
    log: 'system',
    index,
    time,
    kind,
    rawType,
    clockBefore: known ? clockBytes(oldValue) : null,
    clockAfter: known ? msBytes(newValue) : null,
  };
}

/** An event from the power-quality log. */
export function powerQualityEvent(answer: unknown): PowerQualityEvent {
  const data = record(answer, 'logevepqi');
  const where = 'power-quality record';
  const time = fromMs(integer(data, 'utc', where));
  const durationMs = integer(data, 'duration', where);
  const rawType = text(data, 'type');
  return {
    type: 'power_quality_event',
    log: 'power_quality',
    index: integer(data, 'index', where),
    time,
    start: new Date(time.getTime() - durationMs),
    channel: integer(data, 'channel', where) + 1, // the log counts channels from 0
    kind: PQ_EVENTS.get(rawType) ?? 'other',
    rawType,
    duration: durationMs / 1000,
    voltage: number(data, 'value', where),
    steadyStateChange: number(data, 'dvss', where),
  };
}

/** An event record from either log: `log` is "EVENTS" or "EVEPQI". */
export function relayEvent(log: string, answer: unknown): RelayEvent {
  if (log === SYSTEM_LOG) return systemEvent(answer);
  if (log === POWER_QUALITY_LOG) return powerQualityEvent(answer);
  throw new RangeError(`unknown event log ${JSON.stringify(log)}`);
}

/** The HANblue's identity and cloud link, from its cloud-status answer. */
export function hanblueInfo(cloudStatus: unknown): HANblueInfo {
  if (!isObject(cloudStatus)) throw new DeviceError("The device's cloud status is not an object.");
  const interval = cloudStatus.publish_frequency; // seconds between meter reads, at least 10
  return {
    deviceId: text(cloudStatus, 'thing_name'),
    cloudConnected: cloudStatus.mqtt_connected === true,
    readInterval: isNumber(interval) && interval > 0 ? interval : null,
  };
}

function phase(n: number, data: Obj): PhaseReading {
  return {
    phase: n,
    voltage: scaled(data, 'voltage', 1000), // mV
    current: scaled(data, 'activeCurrent', 1000), // mA
    activePower: scaled(data, 'activePower', 1000), // mW
    powerFactor: scaled(data, 'powerFactor', 10000), // 1/10000
  };
}

function tariff(n: number, data: Obj): TariffReading {
  return { tariff: n, energyImported: scaled(data, 'imported', 1000), energyExported: scaled(data, 'exported', 1000) };
}

/** A meter reading, from the HANblue's snapshot. The snapshot uses Matter's units:
 * mV, mA, mW, mVA, mvar, mWh, mvarh, mHz, and power factor in 1/10000. */
export function meterReading(snapshot: unknown): MeterReading {
  if (!isObject(snapshot)) throw new DeviceError("The device's meter reading is not an object.");
  const total = mapping(snapshot.total);
  const phases = mapping(snapshot.phases);
  const tariffs = mapping(snapshot.tariffs);
  const phaseList = [1, 2, 3]
    .filter((n) => Object.prototype.hasOwnProperty.call(phases, `l${n}`))
    .map((n) => phase(n, mapping(phases[`l${n}`])));
  const tariffList = [1, 2, 3, 4, 5, 6]
    .filter((n) => isObject(tariffs[`t${n}`]))
    .map((n) => tariff(n, tariffs[`t${n}`] as Obj));
  if (Object.keys(total).length === 0 && phaseList.length === 0 && tariffList.length === 0) {
    throw new NoDataError('The HANblue has no meter reading yet.');
  }
  const seconds = snapshot.time;
  const supply = mapping(snapshot.dcp).onOff;
  const active = tariffs.activeTariff;
  return {
    time: isNumber(seconds) && seconds > 0 ? fromMs(Math.round(seconds * 1000)) : null,
    supplyOn: typeof supply === 'boolean' ? supply : null,
    activePower: scaled(total, 'activePower', 1000),
    reactivePower: scaled(total, 'reactivePower', 1000),
    apparentPower: scaled(total, 'apparentPower', 1000),
    current: scaled(total, 'activeCurrent', 1000),
    powerFactor: scaled(total, 'powerFactor', 10000),
    frequency: scaled(total, 'frequency', 1000),
    neutralCurrent: scaled(total, 'neutralCurrent', 1000),
    energyImported: scaled(total, 'cumulativeEnergyImported', 1000),
    energyExported: scaled(total, 'cumulativeEnergyExported', 1000),
    reactiveEnergyImported: scaled(total, 'reactiveEnergyImported', 1000),
    reactiveEnergyExported: scaled(total, 'reactiveEnergyExported', 1000),
    phases: phaseList,
    activeTariff: isNumber(active) ? Math.trunc(active) : null,
    tariffs: tariffList,
  };
}
