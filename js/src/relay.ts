/** The iON Smart Relay: four monitored circuits, each with a relay. */

import { performance } from 'node:perf_hooks';
import { inspect } from 'node:util';

import { relayInfo, relayReading, relayVariant } from './decode';
import { ChannelError, CommandTimeoutError, DeviceError, TimetableModeError, channelNames } from './errors';
import { RelayMode, RelayVariant } from './models';
import type { RelayInfo, RelayReading } from './models';
import { Transport, sleep } from './transport';
import type { ConnectionOptions } from './transport';
import * as v1 from './v1';

const ALL_CHANNELS = [1, 2, 3, 4];
/** Seconds turnOn(), turnOff() and switch() wait for the relays to move, unless told otherwise. */
export const COMMAND_TIMEOUT_SECONDS = 10;
const MODE_CHANGE_GAP_MS = 3000; // the relay needs this long between a mode change and a switch command
const CONFIRM_INTERVAL_MS = 1000; // between readings while waiting for relays to move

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
  private knownVariant: RelayVariant | null = null;
  private modeChangedAt: number | null = null; // performance.now() of the last mode change
  private commandQueue: Promise<unknown> = Promise.resolve();
  // Settings the tests shorten.
  private confirmIntervalMs = CONFIRM_INTERVAL_MS;
  private modeChangeGapMs = MODE_CHANGE_GAP_MS;

  constructor(address: string, options: ConnectionOptions = {}) {
    this.#transport = new Transport(address, options);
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

  private call(request: v1.Request): Promise<unknown> {
    const [method, path, body] = request;
    return this.#transport.request(method, path, body);
  }
}
