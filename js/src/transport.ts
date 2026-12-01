/**
 * HTTP or HTTPS to one device. Private.
 *
 * The transport finds out whether the device uses HTTPS, sets up TLS (a CA for
 * the device's certificate, a client certificate for mTLS), adds the passcode,
 * sends one request at a time, retries when the device is busy or drops a
 * connection, and turns every failure into one of this library's errors.
 */

import * as fs from 'node:fs';
import * as http from 'node:http';
import * as https from 'node:https';
import * as tls from 'node:tls';

import { parseAnswer } from './decode';
import {
  AuthenticationError,
  DeviceBusyError,
  DeviceNotReadyError,
  DeviceConnectionError,
  DeviceError,
  IonLanError,
  TLSError,
} from './errors';
import { VERSION } from './version';

/** A certificate or key: the path of a PEM file, the PEM text itself, or its bytes. */
export type CertSource = string | Buffer;

/** How to reach a device. */
export interface ConnectionOptions {
  /** The port, when it isn't the default (443 for HTTPS, 80 for HTTP). */
  port?: number;
  /** true for HTTPS, false for plain HTTP, undefined (the default) to find out
   * on the first request. true never falls back to plain HTTP. */
  https?: boolean;
  /** The device's 8-digit passcode, if it requires one, as a string. */
  passcode?: string;
  /** The certificate authority that signed the device's HTTPS certificate. */
  caCert?: CertSource;
  /** false accepts any HTTPS certificate. For a test bench only. */
  verify?: boolean;
  /** A client certificate, for a device that requires one (mTLS). */
  clientCert?: CertSource;
  /** The client certificate's private key, unless it's in the same PEM as the certificate. */
  clientKey?: CertSource;
  /** Seconds to wait for each answer. 10 by default. */
  timeoutSeconds?: number;
}

export const DEFAULT_TIMEOUT_SECONDS = 10;
const KEEPALIVE_MS = 4000; // an idle connection is kept this long; the devices close theirs after about 5 s
const MAX_ANSWER_BYTES = 4 * 1024 * 1024; // the devices' answers are a few kilobytes
const TIMEOUT = 'ION_LAN_TIMEOUT';

type Scheme = 'http' | 'https';
type Kind =
  | 'untrusted'
  | 'not_tls'
  | 'cert_required'
  | 'cert_refused'
  | 'tls'
  | 'dns'
  | 'refused'
  | 'unreachable'
  | 'closed'
  | 'connect_timeout'
  | 'timeout'
  | 'other';

const UNTRUSTED = new Set([
  'SELF_SIGNED_CERT_IN_CHAIN',
  'DEPTH_ZERO_SELF_SIGNED_CERT',
  'UNABLE_TO_VERIFY_LEAF_SIGNATURE',
  'UNABLE_TO_GET_ISSUER_CERT_LOCALLY',
  'UNABLE_TO_GET_ISSUER_CERT',
  'CERT_HAS_EXPIRED',
  'CERT_NOT_YET_VALID',
  'CERT_UNTRUSTED',
  'CERT_REJECTED',
  'CERT_REVOKED',
  'CERT_SIGNATURE_FAILURE',
  'INVALID_CA',
  'INVALID_PURPOSE',
  'HOSTNAME_MISMATCH',
  'UNABLE_TO_DECRYPT_CERT_SIGNATURE',
  'ERR_TLS_CERT_ALTNAME_INVALID',
]);
// OpenSSL's words when the other side doesn't speak TLS at all. OpenSSL 3.5 reports an
// HTTP answer to a TLS hello only as a "record layer failure".
const NOT_TLS = ['WRONG_VERSION_NUMBER', 'RECORD_LAYER_FAILURE', 'HTTP_REQUEST', 'UNKNOWN_PROTOCOL', 'PACKET_LENGTH_TOO_LONG'];
const CERT_REQUIRED = ['TLSV13_ALERT_CERTIFICATE_REQUIRED', 'SSLV3_ALERT_NO_CERTIFICATE'];
const CERT_REFUSED = [
  'TLSV1_ALERT_UNKNOWN_CA',
  'TLSV1_ALERT_ACCESS_DENIED',
  'SSLV3_ALERT_BAD_CERTIFICATE',
  'SSLV3_ALERT_CERTIFICATE_UNKNOWN',
  'SSLV3_ALERT_CERTIFICATE_EXPIRED',
  'SSLV3_ALERT_CERTIFICATE_REVOKED',
  'SSLV3_ALERT_UNSUPPORTED_CERTIFICATE',
];
const UNREACHABLE = new Set(['EHOSTUNREACH', 'ENETUNREACH', 'EHOSTDOWN', 'ENETDOWN', 'EADDRNOTAVAIL']);
const DNS = new Set(['ENOTFOUND', 'EAI_AGAIN', 'EAI_NONAME', 'EAI_FAIL', 'EAI_NODATA']);
const CLOSED = new Set(['ECONNRESET', 'EPIPE', 'ECONNABORTED']);

function portNumber(text: string, address: string): number {
  if (!/^\d+$/.test(text) || Number(text) < 1 || Number(text) > 65535) {
    throw new TypeError(`${JSON.stringify(address)} has no valid port number.`);
  }
  return Number(text);
}

/** Split "host", "host:port", "[IPv6]:port" or "http(s)://host:port" into scheme, host and port.
 * The scheme is null when the address doesn't say. */
export function splitAddress(address: string): [Scheme | null, string, number | null] {
  if (typeof address !== 'string' || !address.trim()) {
    throw new TypeError('Give the device\'s address as a string, for example "192.168.1.50".');
  }
  let text = address.trim();
  let scheme: Scheme | null = null;
  for (const name of ['https', 'http'] as const) {
    if (text.toLowerCase().startsWith(`${name}://`)) {
      scheme = name;
      text = text.slice(name.length + 3);
      break;
    }
  }
  text = text.replace(/\/+$/, '');
  if (/[/?#@]/.test(text)) throw new TypeError(`${JSON.stringify(address)}: give only the device's address, without a path.`);
  let host: string;
  let port: number | null = null;
  if (text.startsWith('[')) {
    const end = text.indexOf(']');
    const rest = end < 0 ? '' : text.slice(end + 1);
    if (end < 0 || (rest && !rest.startsWith(':'))) throw new TypeError(`${JSON.stringify(address)} is not a valid address.`);
    host = text.slice(1, end);
    if (rest) port = portNumber(rest.slice(1), address);
  } else if (text.split(':').length === 2) {
    const [name, portText] = text.split(':') as [string, string];
    host = name;
    port = portNumber(portText, address);
  } else {
    host = text; // a name, an IPv4 address, or an IPv6 address without brackets
  }
  if (!host) throw new TypeError(`${JSON.stringify(address)} has no host.`);
  return [scheme, host, port];
}

function urlHost(host: string): string {
  return host.includes(':') ? `[${host}]` : host;
}

function load(source: CertSource, what: string): Buffer {
  if (Buffer.isBuffer(source)) return source;
  if (typeof source !== 'string') throw new TypeError(`Pass the ${what} as a file path, PEM text or a Buffer.`);
  if (source.includes('-----BEGIN')) return Buffer.from(source, 'ascii');
  try {
    return fs.readFileSync(source);
  } catch (error) {
    throw new TLSError(`Can't load the ${what}: ${(error as Error).message}`, { cause: error });
  }
}

/** TLS settings for a device: what to trust, and the client certificate for mTLS.
 * With caCert, the device's certificate must be signed by that CA. Its host name
 * isn't checked: devices are reached by IP address, and their certificates name
 * a .local wildcard that no address matches. */
export function tlsOptions(options: ConnectionOptions): tls.ConnectionOptions {
  const { caCert, clientCert, clientKey, verify = true } = options;
  if (caCert !== undefined && !verify) {
    throw new TypeError("Pass caCert to check the device's certificate, or verify: false to skip the check.");
  }
  if (clientKey !== undefined && clientCert === undefined) throw new TypeError('clientKey needs clientCert.');
  const settings: tls.ConnectionOptions = { minVersion: 'TLSv1.2' };
  if (caCert !== undefined) {
    settings.ca = load(caCert, 'CA certificate');
    settings.checkServerIdentity = () => undefined;
    try {
      tls.createSecureContext({ ca: settings.ca });
    } catch (error) {
      throw new TLSError(`Can't load the CA certificate: ${(error as Error).message}`, { cause: error });
    }
  } else if (!verify) {
    settings.rejectUnauthorized = false;
  }
  if (clientCert !== undefined) {
    settings.cert = load(clientCert, 'client certificate');
    settings.key = clientKey === undefined ? settings.cert : load(clientKey, 'client key'); // the key may share the file
    try {
      tls.createSecureContext({ cert: settings.cert, key: settings.key });
    } catch (error) {
      throw new TLSError(`Can't load the client certificate or its key: ${(error as Error).message}`, { cause: error });
    }
  }
  return settings;
}

interface Answer {
  status: number;
  body: string;
}

/** @internal Why a request failed, in one word the transport acts on. */
export function classify(error: Error, connected: boolean): Kind {
  const coded = error as NodeJS.ErrnoException & { reason?: string };
  const code = coded.code ?? '';
  if (!code && error instanceof AggregateError) {
    // Node tries each address of a name in turn (IPv6 and IPv4) and groups the failures.
    const first = error.errors.find((member): member is Error => member instanceof Error);
    if (first) return classify(first, connected);
  }
  if (code === TIMEOUT) return connected ? 'timeout' : 'connect_timeout';
  if (code === 'ERR_SOCKET_CONNECTION_TIMEOUT') return 'connect_timeout';
  if (UNTRUSTED.has(code)) return 'untrusted';
  // OpenSSL 3 spells the alerts "ssl/tls alert ..." in its messages, and "SSLV3_ALERT_..." in the codes.
  const words = `${code} ${coded.reason ?? ''} ${error.message}`
    .toUpperCase()
    .replace(/[ -]/g, '_')
    .replace(/SSL\/TLS_ALERT/g, 'SSLV3_ALERT');
  if (NOT_TLS.some((w) => words.includes(w))) return 'not_tls';
  if (CERT_REQUIRED.some((w) => words.includes(w))) return 'cert_required';
  if (CERT_REFUSED.some((w) => words.includes(w))) return 'cert_refused';
  // EPROTO: an OpenSSL error that surfaced while the request was being written.
  if (/^ERR_(SSL|TLS|OSSL)_/.test(code) || code === 'EPROTO') return 'tls';
  if (DNS.has(code)) return 'dns';
  if (code === 'ECONNREFUSED') return 'refused';
  if (UNREACHABLE.has(code)) return 'unreachable';
  if (CLOSED.has(code) || /socket hang up|disconnected/i.test(error.message)) return 'closed';
  return 'other';
}

// "write EPROTO 80...:error:0A000410:SSL routines:ssl3_read_bytes:ssl/tls alert handshake failure:..."
const OPENSSL_REASON = /error:[0-9A-F]+:SSL routines:[^:]*:([^:]+)/i;

/** The most telling part of an error, for messages. */
function detailOf(error: Error): string {
  const reason = (error as { reason?: unknown }).reason;
  if (typeof reason === 'string' && reason) return reason; // OpenSSL's reason, e.g. "sslv3 alert handshake failure"
  const openssl = OPENSSL_REASON.exec(error.message);
  if (openssl?.[1]) return openssl[1];
  if (error.message) return error.message;
  if (error instanceof AggregateError) {
    for (const member of error.errors) if (member instanceof Error && member.message) return member.message;
  }
  return error.name;
}

/** A failed attempt, before it becomes one of this library's errors. */
class Failure extends Error {
  readonly kind: Kind;
  readonly detail: string;
  /** The HTTPS attempt, when plain HTTP was tried after it. */
  earlier: Failure | null = null;

  constructor(
    readonly original: Error,
    readonly scheme: Scheme,
    readonly port: number,
    readonly timeoutMs: number,
    /** Failed while connecting or during the TLS handshake: the request never reached the device. */
    readonly connecting: boolean,
  ) {
    super(original.message);
    this.kind = classify(original, !connecting);
    this.detail = detailOf(original);
  }

  /** True when nothing on the port speaks TLS, so plain HTTP is worth a try. */
  get noTlsServer(): boolean {
    return this.kind === 'refused' || this.kind === 'not_tls' || (this.kind === 'closed' && this.connecting);
  }
}

/** @internal */
export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** @internal Settings for tests, on top of the public ones. */
export interface TransportOptions extends ConnectionOptions {
  busyRetries?: number;
  busyDelaySeconds?: number;
  notReadyDelaySeconds?: number;
}

/** @internal */
export type Method = 'GET' | 'POST' | 'PATCH';

/**
 * @internal Requests to one device, one at a time, over HTTP or HTTPS.
 *
 * With `https` unset, the first request finds out which: HTTPS on port 443 (or
 * `port`) first, then plain HTTP on port 80 (or `port`) when nothing there
 * speaks TLS. A device whose certificate isn't trusted is an error, never a
 * reason to fall back to plain HTTP.
 */
export class Transport {
  readonly host: string;
  readonly timeoutMs: number;
  private readonly httpsOption: boolean | undefined;
  private currentScheme: Scheme | null;
  private currentPort: number | null;
  private tlsPort: number;
  private plainPort: number;
  private readonly tls: tls.ConnectionOptions;
  private readonly hasClientCert: boolean;
  private readonly headers: Record<string, string>;
  private readonly busyRetries: number;
  private readonly busyDelayMs: number;
  private readonly notReadyDelayMs: number;
  private queue: Promise<unknown> = Promise.resolve();
  private agents: { http?: http.Agent; https?: https.Agent } = {};

  constructor(address: string, options: TransportOptions = {}) {
    const [scheme, host, addressPort] = splitAddress(address);
    let useHttps = options.https;
    if (useHttps !== undefined && typeof useHttps !== 'boolean') {
      throw new TypeError('https must be true, false or left out.');
    }
    if (scheme !== null) {
      if (useHttps !== undefined && useHttps !== (scheme === 'https')) {
        throw new TypeError(`${JSON.stringify(address)} says ${scheme}, but https is ${useHttps}.`);
      }
      useHttps = scheme === 'https';
    }
    let port = options.port;
    if (port === undefined) port = addressPort ?? undefined;
    else if (addressPort !== null && addressPort !== port) {
      throw new TypeError(`${JSON.stringify(address)} names port ${addressPort}, but port is ${String(port)}.`);
    }
    if (port !== undefined && (!Number.isInteger(port) || port < 1 || port > 65535)) {
      throw new RangeError(`port must be a number from 1 to 65535, not ${String(port)}.`);
    }
    if (options.passcode !== undefined && typeof options.passcode !== 'string') {
      throw new TypeError('Pass the passcode as a string, such as "01234567", so leading zeros are kept.');
    }
    const seconds = options.timeoutSeconds ?? DEFAULT_TIMEOUT_SECONDS;
    if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) {
      throw new RangeError('timeoutSeconds must be a positive number of seconds.');
    }
    this.host = host;
    this.timeoutMs = seconds * 1000;
    this.httpsOption = useHttps;
    this.currentScheme = useHttps === undefined ? null : useHttps ? 'https' : 'http';
    this.currentPort = useHttps === undefined || port !== undefined ? (port ?? null) : useHttps ? 443 : 80;
    this.tlsPort = port ?? 443;
    this.plainPort = port ?? 80;
    this.tls = tlsOptions(options);
    this.hasClientCert = options.clientCert !== undefined;
    this.headers = { 'User-Agent': `ion-lan-js/${VERSION}`, Accept: 'application/json' };
    if (options.passcode) this.headers['X-API-Key'] = options.passcode;
    this.busyRetries = Math.max(0, Math.trunc(options.busyRetries ?? 3));
    this.busyDelayMs = (options.busyDelaySeconds ?? 0.25) * 1000;
    // 0.5, 1 and 2 s: a relay takes a few seconds to start.
    this.notReadyDelayMs = (options.notReadyDelaySeconds ?? 0.5) * 1000;
  }

  /** "https" or "http", or null until the first request finds out. */
  get scheme(): Scheme | null {
    return this.currentScheme;
  }

  /** The device's port, or null until the first request finds out. */
  get port(): number | null {
    return this.currentPort;
  }

  /** The device's base URL; only its address while the scheme is unknown. */
  get url(): string {
    const host = urlHost(this.host);
    if (this.currentScheme === null || this.currentPort === null) {
      return this.currentPort === null ? host : `${host}:${this.currentPort}`;
    }
    return `${this.currentScheme}://${host}:${this.currentPort}`;
  }

  /** Close the open connection, if any. The next request opens a new one. */
  close(): void {
    const { http: plain, https: secure } = this.agents;
    this.agents = {};
    plain?.destroy();
    secure?.destroy();
  }

  /**
   * Send one request and return the JSON value the device answered. Each
   * request waits for the ones before it: the devices answer one at a time.
   * Rejects with an IonLanError when the device can't be reached, refuses the
   * request or answers with an error. A busy device, and a relay that is
   * still starting, are asked again a few times, with growing pauses.
   */
  request(method: Method, path: string, body?: object, timeoutSeconds?: number): Promise<unknown> {
    const data = body === undefined ? null : Buffer.from(JSON.stringify(body), 'utf8');
    const timeoutMs = timeoutSeconds === undefined ? this.timeoutMs : timeoutSeconds * 1000;
    const run = this.queue.then(() => this.exchange(method, path, data, timeoutMs));
    this.queue = run.catch(() => undefined);
    return run;
  }

  private async exchange(method: Method, path: string, data: Buffer | null, timeoutMs: number): Promise<unknown> {
    for (let attempt = 0; ; attempt += 1) {
      const answer = await this.send(method, path, data, timeoutMs);
      let delayMs: number;
      try {
        return this.parse(answer, path);
      } catch (error) {
        if (!(error instanceof DeviceBusyError)) throw error;
        const starting = error instanceof DeviceNotReadyError; // the relay routes answer 503 for a while
        if (attempt >= this.busyRetries) {
          if (starting) {
            throw new DeviceNotReadyError(
              `The relay was still starting after ${attempt + 1} tries: it hasn't read its relays since it ` +
                'powered up. Try again in a few seconds.',
            );
          }
          throw new DeviceBusyError(`The device was still busy after ${attempt + 1} tries.`);
        }
        delayMs = (starting ? this.notReadyDelayMs : this.busyDelayMs) * 2 ** attempt;
      }
      await sleep(delayMs);
    }
  }

  private parse(answer: Answer, path: string): unknown {
    if (answer.status === 401) {
      if ('X-API-Key' in this.headers) throw new AuthenticationError('The device refused the passcode.');
      throw new AuthenticationError('The device requires a passcode: pass { passcode: "..." } (8 digits).');
    }
    return parseAnswer(answer.status, answer.body, path);
  }

  private async send(method: Method, path: string, data: Buffer | null, timeoutMs: number): Promise<Answer> {
    for (let attempt = 1; ; attempt += 1) {
      try {
        return await this.once(method, path, data, timeoutMs);
      } catch (error) {
        if (!(error instanceof Failure)) throw error;
        // The device closed a connection it had kept open: try once more on a new one.
        if (error.kind === 'closed' && !error.connecting && attempt === 1) continue;
        if (error.kind === 'refused' && this.httpsOption === undefined) {
          this.currentScheme = null; // look for HTTPS again on the next request
          this.currentPort = null;
        }
        throw this.error(error);
      }
    }
  }

  private async once(method: Method, path: string, data: Buffer | null, timeoutMs: number): Promise<Answer> {
    if (this.currentScheme !== null && this.currentPort !== null) {
      return this.attempt(this.currentScheme, this.currentPort, method, path, data, timeoutMs);
    }
    let earlier: Failure;
    try {
      const answer = await this.attempt('https', this.tlsPort, method, path, data, timeoutMs);
      this.currentScheme = 'https';
      this.currentPort = this.tlsPort;
      return answer;
    } catch (error) {
      if (!(error instanceof Failure) || !error.noTlsServer) throw error;
      earlier = error;
    }
    try {
      const answer = await this.attempt('http', this.plainPort, method, path, data, timeoutMs);
      this.currentScheme = 'http';
      this.currentPort = this.plainPort;
      return answer;
    } catch (error) {
      if (error instanceof Failure) error.earlier = earlier;
      throw error;
    }
  }

  private agent(scheme: Scheme): http.Agent {
    // One connection per device, kept open between requests: the relay's HTTPS
    // server takes only two clients at a time.
    const settings = { keepAlive: true, maxSockets: 1, maxFreeSockets: 1, timeout: KEEPALIVE_MS };
    if (scheme === 'https') {
      this.agents.https ??= new https.Agent({ ...this.tls, ...settings });
      return this.agents.https;
    }
    this.agents.http ??= new http.Agent(settings);
    return this.agents.http;
  }

  private attempt(
    scheme: Scheme,
    port: number,
    method: Method,
    path: string,
    data: Buffer | null,
    timeoutMs: number,
  ): Promise<Answer> {
    const headers: Record<string, string> = { ...this.headers };
    if (data !== null) {
      headers['Content-Type'] = 'application/json';
      headers['Content-Length'] = String(data.length);
    }
    const options = { host: this.host, port, method, path, headers, agent: this.agent(scheme) };
    return new Promise<Answer>((resolve, reject) => {
      let connected = false;
      let settled = false;
      let timer: NodeJS.Timeout | undefined;
      const finish = (error: Error | null, answer?: Answer): void => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        if (error === null) resolve(answer as Answer);
        else reject(error instanceof IonLanError ? error : new Failure(error, scheme, port, timeoutMs, !connected));
      };
      const request = scheme === 'https' ? https.request(options) : http.request(options);
      timer = setTimeout(() => {
        const error: NodeJS.ErrnoException = new Error(`No answer within ${timeoutMs} ms.`);
        error.code = TIMEOUT;
        finish(error); // before destroy(), so the timeout isn't reported as a closed connection
        request.destroy();
      }, timeoutMs);
      request.on('socket', (socket) => {
        if (request.reusedSocket) connected = true;
        else socket.once(scheme === 'https' ? 'secureConnect' : 'connect', () => (connected = true));
      });
      request.on('error', (error) => finish(error));
      request.on('response', (response) => {
        const chunks: Buffer[] = [];
        let size = 0;
        response.on('data', (chunk: Buffer) => {
          size += chunk.length;
          if (size <= MAX_ANSWER_BYTES) {
            chunks.push(chunk);
            return;
          }
          finish(new DeviceError(`The device's answer to ${path} is too large.`));
          request.destroy();
        });
        response.on('end', () => {
          finish(null, { status: response.statusCode ?? 0, body: Buffer.concat(chunks).toString('utf8') });
        });
        response.on('error', (error) => finish(error));
        response.on('close', () => {
          if (response.complete) return;
          const error: NodeJS.ErrnoException = new Error('The connection closed in the middle of the answer.');
          error.code = 'ECONNRESET';
          finish(error);
        });
      });
      request.end(data ?? undefined);
    });
  }

  private error(failure: Failure): IonLanError {
    const { kind, detail } = failure;
    const host = urlHost(this.host);
    const where = `${host}:${failure.port}`;
    const cause = { cause: failure.original };
    switch (kind) {
      case 'untrusted':
        return new TLSError(
          `The device at ${where} uses HTTPS, but its certificate isn't trusted (${detail}). Pass ` +
            'caCert with the iON certificate authority file, or verify: false to skip the check.',
          cause,
        );
      case 'not_tls':
        return new TLSError(`The device at ${where} doesn't use HTTPS. Pass https: false or leave it unset.`, cause);
      case 'cert_required':
        return new AuthenticationError(
          `The device at ${where} requires a client certificate: pass clientCert and clientKey.`,
          cause,
        );
      case 'cert_refused':
        return new AuthenticationError(`The device at ${where} refused the client certificate (${detail}).`, cause);
      case 'tls':
        if (!this.hasClientCert && detail.includes('handshake failure')) {
          // What a TLS 1.2 server says when it requires a client certificate and got none.
          return new AuthenticationError(
            `The device at ${where} refused the TLS handshake (${detail}). It probably requires a ` +
              'client certificate: pass clientCert and clientKey.',
            cause,
          );
        }
        return new TLSError(`The HTTPS connection to ${where} failed (${detail}).`, cause);
      case 'refused':
        if (failure.earlier !== null && failure.earlier.kind === 'refused') {
          return new DeviceConnectionError(
            `${host} refused connections on port ${failure.earlier.port} (HTTPS) and port ${failure.port} ` +
              '(HTTP). Check the address, and that the device is on.',
            cause,
          );
        }
        return new DeviceConnectionError(`${where} refused the connection: nothing listens on that port.`, cause);
      case 'dns':
        return new DeviceConnectionError(
          `Can't find ${this.host}: the name doesn't resolve (${detail}). Use the device's IP address; ` +
            ".local names don't work on every network.",
          cause,
        );
      case 'unreachable':
        return new DeviceConnectionError(`Can't reach ${host} (${detail}). Is this computer on its network?`, cause);
      case 'connect_timeout':
        return new DeviceConnectionError(`Connecting to ${where} timed out. Check the address and the power.`, cause);
      case 'timeout':
        return new DeviceConnectionError(
          `The device at ${where} didn't answer within ${failure.timeoutMs / 1000} s.`,
          cause,
        );
      case 'closed': {
        let hint = '';
        if (failure.scheme === 'https') {
          // TLS 1.3 refuses a client certificate by closing the connection after the handshake.
          hint = this.hasClientCert
            ? ' It may have refused the client certificate.'
            : ' If it requires a client certificate, pass clientCert and clientKey.';
        }
        return new DeviceConnectionError(
          `The device at ${where} closed the connection without answering.${hint}`,
          cause,
        );
      }
      default:
        return new DeviceConnectionError(`The request to ${where} failed: ${detail}`, cause);
    }
  }
}
