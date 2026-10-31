/**
 * @internal The relay's current LAN API (version 1): request paths and bodies.
 *
 * Private: none of this is part of the package's interface. When the firmware
 * offers the next API version, a sibling module will speak it and the clients
 * will use whichever the relay supports. Code that uses the clients won't change.
 */

import { CHANNELS, POWER_QUALITY_LOG, SYSTEM_LOG, isObject } from './decode';
import { DeviceError } from './errors';
import type { Method } from './transport';

/** Method, path, and the JSON body or undefined. */
export type Request = readonly [Method, string, object | undefined];

/** The relay's name for an event log. */
export type LogName = typeof SYSTEM_LOG | typeof POWER_QUALITY_LOG;

export const LOGS: readonly LogName[] = [SYSTEM_LOG, POWER_QUALITY_LOG];

const KEEP = 255; // "leave this channel's mode as it is"

export const DEVICE_INFO: Request = ['GET', '/api/deviceInfo', undefined];
export const INFO_PAGE: Request = ['POST', '/api/readInfo', { page: 'pageInfo' }];
export const LIVE_PAGE: Request = ['POST', '/api/readInfo', { page: 'pageMData' }];
export const HARMONICS_PAGE: Request = ['POST', '/api/readInfo', { page: 'pageFFTData' }];

/** Where the info page counts the records written to each log since the relay was made. */
const RECORD_COUNT_INDEX: Record<LogName, number> = { [SYSTEM_LOG]: 7, [POWER_QUALITY_LOG]: 6 };

/** How many records each log keeps before the oldest is overwritten. */
export const LOG_SIZE: Record<LogName, number> = { [SYSTEM_LOG]: 4096, [POWER_QUALITY_LOG]: 1024 };

/** Put channels in manual mode (true) or back on their timetable (false). */
export function setModes(manual: ReadonlyMap<number, boolean>): Request {
  const values = new Array<number>(CHANNELS).fill(KEEP);
  for (const [channel, onManual] of manual) values[channel - 1] = onManual ? 1 : 0;
  return ['POST', '/api/enableRelayComand', { relayMode: values }];
}

/** Switch the relays of these channels on or off. */
export function switchRelays(channels: Iterable<number>, on: boolean): Request {
  const mask = new Array<number>(CHANNELS).fill(0);
  for (const channel of channels) mask[channel - 1] = 1;
  return ['POST', '/api/relayComand', { [on ? 'setRelay' : 'resetRelay']: mask }];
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

/** The modes in the answer to setModes(): true for manual, false for timetable, null if unclear. */
export function manualModes(answer: unknown): (boolean | null)[] {
  const values = isObject(answer) ? answer.relayMode : undefined;
  if (!Array.isArray(values) || values.length < CHANNELS) return new Array<null>(CHANNELS).fill(null);
  return values.slice(0, CHANNELS).map((value) => (value === 1 ? true : value === 0 ? false : null));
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
