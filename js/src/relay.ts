/** The iON Smart Relay: four monitored circuits, each with a relay. */

import type { EventEmitter } from 'node:events';
import { performance } from 'node:perf_hooks';
import { inspect } from 'node:util';

import { relayEvent, relayHarmonics, relayInfo, relayReading, relayVariant } from './decode';
import {
  ChannelError,
  CommandTimeoutError,
  DeviceBusyError,
  DeviceError,
  NoDataError,
  TimetableModeError,
  channelNames,
} from './errors';
import { RelayMode, RelayVariant } from './models';
import type { EventCursor, RelayChanged, RelayEvent, RelayHarmonics, RelayInfo, RelayReading } from './models';
import { Monitor } from './monitor';
import type { Feed } from './monitor';
import { Outage, Schedule, checkInterval, isTransient, loggerOf, stoppable } from './polling';
import type { ClientOptions, Logger, Stop, WatchOptions } from './polling';
import { Transport, sleep } from './transport';
import * as v1 from './v1';

const ALL_CHANNELS = [1, 2, 3, 4];
/** Seconds turnOn(), turnOff() and switch() wait for the relays to move, unless told otherwise. */
export const COMMAND_TIMEOUT_SECONDS = 10;
const MODE_CHANGE_GAP_MS = 3000; // the relay needs this long between a mode change and a switch command
const CONFIRM_INTERVAL_MS = 1000; // between readings while waiting for relays to move
/** Seconds: the relay refreshes its measurements every 3 s, so polling faster brings nothing new. */
export const MIN_INTERVAL_SECONDS = 3;
const WHY_3S = 'the relay refreshes its data every 3 s';
const EVENT_BATCH = 16; // records read ahead from each log
const LOG_NAMES: Record<v1.LogName, string> = { EVENTS: 'system event log', EVEPQI: 'power-quality log' };

/** Options of events(). */
export interface EventsOptions extends WatchOptions {
  /**
   * Where to begin. Left out: with the events that happen from now on. An
   * event's `cursor`: right after that event. `{ system: 0, powerQuality: 0 }`:
   * with the oldest events the relay still keeps (up to 4096 system events and
   * 1024 power-quality events).
   */
  start?: EventCursor;
}

/** Options of monitor(): those of watch() and events(), and which of the two to run. */
export interface MonitorOptions extends EventsOptions {
  /** Emit `reading`. true by default. */
  readings?: boolean;
  /** Emit `event` and `relayChanged`. true by default. */
  events?: boolean;
}

/** What a relay's monitor() emits. */
export interface RelayMonitorEvents {
  /** Each new reading, as watch() yields them. */
  reading: RelayReading;
  /** Every event, as events() yields them. */
  event: RelayEvent;
  /** Only the relay changes. */
  relayChanged: RelayChanged;
  /** An error that waiting won't fix. The monitor has stopped. */
  error: Error;
}

function asCursor(start: unknown): EventCursor {
  const whole = (value: unknown): boolean => typeof value === 'number' && Number.isInteger(value) && value >= 0;
  const cursor = start as { system?: unknown; powerQuality?: unknown } | null;
  if (typeof start !== 'object' || cursor === null || !whole(cursor.system) || !whole(cursor.powerQuality)) {
    const given = typeof start === 'object' && start !== null ? JSON.stringify(start) : String(start);
    throw new TypeError(`start must be an EventCursor, such as an earlier event's cursor, not ${given}.`);
  }
  return { system: cursor.system as number, powerQuality: cursor.powerQuality as number };
}

/** Channels for a command: one number, a list of them, or none (undefined) for all four. */
export type Channels = number | readonly number[];

/** Options of turnOn(), turnOff() and switch(). */
export interface CommandOptions {
  /** Seconds to wait for the relays to move. 10 by default. */
  timeoutSeconds?: number;
}

/** The channels a command applies to: all four when none are given. */
function chooseChannels(channels: Channels | undefined, variant: RelayVariant): number[] {
  const list: readonly unknown[] = channels === undefined ? [] : Array.isArray(channels) ? channels : [channels];
  for (const channel of list) {
    if (typeof channel !== 'number' || !ALL_CHANNELS.includes(channel)) {
      throw new ChannelError(`There is no channel ${JSON.stringify(channel)}: channels are numbered 1 to 4.`);
    }
  }
  const chosen = [...new Set(list as readonly number[])]; // without repeats, in order
  if (chosen.length === 0 || chosen.length === ALL_CHANNELS.length) return [...ALL_CHANNELS];
  if (variant === RelayVariant.THREE_PHASE) {
    throw new ChannelError('A three-phase relay switches all its channels together: give no channels.');
  }
  return chosen;
}

function timeoutOf(options: CommandOptions | undefined): number {
  const seconds = options?.timeoutSeconds ?? COMMAND_TIMEOUT_SECONDS;
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) {
    throw new RangeError('timeoutSeconds must be a positive number of seconds.');
  }
  return seconds;
}

/**
 * An iON Smart Relay on the local network.
 *
 * ```js
 * const relay = new SmartRelay('192.168.1.50');
 * const reading = await relay.read();
 * console.log(reading.channels[0].activePower, 'W');
 * relay.close();
 * ```
 *
 * The address is the relay's IP address, optionally with a port or a scheme
 * ("https://192.168.1.50:8443"). Its mDNS name works too, but mDNS isn't
 * reliable on every network. One relay object sends one request at a time.
 */
export class SmartRelay {
  readonly #transport: Transport;
  private readonly logger: Logger;
  private knownVariant: RelayVariant | null = null;
  private modeChangedAt: number | null = null; // performance.now() of the last mode change
  private commandQueue: Promise<unknown> = Promise.resolve();
  // Settings the tests shorten.
  private confirmIntervalMs = CONFIRM_INTERVAL_MS;
  private modeChangeGapMs = MODE_CHANGE_GAP_MS;
  private minIntervalSeconds = MIN_INTERVAL_SECONDS;
  private recordRetryDelayMs = 200; // before trying an unreadable event record again

  constructor(address: string, options: ClientOptions = {}) {
    this.#transport = new Transport(address, options);
    this.logger = loggerOf(options);
  }

  /** The relay's address, without scheme or port. */
  get host(): string {
    return this.#transport.host;
  }

  /** The relay's base URL. Until the first request has found out whether the
   * relay uses HTTPS, this is only the address. */
  get url(): string {
    return this.#transport.url;
  }

  /** Close the connection to the relay. The next request opens a new one. */
  close(): void {
    this.#transport.close();
  }

  [inspect.custom](): string {
    return `SmartRelay(${JSON.stringify(this.url)})`;
  }

  /** Four single-phase channels or three-phase. Asked once, then remembered. */
  async variant(): Promise<RelayVariant> {
    if (this.knownVariant === null) this.knownVariant = relayVariant(await this.call(v1.DEVICE_INFO));
    return this.knownVariant;
  }

  /** The relay's serial number, variant, firmware version and clock. */
  async info(): Promise<RelayInfo> {
    const deviceInfo = await this.call(v1.DEVICE_INFO);
    const info = relayInfo(deviceInfo, await this.call(v1.INFO_PAGE));
    this.knownVariant = info.variant;
    return info;
  }

  /** The live measurements of all four channels and the state of each relay.
   * The relay refreshes them every 3 seconds, so reading more often returns
   * the same values. */
  async read(): Promise<RelayReading> {
    const variant = await this.variant();
    return relayReading(await this.call(v1.LIVE_PAGE), variant);
  }

  /** The spectrum of each channel's voltage and current: the DC component and
   * harmonics 1 to 50, as magnitudes on the relay's own scale (see ChannelHarmonics). */
  async readHarmonics(): Promise<RelayHarmonics> {
    return relayHarmonics(await this.call(v1.HARMONICS_PAGE));
  }

  /**
   * Switch relays on, and wait until the relay reports them on. Resolves to
   * the first reading that shows the change.
   *
   * `channels` is one channel (1 to 4), a list of them, or nothing for all
   * four. A three-phase relay switches all its channels together, so give it
   * none.
   *
   * Rejects with a TimetableModeError when a channel follows its timetable,
   * because the relay would ignore the command; nothing is sent then, and
   * setMode('manual', ...) comes first. Rejects with a CommandTimeoutError when
   * the relays don't move in time: the relay keeps trying, and a protection
   * trip can also keep a relay from switching.
   */
  async turnOn(channels?: Channels, options?: CommandOptions): Promise<RelayReading> {
    const timeout = timeoutOf(options);
    const chosen = chooseChannels(channels, await this.variant());
    return this.switchTo(new Map(chosen.map((channel) => [channel, true])), timeout);
  }

  /** Switch relays off, and wait until the relay reports them off. See turnOn(). */
  async turnOff(channels?: Channels, options?: CommandOptions): Promise<RelayReading> {
    const timeout = timeoutOf(options);
    const chosen = chooseChannels(channels, await this.variant());
    return this.switchTo(new Map(chosen.map((channel) => [channel, false])), timeout);
  }

  /**
   * Switch several relays at once, some on and some off:
   * `switch({ 1: true, 4: false })`, or a Map from channel to state. For
   * four-channel relays; a three-phase relay takes turnOn() and turnOff().
   * Waits until the relay reports every change. See turnOn().
   */
  async switch(
    states: Readonly<Record<number, boolean>> | ReadonlyMap<number, boolean>,
    options?: CommandOptions,
  ): Promise<RelayReading> {
    const timeout = timeoutOf(options);
    const entries: [unknown, unknown][] =
      states instanceof Map ? [...states] : states !== null && typeof states === 'object' ? Object.entries(states) : [];
    if (entries.length === 0) {
      throw new ChannelError('Give the channels to switch and their states, such as { 1: true, 4: false }.');
    }
    const wanted = new Map<unknown, boolean>();
    for (const [key, on] of entries) {
      const channel = typeof key === 'string' && /^\d+$/.test(key) ? Number(key) : key;
      if (typeof on !== 'boolean') {
        throw new TypeError(`The state of channel ${String(channel)} must be true or false, not ${JSON.stringify(on)}.`);
      }
      wanted.set(channel, on);
    }
    if ((await this.variant()) === RelayVariant.THREE_PHASE) {
      throw new ChannelError('A three-phase relay switches all its channels at once: use turnOn() or turnOff().');
    }
    const chosen = chooseChannels([...wanted.keys()] as number[], RelayVariant.FOUR_SINGLE_PHASE);
    return this.switchTo(new Map(chosen.map((channel) => [channel, wanted.get(channel) as boolean])), timeout);
  }

  /**
   * Choose what controls the relays: their timetable, or switch commands (manual).
   *
   * A channel that follows its timetable ignores turnOn(), turnOff() and
   * switch(), so put it in manual mode first:
   *
   * ```js
   * await relay.setMode('manual', 2);
   * await relay.turnOn(2);
   * ```
   *
   * The relay needs 3 seconds between a mode change and a switch command, so
   * turnOn() waits for the rest of them. Back on its timetable, a channel
   * returns to the timetable's state. `channels` is as for turnOn(). Sends
   * nothing when the channels are in that mode already.
   */
  async setMode(mode: RelayMode, channels?: Channels): Promise<void> {
    if (mode !== RelayMode.MANUAL && mode !== RelayMode.TIMETABLE) {
      throw new TypeError(`mode must be "manual" or "timetable", not ${JSON.stringify(mode)}.`);
    }
    const manual = mode === RelayMode.MANUAL;
    const chosen = chooseChannels(channels, await this.variant());
    return this.exclusive(async () => {
      const current = await this.read();
      if (chosen.every((channel) => current.channels[channel - 1]?.mode === mode)) return; // so no pause follows
      const answer = await this.call(v1.setModes(new Map(chosen.map((channel) => [channel, manual]))));
      this.modeChangedAt = performance.now();
      const reported = v1.manualModes(answer);
      const refused = chosen.filter((channel) => {
        const value = reported[channel - 1];
        return value !== null && value !== manual;
      });
      if (refused.length > 0) throw new DeviceError(`${channelNames(refused)}: the relay didn't take the mode ${mode}.`);
    });
  }

  /**
   * A reading every `intervalSeconds`, for as long as the loop runs:
   *
   * ```js
   * for await (const reading of relay.watch({ intervalSeconds: 5 })) {
   *   console.log(reading.time, reading.activePower);
   * }
   * ```
   *
   * A reading the relay hasn't refreshed yet isn't yielded twice, unless it is
   * stale: then it comes every time, so a stuck measurement shows. When the
   * relay can't be reached or is busy, the stream logs a warning and tries
   * again every `intervalSeconds`. Errors that waiting won't fix, such as a
   * wrong passcode, end the loop. `break` (or `return()`) stops the polling.
   */
  watch(options: WatchOptions = {}): AsyncIterableIterator<RelayReading> {
    const interval = checkInterval(options.intervalSeconds ?? MIN_INTERVAL_SECONDS, this.minIntervalSeconds, WHY_3S);
    const retry = options.retry ?? true;
    return stoppable((stop) => this.readings(interval, retry, stop));
  }

  /**
   * The relay's events as they happen: relays switching (`relay_changed`),
   * voltage events (`power_quality_event`) and power-ups and clock changes
   * (`device_event`):
   *
   * ```js
   * for await (const event of relay.events()) {
   *   if (event.type === 'relay_changed') {
   *     for (const change of event.changes) console.log(event.time, change.channel, change.on);
   *   }
   * }
   * ```
   *
   * The relay logs every event, so none is lost between polls, and they come
   * in the order the relay logged them. Each event carries a `cursor`. Save the
   * last one and pass it back as `start` after a restart to carry on where you
   * stopped. A record the relay can't read (overwritten before it was read, or
   * damaged) is skipped with a logged warning. Outages are handled as in watch().
   */
  events(options: EventsOptions = {}): AsyncIterableIterator<RelayEvent> {
    const start = options.start === undefined ? null : asCursor(options.start);
    const interval = checkInterval(options.intervalSeconds ?? MIN_INTERVAL_SECONDS, this.minIntervalSeconds, WHY_3S);
    const retry = options.retry ?? true;
    const position = start === null ? null : { EVENTS: start.system, EVEPQI: start.powerQuality };
    return stoppable((stop) => this.eventStream(position, interval, retry, stop));
  }

  /**
   * The relay's readings and events as an EventEmitter, for code built on
   * callbacks. It polls in the background until `stop()`:
   *
   * ```js
   * const monitor = relay.monitor();
   * monitor.on('relayChanged', (event) => console.log(event.time, event.changes));
   * monitor.on('reading', (reading) => console.log(reading.activePower, 'W'));
   * monitor.on('error', (error) => console.error(error.message));
   * // later:
   * await monitor.stop();
   * ```
   *
   * It emits `reading` (each new reading, as watch() yields them), `event`
   * (every event, as events() yields them), `relayChanged` (only the relay
   * changes) and `error` (an error that waiting won't fix; the monitor stops).
   * `readings: false` or `events: false` leaves out one of the two polls. The
   * other options are those of watch() and events().
   */
  monitor(options: MonitorOptions = {}): Monitor<RelayMonitorEvents> {
    const { readings = true, events = true, start, intervalSeconds, retry } = options;
    if (!readings && !events) throw new TypeError('monitor() needs readings, events or both.');
    const feeds: Feed[] = [];
    if (events) {
      const deliver = (to: EventEmitter, event: RelayEvent): void => {
        to.emit('event', event);
        if (event.type === 'relay_changed') to.emit('relayChanged', event);
      };
      feeds.push([this.events({ start, intervalSeconds, retry }), deliver]);
    }
    if (readings) {
      const deliver = (to: EventEmitter, reading: RelayReading): void => void to.emit('reading', reading);
      feeds.push([this.watch({ intervalSeconds, retry }), deliver]);
    }
    return new Monitor<RelayMonitorEvents>(feeds);
  }

  /** One command at a time, so commands and their confirmations don't interleave. */
  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const run = this.commandQueue.then(work);
    this.commandQueue = run.catch(() => undefined);
    return run;
  }

  private switchTo(targets: ReadonlyMap<number, boolean>, timeoutSeconds: number): Promise<RelayReading> {
    return this.exclusive(async () => {
      const reading = await this.read();
      const following = [...targets.keys()].filter(
        (channel) => reading.channels[channel - 1]?.mode === RelayMode.TIMETABLE,
      );
      if (following.length > 0) throw new TimetableModeError(following);
      if (this.modeChangedAt !== null) {
        // The relay's rule: a pause after a mode change.
        const remaining = this.modeChangedAt + this.modeChangeGapMs - performance.now();
        if (remaining > 0) await sleep(remaining);
      }
      for (const on of [true, false]) {
        // The relay takes one command for "on" and another for "off".
        const channels = [...targets].filter(([, state]) => state === on).map(([channel]) => channel);
        if (channels.length > 0) await this.call(v1.switchRelays(channels, on));
      }
      return this.confirm(targets, timeoutSeconds);
    });
  }

  /** Read until every targeted relay is in its new state, or the time is up. */
  private async confirm(targets: ReadonlyMap<number, boolean>, timeoutSeconds: number): Promise<RelayReading> {
    const deadline = performance.now() + timeoutSeconds * 1000;
    for (;;) {
      const reading = await this.read();
      const pending = [...targets]
        .filter(([channel, on]) => reading.channels[channel - 1]?.relayOn !== on)
        .map(([channel]) => channel);
      if (pending.length === 0) return reading;
      if (performance.now() + this.confirmIntervalMs > deadline) {
        const states = new Set(pending.map((channel) => targets.get(channel)));
        const how = states.size === 1 ? ` ${[...states][0] ? 'on' : 'off'}` : '';
        throw new CommandTimeoutError(
          `${channelNames(pending)} didn't switch${how} within ${timeoutSeconds} s. The relay keeps ` +
            'trying, and read() shows when it succeeds. A protection trip can also keep a relay from switching.',
          pending,
        );
      }
      await sleep(this.confirmIntervalMs);
    }
  }

  private async *readings(intervalSeconds: number, retry: boolean, stop: Stop): AsyncGenerator<RelayReading, void> {
    const outage = new Outage(this.host, 'readings', this.logger);
    const schedule = new Schedule(intervalSeconds * 1000);
    let last: number | null = null;
    while (!stop.stopped) {
      let reading: RelayReading | null = null;
      try {
        reading = await this.read();
      } catch (error) {
        if (!retry || !isTransient(error)) throw error;
        outage.failed(error, intervalSeconds);
      }
      if (reading !== null) {
        outage.recovered();
        if (reading.time.getTime() !== last || reading.stale) {
          last = reading.time.getTime();
          if (stop.stopped) return;
          yield reading;
        }
      }
      await schedule.wait(stop);
    }
  }

  private async *eventStream(
    start: Record<v1.LogName, number> | null,
    intervalSeconds: number,
    retry: boolean,
    stop: Stop,
  ): AsyncGenerator<RelayEvent, void> {
    const outage = new Outage(this.host, 'events', this.logger);
    const schedule = new Schedule(intervalSeconds * 1000);
    let position = start;
    while (!stop.stopped) {
      try {
        const counts = v1.recordCounts(await this.call(v1.INFO_PAGE));
        position ??= { ...counts }; // begin at the end of each log: events from now on
        for (const log of v1.LOGS) position[log] = this.resumePoint(log, position[log], counts[log]);
        const ahead = { ...position }; // the next record to read from each log
        const queued: Record<v1.LogName, [number, RelayEvent][]> = { EVENTS: [], EVEPQI: [] };
        for (;;) {
          for (const log of v1.LOGS) {
            // Keep the next record of every log at hand, to merge them by time.
            while (queued[log].length === 0 && ahead[log] < counts[log]) {
              [ahead[log], queued[log]] = await this.readBatch(log, ahead[log], counts[log]);
            }
          }
          const ready = v1.LOGS.filter((log) => queued[log].length > 0);
          if (ready.length === 0) break;
          let log = ready[0] as v1.LogName;
          for (const other of ready) {
            if ((queued[other][0] as [number, RelayEvent])[1].time < (queued[log][0] as [number, RelayEvent])[1].time) {
              log = other;
            }
          }
          const [, event] = queued[log].shift() as [number, RelayEvent];
          for (const name of v1.LOGS) position[name] = queued[name][0]?.[0] ?? ahead[name];
          if (stop.stopped) return;
          yield { ...event, cursor: { system: position.EVENTS, powerQuality: position.EVEPQI } };
        }
        Object.assign(position, ahead); // past any records that were skipped at the end
        outage.recovered();
      } catch (error) {
        if (!retry || !isTransient(error)) throw error;
        outage.failed(error, intervalSeconds);
      }
      await schedule.wait(stop);
    }
  }

  /** Up to EVENT_BATCH records of a log from index `first`: the next index, and the events read. */
  private async readBatch(log: v1.LogName, first: number, end: number): Promise<[number, [number, RelayEvent][]]> {
    let index = first;
    const found: [number, RelayEvent][] = [];
    while (index < end && index < first + EVENT_BATCH) {
      const event = await this.readRecord(log, index);
      if (event !== null) found.push([index, event]);
      index += 1;
    }
    return [index, found];
  }

  /**
   * One record, tried three times. null when the record itself can't be read
   * (overwritten meanwhile, or damaged), so the stream skips it instead of
   * stopping there for good. A relay that can't read its logs at all just now
   * rejects with DeviceBusyError, so the stream tries again later from the same record.
   */
  private async readRecord(log: v1.LogName, index: number): Promise<RelayEvent | null> {
    const name = LOG_NAMES[log];
    let problem: Error | null = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      if (attempt > 0) await sleep(this.recordRetryDelayMs * attempt);
      let answer: unknown;
      try {
        answer = await this.call(v1.readRecord(log, index));
      } catch (error) {
        // Anything else, such as a firmware without this request: waiting won't help.
        if (!(error instanceof NoDataError) && v1.recordFault(error) === null) throw error;
        problem = error as Error;
        continue;
      }
      try {
        return relayEvent(log, answer);
      } catch (error) {
        if (!(error instanceof DeviceError)) throw error;
        problem = error; // the same record decodes the same way: no point reading it again
        break;
      }
    }
    if (v1.recordFault(problem) === 'unanswered') {
      throw new DeviceBusyError(`The relay couldn't read record ${index} of its ${name} just now.`, { cause: problem });
    }
    this.logger.warn(`${this.host}: skipped record ${index} of the ${name}, which can't be read: ${problem?.message}`);
    return null;
  }

  /** Where to read a log from: `position`, unless those records are gone or the log is shorter. */
  private resumePoint(log: v1.LogName, position: number, count: number): number {
    const oldest = Math.max(0, count - v1.LOG_SIZE[log]); // the logs are circular: older records are overwritten
    const name = LOG_NAMES[log];
    if (position > count) {
      this.logger.warn(
        `${this.host}: the ${name} has ${count} records, fewer than the cursor expects (${position}): the relay ` +
          'may have been reset or replaced. Reading it from its oldest record.',
      );
      return oldest;
    }
    if (position < oldest) {
      if (position > 0) {
        // 0 asks for everything the relay keeps, so nothing is lost.
        this.logger.warn(`${this.host}: ${oldest - position} records of the ${name} were overwritten before they were read.`);
      }
      return oldest;
    }
    return position;
  }

  private call(request: v1.Request): Promise<unknown> {
    const [method, path, body] = request;
    return this.#transport.request(method, path, body);
  }
}
