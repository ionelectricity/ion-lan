/** The iON Smart Relay: four monitored circuits whose relays switch in relay groups. */

import type { EventEmitter } from 'node:events';
import { performance } from 'node:perf_hooks';
import { inspect } from 'node:util';

import {
  answersAgree,
  groupMap,
  groupModes,
  pickGroup,
  relayEvent,
  relayGroups,
  relayHarmonics,
  relayInfo,
  relayReading,
  relayStates,
} from './decode';
import {
  CommandTimeoutError,
  DeviceBusyError,
  DeviceError,
  GroupError,
  NoDataError,
  NotSupportedError,
  RelayLockedError,
  RelayModeError,
  groupNames,
} from './errors';
import { RelayMode } from './models';
import type { EventCursor, RelayChanged, RelayEvent, RelayGroup, RelayHarmonics, RelayInfo, RelayReading } from './models';
import { Monitor } from './monitor';
import type { Feed } from './monitor';
import { Outage, Schedule, checkInterval, isTransient, loggerOf, stoppable } from './polling';
import type { ClientOptions, Logger, Stop, WatchOptions } from './polling';
import type { CertSource } from './transport';
import { Transport, sleep } from './transport';
import * as wire from './wire';

const ALL_GROUPS = [1, 2, 3, 4];
/** Seconds turnOn(), turnOff(), switch() and setMode() wait for the relay, unless told otherwise. */
export const COMMAND_TIMEOUT_SECONDS = 10;
const MODE_CHANGE_GAP_MS = 3000; // the relay needs this long between a mode change and a switch command
const CONFIRM_INTERVAL_MS = 1000; // between checks while waiting for the relays or a mode
const GROUP_MAP_MAX_AGE_MS = 60_000; // before the group map is read again, unless the groups change
/** Seconds: the relay refreshes its measurements every 3 s, so polling faster brings nothing new. */
export const MIN_INTERVAL_SECONDS = 3;
const WHY_3S = 'the relay refreshes its data every 3 s';
const EVENT_BATCH = 16; // records read ahead from each log
const LOG_NAMES: Record<wire.LogName, string> = { EVENTS: 'system event log', EVEPQI: 'power-quality log' };
// Firmware issue #104 asks for these over the LAN (marked UNPLANNED); until the firmware offers
// them, the methods that will use them reject with NotSupportedError.
const NOT_SUPPORTED = "The relay's firmware doesn't offer this over the local network yet.";
const WHY_LOCKED: Partial<Record<RelayMode, string>> = {
  [RelayMode.FAULT]: 'a protection tripped',
  [RelayMode.LOCAL_CONTROL]: 'it was switched by hand on the panel',
};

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

/** Relay groups for a command: one number, a list of them, or none (undefined) for every group. */
export type Groups = number | readonly number[];

/** Options of turnOn(), turnOff(), switch() and setMode(). */
export interface CommandOptions {
  /** Seconds to wait for the relay to report the change. 10 by default. */
  timeoutSeconds?: number;
}

/** The groups a command names, without repeats, in order; none (undefined) is an empty list. */
function groupNumbers(groups: Groups | undefined): number[] {
  if (Array.isArray(groups) && groups.length === 0) {
    // An empty list is more often a selection that came out empty than a wish to switch everything.
    throw new GroupError('Give at least one group, or leave the groups out for every group.');
  }
  const list: readonly unknown[] = groups === undefined ? [] : Array.isArray(groups) ? groups : [groups];
  for (const group of list) {
    if (typeof group !== 'number' || !ALL_GROUPS.includes(group)) {
      throw new GroupError(`There is no group ${JSON.stringify(group)}: groups are numbered 1 to 4.`);
    }
  }
  return [...new Set(list as readonly number[])];
}

/** The groups asked for (every group when none are), or GroupError for one that doesn't exist. */
function existing(current: readonly RelayGroup[], numbers: readonly number[]): Map<number, RelayGroup> {
  const chosen = numbers.length > 0 ? numbers : current.map((g) => g.group);
  return new Map(chosen.map((n) => [n, pickGroup(current, n)]));
}

function join(items: readonly string[]): string {
  return items.length === 1 ? (items[0] as string) : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

function modeName(group: RelayGroup): string {
  return group.modeCause ? `${group.mode}_${group.modeCause}` : group.mode;
}

/** "group 2 (fault_overvoltage) and group 3 (local_control)" */
function listing(groups: readonly RelayGroup[]): string {
  return join(groups.map((g) => `group ${g.group} (${modeName(g)})`));
}

function lockedError(locked: readonly RelayGroup[]): RelayLockedError {
  const numbers = locked.map((g) => g.group);
  const why = join(
    locked.map((g) => `group ${g.group} is locked because ${WHY_LOCKED[g.mode] ?? 'the relay holds it'} (${modeName(g)})`),
  );
  return new RelayLockedError(
    `${why.charAt(0).toUpperCase()}${why.slice(1)}. A locked group takes no command until it is released with ` +
      `setMode(RelayMode.MANUAL_OVERRIDE, ${JSON.stringify(numbers.length === 1 ? numbers[0] : numbers)}), ` +
      'which puts it in manual override.',
    numbers,
  );
}

/** The mode setMode() was given, or TypeError when it isn't one it can choose. */
function commandable(mode: unknown): RelayMode {
  if (!RelayMode.COMMANDABLE.includes(mode as RelayMode)) {
    const known = Object.values(RelayMode).includes(mode as RelayMode) ? ' (the relay only reports it)' : '';
    throw new TypeError(`setMode() takes ${RelayMode.COMMANDABLE.join(', ')}, not ${JSON.stringify(mode)}${known}.`);
  }
  return mode as RelayMode;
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
 * console.log(reading.channel(1).activePower, 'W');
 * relay.close();
 * ```
 *
 * The relay measures four channels. Their relays switch in relay groups: each
 * channel is in one group, the channels of a group switch together, and each
 * group has a mode (see RelayMode). Commands address groups; measurements
 * come per channel.
 *
 * The address is the relay's IP address, optionally with a port or a scheme
 * ("https://192.168.1.50:8443"). Its mDNS name works too, but mDNS isn't
 * reliable on every network. One relay object sends one request at a time.
 */
export class SmartRelay {
  readonly #transport: Transport;
  private readonly logger: Logger;
  private channelGroups: number[] | null = null; // the group of each channel
  private channelGroupsAt = 0; // performance.now() when it was read
  private modeChangedAt: number | null = null; // performance.now() of the last mode change
  private commandQueue: Promise<unknown> = Promise.resolve();
  // Settings the tests shorten.
  private confirmIntervalMs = CONFIRM_INTERVAL_MS;
  private modeChangeGapMs = MODE_CHANGE_GAP_MS;
  private groupMapMaxAgeMs = GROUP_MAP_MAX_AGE_MS;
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

  /** The relay's serial number, firmware versions, network interfaces and clock. */
  async info(): Promise<RelayInfo> {
    const deviceInfo = await this.call(wire.DEVICE_INFO);
    return relayInfo(deviceInfo, await this.call(wire.INFO_PAGE));
  }

  /** The live measurements of the four channels, and the state and mode of each
   * relay group. The relay refreshes its measurements every 3 seconds, so
   * reading more often returns the same values. */
  async read(): Promise<RelayReading> {
    const page = await this.call(wire.LIVE_PAGE);
    const [groups, relays, modes] = await this.groupState();
    return relayReading(page, groups, relays, modes);
  }

  /** The relay groups that exist, with their state and mode, without the
   * measurements: quicker than read(). */
  async readGroups(): Promise<RelayGroup[]> {
    const [groups, relays, modes] = await this.groupState();
    return relayGroups(groups, relays, modes);
  }

  /** The spectrum of each channel's voltage and current: the DC component and
   * harmonics 1 to 50, as magnitudes on the relay's own scale (see ChannelHarmonics). */
  async readHarmonics(): Promise<RelayHarmonics> {
    return relayHarmonics(await this.call(wire.HARMONICS_PAGE));
  }

  /**
   * Switch relay groups on, and wait until the relay reports them on. Resolves
   * to a reading taken once the relay reports the change.
   *
   * `groups` is one group (1 to 4), a list of them, or nothing for every group.
   *
   * Rejects, without sending anything, with a GroupError for a group that
   * doesn't exist; a RelayLockedError for a locked group (a protection trip, or
   * a switch on the panel: release it with setMode(RelayMode.MANUAL_OVERRIDE,
   * group)); a RelayModeError for a group whose mode doesn't take switch
   * commands (its schedule or demand management drives it: use
   * setMode(RelayMode.MANUAL_OVERRIDE, group) first). Rejects with a
   * CommandTimeoutError when the relays don't move in time; the relay keeps
   * the command and may still carry it out. An empty list throws a GroupError:
   * leave the groups out to switch every group. A command sent while another
   * one is still moving a group the other way waits for that one to finish
   * first, within the same timeout.
   */
  async turnOn(groups?: Groups, options?: CommandOptions): Promise<RelayReading> {
    const timeout = timeoutOf(options);
    const numbers = groupNumbers(groups);
    return this.switchTo((current) => new Map([...existing(current, numbers).keys()].map((n) => [n, true])), timeout);
  }

  /** Switch relay groups off (none given: every group), and wait until the relay
   * reports them off. See turnOn(). */
  async turnOff(groups?: Groups, options?: CommandOptions): Promise<RelayReading> {
    const timeout = timeoutOf(options);
    const numbers = groupNumbers(groups);
    return this.switchTo((current) => new Map([...existing(current, numbers).keys()].map((n) => [n, false])), timeout);
  }

  /**
   * Switch several groups at once, some on and some off:
   * `switch({ 1: true, 2: false })`, or a Map from group to state. Waits until
   * the relay reports every change. See turnOn().
   */
  async switch(
    states: Readonly<Record<number, boolean>> | ReadonlyMap<number, boolean>,
    options?: CommandOptions,
  ): Promise<RelayReading> {
    const timeout = timeoutOf(options);
    const entries: [unknown, unknown][] =
      states instanceof Map ? [...states] : states !== null && typeof states === 'object' ? Object.entries(states) : [];
    if (entries.length === 0) {
      throw new GroupError('Give the groups to switch and their states, such as { 1: true, 2: false }.');
    }
    const wanted = new Map<unknown, boolean>();
    for (const [key, on] of entries) {
      const group = typeof key === 'string' && /^\d+$/.test(key) ? Number(key) : key;
      if (typeof on !== 'boolean') {
        throw new TypeError(`The state of group ${String(group)} must be true or false, not ${JSON.stringify(on)}.`);
      }
      wanted.set(group, on);
    }
    const numbers = groupNumbers([...wanted.keys()] as number[]);
    return this.switchTo((current) => {
      existing(current, numbers);
      return new Map(numbers.map((n) => [n, wanted.get(n) as boolean]));
    }, timeout);
  }

  /**
   * Choose what drives relay groups: their schedule, switch commands (manual
   * override) or demand management.
   *
   * A group on its schedule or under demand management ignores turnOn(),
   * turnOff() and switch(), so put it in manual override first:
   *
   * ```js
   * await relay.setMode(RelayMode.MANUAL_OVERRIDE, 2);
   * await relay.turnOn(2);
   * ```
   *
   * The relay needs 3 seconds between a mode change and a switch command, so
   * turnOn() waits for the rest of them. MANUAL_OVERRIDE also releases a
   * locked group (a protection trip, or a switch on the panel), and is the only
   * mode a locked group takes. `groups` is as for turnOn().
   *
   * Resolves to a reading taken once every group has the mode (managed counts
   * with any cause); when they all have it already, nothing is sent. Rejects
   * with a TypeError for a mode setMode() can't choose, a GroupError for a
   * group that doesn't exist, a RelayLockedError for a locked group and a mode
   * other than MANUAL_OVERRIDE, a RelayModeError when the relay refuses the
   * change (with its reason: another mode change still under way, for example)
   * and a CommandTimeoutError when a group doesn't get there in time.
   */
  async setMode(mode: RelayMode, groups?: Groups, options?: CommandOptions): Promise<RelayReading> {
    const wanted = commandable(mode);
    const timeout = timeoutOf(options);
    const numbers = groupNumbers(groups);
    return this.exclusive(async () => {
      const chosen = existing(await this.readGroups(), numbers);
      const locked = [...chosen.values()].filter((g) => g.locked);
      if (locked.length > 0 && wanted !== RelayMode.MANUAL_OVERRIDE) throw lockedError(locked);
      const todo = [...chosen].filter(([, g]) => g.mode !== wanted || g.modePending !== null).map(([n]) => n);
      if (todo.length === 0) return this.read(); // nothing to change, so no pause before the next switch command
      let answer: unknown;
      try {
        answer = await this.call(wire.setModes(new Map(todo.map((n) => [n, wanted]))));
      } catch (error) {
        const reason = wire.refusal(error);
        if (reason === null) throw error;
        throw new RelayModeError(
          `The relay refused the mode ${wanted} for ${groupNames(todo).toLowerCase()}: ${reason}.`,
          todo,
        );
      }
      this.modeChangedAt = performance.now();
      await this.confirmModes(todo, wanted, answer, timeout);
      return this.read();
    });
  }

  // UNPLANNED: the relay's firmware doesn't offer these over the LAN yet (firmware issue #104).

  /** Give the relay its own HTTPS certificate and key, and optionally the CA it
   * should trust for client certificates. Not available yet: rejects with NotSupportedError. */
  async uploadHttpsCertificate(cert: CertSource, key: CertSource, ca?: CertSource): Promise<void> {
    void [cert, key, ca];
    throw new NotSupportedError(NOT_SUPPORTED);
  }

  /** What the relay's HTTPS certificate is (subject, issuer, validity). Not
   * available yet: rejects with NotSupportedError. */
  async httpsCertificate(): Promise<unknown> {
    throw new NotSupportedError(NOT_SUPPORTED);
  }

  /** Put back the relay's factory HTTPS certificate. Not available yet: rejects
   * with NotSupportedError. */
  async resetHttpsCertificate(): Promise<void> {
    throw new NotSupportedError(NOT_SUPPORTED);
  }

  /** Give the relay a client certificate for an MQTT broker of your own (MQTTS).
   * Not available yet: rejects with NotSupportedError. */
  async uploadMqttCertificate(cert: CertSource, key: CertSource, ca?: CertSource): Promise<void> {
    void [cert, key, ca];
    throw new NotSupportedError(NOT_SUPPORTED);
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

  /** The group of each channel. The map changes only when an installer regroups the
   * channels, so it is kept, and read again every minute or when the groups change. */
  private async groupsOfChannels(refresh = false): Promise<number[]> {
    const now = performance.now();
    const cached = this.channelGroups;
    if (refresh || cached === null || now - this.channelGroupsAt >= this.groupMapMaxAgeMs) {
      let fresh: number[];
      try {
        fresh = groupMap(await this.call(wire.GROUP_MAP));
      } catch (error) {
        // The relay reads the map from its measuring chip, which can be busy: keep the one it
        // gave before, and ask again on the next reading.
        if (refresh || cached === null || !(error instanceof DeviceBusyError || error instanceof NoDataError)) throw error;
        return cached;
      }
      this.channelGroups = fresh;
      this.channelGroupsAt = now;
      return fresh;
    }
    return cached;
  }

  /** The group map, the relays' states and the groups' modes. */
  private async groupState(): Promise<[number[], unknown, unknown]> {
    let groups = await this.groupsOfChannels();
    let relays = await this.call(wire.RELAYS);
    let modes = await this.call(wire.MODES);
    if (!answersAgree(groups, relays, modes)) {
      // Regrouped since the map was read: read the map again, then the rest with it, so the three agree.
      groups = await this.groupsOfChannels(true);
      relays = await this.call(wire.RELAYS);
      modes = await this.call(wire.MODES);
    }
    return [groups, relays, modes];
  }

  private switchTo(
    pick: (current: readonly RelayGroup[]) => Map<number, boolean>,
    timeoutSeconds: number,
  ): Promise<RelayReading> {
    return this.exclusive(async () => {
      const current = await this.readGroups();
      const targets = pick(current);
      const chosen = [...targets.keys()].map((n) => pickGroup(current, n));
      const locked = chosen.filter((g) => g.locked);
      if (locked.length > 0) throw lockedError(locked);
      const changing = chosen.filter((g) => g.modePending !== null);
      if (changing.length > 0) {
        throw new RelayModeError(
          `A mode change is still under way for ${join(changing.map((g) => `group ${g.group} (to ${g.modePending})`))}, ` +
            "so the relay can't take a switch command for it yet. Wait for setMode() to resolve, or until " +
            'modePending is null.',
          changing.map((g) => g.group),
        );
      }
      const refused = chosen.filter((g) => !g.switchable);
      if (refused.length > 0) {
        const numbers = refused.map((g) => g.group);
        throw new RelayModeError(
          `The relay would ignore a switch command for ${listing(refused)}: it switches only groups in manual ` +
            `override. Put ${refused.length > 1 ? 'them' : 'it'} in manual override first: ` +
            `setMode(RelayMode.MANUAL_OVERRIDE, ${JSON.stringify(numbers.length === 1 ? numbers[0] : numbers)}).`,
          numbers,
        );
      }
      const deadline = performance.now() + timeoutSeconds * 1000;
      const opposite = chosen.filter((g) => g.pending !== null && g.pending !== targets.get(g.group)).map((g) => g.group);
      // The relay answers a command for relays already in that state with "done", and leaves an
      // earlier command for the other state in force: wait for that one first.
      if (opposite.length > 0) await this.waitForPending(opposite, deadline, timeoutSeconds);
      if (this.modeChangedAt !== null) {
        // The relay's rule: a pause after a mode change.
        const remaining = this.modeChangedAt + this.modeChangeGapMs - performance.now();
        if (remaining > 0) await sleep(remaining);
      }
      const answer = await this.call(wire.switchGroups(targets));
      await this.confirmSwitch(targets, answer, deadline, timeoutSeconds);
      return this.read();
    });
  }

  /** Wait until no command is pending for these groups, or CommandTimeoutError. */
  private async waitForPending(groups: readonly number[], deadline: number, timeoutSeconds: number): Promise<void> {
    for (;;) {
      await sleep(this.confirmIntervalMs);
      const { desired } = relayStates(await this.call(wire.RELAYS));
      const busy = groups.filter((n) => (desired.get(n) ?? null) !== null);
      if (busy.length === 0) return;
      if (performance.now() + this.confirmIntervalMs > deadline) {
        throw new CommandTimeoutError(
          `${groupNames(busy)} still had another switch command under way after ${timeoutSeconds} s, so nothing ` +
            "was sent. read() shows the groups' states.",
          busy,
        );
      }
    }
  }

  /** Check the relays' states until every group reports its target and no command
   * is pending, or the time is up. */
  private async confirmSwitch(
    targets: ReadonlyMap<number, boolean>,
    answer: unknown,
    deadline: number,
    timeoutSeconds: number,
  ): Promise<void> {
    for (;;) {
      const { reported, desired } = relayStates(answer);
      const waiting = [...targets]
        .filter(([n, on]) => reported.get(n) !== on || (desired.get(n) ?? null) !== null)
        .map(([n]) => n);
      if (waiting.length === 0) return;
      if (performance.now() + this.confirmIntervalMs > deadline) {
        const states = new Set(waiting.map((n) => targets.get(n)));
        const how = states.size === 1 ? ` ${[...states][0] ? 'on' : 'off'}` : '';
        throw new CommandTimeoutError(
          `${groupNames(waiting)} didn't switch${how} within ${timeoutSeconds} s. The relay keeps the command ` +
            "and may still carry it out; read() shows the groups' states. A protection trip or a switch on the " +
            'panel can keep relays from switching.',
          waiting,
        );
      }
      await sleep(this.confirmIntervalMs);
      answer = await this.call(wire.RELAYS);
    }
  }

  /** Check the groups' modes until each has the mode, with no change under way. */
  private async confirmModes(todo: readonly number[], wanted: RelayMode, answer: unknown, timeoutSeconds: number): Promise<void> {
    const deadline = performance.now() + timeoutSeconds * 1000;
    for (;;) {
      const modes = groupModes(answer);
      const waiting = todo.filter((n) => {
        const found = modes.get(n);
        return found === undefined || found[0] !== wanted || found[2] !== null;
      });
      if (waiting.length === 0) return;
      if (performance.now() + this.confirmIntervalMs > deadline) {
        throw new CommandTimeoutError(
          `${groupNames(waiting)} didn't reach the mode ${wanted} within ${timeoutSeconds} s. read() shows the ` +
            "groups' modes.",
          waiting,
        );
      }
      await sleep(this.confirmIntervalMs);
      answer = await this.call(wire.MODES);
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
    start: Record<wire.LogName, number> | null,
    intervalSeconds: number,
    retry: boolean,
    stop: Stop,
  ): AsyncGenerator<RelayEvent, void> {
    const outage = new Outage(this.host, 'events', this.logger);
    const schedule = new Schedule(intervalSeconds * 1000);
    let position = start;
    while (!stop.stopped) {
      try {
        const counts = wire.recordCounts(await this.call(wire.INFO_PAGE));
        position ??= { ...counts }; // begin at the end of each log: events from now on
        for (const log of wire.LOGS) position[log] = this.resumePoint(log, position[log], counts[log]);
        const ahead = { ...position }; // the next record to read from each log
        const queued: Record<wire.LogName, [number, RelayEvent][]> = { EVENTS: [], EVEPQI: [] };
        for (;;) {
          for (const log of wire.LOGS) {
            // Keep the next record of every log at hand, to merge them by time.
            while (queued[log].length === 0 && ahead[log] < counts[log]) {
              [ahead[log], queued[log]] = await this.readBatch(log, ahead[log], counts[log]);
            }
          }
          const ready = wire.LOGS.filter((log) => queued[log].length > 0);
          if (ready.length === 0) break;
          let log = ready[0] as wire.LogName;
          for (const other of ready) {
            if ((queued[other][0] as [number, RelayEvent])[1].time < (queued[log][0] as [number, RelayEvent])[1].time) {
              log = other;
            }
          }
          const [, event] = queued[log].shift() as [number, RelayEvent];
          for (const name of wire.LOGS) position[name] = queued[name][0]?.[0] ?? ahead[name];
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
  private async readBatch(log: wire.LogName, first: number, end: number): Promise<[number, [number, RelayEvent][]]> {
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
  private async readRecord(log: wire.LogName, index: number): Promise<RelayEvent | null> {
    const name = LOG_NAMES[log];
    let problem: Error | null = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      if (attempt > 0) await sleep(this.recordRetryDelayMs * attempt);
      let answer: unknown;
      try {
        answer = await this.call(wire.readRecord(log, index));
      } catch (error) {
        // Anything else, such as a firmware without this request: waiting won't help.
        if (!(error instanceof NoDataError) && wire.recordFault(error) === null) throw error;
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
    if (wire.recordFault(problem) === 'unanswered') {
      throw new DeviceBusyError(`The relay couldn't read record ${index} of its ${name} just now.`, { cause: problem });
    }
    this.logger.warn(`${this.host}: skipped record ${index} of the ${name}, which can't be read: ${problem?.message}`);
    return null;
  }

  /** Where to read a log from: `position`, unless those records are gone or the log is shorter. */
  private resumePoint(log: wire.LogName, position: number, count: number): number {
    const oldest = Math.max(0, count - wire.LOG_SIZE[log]); // the logs are circular: older records are overwritten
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

  private call(request: wire.Request): Promise<unknown> {
    const [method, path, body] = request;
    return this.#transport.request(method, path, body);
  }
}
