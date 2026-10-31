/** The HANblue meter reader: the readings of the electricity meter it's plugged into. */

import type { EventEmitter } from 'node:events';
import { inspect, isDeepStrictEqual } from 'node:util';

import { hanblueInfo, meterReading } from './decode';
import type { HANblueInfo, MeterReading } from './models';
import { Monitor } from './monitor';
import { Outage, Schedule, checkInterval, isTransient, loggerOf, stoppable } from './polling';
import type { Logger, Stop, WatchOptions } from './polling';
import { Transport, splitAddress } from './transport';

/** Seconds: the HANblue reads the meter at most this often. */
export const HANBLUE_MIN_INTERVAL_SECONDS = 10;
/** Seconds between the HANblue's meter reads, unless it was set to something else. */
export const HANBLUE_DEFAULT_INTERVAL_SECONDS = 60;
const WHY = 'the HANblue reads the meter at most every 10 s';
// The HANblue's current LAN API. When its firmware changes the API, these change
// and code that uses the HANblue class doesn't.
const METER_READING = '/api/meter/snapshot';
const CLOUD_STATUS = '/api/cloud/status';

/** Options of `new HANblue()`. The HANblue serves plain HTTP and asks for no passcode. */
export interface HANblueOptions {
  /** The port, when it isn't 80. */
  port?: number;
  /** Seconds to wait for each answer. 10 by default. */
  timeoutSeconds?: number;
  /** Where to report problems the client works around. By default warnings
   * go to `console.warn`; `null` keeps quiet. */
  logger?: Logger | null;
}

/** What a HANblue's monitor() emits. */
export interface HANblueMonitorEvents {
  /** Each new meter reading, as watch() yields them. */
  reading: MeterReading;
  /** An error that waiting won't fix. The monitor has stopped. */
  error: Error;
}

/** A reading with another meter time is new (earlier too: the meter's clock may have
 * been set back). Without a meter clock, a reading is new when any value differs. */
function isNew(reading: MeterReading, last: MeterReading | null): boolean {
  if (last === null) return true;
  if (reading.time !== null && last.time !== null) return reading.time.getTime() !== last.time.getTime();
  return !isDeepStrictEqual(reading, last);
}

/**
 * A HANblue meter reader on the local network.
 *
 * ```js
 * const hanblue = new HANblue('192.168.1.60');
 * const reading = await hanblue.read();
 * console.log(reading.activePower, 'W');
 * hanblue.close();
 * ```
 *
 * The address is the HANblue's IP address, optionally with a port. Its mDNS
 * name works too, but mDNS isn't reliable on every network. The HANblue reads
 * the meter every 60 seconds unless set otherwise (`info()` says), and read()
 * returns the latest reading.
 */
export class HANblue {
  readonly #transport: Transport;
  private readonly logger: Logger;
  private minIntervalSeconds = HANBLUE_MIN_INTERVAL_SECONDS; // the tests shorten it

  constructor(address: string, options: HANblueOptions = {}) {
    if (splitAddress(address)[0] === 'https') {
      throw new TypeError('The HANblue serves plain HTTP only: give its address without https://.');
    }
    const { port, timeoutSeconds } = options;
    this.#transport = new Transport(address, { port, timeoutSeconds, https: false });
    this.logger = loggerOf(options);
  }

  /** The HANblue's address, without scheme or port. */
  get host(): string {
    return this.#transport.host;
  }

  /** The HANblue's base URL. */
  get url(): string {
    return this.#transport.url;
  }

  /** Close the connection to the HANblue. The next request opens a new one. */
  close(): void {
    this.#transport.close();
  }

  [inspect.custom](): string {
    return `HANblue(${JSON.stringify(this.url)})`;
  }

  /** The meter's latest reading. Rejects with a NoDataError when the HANblue
   * hasn't read the meter yet, for example just after starting. */
  async read(): Promise<MeterReading> {
    return meterReading(await this.#transport.request('GET', METER_READING));
  }

  /** The HANblue's cloud ID, its cloud link and how often it reads the meter. */
  async info(): Promise<HANblueInfo> {
    return hanblueInfo(await this.#transport.request('GET', CLOUD_STATUS));
  }

  /**
   * Each new meter reading, checking every `intervalSeconds` (60 by default,
   * at least 10):
   *
   * ```js
   * for await (const reading of hanblue.watch()) {
   *   console.log(reading.time, reading.activePower);
   * }
   * ```
   *
   * A reading is yielded once, when it's new. To get every reading, match the
   * HANblue's own read interval (`info().readInterval`). When the HANblue can't
   * be reached or has no reading yet, the stream logs a warning and tries again
   * every `intervalSeconds`. Errors that waiting won't fix end the loop.
   */
  watch(options: WatchOptions = {}): AsyncIterableIterator<MeterReading> {
    const interval = checkInterval(
      options.intervalSeconds ?? HANBLUE_DEFAULT_INTERVAL_SECONDS,
      this.minIntervalSeconds,
      WHY,
    );
    const retry = options.retry ?? true;
    return stoppable((stop) => this.readings(interval, retry, stop));
  }

  /**
   * The meter readings as an EventEmitter, for code built on callbacks. It
   * polls in the background until `stop()`, and emits `reading` (each new
   * reading, as watch() yields them) and `error` (an error that waiting won't
   * fix; the monitor stops). The options are those of watch().
   *
   * ```js
   * const monitor = hanblue.monitor();
   * monitor.on('reading', (reading) => console.log(reading.activePower, 'W'));
   * monitor.on('error', (error) => console.error(error.message));
   * ```
   */
  monitor(options: WatchOptions = {}): Monitor<HANblueMonitorEvents> {
    const deliver = (to: EventEmitter, reading: MeterReading): void => void to.emit('reading', reading);
    return new Monitor<HANblueMonitorEvents>([[this.watch(options), deliver]]);
  }

  private async *readings(intervalSeconds: number, retry: boolean, stop: Stop): AsyncGenerator<MeterReading, void> {
    const outage = new Outage(this.host, 'meter readings', this.logger);
    const schedule = new Schedule(intervalSeconds * 1000);
    let last: MeterReading | null = null;
    while (!stop.stopped) {
      let reading: MeterReading | null = null;
      try {
        reading = await this.read();
      } catch (error) {
        if (!retry || !isTransient(error)) throw error;
        outage.failed(error, intervalSeconds);
      }
      if (reading !== null) {
        outage.recovered();
        if (isNew(reading, last)) {
          last = reading;
          if (stop.stopped) return;
          yield reading;
        }
      }
      await schedule.wait(stop);
    }
  }
}
