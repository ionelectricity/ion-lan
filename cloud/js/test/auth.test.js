'use strict';
// Signing in against the fake Cognito: the PKCE flow through a simulated browser, the token
// store, renewing on expiry and after a 401, rotation, revocation and failures.

const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { inspect } = require('node:util');
const { afterEach, beforeEach, test } = require('node:test');

const {
  AuthenticationError,
  FileTokenStore,
  IonCloud,
  MemoryTokenStore,
  OAuthError,
  OAuthSession,
  SCOPE_CONTROL,
  SCOPE_READ,
  SignInRequiredError,
  StaticToken,
} = require('..');
const { RELAY, browser, startFake } = require('./fake');

let fake;
let folder;
beforeEach(async () => {
  fake = await startFake();
  folder = fs.mkdtempSync(path.join(os.tmpdir(), 'ion-cloud-test-'));
});
afterEach(async () => {
  await fake.stop();
  fs.rmSync(folder, { recursive: true, force: true });
});

async function oauthLog(endpoint) {
  return (await fake.oauth()).filter((r) => r.endpoint === endpoint);
}

function sessionFor(options = {}) {
  return new OAuthSession('test-client', { issuer: fake.issuer, redirectPort: 0, openBrowser: browser(), ...options });
}

test('sign in with PKCE', async () => {
  const file = path.join(folder, 'tokens.json');
  const session = sessionFor({ store: new FileTokenStore(file), scopes: ['openid', SCOPE_READ, SCOPE_CONTROL] });
  assert.equal(await session.signedIn(), false);
  const tokens = await session.signIn({ timeoutSeconds: 10 });
  assert.equal(await session.signedIn(), true);
  assert.match(tokens.accessToken, /^fake-at-/);
  assert.ok(tokens.refreshToken);

  const [{ query: authorize }] = await oauthLog('authorize');
  assert.equal(authorize.response_type, 'code');
  assert.equal(authorize.client_id, 'test-client');
  assert.equal(authorize.code_challenge_method, 'S256');
  assert.ok(authorize.state.length >= 32);
  assert.equal(authorize.scope, `openid ${SCOPE_READ} ${SCOPE_CONTROL}`);
  const redirect = new URL(authorize.redirect_uri);
  assert.deepEqual([redirect.protocol, redirect.hostname, redirect.pathname], ['http:', 'localhost', '/callback']);

  const [{ form: exchange }] = await oauthLog('token');
  assert.equal(exchange.grant_type, 'authorization_code');
  assert.equal(exchange.redirect_uri, authorize.redirect_uri);
  assert.ok(exchange.code_verifier.length >= 43 && exchange.code_verifier.length <= 128);
  const digest = createHash('sha256').update(exchange.code_verifier).digest('base64url');
  assert.equal(digest, authorize.code_challenge);

  const saved = JSON.parse(fs.readFileSync(file, 'utf8'));
  // The Python package writes the same keys, in the same order.
  assert.deepEqual(Object.keys(saved), ['client_id', 'issuer', 'access_token', 'expires_at', 'refresh_token', 'id_token', 'token_type', 'scope']);
  assert.equal(saved.access_token, tokens.accessToken);
  assert.equal(saved.refresh_token, tokens.refreshToken);
  assert.equal(saved.client_id, 'test-client');
  assert.equal(saved.issuer, fake.issuer);
  assert.ok(Math.abs(saved.expires_at - (Date.now() / 1000 + 3600)) < 30);

  // A later run uses the stored tokens, and the Python package's format is the same.
  const later = new IonCloud(new OAuthSession('test-client', { issuer: fake.issuer, store: new FileTokenStore(file) }), { baseUrl: fake.baseUrl });
  assert.equal((await later.relayGroups(RELAY)).deviceId, RELAY);
  assert.equal((await fake.requests()).at(-1).authorization, `Bearer ${tokens.accessToken}`);
});

test('token file permissions', { skip: process.platform === 'win32' }, async () => {
  const file = path.join(folder, 'new-folder', 'tokens.json');
  const old = process.umask(0o002); // permissive, so the store must set the permissions itself
  try {
    const session = sessionFor({ store: new FileTokenStore(file) });
    await session.signIn({ timeoutSeconds: 10 });
    await session.refresh();
  } finally {
    process.umask(old);
  }
  assert.equal(fs.statSync(file).mode & 0o777, 0o600);
  assert.equal(fs.statSync(path.dirname(file)).mode & 0o777, 0o700);
  assert.deepEqual(fs.readdirSync(path.dirname(file)), ['tokens.json']); // no temporary file left
});

test('renews shortly before expiry', async () => {
  const session = sessionFor();
  const first = await session.signIn({ timeoutSeconds: 10 });
  assert.equal(await session.getToken(), first.accessToken);
  session.now = () => first.expiresAt - 30; // within the 60 s margin
  const renewed = await session.getToken();
  assert.notEqual(renewed, first.accessToken);
  const refresh = (await oauthLog('token')).at(-1).form;
  assert.equal(refresh.grant_type, 'refresh_token');
  assert.equal(refresh.refresh_token, first.refreshToken);
  assert.equal((await session.tokens()).refreshToken, first.refreshToken); // not rotated
});

test('concurrent requests share one renewal', async () => {
  const session = sessionFor();
  const first = await session.signIn({ timeoutSeconds: 10 });
  session.now = () => first.expiresAt + 1;
  const tokens = await Promise.all([session.getToken(), session.getToken(), session.getToken()]);
  assert.equal(new Set(tokens).size, 1);
  assert.equal((await oauthLog('token')).filter((r) => r.form.grant_type === 'refresh_token').length, 1);
});

test('keeps a rotated refresh token', async () => {
  await fake.control({ settings: { rotate_refresh_tokens: true } });
  const file = path.join(folder, 'tokens.json');
  const session = sessionFor({ store: new FileTokenStore(file) });
  const first = await session.signIn({ timeoutSeconds: 10 });
  const second = await session.refresh();
  assert.ok(second.refreshToken && second.refreshToken !== first.refreshToken);
  assert.equal(JSON.parse(fs.readFileSync(file, 'utf8')).refresh_token, second.refreshToken);
  const third = await session.refresh(); // with the rotated token: the old one is no longer valid
  assert.notEqual(third.accessToken, second.accessToken);
});

test('renews once after a 401', async () => {
  const session = sessionFor();
  await session.signIn({ timeoutSeconds: 10 });
  const cloud = new IonCloud(session, { baseUrl: fake.baseUrl });
  await cloud.relayGroups(RELAY);
  await fake.control({ expire_access_tokens: true }); // the cloud ends the token before its expiry time
  assert.equal((await cloud.relayGroups(RELAY)).deviceId, RELAY);
  const requests = await fake.requests();
  assert.deepEqual(
    requests.map((r) => r.status),
    [200, 401, 200],
  );
  assert.notEqual(requests[1].authorization, requests[2].authorization);
  assert.equal((await oauthLog('token')).at(-1).form.grant_type, 'refresh_token');
});

test('a refused refresh token needs a new sign-in', async () => {
  const file = path.join(folder, 'tokens.json');
  const session = sessionFor({ store: new FileTokenStore(file) });
  const tokens = await session.signIn({ timeoutSeconds: 10 });
  await fetch(`${fake.url}/oauth2/revoke`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ token: tokens.refreshToken, client_id: 'test-client' }),
  });
  session.now = () => Date.now() / 1000 + 7200;
  const error = await session.getToken().catch((e) => e);
  assert.ok(error instanceof SignInRequiredError);
  assert.equal(error.error, 'invalid_grant');
  assert.equal(error.status, 400);
  assert.equal(await session.signedIn(), false);
  assert.equal(fs.existsSync(file), false);
});

test('revoke', async () => {
  const file = path.join(folder, 'tokens.json');
  const session = sessionFor({ store: new FileTokenStore(file) });
  const tokens = await session.signIn({ timeoutSeconds: 10 });
  await session.revoke();
  assert.equal(await session.signedIn(), false);
  assert.equal(fs.existsSync(file), false);
  await assert.rejects(session.getToken(), SignInRequiredError);
  assert.deepEqual((await oauthLog('revoke'))[0].form, { token: tokens.refreshToken, client_id: 'test-client' });
  // Revoking the refresh token ends its access tokens.
  await assert.rejects(new IonCloud(new StaticToken(tokens.accessToken), { baseUrl: fake.baseUrl }).relayGroups(RELAY), AuthenticationError);
});

test('a confidential client uses HTTP Basic', async () => {
  const session = new OAuthSession('secret-client', { clientSecret: 'test-secret', issuer: fake.issuer, redirectPort: 0, openBrowser: browser() });
  await session.signIn({ timeoutSeconds: 10 });
  await session.refresh();
  assert.ok((await oauthLog('token')).every((r) => r.basic));
  assert.equal(inspect(session).includes('test-secret'), false);
  const wrong = new OAuthSession('secret-client', { clientSecret: 'wrong', issuer: fake.issuer, redirectPort: 0, openBrowser: browser() });
  const error = await wrong.signIn({ timeoutSeconds: 10 }).catch((e) => e);
  assert.ok(error instanceof OAuthError);
  assert.equal(error.error, 'invalid_client');
  assert.equal(error.status, 401);
});

test('a state mismatch is refused', async () => {
  const forged = (location) => {
    const url = new URL(location);
    url.searchParams.set('state', 'forged');
    return url.toString();
  };
  const session = sessionFor({ openBrowser: browser(forged) });
  const error = await session.signIn({ timeoutSeconds: 10 }).catch((e) => e);
  assert.ok(error instanceof OAuthError);
  assert.equal(error.error, 'state_mismatch');
  assert.equal(await session.signedIn(), false);
  assert.deepEqual(await oauthLog('token'), []); // the code was never exchanged
});

test('the user denies, no answer comes, a scope is refused', async () => {
  await fake.control({ settings: { deny_authorize: true } });
  const denied = await sessionFor().signIn({ timeoutSeconds: 10 }).catch((e) => e);
  assert.equal(denied.error, 'access_denied');
  assert.equal(denied.detail, 'The user denied the request');
  await fake.control({ settings: { deny_authorize: false } });
  const late = await sessionFor({ openBrowser: () => undefined }).signIn({ timeoutSeconds: 0.3 }).catch((e) => e);
  assert.ok(late instanceof OAuthError);
  assert.match(late.message, /No sign-in within/);
  const scope = await sessionFor({ scopes: ['openid', 'admin'] }).signIn({ timeoutSeconds: 10 }).catch((e) => e);
  assert.equal(scope.error, 'invalid_scope');
});

test('discovery is read once and checked; endpoints can be given', async () => {
  const session = sessionFor();
  const endpoints = await session.endpoints();
  assert.equal(endpoints.token, `${fake.url}/oauth2/token`);
  assert.equal(endpoints.revocation, `${fake.url}/oauth2/revoke`);
  assert.equal(await session.endpoints(), endpoints);
  await new OAuthSession('test-client', { issuer: `${fake.issuer}/` }).endpoints(); // a trailing slash is the same issuer
  await assert.rejects(new OAuthSession('test-client', { issuer: `${fake.url}/other-pool` }).endpoints(), /discovery document/);
  const given = new OAuthSession('test-client', {
    issuer: 'https://unused.example',
    redirectPort: 0,
    openBrowser: browser(),
    authorizationEndpoint: `${fake.url}/oauth2/authorize`,
    tokenEndpoint: `${fake.url}/oauth2/token`,
    revocationEndpoint: `${fake.url}/oauth2/revoke`,
  });
  await given.signIn({ timeoutSeconds: 10 });
  await given.revoke();
});

test('stored tokens of another client are ignored; not signed in', async () => {
  const store = new MemoryTokenStore();
  store.save({ client_id: 'other-client', access_token: 'x', refresh_token: 'y', expires_at: 1 });
  assert.equal(await new OAuthSession('test-client', { issuer: fake.issuer, store }).signedIn(), false);
  const cloud = new IonCloud(new OAuthSession('test-client', { issuer: fake.issuer }), { baseUrl: fake.baseUrl });
  await assert.rejects(cloud.relayGroups(RELAY), (e) => e instanceof SignInRequiredError && /signIn/.test(e.message));
  assert.deepEqual(await fake.requests(), []);
});

test('settings are checked', () => {
  assert.throws(() => new OAuthSession(''), /clientId/);
  assert.throws(() => new OAuthSession('x', { redirectPort: 70000 }), /redirectPort/);
  assert.throws(() => new OAuthSession('x', { scopes: ['two words'] }), /scopes/);
});

test('tokens never show', async () => {
  const session = sessionFor();
  const tokens = await session.signIn({ timeoutSeconds: 10 });
  await session.refresh();
  const current = await session.tokens();
  const shown = [inspect(tokens), String(tokens), JSON.stringify(tokens), inspect(current), inspect(session), String(session)].join('\n');
  for (const secret of [tokens.accessToken, tokens.refreshToken, tokens.idToken, current.accessToken]) {
    assert.ok(secret && !shown.includes(secret));
  }
});

test('the address is printed when there is no browser function', async () => {
  const written = [];
  const write = process.stderr.write;
  process.stderr.write = (chunk, ...rest) => (written.push(String(chunk)), true);
  try {
    await new OAuthSession('test-client', { issuer: fake.issuer, redirectPort: 0 }).signIn({ timeoutSeconds: 0.2 }).catch(() => undefined);
  } finally {
    process.stderr.write = write;
  }
  const text = written.join('');
  assert.match(text, /Go to this address to sign in to iON/);
  assert.ok(text.includes(`${fake.url}/oauth2/authorize?`));
});

test('two sessions share a store with rotation', async () => {
  // One session's rotation must not make the other clear the shared file.
  await fake.control({ settings: { rotate_refresh_tokens: true } });
  const file = path.join(folder, 'tokens.json');
  const first = sessionFor({ store: new FileTokenStore(file) });
  const signed = await first.signIn({ timeoutSeconds: 10 });
  const second = new OAuthSession('test-client', { issuer: fake.issuer, store: new FileTokenStore(file) });
  assert.equal((await second.tokens()).refreshToken, signed.refreshToken);
  const rotated = await first.refresh(); // the token second holds in memory is no longer valid
  second.now = () => Date.now() / 1000 + 3570; // second's access token is about to expire
  assert.ok(await second.getToken());
  assert.ok(fs.existsSync(file));
  assert.equal((await oauthLog('token')).at(-1).form.refresh_token, rotated.refreshToken);
});

test('an idle connection does not hold up the sign-in', async () => {
  const net = require('node:net');
  const sockets = [];
  const openPage = async (url) => {
    const port = Number(new URL(new URL(url).searchParams.get('redirect_uri')).port);
    sockets.push(net.connect(port, '127.0.0.1')); // a browser's speculative connection
    await browser()(url);
  };
  const started = Date.now();
  await sessionFor({ openBrowser: openPage }).signIn({ timeoutSeconds: 10 });
  assert.ok(Date.now() - started < 3000);
  for (const socket of sockets) socket.destroy();
});

test('the page says when the state is wrong', async () => {
  const answers = [];
  const openPage = async (url) => {
    const location = (await fetch(url, { redirect: 'manual' })).headers.get('location');
    const answer = await fetch(location.replace('state=', 'state=x'));
    answers.push([answer.status, await answer.text()]);
  };
  await assert.rejects(sessionFor({ openBrowser: openPage }).signIn({ timeoutSeconds: 10 }), /state/);
  assert.equal(answers[0][0], 400);
  assert.match(answers[0][1], /Sign-in refused/);
});

test("revoke leaves another client's record; plain http only for this computer", async () => {
  const store = new MemoryTokenStore();
  const record = { client_id: 'other-client', access_token: 'x', refresh_token: 'y' };
  store.save(record);
  await new OAuthSession('test-client', { issuer: fake.issuer, store }).revoke();
  assert.deepEqual(store.load(), record);
  assert.throws(() => new IonCloud(new StaticToken('x'), { baseUrl: 'http://api.example.com/v4' }), /https/);
  assert.throws(() => new OAuthSession('x', { issuer: 'http://example.com/pool' }), /https/);
  new IonCloud(new StaticToken('x'), { baseUrl: 'http://localhost:8000/v4' });
});

test('a discovery document without optional fields', async () => {
  const issuer = 'https://issuer.example/pool';
  const document = { issuer, authorization_endpoint: `${issuer}/authorize`, token_endpoint: `${issuer}/token` };
  const fetchDocument = async () => new Response(JSON.stringify(document), { status: 200 });
  const endpoints = await new OAuthSession('x', { issuer, fetch: fetchDocument }).endpoints();
  assert.deepEqual([endpoints.token, endpoints.revocation], [`${issuer}/token`, null]);
  document.code_challenge_methods_supported = ['plain'];
  await assert.rejects(new OAuthSession('x', { issuer, fetch: fetchDocument }).endpoints(), /S256/);
});
