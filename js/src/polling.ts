/** What the clients' polling loops share: a steady schedule, outage logging, interval checks. */

import { performance } from 'node:perf_hooks';

import { DeviceBusyError, DeviceConnectionError, NoDataError } from './errors';
import type { ConnectionOptions } from './transport';

/**
 * Where the clients report problems they work around: a device that stopped
 * answering for a while, an event record that can't be read. `console` fits,
 * and so do most logging libraries.
 */
export interface Logger {
  warn(message: string): void;
  info?(message: string): void;
}

/** Options of `new SmartRelay()`. */
export interface ClientOptions extends ConnectionOptions {
  /** Where to report problems the client works around. By default warnings
   * go to `console.warn`; `null` keeps quiet. */
  logger?: Logger | null;
}

/** Options of watch() and events(). */
export interface WatchOptions {
  /** Seconds between polls. For a relay, at least 3 (the default): it
   * refreshes its measurements every 3 seconds. For a HANblue, 60 by
   * default and at least 10: it reads the meter at most every 10 seconds. */
  intervalSeconds?: number;
  /** false rejects on connection and busy errors instead of trying again. */
  retry?: boolean;
}

const QUIET: Logger = { warn: () => undefined };
const DEFAULT_LOGGER: Logger = { warn: (message) => console.warn(`ion-lan: ${message}`) };

/** @internal The logger a client uses, from its options. */
export function loggerOf(options: { logger?: Logger | null }): Logger {
  const { logger } = options;
  if (logger === null) return QUIET;
  if (logger === undefined) return DEFAULT_LOGGER;
  if (typeof logger.warn !== 'function') throw new TypeError('logger must have a warn() method, like console.');
  return logger;
}

/** @internal Errors a polling loop waits out: the next poll may well succeed. */
export function isTransient(error: unknown): error is Error {
  return error instanceof DeviceConnectionError || error instanceof DeviceBusyError || error instanceof NoDataError;
}

/** @internal The interval in seconds, or an error when it's not a number of at least `minimum` seconds. */
export function checkInterval(interval: unknown, minimum: number, why: string): number {
  if (typeof interval !== 'number' || !Number.isFinite(interval) || interval < minimum) {
    const given = typeof interval === 'string' ? JSON.stringify(interval) : String(interval);
    const message = `interval must be at least ${minimum} seconds, not ${given}: ${why}.`;
    throw typeof interval === 'number' ? new RangeError(message) : new TypeError(message);
  }
  return interval;
}

const LONGEST_TIMER_MS = 2 ** 31 - 1; // setTimeout() fires at once for anything longer

/** @internal Tells a polling loop to end, and wakes it from its pause. */
export class Stop {
  stopped = false;
  private wake: (() => void) | null = null;

  stop(): void {
    this.stopped = true;
    this.wake?.();
  }

  /** A pause that stop() ends early. */
  sleep(ms: number): Promise<void> {
    if (this.stopped || !(ms > 0)) return Promise.resolve();
    const due = performance.now() + ms;
    return new Promise((resolve) => {
      let timer: NodeJS.Timeout | undefined;
      const done = (): void => {
        clearTimeout(timer);
        this.wake = null;
        resolve();
      };
      const arm = (): void => {
        const left = due - performance.now();
        if (left <= 0 || this.stopped) return done();
        timer = setTimeout(arm, Math.min(left, LONGEST_TIMER_MS));
      };
      this.wake = done;
      arm();
    });
  }
}

/** @internal Ticks every `intervalMs` from when it was made. A tick missed while the
 * caller was busy is skipped, so slow answers don't make the polls drift or bunch up. */
export class Schedule {
  private next: number;

  constructor(private readonly intervalMs: number) {
    this.next = performance.now() + intervalMs;
  }

  async wait(stop: Stop): Promise<void> {
    const now = performance.now();
    if (this.next <= now) this.next += (Math.floor((now - this.next) / this.intervalMs) + 1) * this.intervalMs;
    await stop.sleep(this.next - now);
    this.next += this.intervalMs;
  }
}

/** @internal Logs a polling loop's first failure as a warning, and its recovery once. */
export class Outage {
  private down = false;

  constructor(
    private readonly host: string,
    private readonly what: string,
    private readonly logger: Logger,
  ) {}

  failed(error: Error, intervalSeconds: number): void {
    if (this.down) return;
    this.down = true;
    this.logger.warn(`${this.host}: can't get ${this.what} (${error.message}). Trying again every ${intervalSeconds} s.`);
  }

  recovered(): void {
    if (!this.down) return;
    this.down = false;
    this.logger.info?.(`${this.host}: getting ${this.what} again.`);
  }
}

/** @internal A polling loop as an async iterator whose return() also ends its pause,
 * so a stream stops promptly even while it waits for the next poll. */
export function stoppable<T>(start: (stop: Stop) => AsyncGenerator<T, void, undefined>): AsyncIterableIterator<T> {
  const stop = new Stop();
  const generator = start(stop);
  const stream: AsyncIterableIterator<T> = {
    next: () => generator.next(),
    return: (value?: unknown) => {
      stop.stop();
      return generator.return(value as undefined);
    },
    throw: (error?: unknown) => {
      stop.stop();
      return generator.throw(error);
    },
    [Symbol.asyncIterator]: () => stream,
  };
  return stream;
}
