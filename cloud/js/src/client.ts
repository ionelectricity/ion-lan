/** The client of API v4: IonCloud. */

import * as api from './api';
import type { RowsOptions, Telemetry, TimeArg } from './api';
import { decodeRelayGroups, isObject } from './decode';
import { ApiError, CloudConnectionError, CommandTimeoutError } from './errors';
import type {
  CommandMode,
  DeviceType,
  MeterReading,
  RelayEvent,
  RelayGroups,
  RelayReading,
  TimetableStatus,
  TimetableUpload,
} from './models';

/**
 * Gives the access token for each request. If it has invalidate(token), a
 * request API v4 refuses with 401 calls it, asks for a token again and is sent
 * once more with the new one.
 */
export interface TokenProvider {
  getToken(): string | Promise<string>;
  invalidate?(token: string): void | Promise<void>;
}

/** A TokenProvider, or a function, plain or async, that returns the access token. */
export type TokenSource = TokenProvider | (() => string | Promise<string>);

/** Options of IonCloud. */
export interface CloudOptions {
  /** API v4's address. */
  baseUrl?: string;
  /** Seconds to wait for each answer. 30 by default. */
  timeoutSeconds?: number;
  /** The fetch function to send requests with; the global fetch by default. */
  fetch?: typeof fetch;
}

/** Options of setGroup() and setGroupMode(). */
export interface CommandOptions {
  /** Wait until the relay reports the change, and resolve to its groups. The
   * relay answers within about 10 seconds. */
  wait?: boolean;
  /** Seconds to wait. 15 by default. */
  timeoutSeconds?: number;
}

/** Options of uploadTimetable(). */
export interface UploadOptions {
  /** false only keeps a copy in the cloud, for a timetable already set over the
   * LAN. true by default: the file goes to the relay. */
  deliver?: boolean;
}

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

function asProvider(source: TokenSource): TokenProvider {
  if (typeof source === 'function') return { getToken: source };
  if (source !== null && typeof source === 'object' && typeof source.getToken === 'function') return source;
  throw new TypeError('Pass a token provider: an OAuthSession, new StaticToken("...") or a function that returns the access token.');
}

interface Body {
  json?: unknown;
  form?: () => FormData;
}

/**
 * API v4 of the iON cloud.
 *
 * ```js
 * const cloud = new IonCloud(session);
 * for await (const reading of cloud.telemetry('smart-relay', 'HB4-59D9D8', start, end)) {
 *   console.log(reading.time, reading.channels[0].activePower, 'W');
 * }
 * await cloud.setGroup('HB4-59D9D8', 2, true, { wait: true });
 * ```
 */
export class IonCloud {
  /** API v4's address. */
  readonly baseUrl: string;
  /** Seconds to wait for each answer. */
  readonly timeoutSeconds: number;
  readonly #provider: TokenProvider;
  readonly #fetch: typeof fetch;
  // Milliseconds between shadow reads while waiting for the relay; the tests shorten it.
  private pollIntervalMs = api.POLL_INTERVAL_MS;

  constructor(tokenProvider: TokenSource, options: CloudOptions = {}) {
    this.#provider = asProvider(tokenProvider);
    this.baseUrl = api.baseUrlOf(options.baseUrl ?? api.DEFAULT_BASE_URL);
    this.timeoutSeconds = api.seconds(options.timeoutSeconds ?? api.DEFAULT_TIMEOUT_SECONDS, 'timeoutSeconds');
    const fetcher = options.fetch ?? globalThis.fetch;
    if (typeof fetcher !== 'function') throw new TypeError('No fetch function: use Node.js 18 or newer, or pass options.fetch.');
    this.#fetch = fetcher;
  }

  /** Nothing to close: fetch manages its own connections. Here for symmetry with the Python client. */
  close(): void {}

  // -- requests ----------------------------------------------------------------

  async #token(): Promise<string> {
    return api.checkToken(await this.#provider.getToken());
  }

  async #renewed(refused: string): Promise<string | null> {
    if (typeof this.#provider.invalidate === 'function') await this.#provider.invalidate(refused);
    const token = await this.#token();
    return token !== refused ? token : null;
  }

  async #send(method: string, path: string, token: string, query: Record<string, string> | undefined, body: Body): Promise<Response> {
    const url = new URL(this.baseUrl + path);
    for (const [key, value] of Object.entries(query ?? {})) url.searchParams.set(key, value);
    const headers: Record<string, string> = { Authorization: `Bearer ${token}`, Accept: 'application/json', 'User-Agent': api.USER_AGENT };
    let payload: string | FormData | undefined;
    if (body.json !== undefined) {
      headers['Content-Type'] = 'application/json';
      payload = JSON.stringify(body.json);
    } else if (body.form) {
      payload = body.form();
    }
    try {
      return await this.#fetch(url, {
        method,
        headers,
        body: payload,
        redirect: 'manual',
        signal: AbortSignal.timeout(this.timeoutSeconds * 1000),
      });
    } catch (error) {
      const name = (error as Error).name;
      if (name === 'TimeoutError' || name === 'AbortError') {
        throw new CloudConnectionError(`${this.baseUrl} didn't answer ${method} within ${this.timeoutSeconds} s.`, { cause: error });
      }
      const cause = (error as { cause?: { message?: string; code?: string } }).cause;
      const why = cause?.code ?? cause?.message ?? (error as Error).message;
      throw new CloudConnectionError(`Can't reach ${this.baseUrl} (${why}).`, { cause: error });
    }
  }

  async #request(method: string, path: string, query?: Record<string, string>, body: Body = {}): Promise<unknown> {
    const token = await this.#token();
    let response = await this.#send(method, path, token, query, body);
    if (response.status === 401) {
      const fresh = await this.#renewed(token);
      if (fresh !== null) {
        await response.arrayBuffer().catch(() => undefined); // let the connection be reused
        response = await this.#send(method, path, fresh, query, body);
      }
    }
    let text: string;
    try {
      text = await response.text();
    } catch (error) {
      throw new CloudConnectionError(`The answer to ${method} ${path} broke off.`, { cause: error });
    }
    return api.answerOf(response.status, text, (name) => response.headers.get(name), method, path);
  }

  // -- telemetry and events ------------------------------------------------------

  /**
   * Yield the device's telemetry from `start` to `end`, both included, page
   * after page: RelayReading for a relay, MeterReading for a HANblue Central,
   * one for each message the device sent (a relay sends one a minute while
   * connected). The cloud keeps about 30 days at full rate and, past that,
   * about one message an hour. API v4 compares whole seconds.
   */
  telemetry(type: 'smart-relay', deviceId: string, start: TimeArg, end: TimeArg, options?: RowsOptions): AsyncGenerator<RelayReading>;
  telemetry(type: 'hanblue', deviceId: string, start: TimeArg, end: TimeArg, options?: RowsOptions): AsyncGenerator<MeterReading>;
  telemetry(type: DeviceType, deviceId: string, start: TimeArg, end: TimeArg, options?: RowsOptions): AsyncGenerator<Telemetry>;
  telemetry(type: DeviceType, deviceId: string, start: TimeArg, end: TimeArg, options: RowsOptions = {}): AsyncGenerator<Telemetry> {
    const kind = api.deviceTypeOf(type);
    const device = api.deviceIdOf(deviceId);
    const params = api.rowsParams(start, end, options);
    const decode = api.telemetryDecoder(kind);
    return this.#rows(kind, device, 'telemetry', params, (item) => [decode(item)]);
  }

  /** The device's newest telemetry message, or null when the cloud has none. It
   * looks up to a day past now, because a device's clock can run ahead. */
  async latestTelemetry(type: 'smart-relay', deviceId: string): Promise<RelayReading | null>;
  async latestTelemetry(type: 'hanblue', deviceId: string): Promise<MeterReading | null>;
  async latestTelemetry(type: DeviceType, deviceId: string): Promise<Telemetry | null>;
  async latestTelemetry(type: DeviceType, deviceId: string): Promise<Telemetry | null> {
    const kind = api.deviceTypeOf(type);
    const device = api.deviceIdOf(deviceId);
    const answer = await this.#request('GET', `${api.devicePath(kind, device)}/telemetry/`, api.latestParams(Date.now()));
    const page = api.pageOf(answer, 'telemetry');
    return page.items.length ? api.telemetryDecoder(kind)(page.items[0]) : null;
  }

  /**
   * Yield the device's events from `start` to `end`, page after page. A relay
   * gives RelayChanged, DeviceEvent and PowerQualityEvent; one power-quality
   * message holds every record of one second, so it gives several events. A
   * message this library can't decode, and any HANblue event, comes as a
   * RawEvent. `limit` counts messages.
   */
  events(type: DeviceType, deviceId: string, start: TimeArg, end: TimeArg, options: RowsOptions = {}): AsyncGenerator<RelayEvent> {
    const kind = api.deviceTypeOf(type);
    const device = api.deviceIdOf(deviceId);
    const params = api.rowsParams(start, end, options);
    return this.#rows(kind, device, 'events', params, api.eventDecoder(kind));
  }

  async *#rows<T>(kind: DeviceType, device: string, route: string, params: Record<string, string>, decode: (item: unknown) => T[]): AsyncGenerator<T> {
    const path = `${api.devicePath(kind, device)}/${route}/`;
    let token: string | null = null;
    for (;;) {
      const query: Record<string, string> = token === null ? params : { ...params, next_token: token };
      const page = api.pageOf(await this.#request('GET', path, query), `the ${route} of ${device}`);
      for (const item of page.items) yield* decode(item);
      if (page.nextToken === null) return;
      if (page.nextToken === token) throw new ApiError(`API v4 sent the same next_token twice for the ${route} of ${device}.`);
      token = page.nextToken;
    }
  }

  // -- shadows -------------------------------------------------------------------

  /**
   * A shadow's reported state, as the device last reported it. `name` is
   * "main" (the relay's firmware versions and timetable name, or the HANblue
   * Central's settings) or "relays" (the relay's groups). The main shadow can
   * hold the device's PIN and Wi-Fi name: never show those.
   */
  async state(type: DeviceType, deviceId: string, name: 'main' | 'relays'): Promise<Record<string, unknown>> {
    const kind = api.deviceTypeOf(type);
    const device = api.deviceIdOf(deviceId);
    const shadow = api.shadowName(name);
    const answer = await this.#request('GET', `${api.devicePath(kind, device)}/state/${shadow}`);
    if (!isObject(answer)) throw new ApiError(`API v4's answer for the ${shadow} shadow of ${device} isn't a JSON object.`);
    return answer;
  }

  /**
   * Write `desired` into a shadow's desired state, as it is, and resolve to the
   * desired state API v4 confirms. The device applies it when it can. For the
   * relays shadow, prefer setGroup() and setGroupMode(); this refuses what the
   * relay never applies: top-level channel_N keys, and a groups change in the
   * same update as group_N commands.
   */
  async updateState(type: DeviceType, deviceId: string, name: 'main' | 'relays', desired: Record<string, unknown>): Promise<Record<string, unknown>> {
    const kind = api.deviceTypeOf(type);
    const device = api.deviceIdOf(deviceId);
    const shadow = api.shadowName(name);
    const body = api.checkDesired(kind, shadow, desired);
    const answer = await this.#request('PATCH', `${api.devicePath(kind, device)}/state/${shadow}`, undefined, { json: body });
    const state = isObject(answer) ? answer.state : undefined;
    const confirmed = isObject(state) ? state.desired : undefined;
    if (!isObject(confirmed)) throw new ApiError(`API v4's answer to the ${shadow} shadow update of ${device} has no desired state.`);
    return confirmed;
  }

  // -- relay groups ------------------------------------------------------------------

  /** The relay's groups: each one's mode, relay state, channels and limits. */
  async relayGroups(relayId: string): Promise<RelayGroups> {
    const relay = api.deviceIdOf(relayId, 'relayId');
    return decodeRelayGroups(await this.state('smart-relay', relay, 'relays'), relay);
  }

  /**
   * Switch a relay group on or off. Sends
   * {"group_N": {"relayMode": "manual_override", "relayState": on}}: the group
   * leaves its schedule or demand-side management and follows commands until
   * another mode is set. Resolves to null, or with `wait` to the relay's groups
   * once it reports the group in manual_override and in the new state.
   *
   * Throws GroupModeError when the group is locked (fault, local_control) or
   * follows the relay's own timetable, so the relay would refuse (nothing is
   * sent); GroupError when the relay has no such group; CommandTimeoutError
   * when, with `wait`, the relay didn't report the change in time.
   */
  async setGroup(relayId: string, group: number, on: boolean, options: CommandOptions = {}): Promise<RelayGroups | null> {
    const relay = api.deviceIdOf(relayId, 'relayId');
    const number = api.groupNumber(group);
    if (typeof on !== 'boolean') throw new TypeError(`on must be true or false, not ${JSON.stringify(on)}: the relay ignores anything else.`);
    const timeout = api.seconds(options.timeoutSeconds ?? api.COMMAND_TIMEOUT_SECONDS, 'timeoutSeconds');
    const body = api.switchBody(await this.relayGroups(relay), number, on);
    await this.#request('PATCH', `${api.devicePath('smart-relay', relay)}/state/relays`, undefined, { json: body });
    if (!options.wait) return null;
    const what = `switch ${on ? 'on' : 'off'} in manual_override`;
    return this.#wait(relay, number, timeout, (groups) => api.switched(groups, number, on), what);
  }

  /**
   * Set what drives a relay group: "schedule", "manual_override", "managed" or
   * "unlock". Sends {"group_N": {"relayMode": mode}}. manual_override keeps the
   * relay as it is until setGroup() switches it; unlock releases a locked group
   * (fault, local_control), after which a mode is set. Throws RangeError for any
   * other mode (the relay refuses them) and GroupModeError when the relay would
   * refuse the change in the group's current mode.
   */
  async setGroupMode(relayId: string, group: number, mode: CommandMode, options: CommandOptions = {}): Promise<RelayGroups | null> {
    const relay = api.deviceIdOf(relayId, 'relayId');
    const number = api.groupNumber(group);
    const wanted = api.commandMode(mode);
    const timeout = api.seconds(options.timeoutSeconds ?? api.COMMAND_TIMEOUT_SECONDS, 'timeoutSeconds');
    const body = api.modeBody(await this.relayGroups(relay), number, wanted);
    await this.#request('PATCH', `${api.devicePath('smart-relay', relay)}/state/relays`, undefined, { json: body });
    if (!options.wait) return null;
    return this.#wait(relay, number, timeout, (groups) => api.modeSet(groups, number, wanted), `report ${wanted}`);
  }

  async #wait(relay: string, number: number, timeoutSeconds: number, done: (groups: RelayGroups) => boolean, what: string): Promise<RelayGroups> {
    const deadline = performance.now() + timeoutSeconds * 1000;
    let last: RelayGroups | null = null;
    let failure: unknown = null;
    for (;;) {
      await sleep(Math.max(0, Math.min(this.pollIntervalMs, deadline - performance.now())));
      try {
        last = await this.relayGroups(relay);
        failure = null;
        if (done(last)) return last;
      } catch (error) {
        if (!api.isTransient(error)) throw error;
        failure = error; // the command is out: keep reading until the time is up
      }
      if (performance.now() >= deadline) {
        throw new CommandTimeoutError(
          `Group ${number} of ${relay} didn't ${what} within ${timeoutSeconds} s; it reports ${api.describe(last, number, failure)}. ` +
            'The relay may be offline, or it refused the command.',
          { relayId: relay, group: number },
        );
      }
    }
  }

  // -- timetables --------------------------------------------------------------------

  /** Which timetable the relay runs, a link to download it when it came through
   * the cloud, and how the last upload went. */
  async timetable(relayId: string): Promise<TimetableStatus> {
    const relay = api.deviceIdOf(relayId, 'relayId');
    return api.timetableStatusOf(await this.#request('GET', `${api.devicePath('smart-relay', relay)}/timetable/`));
  }

  /**
   * Upload a timetable file (.ndjson) and, unless `deliver` is false, send it to
   * the relay. API v4 checks the file as the relay would and refuses a bad one
   * with InvalidRequestError, saying which line is wrong. The relay downloads a
   * delivered file and replaces its schedule; timetable() shows how it went.
   */
  async uploadTimetable(relayId: string, filename: string, content: string | Uint8Array, options: UploadOptions = {}): Promise<TimetableUpload> {
    const relay = api.deviceIdOf(relayId, 'relayId');
    if (typeof filename !== 'string' || !filename) throw new TypeError('filename must be the timetable\'s file name, such as "week.ndjson".');
    if (typeof content !== 'string' && !(content instanceof Uint8Array)) throw new TypeError("content must be the file's text or bytes.");
    const deliver = options.deliver ?? true;
    if (typeof deliver !== 'boolean') throw new TypeError(`deliver must be true or false, not ${JSON.stringify(deliver)}.`);
    const bytes = typeof content === 'string' ? Buffer.from(content, 'utf8') : Buffer.from(content);
    const form = (): FormData => {
      const data = new FormData();
      data.append('file', new Blob([bytes], { type: 'application/x-ndjson' }), filename);
      return data;
    };
    const answer = await this.#request('POST', `${api.devicePath('smart-relay', relay)}/timetable/`, { deliver: String(deliver) }, { form });
    return api.timetableUploadOf(answer);
  }
}
