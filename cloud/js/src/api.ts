/**
 * What the client needs besides I/O: checking arguments, reading answers and
 * turning error answers into exceptions. Private.
 */

import { decodeRawEvent, decodeRelayEvents, decodeMeterReading, decodeRelayReading, hasZone, isObject, parseTime } from './decode';
import {
  ApiError,
  AuthenticationError,
  CloudConnectionError,
  ConflictError,
  GroupError,
  GroupModeError,
  InvalidRequestError,
  IonCloudError,
  NotFoundError,
  PermissionDeniedError,
  RateLimitError,
  ServerError,
} from './errors';
import type {
  CommandMode,
  DeviceType,
  MeterReading,
  RelayEvent,
  RelayGroup,
  RelayGroups,
  RelayReading,
  TimetableStatus,
  TimetableUpload,
} from './models';
import { VERSION } from './version';

export const DEFAULT_BASE_URL = 'https://api.ionelectricity.com/v4';
export const DEFAULT_TIMEOUT_SECONDS = 30;
/** Rows per request: API v4 takes 1 to 5000, and allows 100 requests a minute. */
export const DEFAULT_LIMIT = 1000;
export const MAX_LIMIT = 5000;
/** Seconds to wait for the relay to report a command; it answers within about 10. */
export const COMMAND_TIMEOUT_SECONDS = 15;
export const POLL_INTERVAL_MS = 1000;
export const COMMAND_MODES: readonly CommandMode[] = ['schedule', 'manual_override', 'managed', 'unlock'];
const LATEST_WINDOW_AHEAD_MS = 86400000; // a day past now: device clocks can run ahead
export const USER_AGENT = `ion-cloud-js/${VERSION}`;

/** A start or end time: a Date, or ISO 8601 text with a time zone. */
export type TimeArg = Date | string;
export type Telemetry = RelayReading | MeterReading;

function loopback(host: string): boolean {
  return host === 'localhost' || host === '[::1]' || host.startsWith('127.') || host.endsWith('.localhost');
}

/** An https URL, or an http one for this computer only: tokens never go out unencrypted. */
export function secureUrl(url: unknown, what: string): string {
  let parsed: URL | null = null;
  try {
    parsed = typeof url === 'string' ? new URL(url) : null;
  } catch {
    parsed = null;
  }
  if (parsed === null || !parsed.hostname || !(parsed.protocol === 'https:' || (parsed.protocol === 'http:' && loopback(parsed.hostname)))) {
    throw new TypeError(`${what} must be an https URL (http only for localhost), not ${JSON.stringify(url)}.`);
  }
  return (url as string).replace(/\/+$/, '');
}

export function baseUrlOf(url: unknown): string {
  return secureUrl(url, 'baseUrl');
}

/** Errors a wait for the relay rides out: the next read may well succeed. */
export function isTransient(error: unknown): boolean {
  return error instanceof RateLimitError || error instanceof ServerError || error instanceof CloudConnectionError;
}

export function seconds(value: unknown, name: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) {
    throw new RangeError(`${name} must be a positive number of seconds, not ${JSON.stringify(value)}.`);
  }
  return value;
}

export function deviceTypeOf(value: unknown): DeviceType {
  if (value !== 'hanblue' && value !== 'smart-relay') {
    throw new TypeError(`type must be "hanblue" or "smart-relay" (DeviceType), not ${JSON.stringify(value)}.`);
  }
  return value;
}

export function deviceIdOf(value: unknown, what = 'deviceId'): string {
  if (typeof value !== 'string' || !value.trim() || value !== value.trim()) {
    throw new TypeError(`${what} must be the device's thing name, such as "HB4-59D9D8", not ${JSON.stringify(value)}.`);
  }
  return value;
}

export function devicePath(type: DeviceType, device: string): string {
  return `/${type}/${encodeURIComponent(device)}`;
}

export function shadowName(value: unknown): 'main' | 'relays' {
  if (value !== 'main' && value !== 'relays') {
    throw new TypeError(`name must be "main" or "relays", not ${JSON.stringify(value)}.`);
  }
  return value;
}

function orderOf(value: unknown): 'asc' | 'desc' {
  if (value !== 'asc' && value !== 'desc') {
    throw new TypeError(`order must be "asc" (oldest first) or "desc" (newest first), not ${JSON.stringify(value)}.`);
  }
  return value;
}

function limitOf(value: unknown): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1 || value > MAX_LIMIT) {
    throw new RangeError(`limit must be a whole number of rows per request from 1 to ${MAX_LIMIT}, not ${JSON.stringify(value)}.`);
  }
  return value;
}

/** A start or end time as API v4 takes it: ISO 8601 in UTC. */
export function timeParam(value: unknown, name: string): string {
  if (typeof value === 'string') {
    const parsed = parseTime(value);
    if (parsed === null || !hasZone(value)) {
      throw new TypeError(`${name} must be ISO 8601 text with a time zone, such as "2026-11-30T08:00:00Z", not ${JSON.stringify(value)}.`);
    }
    return parsed.toISOString();
  }
  if (value instanceof Date) {
    if (Number.isNaN(value.getTime())) throw new TypeError(`${name} is an invalid Date.`);
    return value.toISOString();
  }
  throw new TypeError(`${name} must be a Date or ISO 8601 text, not ${typeof value}.`);
}

/** Options of telemetry() and events(). */
export interface RowsOptions {
  /** "asc" (oldest first, the default) or "desc" (newest first). */
  order?: 'asc' | 'desc';
  /** Rows in each request to API v4, 1 to 5000; 1000 by default. API v4 allows
   * 100 requests a minute, so large pages go further. */
  limit?: number;
}

export function rowsParams(start: unknown, end: unknown, options: RowsOptions = {}): Record<string, string> {
  const params = {
    start_time: timeParam(start, 'start'),
    end_time: timeParam(end, 'end'),
    order: orderOf(options.order ?? 'asc'),
    limit: String(limitOf(options.limit ?? DEFAULT_LIMIT)),
  };
  if (params.start_time > params.end_time) {
    throw new RangeError(`start (${params.start_time}) is after end (${params.end_time}).`);
  }
  return params;
}

export function latestParams(nowMs: number): Record<string, string> {
  return {
    start_time: new Date(0).toISOString(),
    end_time: new Date(nowMs + LATEST_WINDOW_AHEAD_MS).toISOString(),
    order: 'desc',
    limit: '1',
  };
}

export interface Page {
  items: unknown[];
  nextToken: string | null;
}

/** A page of rows: {"items": [...], "next_token"?: "..."}. */
export function pageOf(answer: unknown, what: string): Page {
  const items = isObject(answer) ? answer.items : undefined;
  const token = isObject(answer) ? answer.next_token : undefined;
  if (!Array.isArray(items) || (token !== undefined && token !== null && typeof token !== 'string')) {
    throw new ApiError(`API v4's answer for ${what} isn't a page of rows.`);
  }
  return { items, nextToken: typeof token === 'string' && token ? token : null };
}

export function telemetryDecoder(type: DeviceType): (item: unknown) => Telemetry {
  return type === 'smart-relay' ? decodeRelayReading : decodeMeterReading;
}

export function eventDecoder(type: DeviceType): (item: unknown) => RelayEvent[] {
  return type === 'smart-relay' ? decodeRelayEvents : (item) => [decodeRawEvent(item)]; // HANblue: no verified format
}

export function checkToken(token: unknown): string {
  if (typeof token !== 'string' || !token) {
    throw new TypeError('The token provider must return the access token as a non-empty string.');
  }
  return token;
}

// ---------------------------------------------------------------------------
// Answers
// ---------------------------------------------------------------------------

/** Seconds from a Retry-After header: a number of seconds or an HTTP date. */
export function retryAfter(value: string | null, nowMs = Date.now()): number | null {
  if (!value || !value.trim()) return null;
  const text = value.trim();
  let wait = Number(text);
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(text)) {
    const date = Date.parse(text);
    if (Number.isNaN(date)) return null;
    wait = (date - nowMs) / 1000;
  }
  return Number.isNaN(wait) ? null : Math.max(0, wait);
}

/** API v4's detail in one line: its text, or FastAPI's list of validation problems. */
export function detailText(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((problem) => {
        if (!isObject(problem)) return String(problem);
        const where = Array.isArray(problem.loc) ? problem.loc.map(String).join('.') : '';
        const message = problem.msg ? String(problem.msg) : 'invalid';
        return where ? `${where}: ${message}` : message;
      })
      .join('; ');
  }
  return JSON.stringify(detail);
}

/** The exception for an error answer. */
export function errorFor(status: number, body: string, header: (name: string) => string | null, method: string, path: string): IonCloudError {
  let data: unknown = null;
  try {
    data = body.trim() ? JSON.parse(body) : null;
  } catch {
    data = null;
  }
  let detail: unknown = isObject(data) && data.detail !== undefined ? data.detail : null;
  if (detail === null && body.trim() && data === null) detail = body.trim().slice(0, 200) || null;
  const said = detail !== null ? `: ${detailText(detail)}` : '';
  const where = `${method} ${path}`;
  const options = { status, detail };
  if (status === 401) {
    return new AuthenticationError(`API v4 refused the access token for ${where} (401${said}). Sign in again or pass a fresh token.`, options);
  }
  if (status === 403) return new PermissionDeniedError(`${where}: the device isn't in a site of this user (403${said}).`, options);
  if (status === 404) return new NotFoundError(`${where}: not found (404${said}).`, options);
  if (status === 409) return new ConflictError(`${where}: conflict (409${said}).`, options);
  if (status === 429) {
    const wait = retryAfter(header('Retry-After'));
    const hint = wait !== null ? ` Try again in ${wait} s.` : ' API v4 allows 100 requests a minute.';
    return new RateLimitError(`${where}: too many requests (429${said}).${hint}`, { ...options, retryAfter: wait });
  }
  if (status === 400 || status === 422) return new InvalidRequestError(`API v4 refused ${where} (${status}${said}).`, options);
  if (status >= 500) return new ServerError(`API v4 failed on ${where} (${status}${said}).`, options);
  return new ApiError(`API v4 answered ${where} with HTTP ${status}${said}.`, options);
}

/** The JSON value of a successful answer, or the error the answer means. */
export function answerOf(status: number, body: string, header: (name: string) => string | null, method: string, path: string): unknown {
  if (status !== 200) throw errorFor(status, body, header, method, path);
  try {
    return body.trim() ? JSON.parse(body) : null;
  } catch {
    throw new ApiError(`API v4's answer to ${method} ${path} is not valid JSON.`, { status });
  }
}

// ---------------------------------------------------------------------------
// Relay commands (device-data.md 2.4)
// ---------------------------------------------------------------------------

export function groupNumber(value: unknown): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1 || value > 4) {
    throw new GroupError(`There is no group ${JSON.stringify(value)}: relay groups are numbered 1 to 4.`);
  }
  return value;
}

export function commandMode(value: unknown): CommandMode {
  if (!COMMAND_MODES.includes(value as CommandMode)) {
    throw new RangeError(
      `A relay group can be set to ${COMMAND_MODES.join(', ')}, not ${JSON.stringify(value)}: the relay refuses any other mode.`,
    );
  }
  return value as CommandMode;
}

/** Group `number` of the relay, or GroupError when the relay has no such group. */
export function groupOf(groups: RelayGroups, number: number): RelayGroup {
  const group = groups.groups.find((g) => g.group === number);
  if (!group) throw new GroupError(`Group ${number} has no channels on relay ${groups.deviceId}, so it takes no command.`);
  return group;
}

function commandable(group: RelayGroup, relay: string): void {
  if (group.mode === 'timetable') {
    throw new GroupModeError(`Group ${group.group} of ${relay} follows the relay's own timetable, which takes no command from the cloud.`, {
      group: group.group,
      mode: group.rawMode,
    });
  }
}

/** The command that switches a group on or off, after the checks the relay would make. */
export function switchBody(groups: RelayGroups, number: number, on: boolean): Record<string, unknown> {
  const group = groupOf(groups, number);
  commandable(group, groups.deviceId);
  if (group.locked) {
    throw new GroupModeError(
      `Group ${number} of ${groups.deviceId} is locked (${group.rawMode}): it takes only an unlock. Unlock it with setGroupMode(..., "unlock"), then switch it.`,
      { group: number, mode: group.rawMode },
    );
  }
  return { [`group_${number}`]: { relayMode: 'manual_override', relayState: on } };
}

/** The command that sets a group's mode, after the checks the relay would make. */
export function modeBody(groups: RelayGroups, number: number, mode: CommandMode): Record<string, unknown> {
  const group = groupOf(groups, number);
  commandable(group, groups.deviceId);
  if (group.locked && mode !== 'unlock') {
    throw new GroupModeError(`Group ${number} of ${groups.deviceId} is locked (${group.rawMode}): it takes only an unlock, not ${mode}.`, {
      group: number,
      mode: group.rawMode,
    });
  }
  if (mode === 'unlock' && !group.locked) {
    throw new GroupModeError(
      `Group ${number} of ${groups.deviceId} isn't locked (${group.rawMode || 'no mode'}): the relay takes an unlock only in fault or local_control mode.`,
      { group: number, mode: group.rawMode },
    );
  }
  return { [`group_${number}`]: { relayMode: mode } };
}

export function switched(groups: RelayGroups, number: number, on: boolean): boolean {
  const group = groups.groups.find((g) => g.group === number);
  return group !== undefined && group.mode === 'manual_override' && group.on === on;
}

export function modeSet(groups: RelayGroups, number: number, mode: CommandMode): boolean {
  const group = groups.groups.find((g) => g.group === number);
  return group !== undefined && group.mode === mode;
}

/** What the relay last reported about a group, for CommandTimeoutError. */
export function describe(groups: RelayGroups | null, number: number, failure: unknown = null): string {
  const said = failure === null ? '' : ` (the last read failed: ${(failure as Error).message})`;
  return groups === null ? `nothing readable${said}` : describeGroup(groups, number) + said;
}

function describeGroup(groups: RelayGroups, number: number): string {
  const group = groups.groups.find((g) => g.group === number);
  if (!group) return 'no such group';
  const state = group.on === true ? 'on' : group.on === false ? 'off' : 'state unknown';
  return `${group.rawMode || 'no mode'}, ${state}`;
}

/** A desired document for updateState(). For the relays shadow, what the relay
 * never applies is refused: top-level channel_N keys, and groups mixed with group_N. */
export function checkDesired(type: DeviceType, name: string, desired: unknown): Record<string, unknown> {
  if (!isObject(desired)) throw new TypeError('desired must be a JSON object.');
  if (type === 'smart-relay' && name === 'relays') {
    const old = Object.keys(desired)
      .filter((k) => k.startsWith('channel_'))
      .sort();
    if (old.length) {
      throw new TypeError(
        `The relay never applies top-level ${old.join(', ')}: command groups (group_N), and move channels with {"groups": {"channel_N": "group_M"}}.`,
      );
    }
    if ('groups' in desired && Object.keys(desired).some((k) => k.startsWith('group_'))) {
      throw new TypeError('Send groups changes and group_N commands in separate updates: the relay can misread an update that has both.');
    }
  }
  return { ...desired };
}

export function timetableStatusOf(answer: unknown): TimetableStatus {
  if (!isObject(answer) || typeof answer.status !== 'string') throw new ApiError("API v4's timetable answer has no status.");
  const text = (key: string): string | null => (typeof answer[key] === 'string' ? (answer[key] as string) : null);
  return {
    status: answer.status,
    deviceId: text('device_id') ?? '',
    activeFilename: text('active_filename'),
    downloadUrl: text('download_url'),
    lastUpload: isObject(answer.last_upload) ? structuredClone(answer.last_upload) : null,
  };
}

export function timetableUploadOf(answer: unknown): TimetableUpload {
  if (!isObject(answer) || typeof answer.status !== 'string') {
    throw new ApiError("API v4's answer to the timetable upload has no status.");
  }
  return {
    status: answer.status,
    deviceId: typeof answer.device_id === 'string' ? answer.device_id : '',
    fileName: typeof answer.file_name === 'string' ? answer.file_name : '',
    entries: typeof answer.entries === 'number' && Number.isInteger(answer.entries) ? answer.entries : 0,
    otaId: typeof answer.ota_id === 'string' ? answer.ota_id : null,
  };
}
