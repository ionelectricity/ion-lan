/** Callbacks instead of loops: a client's streams running in the background, as an EventEmitter. */

import { EventEmitter } from 'node:events';

/** @internal A stream, and how to emit what it yields. */
export type Feed = readonly [AsyncIterableIterator<unknown>, (to: EventEmitter, value: never) => void];

/** The typed listener methods of a Monitor. */
export interface Monitor<Events> {
  on<K extends keyof Events & string>(event: K, listener: (value: Events[K]) => void): this;
  once<K extends keyof Events & string>(event: K, listener: (value: Events[K]) => void): this;
  off<K extends keyof Events & string>(event: K, listener: (value: Events[K]) => void): this;
}

/**
 * What `monitor()` returns: an EventEmitter that polls the device in the
 * background until `stop()`.
 *
 * Problems that waiting fixes (the device is unreachable or busy for a while)
 * are logged and ridden out, as in watch(). An error that waiting won't fix,
 * such as a wrong passcode, stops the monitor and is emitted as `error`. As
 * with any EventEmitter, an `error` that nothing listens for ends the process,
 * so add a listener. An exception thrown by a listener also stops the monitor
 * and comes back as `error`.
 */
export class Monitor<Events> extends EventEmitter {
  readonly #streams: AsyncIterableIterator<unknown>[];
  readonly #done: Promise<void>;
  #stopping = false;

  /** @internal Use the clients' monitor(). */
  constructor(feeds: readonly Feed[]) {
    super();
    this.#streams = feeds.map(([stream]) => stream);
    this.#done = Promise.all(feeds.map(([stream, deliver]) => this.#run(stream, deliver))).then(() => undefined);
  }

  /** Stop polling. Resolves once every stream has ended; nothing is emitted after that. */
  stop(): Promise<void> {
    if (!this.#stopping) {
      this.#stopping = true;
      for (const stream of this.#streams) void stream.return?.();
    }
    return this.#done;
  }

  async #run(stream: AsyncIterableIterator<unknown>, deliver: Feed[1]): Promise<void> {
    try {
      for await (const value of stream) {
        if (this.#stopping) break;
        (deliver as (to: EventEmitter, value: unknown) => void)(this, value);
      }
    } catch (error) {
      if (this.#stopping) return;
      void this.stop(); // the other streams too
      if (this.listenerCount('error') > 0) this.emit('error', error);
      else {
        // What an EventEmitter does with an 'error' nobody listens for, without leaving stop() rejected.
        process.nextTick(() => {
          throw error;
        });
      }
    }
  }
}
