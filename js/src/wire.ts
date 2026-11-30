/**
 * @internal The relay's LAN API: request paths and bodies.
 *
 * Private: none of this is part of the package's interface. When the
 * firmware's API changes, this module changes and code that uses the clients
 * doesn't.
 */

import { POWER_QUALITY_LOG, SYSTEM_LOG, isObject } from './decode';
import { DeviceError } from './errors';
import type { Method } from './transport';

/** Method, path, and the JSON body or undefined. */
export type Request = readonly [Method, string, object | undefined];

/** The relay's name for an event log. */
export type LogName = typeof SYSTEM_LOG | typeof POWER_QUALITY_LOG;

export const LOGS: readonly LogName[] = [SYSTEM_LOG, POWER_QUALITY_LOG];

export const DEVICE_INFO: Request = ['GET', '/api/deviceInfo', undefined];
export const INFO_PAGE: Request = ['POST', '/api/readInfo', { page: 'pageInfo' }];
export const LIVE_PAGE: Request = ['POST', '/api/readInfo', { page: 'pageMData' }];
export const HARMONICS_PAGE: Request = ['POST', '/api/readInfo', { page: 'pageFFTData' }];
/** Which group each channel is in. Read only: grouping the channels is the installer's job. */
export const GROUP_MAP: Request = ['GET', '/api/relays/groups', undefined];
export const RELAYS: Request = ['GET', '/api/relays', undefined];
export const MODES: Request = ['GET', '/api/relays/modes', undefined];

/** Where the info page counts the records written to each log since the relay was made. */
const RECORD_COUNT_INDEX: Record<LogName, number> = { [SYSTEM_LOG]: 7, [POWER_QUALITY_LOG]: 6 };

/** How many records each log keeps before the oldest is overwritten. */
export const LOG_SIZE: Record<LogName, number> = { [SYSTEM_LOG]: 4096, [POWER_QUALITY_LOG]: 1024 };

/** Switch groups on (true) or off (false). The relay answers 202 and carries it out. */
export function switchGroups(states: ReadonlyMap<number, boolean>): Request {
  const desired: Record<string, boolean> = {};
  for (const [group, on] of [...states].sort(([a], [b]) => a - b)) desired[`group_${group}`] = on;
  return ['PATCH', '/api/relays', { desired }];
}

/** Give groups a mode: "schedule", "manual_override" or "managed". The relay answers 202. */
export function setModes(modes: ReadonlyMap<number, string>): Request {
  const body: Record<string, string> = {};
  for (const [group, mode] of [...modes].sort(([a], [b]) => a - b)) body[`group_${group}`] = mode;
  return ['PATCH', '/api/relays/modes', body];
}

/** One record of an event log. */
export function readRecord(log: LogName, index: number): Request {
  return ['POST', '/api/readFile', { fn: log, index, addr: 1 }];
}

/**
 * What a device error on readRecord() means: "damaged" when the record failed
 * its checksum (reading it again won't help), "unanswered" when the relay's
 * measuring chip, which keeps the logs, didn't answer (try again later), null
 * for anything else.
 */
export function recordFault(error: unknown): 'damaged' | 'unanswered' | null {
  if (!(error instanceof DeviceError) || error.reported.code !== 'ERROR') return null;
  return error.reported.message === 'DATA ERROR' ? 'damaged' : 'unanswered';
}

/** The relay's reason when it refused a command in the group's present state (409), else null. */
export function refusal(error: unknown): string | null {
  if (!(error instanceof DeviceError) || error.status !== 409) return null;
  return error.reported.message ?? 'the relay refused the change';
}

/** Records written to each event log so far, from the info page. */
export function recordCounts(pageInfo: unknown): Record<LogName, number> {
  const counts = isObject(pageInfo) ? pageInfo.index : undefined;
  const found = { [SYSTEM_LOG]: 0, [POWER_QUALITY_LOG]: 0 } as Record<LogName, number>;
  for (const log of LOGS) {
    const value: unknown = Array.isArray(counts) ? counts[RECORD_COUNT_INDEX[log]] : undefined;
    found[log] = typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : 0;
  }
  return found;
}
