/**
 * Signing in to the iON cloud, and giving API v4 an access token.
 *
 * API v4 takes a Cognito access token of the iON account's user pool.
 * OAuthSession signs the user in with OAuth 2.1: the authorization code flow
 * with PKCE (S256) and a state value, through the user's browser and a
 * one-shot web server on http://localhost:<port>/callback. It keeps the tokens
 * in a token store and renews the access token with the refresh token shortly
 * before it expires, or once after API v4 refuses it. StaticToken passes a
 * token obtained some other way. cloud/docs/auth.md has the scopes, the flow
 * and the app client settings.
 */

import { spawn } from 'node:child_process';
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { promises as fs } from 'node:fs';
import * as http from 'node:http';
import type { AddressInfo } from 'node:net';
import * as path from 'node:path';
import { inspect } from 'node:util';

import { secureUrl } from './api';
import type { TokenProvider } from './client';
import { isObject } from './decode';
import { CloudConnectionError, OAuthError, SignInRequiredError } from './errors';
import { VERSION } from './version';

export const USER_POOL_ID = 'eu-central-1_Fzbfyp34o';
/** The iON account's Cognito user pool. Its discovery document names the sign-in endpoints. */
export const ISSUER = `https://cognito-idp.eu-central-1.amazonaws.com/${USER_POOL_ID}`;
export const RESOURCE_SERVER = 'https://api.ionelectricity.com/v4';
/** Read telemetry, events, shadows and timetables. */
export const SCOPE_READ = `${RESOURCE_SERVER}/read`;
/** Switch relays and change their modes. */
export const SCOPE_CONTROL = `${RESOURCE_SERVER}/control`;
/** Change device settings, such as a relay's limits. */
export const SCOPE_CONFIGURE = `${RESOURCE_SERVER}/configure`;
export const SCOPE_OPENID = 'openid';
export const SCOPE_EMAIL = 'email';
export const DEFAULT_SCOPES: readonly string[] = [SCOPE_OPENID, SCOPE_EMAIL, SCOPE_READ];
export const DEFAULT_REDIRECT_PORT = 8765;
export const REDIRECT_PATH = '/callback';
const REFRESH_MARGIN_SECONDS = 60;
const SIGN_IN_TIMEOUT_SECONDS = 300;
const TIMEOUT_SECONDS = 30;
const USER_AGENT = `ion-cloud-js/${VERSION}`;

/** A token provider for an access token obtained some other way. It can't renew
 * the token: once the token expires, API v4 refuses it (AuthenticationError). */
export class StaticToken implements TokenProvider {
  readonly #token: string;

  constructor(accessToken: string) {
    if (typeof accessToken !== 'string' || !accessToken.trim()) {
      throw new TypeError('StaticToken needs the access token, as a non-empty string.');
    }
    this.#token = accessToken.trim();
  }

  getToken(): string {
    return this.#token;
  }

  toString(): string {
    return 'StaticToken(***)';
  }

  toJSON(): string {
    return 'StaticToken(***)';
  }

  [inspect.custom](): string {
    return 'StaticToken(***)';
  }
}

/** The tokens of a sign-in. inspect(), toString() and JSON.stringify() hide them. */
export class Tokens {
  /** What API v4 takes. */
  readonly accessToken: string;
  /** When the access token expires, in Unix seconds, or null if the sign-in service didn't say. */
  readonly expiresAt: number | null;
  /** What renews the access token, or null. */
  readonly refreshToken: string | null;
  /** The OpenID Connect ID token, or null. */
  readonly idToken: string | null;
  /** "Bearer". */
  readonly tokenType: string;
  /** The scopes granted, separated by spaces. */
  readonly scope: string | null;

  constructor(fields: {
    accessToken: string;
    expiresAt?: number | null;
    refreshToken?: string | null;
    idToken?: string | null;
    tokenType?: string;
    scope?: string | null;
  }) {
    this.accessToken = fields.accessToken;
    this.expiresAt = fields.expiresAt ?? null;
    this.refreshToken = fields.refreshToken ?? null;
    this.idToken = fields.idToken ?? null;
    this.tokenType = fields.tokenType ?? 'Bearer';
    this.scope = fields.scope ?? null;
  }

  /** A copy with other values. */
  with(changes: Partial<Pick<Tokens, 'expiresAt'>>): Tokens {
    return new Tokens({ ...this, ...changes });
  }

  toString(): string {
    const refresh = this.refreshToken ? "'***'" : 'null';
    return `Tokens { accessToken: '***', refreshToken: ${refresh}, expiresAt: ${this.expiresAt}, scope: ${JSON.stringify(this.scope)} }`;
  }

  toJSON(): Record<string, unknown> {
    return { accessToken: '***', refreshToken: this.refreshToken ? '***' : null, expiresAt: this.expiresAt, scope: this.scope };
  }

  [inspect.custom](): string {
    return this.toString();
  }
}

/** Where a session keeps its tokens between runs: a JSON object, see FileTokenStore. */
export interface TokenStore {
  load(): Promise<Record<string, unknown> | null> | Record<string, unknown> | null;
  save(data: Record<string, unknown>): Promise<void> | void;
  clear(): Promise<void> | void;
}

/** Keeps the tokens in memory only: every run signs in again. */
export class MemoryTokenStore implements TokenStore {
  #data: Record<string, unknown> | null = null;

  load(): Record<string, unknown> | null {
    return this.#data === null ? null : structuredClone(this.#data);
  }

  save(data: Record<string, unknown>): void {
    this.#data = structuredClone(data);
  }

  clear(): void {
    this.#data = null;
  }
}

/**
 * Keeps the tokens in a JSON file that only the current user may read or write
 * (permissions 0600, in a folder created with 0700). It is replaced in one
 * step, so a crash never leaves half a file. The Python package reads and
 * writes the same file format. On Windows the permissions are those of the
 * folder: keep the file in the user's profile.
 */
export class FileTokenStore implements TokenStore {
  readonly path: string;

  constructor(file: string) {
    if (typeof file !== 'string' || !file) throw new TypeError('FileTokenStore needs the path of the token file.');
    const home = process.env.HOME ?? process.env.USERPROFILE ?? '';
    this.path = path.resolve(file.startsWith('~/') && home ? path.join(home, file.slice(2)) : file);
  }

  async load(): Promise<Record<string, unknown> | null> {
    let text: string;
    try {
      text = await fs.readFile(this.path, 'utf8');
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
      throw error;
    }
    try {
      const data: unknown = JSON.parse(text);
      return isObject(data) ? data : null;
    } catch {
      process.emitWarning(`Ignoring the token file ${this.path}: it isn't valid JSON.`);
      return null;
    }
  }

  async save(data: Record<string, unknown>): Promise<void> {
    const folder = path.dirname(this.path);
    await fs.mkdir(folder, { recursive: true, mode: 0o700 });
    const temporary = path.join(folder, `.${path.basename(this.path)}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`);
    try {
      await fs.writeFile(temporary, `${JSON.stringify(data, null, 2)}\n`, { mode: 0o600, flag: 'wx' });
      await fs.chmod(temporary, 0o600);
      await fs.rename(temporary, this.path);
    } catch (error) {
      await fs.unlink(temporary).catch(() => undefined);
      throw error;
    }
  }

  async clear(): Promise<void> {
    await fs.unlink(this.path).catch((error: NodeJS.ErrnoException) => {
      if (error.code !== 'ENOENT') throw error;
    });
  }
}

/** The sign-in service's endpoints. */
export interface Endpoints {
  readonly authorization: string;
  readonly token: string;
  readonly revocation: string | null;
}

/** Options of OAuthSession. */
export interface OAuthSessionOptions {
  /** The app client's secret, for a confidential app client (sent with HTTP
   * Basic); left out for a public one. */
  clientSecret?: string;
  /** The scopes to ask for (SCOPE_READ, SCOPE_CONTROL, ...). */
  scopes?: readonly string[];
  /** Where the tokens are kept: a MemoryTokenStore (the default) or a FileTokenStore. */
  store?: TokenStore;
  /** The port of http://localhost:<port>/callback, which must be a callback URL
   * of the app client. 8765 by default; 0 picks a free port. */
  redirectPort?: number;
  /** false (the default) prints the sign-in address on stderr; true also opens
   * it in the default browser; a function gets the address instead. */
  openBrowser?: boolean | ((url: string) => void | Promise<void>);
  /** The user pool's issuer, whose discovery document names the endpoints. */
  issuer?: string;
  authorizationEndpoint?: string;
  tokenEndpoint?: string;
  revocationEndpoint?: string;
  /** Seconds to wait for each answer of the sign-in service. 30 by default. */
  timeoutSeconds?: number;
  /** Renew the access token this many seconds before it expires. 60 by default. */
  refreshMarginSeconds?: number;
  /** The fetch function for the sign-in service; the global fetch by default. */
  fetch?: typeof fetch;
}

function base64url(data: Buffer): string {
  return data.toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function verifier(): string {
  return base64url(randomBytes(64)); // 86 characters, within PKCE's 43 to 128
}

function challenge(code: string): string {
  return base64url(createHash('sha256').update(code, 'ascii').digest());
}

function same(a: string, b: string): boolean {
  const x = Buffer.from(a, 'utf8');
  const y = Buffer.from(b, 'utf8');
  return x.length === y.length && timingSafeEqual(x, y);
}

function query(params: Record<string, string>): string {
  return Object.entries(params)
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join('&');
}

function form(params: Record<string, string>): string {
  return new URLSearchParams(params).toString();
}

const PAGE = (title: string, text: string): string =>
  `<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>iON sign-in</title></head>\n` +
  `<body style="font-family: sans-serif; margin: 3em"><h1>${escape(title)}</h1><p>${escape(text)}</p></body></html>\n`;

function escape(text: string): string {
  return text.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#x27;' })[c] as string);
}

/** The one-shot local web server that receives the browser's redirect after sign-in.
 * It listens on the loopback addresses only (127.0.0.1, and ::1 where there is one). */
class CallbackServer {
  params: Record<string, string> | null = null;
  #servers: http.Server[] = [];
  #waiters: (() => void)[] = [];
  port = 0;

  private constructor(
    private readonly path: string,
    private readonly state: string | null,
  ) {}

  static async start(port: number, callbackPath: string, state: string | null = null): Promise<CallbackServer> {
    const server = new CallbackServer(callbackPath, state);
    const first = server.#server();
    try {
      await listen(first, port, '127.0.0.1');
    } catch (error) {
      throw new OAuthError(
        `Can't listen on port ${port} of this computer for the sign-in redirect (${(error as Error).message}). ` +
          'Close the program using it, or use another port that is registered on the app client.',
        { cause: error },
      );
    }
    server.port = (first.address() as AddressInfo).port;
    server.#servers.push(first);
    const second = server.#server();
    try {
      await listen(second, server.port, '::1'); // browsers may try ::1 first for localhost
      server.#servers.push(second);
    } catch {
      second.close();
    }
    return server;
  }

  get redirectUri(): string {
    return `http://localhost:${this.port}${this.path}`;
  }

  #server(): http.Server {
    const server = http.createServer((request, response) => {
      const url = new URL(request.url ?? '/', 'http://localhost');
      const page = (status: number, title: string, text: string): void => {
        response.writeHead(status, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store', Connection: 'close' });
        response.end(PAGE(title, text));
      };
      if (url.pathname !== this.path) {
        page(404, 'Not found', 'This address only takes the iON sign-in.');
        return;
      }
      if (this.params !== null) {
        page(404, 'Not found', 'This sign-in is over. You can close this window.');
        return;
      }
      const params: Record<string, string> = {};
      for (const [key, value] of url.searchParams) if (!(key in params)) params[key] = value;
      this.params = params; // kept even if the page can't be sent
      for (const wake of this.#waiters.splice(0)) wake();
      if (this.state !== null && !same(params.state ?? '', this.state)) page(400, 'Sign-in refused', "This answer isn't for the sign-in in progress.");
      else if ('error' in params) page(400, 'Sign-in failed', `${params.error_description || params.error}. You can close this window.`);
      else if ('code' in params) page(200, 'Signed in to iON', 'You can close this window and go back to the program.');
      else page(400, 'Sign-in failed', 'The answer has no authorization code.');
    });
    server.setTimeout(5000, (socket) => socket.destroy()); // an idle connection can't hold the server
    return server;
  }

  /** The redirect's query parameters, or null if none came in time. */
  wait(timeoutMs: number): Promise<Record<string, string> | null> {
    if (this.params !== null) return Promise.resolve(this.params);
    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(this.params), timeoutMs);
      this.#waiters.push(() => {
        clearTimeout(timer);
        resolve(this.params);
      });
    });
  }

  async close(): Promise<void> {
    await Promise.all(
      this.#servers.map(
        (server) =>
          new Promise<void>((resolve) => {
            server.close(() => resolve());
            (server as { closeAllConnections?: () => void }).closeAllConnections?.();
          }),
      ),
    );
  }
}

function listen(server: http.Server, port: number, host: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const failed = (error: Error): void => reject(error);
    server.once('error', failed);
    server.listen(port, host, () => {
      server.off('error', failed);
      resolve();
    });
  });
}

function openInBrowser(url: string): void {
  const [command, args] =
    process.platform === 'win32'
      ? ['rundll32', ['url.dll,FileProtocolHandler', url]]
      : process.platform === 'darwin'
        ? ['open', [url]]
        : ['xdg-open', [url]];
  try {
    const child = spawn(command as string, args as string[], { detached: true, stdio: 'ignore' });
    child.on('error', () => undefined); // no browser: the printed address remains
    child.unref();
  } catch {
    // no browser: the printed address remains
  }
}

/**
 * Signs a user in to iON and gives IonCloud a current access token.
 *
 * ```js
 * const session = new OAuthSession('<app client id>', { store: new FileTokenStore('~/.config/ion/tokens.json') });
 * if (!(await session.signedIn())) await session.signIn(); // prints the sign-in address
 * const cloud = new IonCloud(session);
 * ```
 *
 * `clientId` is required: see cloud/docs/auth.md.
 */
export class OAuthSession implements TokenProvider {
  readonly clientId: string;
  readonly scopes: readonly string[];
  readonly store: TokenStore;
  readonly redirectPort: number;
  readonly issuer: string;
  readonly timeoutSeconds: number;
  readonly refreshMarginSeconds: number;
  readonly #clientSecret: string | null;
  readonly #openBrowser: boolean | ((url: string) => void | Promise<void>);
  readonly #overrides: { authorization: string | null; token: string | null; revocation: string | null };
  readonly #fetch: typeof fetch;
  #endpoints: Endpoints | null = null;
  #tokens: Tokens | null = null;
  #loaded: Promise<void> | null = null;
  #refreshing: Promise<Tokens> | null = null;
  // The clock, in Unix seconds; the tests move it.
  private now: () => number = () => Date.now() / 1000;

  constructor(clientId: string, options: OAuthSessionOptions = {}) {
    if (typeof clientId !== 'string' || !clientId.trim()) {
      throw new TypeError('clientId is required: the id of an app client of the iON user pool (see cloud/docs/auth.md).');
    }
    const scopes = options.scopes ?? DEFAULT_SCOPES;
    if (!Array.isArray(scopes) || !scopes.length || !scopes.every((s) => typeof s === 'string' && s && !s.includes(' '))) {
      throw new TypeError('scopes must be scope names without spaces, such as SCOPE_READ.');
    }
    const port = options.redirectPort ?? DEFAULT_REDIRECT_PORT;
    if (!Number.isInteger(port) || port < 0 || port > 65535) {
      throw new RangeError(`redirectPort must be a port number (0 picks a free one), not ${JSON.stringify(port)}.`);
    }
    if (options.clientSecret !== undefined && (typeof options.clientSecret !== 'string' || !options.clientSecret)) {
      throw new TypeError('clientSecret must be a non-empty string, or left out for a public app client.');
    }
    const margin = options.refreshMarginSeconds ?? REFRESH_MARGIN_SECONDS;
    if (typeof margin !== 'number' || !(margin >= 0)) throw new RangeError('refreshMarginSeconds must be a number of seconds.');
    const timeout = options.timeoutSeconds ?? TIMEOUT_SECONDS;
    if (typeof timeout !== 'number' || !(timeout > 0)) throw new RangeError('timeoutSeconds must be a positive number of seconds.');
    this.clientId = clientId.trim();
    this.#clientSecret = options.clientSecret ?? null;
    this.scopes = [...scopes];
    this.store = options.store ?? new MemoryTokenStore();
    this.redirectPort = port;
    this.#openBrowser = options.openBrowser ?? false;
    this.issuer = secureUrl(options.issuer ?? ISSUER, 'issuer');
    this.#overrides = {
      authorization: options.authorizationEndpoint ?? null,
      token: options.tokenEndpoint ?? null,
      revocation: options.revocationEndpoint ?? null,
    };
    this.timeoutSeconds = timeout;
    this.refreshMarginSeconds = margin;
    const fetcher = options.fetch ?? globalThis.fetch;
    if (typeof fetcher !== 'function') throw new TypeError('No fetch function: use Node.js 18 or newer, or pass options.fetch.');
    this.#fetch = fetcher;
  }

  toString(): string {
    return `OAuthSession { clientId: ${JSON.stringify(this.clientId)}, issuer: ${JSON.stringify(this.issuer)} }`;
  }

  [inspect.custom](): string {
    return this.toString();
  }

  // -- the tokens ------------------------------------------------------------------

  async #load(): Promise<void> {
    if (this.#loaded === null) {
      this.#loaded = (async () => {
        const data = await this.store.load();
        this.#tokens = this.#fromRecord(data);
      })();
      this.#loaded.catch(() => (this.#loaded = null));
    }
    await this.#loaded;
  }

  #fromRecord(data: Record<string, unknown> | null): Tokens | null {
    if (!isObject(data) || typeof data.access_token !== 'string') return null;
    if ((data.client_id != null && data.client_id !== this.clientId) || (data.issuer != null && data.issuer !== this.issuer)) {
      return null; // another app client's tokens
    }
    const text = (key: string): string | null => (typeof data[key] === 'string' && data[key] ? (data[key] as string) : null);
    return new Tokens({
      accessToken: data.access_token,
      expiresAt: typeof data.expires_at === 'number' ? data.expires_at : null,
      refreshToken: text('refresh_token'),
      idToken: text('id_token'),
      tokenType: text('token_type') ?? 'Bearer',
      scope: text('scope'),
    });
  }

  async #keep(tokens: Tokens): Promise<void> {
    this.#tokens = tokens;
    this.#loaded = Promise.resolve();
    const record: Record<string, unknown> = { client_id: this.clientId, issuer: this.issuer, access_token: tokens.accessToken };
    if (tokens.expiresAt !== null) record.expires_at = tokens.expiresAt;
    if (tokens.refreshToken !== null) record.refresh_token = tokens.refreshToken;
    if (tokens.idToken !== null) record.id_token = tokens.idToken;
    record.token_type = tokens.tokenType;
    if (tokens.scope !== null) record.scope = tokens.scope;
    await this.store.save(record);
  }

  /** Drop the tokens, and clear the store unless it holds another app client's record. */
  async #forget(): Promise<void> {
    this.#tokens = null;
    this.#loaded = Promise.resolve();
    const data = await this.store.load();
    const ours = !isObject(data) || ((data.client_id == null || data.client_id === this.clientId) && (data.issuer == null || data.issuer === this.issuer));
    if (ours) await this.store.clear();
  }

  /** Tokens in the store that another session (another program, perhaps the other
   * package) saved after these ones, or null. */
  async #storedInstead(tokens: Tokens): Promise<Tokens | null> {
    const stored = this.#fromRecord(await this.store.load());
    if (stored === null || (stored.accessToken === tokens.accessToken && stored.refreshToken === tokens.refreshToken)) return null;
    return stored;
  }

  #expiring(tokens: Tokens): boolean {
    return tokens.expiresAt !== null && this.now() >= tokens.expiresAt - this.refreshMarginSeconds;
  }

  /** The current tokens, loaded from the store on first use; null when not signed in. */
  async tokens(): Promise<Tokens | null> {
    await this.#load();
    return this.#tokens;
  }

  /** Whether there are tokens that give an access token: a refresh token, or an
   * access token that hasn't expired. API v4 may still refuse them. */
  async signedIn(): Promise<boolean> {
    const tokens = await this.tokens();
    return tokens !== null && (tokens.refreshToken !== null || !this.#expiring(tokens));
  }

  // -- the sign-in service -------------------------------------------------------------

  get #discoveryUrl(): string {
    return `${this.issuer}/.well-known/openid-configuration`;
  }

  async #send(url: string, init: RequestInit): Promise<{ status: number; body: string }> {
    try {
      const response = await this.#fetch(url, { ...init, redirect: 'manual', signal: AbortSignal.timeout(this.timeoutSeconds * 1000) });
      return { status: response.status, body: await response.text() };
    } catch (error) {
      const name = (error as Error).name;
      if (name === 'TimeoutError' || name === 'AbortError') {
        throw new CloudConnectionError(`The sign-in service at ${url} didn't answer within ${this.timeoutSeconds} s.`, { cause: error });
      }
      const cause = (error as { cause?: { code?: string; message?: string } }).cause;
      throw new CloudConnectionError(`Can't reach the sign-in service at ${url} (${cause?.code ?? cause?.message ?? (error as Error).message}).`, {
        cause: error,
      });
    }
  }

  /** The sign-in service's endpoints, from its discovery document (read once) or the options. */
  async endpoints(): Promise<Endpoints> {
    if (this.#endpoints !== null) return this.#endpoints;
    let found: Record<string, unknown> = {};
    if (Object.values(this.#overrides).some((value) => value === null)) {
      const { status, body } = await this.#send(this.#discoveryUrl, { headers: { Accept: 'application/json' } });
      if (status !== 200) throw new OAuthError(`Can't read the discovery document at ${this.#discoveryUrl} (HTTP ${status}).`, { status });
      let document: unknown;
      try {
        document = JSON.parse(body);
      } catch {
        document = null;
      }
      if (!isObject(document)) throw new OAuthError(`The discovery document at ${this.#discoveryUrl} isn't a JSON object.`);
      if (String(document.issuer ?? '').replace(/\/+$/, '') !== this.issuer) {
        throw new OAuthError(`The discovery document at ${this.#discoveryUrl} is for another issuer: ${JSON.stringify(document.issuer)}.`);
      }
      const methods = document.code_challenge_methods_supported;
      if (Array.isArray(methods) && !methods.includes('S256')) throw new OAuthError("The sign-in service doesn't support PKCE with S256.");
      found = { authorization: document.authorization_endpoint, token: document.token_endpoint, revocation: document.revocation_endpoint };
    }
    const pick = (key: 'authorization' | 'token' | 'revocation'): string | null => {
      const value = this.#overrides[key] ?? found[key];
      return typeof value === 'string' && value ? value : null;
    };
    const authorization = pick('authorization');
    const token = pick('token');
    if (authorization === null) throw new OAuthError('The sign-in service names no authorization endpoint: pass authorizationEndpoint.');
    if (token === null) throw new OAuthError('The sign-in service names no token endpoint: pass tokenEndpoint.');
    const revocation = pick('revocation');
    this.#endpoints = {
      authorization: secureUrl(authorization, 'the authorization endpoint'),
      token: secureUrl(token, 'the token endpoint'),
      revocation: revocation === null ? null : secureUrl(revocation, 'the revocation endpoint'),
    };
    return this.#endpoints;
  }

  /** The address the browser opens to sign in. */
  authorizationUrl(endpoints: Endpoints, redirectUri: string, state: string, codeChallenge: string): string {
    const params = {
      response_type: 'code',
      client_id: this.clientId,
      redirect_uri: redirectUri,
      scope: this.scopes.join(' '),
      state,
      code_challenge: codeChallenge,
      code_challenge_method: 'S256',
    };
    return `${endpoints.authorization}${endpoints.authorization.includes('?') ? '&' : '?'}${query(params)}`;
  }

  async #post(url: string, params: Record<string, string>): Promise<{ status: number; body: string }> {
    const headers: Record<string, string> = {
      'Content-Type': 'application/x-www-form-urlencoded',
      Accept: 'application/json',
      'User-Agent': USER_AGENT,
    };
    if (this.#clientSecret !== null) {
      const pair = `${encodeURIComponent(this.clientId)}:${encodeURIComponent(this.#clientSecret)}`;
      headers.Authorization = `Basic ${Buffer.from(pair, 'utf8').toString('base64')}`;
    }
    return this.#send(url, { method: 'POST', headers, body: form({ ...params, client_id: this.clientId }) });
  }

  #oauthError(status: number, body: string, what: string): OAuthError {
    let data: unknown = null;
    try {
      data = body.trim() ? JSON.parse(body) : null;
    } catch {
      data = null;
    }
    const code = isObject(data) && typeof data.error === 'string' ? data.error : null;
    const description = isObject(data) && typeof data.error_description === 'string' && data.error_description ? data.error_description : null;
    const parts = [code, description].filter(Boolean);
    const said = parts.length ? `: ${parts.join(', ')}` : '';
    return new OAuthError(`The sign-in service refused the ${what} request (HTTP ${status}${said}).`, {
      error: code,
      status,
      detail: description ?? code,
    });
  }

  #tokensFrom(status: number, body: string, previous: Tokens | null, what: string): Tokens {
    if (status !== 200) throw this.#oauthError(status, body, what);
    let data: unknown = null;
    try {
      data = JSON.parse(body);
    } catch {
      data = null;
    }
    if (!isObject(data) || typeof data.access_token !== 'string' || !data.access_token) {
      throw new OAuthError(`The sign-in service's answer to the ${what} request has no access token.`, { status });
    }
    const type = typeof data.token_type === 'string' ? data.token_type : 'Bearer';
    if (type.toLowerCase() !== 'bearer') throw new OAuthError(`The sign-in service gave a ${type} token; API v4 takes Bearer tokens.`);
    const text = (key: string): string | null => (typeof data[key] === 'string' && data[key] ? (data[key] as string) : null);
    const lifetime = data.expires_in;
    return new Tokens({
      accessToken: data.access_token,
      expiresAt: typeof lifetime === 'number' ? this.now() + lifetime : null,
      // Cognito returns a refresh token at sign-in, and a new one at a refresh only
      // when the app client rotates them: then the new one replaces the old.
      refreshToken: text('refresh_token') ?? previous?.refreshToken ?? null,
      idToken: text('id_token') ?? previous?.idToken ?? null,
      tokenType: 'Bearer',
      scope: text('scope') ?? previous?.scope ?? this.scopes.join(' '),
    });
  }

  #code(params: Record<string, string> | null, state: string, timeoutSeconds: number, redirectUri: string): string {
    if (params === null) throw new OAuthError(`No sign-in within ${timeoutSeconds} s: the browser didn't come back to ${redirectUri}.`);
    if (!same(params.state ?? '', state)) {
      throw new OAuthError(
        "The sign-in answer doesn't carry this sign-in's state, so it was refused: it may belong to another sign-in, or be forged. Sign in again.",
        { error: 'state_mismatch' },
      );
    }
    if (params.error !== undefined) {
      const description = params.error_description || null;
      throw new OAuthError(`Sign-in failed (${params.error}${description ? `: ${description}` : ''}).`, {
        error: params.error,
        detail: description ?? params.error,
      });
    }
    if (!params.code) throw new OAuthError('The sign-in answer has no authorization code.');
    return params.code;
  }

  async #show(url: string): Promise<void> {
    if (typeof this.#openBrowser === 'function') {
      await this.#openBrowser(url);
      return;
    }
    process.stderr.write(`Go to this address to sign in to iON:\n${url}\n`);
    if (this.#openBrowser) openInBrowser(url);
  }

  /**
   * Sign in through the browser, keep the tokens in the store and resolve to them.
   * Starts the one-shot web server on http://localhost:<redirectPort>/callback,
   * prints (or opens) the sign-in page, and waits up to `timeoutSeconds` for the
   * browser to come back with an authorization code. Then it checks the state
   * and exchanges the code and its PKCE verifier for tokens. Throws OAuthError
   * when the user cancels, the state doesn't match, the code is refused, or no
   * answer comes in time.
   */
  async signIn(options: { timeoutSeconds?: number } = {}): Promise<Tokens> {
    const timeout = options.timeoutSeconds ?? SIGN_IN_TIMEOUT_SECONDS;
    if (typeof timeout !== 'number' || !(timeout > 0)) throw new RangeError('timeoutSeconds must be a positive number of seconds.');
    const endpoints = await this.endpoints();
    const code = verifier();
    const state = base64url(randomBytes(24));
    const server = await CallbackServer.start(this.redirectPort, REDIRECT_PATH, state);
    let params: Record<string, string> | null;
    const redirectUri = server.redirectUri;
    try {
      await this.#show(this.authorizationUrl(endpoints, redirectUri, state, challenge(code)));
      params = await server.wait(timeout * 1000);
    } finally {
      await server.close();
    }
    const authorizationCode = this.#code(params, state, timeout, redirectUri);
    const { status, body } = await this.#post(endpoints.token, {
      grant_type: 'authorization_code',
      code: authorizationCode,
      redirect_uri: redirectUri,
      code_verifier: code,
    });
    const tokens = this.#tokensFrom(status, body, null, 'sign-in');
    await this.#keep(tokens);
    return tokens;
  }

  /** Renew the access token with the refresh token now, and resolve to the tokens. */
  async refresh(): Promise<Tokens> {
    await this.#load();
    const tokens = this.#tokens;
    if (tokens === null || tokens.refreshToken === null) throw new SignInRequiredError('There is no refresh token: sign in first.');
    return this.#refresh(tokens);
  }

  #refresh(tokens: Tokens): Promise<Tokens> {
    if (this.#refreshing === null) {
      this.#refreshing = this.#renew(tokens, true).finally(() => (this.#refreshing = null));
    }
    return this.#refreshing;
  }

  async #renew(current: Tokens, retry: boolean): Promise<Tokens> {
    let tokens = current;
    const stored = await this.#storedInstead(tokens);
    if (stored !== null) {
      // another session renewed meanwhile: use its tokens
      this.#tokens = stored;
      if (!this.#expiring(stored)) return stored;
      tokens = stored;
    }
    if (tokens.refreshToken === null) throw new SignInRequiredError('The access token has expired and there is no refresh token: sign in again.');
    const endpoints = await this.endpoints();
    const { status, body } = await this.#post(endpoints.token, { grant_type: 'refresh_token', refresh_token: tokens.refreshToken });
    let fresh: Tokens;
    try {
      fresh = this.#tokensFrom(status, body, tokens, 'refresh');
    } catch (error) {
      if (!(error instanceof OAuthError) || error.error !== 'invalid_grant') throw error;
      if (retry && (await this.#storedInstead(tokens)) !== null) return this.#renew(tokens, false); // rotated by another session meanwhile
      await this.#forget();
      throw new SignInRequiredError('The refresh token was refused (expired or revoked): sign in again.', {
        error: error.error,
        status: error.status,
        detail: error.detail,
        cause: error,
      });
    }
    await this.#keep(fresh);
    return fresh;
  }

  /** The current access token, renewed first if it expires within refreshMarginSeconds. */
  async getToken(): Promise<string> {
    await this.#load();
    const tokens = this.#tokens;
    if (tokens === null) throw new SignInRequiredError('Not signed in to iON: call signIn() first.');
    if (!this.#expiring(tokens)) return tokens.accessToken;
    if (tokens.refreshToken === null) throw new SignInRequiredError('The access token has expired and there is no refresh token: sign in again.');
    return (await this.#refresh(tokens)).accessToken;
  }

  /** API v4 refused `token`: renew the access token on the next call. */
  invalidate(token: string): void {
    const tokens = this.#tokens;
    if (tokens !== null && same(tokens.accessToken, token)) this.#tokens = tokens.with({ expiresAt: 0 });
  }

  /** Sign out: revoke the refresh token (which ends the access tokens it gave) at
   * the sign-in service, then clear the store. When the sign-in service refuses or
   * can't be reached, the tokens stay, so revoke() can be tried again. */
  async revoke(): Promise<void> {
    await this.#load();
    const tokens = this.#tokens;
    if (tokens !== null && tokens.refreshToken !== null) {
      const endpoints = await this.endpoints();
      if (endpoints.revocation === null) throw new OAuthError('The sign-in service names no revocation endpoint: pass revocationEndpoint.');
      const { status, body } = await this.#post(endpoints.revocation, { token: tokens.refreshToken });
      if (status !== 200) throw this.#oauthError(status, body, 'revocation');
    }
    await this.#forget();
  }
}
