'use strict';
// IonCloud against the fake cloud: pages, decoding, shadows, timetables, errors.

const assert = require('node:assert/strict');
const { afterEach, beforeEach, test } = require('node:test');

const {
  ApiError,
  AuthenticationError,
  CloudConnectionError,
  ConflictError,
  InvalidRequestError,
  IonCloud,
  IonCloudError,
  NotFoundError,
  PermissionDeniedError,
  RateLimitError,
  ServerError,
  StaticToken,
} = require('..');
const { CENTRAL, OTHER_RELAY, RELAY, TOKEN, UNASSIGNED_RELAY, startFake } = require('./fake');

const START = new Date('2026-11-01T00:00:00Z');
const END = new Date('2026-11-01T01:00:00Z');
const minutes = (n) => new Date(START.getTime() + n * 60000);

let fake;
let cloud;
beforeEach(async () => {
  fake = await startFake();
  cloud = new IonCloud(new StaticToken(TOKEN), { baseUrl: fake.baseUrl });
});
afterEach(() => fake.stop());

async function all(stream) {
  const items = [];
  for await (const item of stream) items.push(item);
  return items;
}

async function telemetryRequests() {
  return (await fake.requests()).filter((r) => r.method === 'GET' && r.path.endsWith('/telemetry/'));
}

test('telemetry follows every page', async () => {
  const readings = await all(cloud.telemetry('smart-relay', RELAY, START, END, { limit: 7 }));
  assert.equal(readings.length, 30);
  assert.deepEqual(
    readings.map((r) => r.time.toISOString()),
    Array.from({ length: 30 }, (_, i) => minutes(i).toISOString()),
  );
  const requests = await telemetryRequests();
  assert.deepEqual(
    requests.map((r) => r.query.next_token === undefined),
    [true, false, false, false, false],
  );
  assert.deepEqual(requests[0].query, {
    start_time: '2026-11-01T00:00:00.000Z',
    end_time: '2026-11-01T01:00:00.000Z',
    order: 'asc',
    limit: '7',
  });
  assert.equal(requests[0].authorization, `Bearer ${TOKEN}`);
  assert.deepEqual(JSON.parse(requests[1].query.next_token), { id: RELAY, time: START.getTime() / 1000 + 6 * 60 });
});

test('a full last page ends with an empty one', async () => {
  assert.equal((await all(cloud.telemetry('smart-relay', RELAY, START, END, { limit: 10 }))).length, 30);
  assert.equal((await telemetryRequests()).length, 4);
});

test('short pages with a next token', async () => {
  await fake.control({ settings: { page_cap: 4 } });
  assert.equal((await all(cloud.telemetry('smart-relay', RELAY, START, END))).length, 30);
  assert.equal((await telemetryRequests()).length, 8);
});

test('newest first, and pages only as needed', async () => {
  const stream = cloud.telemetry('smart-relay', RELAY, START, END, { order: 'desc', limit: 11 });
  assert.equal((await telemetryRequests()).length, 0);
  const first = await stream.next();
  assert.equal(first.value.time.toISOString(), minutes(29).toISOString());
  assert.equal((await telemetryRequests()).length, 1);
  await stream.return();
});

test('relay reading values', async () => {
  const [reading] = await all(cloud.telemetry('smart-relay', RELAY, START, START));
  assert.equal(reading.deviceId, RELAY);
  const channel = reading.channels[3];
  assert.deepEqual(
    [channel.channel, channel.voltage, channel.current, channel.activePower, channel.powerFactor],
    [4, 230.16, 5, -480, -0.512],
  );
  assert.equal(channel.energyImported, 152004);
  assert.equal(channel.mode, 'external');
  assert.equal(channel.relayOn, true);
  assert.equal(reading.channels[2].relayOn, false);
  assert.equal(channel.raw.pam, 480);
  assert.equal('vrms' in channel.raw, false);
});

test('HANblue telemetry and the latest message', async () => {
  const readings = await all(cloud.telemetry('hanblue', CENTRAL, START, END));
  assert.equal(readings.length, 30);
  assert.deepEqual([readings[0].activePower, readings[0].energyImported, readings[0].powerFactor], [1234, 123456, 0.823]);
  assert.equal(readings[0].phases[2].voltage, 229.8);
  const latest = await cloud.latestTelemetry('smart-relay', RELAY);
  assert.equal(latest.time.toISOString(), minutes(29).toISOString());
  const query = (await telemetryRequests()).at(-1).query;
  assert.deepEqual([query.order, query.limit, query.start_time], ['desc', '1', '1970-01-01T00:00:00.000Z']);
  await fake.control({ devices: [{ type: 'smart-relay', id: 'HB4-EMPTY1', owners: ['user-1'] }] });
  assert.equal(await cloud.latestTelemetry('smart-relay', 'HB4-EMPTY1'), null);
});

test('events flatten power-quality messages; HANblue events stay raw', async () => {
  const events = await all(cloud.events('smart-relay', RELAY, '2020-01-01T00:00:00Z', '2030-01-01T00:00:00Z'));
  assert.deepEqual(
    events.map((e) => e.type),
    ['relay_changed', 'device_event', 'power_quality_event', 'power_quality_event'],
  );
  assert.deepEqual(
    events.map((e) => e.time.getUTCSeconds()),
    [0, 1, 2, 2],
  );
  assert.equal(events[0].changes[0].group, 1);
  assert.equal(events[3].voltage, 90);
  await fake.control({ rows: [{ type: 'hanblue', id: CENTRAL, kind: 'events', rows: [{ time: 1793491200, error: 'meter link lost' }] }] });
  const raw = await all(cloud.events('hanblue', CENTRAL, '2020-01-01T00:00:00Z', '2030-01-01T00:00:00Z'));
  assert.deepEqual(
    raw.map((e) => [e.type, e.raw]),
    [['raw_event', { error: 'meter link lost' }]],
  );
});

test('arguments are checked before any request', async () => {
  assert.throws(() => cloud.telemetry('relay', RELAY, START, END), /type/);
  assert.throws(() => cloud.telemetry('smart-relay', RELAY, '2026-11-01T00:00:00', END), /time zone/);
  assert.throws(() => cloud.telemetry('smart-relay', RELAY, START, END, { limit: 5001 }), /limit/);
  assert.throws(() => cloud.events('smart-relay', RELAY, START, END, { order: 'newest' }), /order/);
  assert.throws(() => cloud.events('smart-relay', RELAY, END, START), /after end/);
  await assert.rejects(cloud.state('smart-relay', RELAY, 'ota_timetable'), /name/);
  assert.deepEqual(await fake.requests(), []);
});

test('ISO text times', async () => {
  const readings = await all(cloud.telemetry('smart-relay', RELAY, '2026-11-01T01:00:00+01:00', '2026-11-01T00:02:00Z'));
  assert.equal(readings.length, 3);
  assert.equal((await telemetryRequests())[0].query.start_time, '2026-11-01T00:00:00.000Z');
});

test('state and updateState', async () => {
  assert.equal((await cloud.state('smart-relay', RELAY, 'main')).firmwareVersion, '1.4.2');
  const central = await cloud.state('hanblue', CENTRAL, 'main');
  assert.equal(central.device_config.publication_frequency_sec, 60);
  const confirmed = await cloud.updateState('hanblue', CENTRAL, 'main', { device_config: { publication_frequency_sec: 30 } });
  assert.deepEqual(confirmed, { device_config: { publication_frequency_sec: 30 } });
  const patch = (await fake.requests()).filter((r) => r.method === 'PATCH').at(-1);
  assert.equal(patch.body, '{"device_config":{"publication_frequency_sec":30}}');
  assert.equal(patch.content_type, 'application/json');
});

test('timetable upload and status', async () => {
  assert.equal((await cloud.timetable(RELAY)).status, 'NO_TIMETABLE_ACTIVE');
  await fake.control({ settings: { apply_delay: 0.5 } }); // the simulated relay downloads for half a second
  const content = '{"UTC":[2026,11,30,8,0,0,0],"groupOn":[1,0,0,0]}\n{"UTC":[2026,11,30,18,0,0,0],"groupOff":[1,0,0,0]}\n';
  const upload = await cloud.uploadTimetable(RELAY, 'week.ndjson', content);
  assert.deepEqual([upload.status, upload.entries, upload.fileName], ['SENT', 2, 'week.ndjson']);
  assert.ok(upload.otaId);
  const request = (await fake.requests()).filter((r) => r.method === 'POST').at(-1);
  assert.deepEqual(request.query, { deliver: 'true' });
  assert.match(request.content_type, /^multipart\/form-data/);
  const conflict = await cloud.uploadTimetable(RELAY, 'other.ndjson', content).catch((e) => e);
  assert.ok(conflict instanceof ConflictError);
  assert.equal(conflict.status, 409);
  assert.equal(conflict.detail, 'The device is still downloading a timetable');
  let status;
  for (let i = 0; i < 100; i++) {
    status = await cloud.timetable(RELAY);
    if (status.status === 'ACTIVE') break;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.equal(status.activeFilename, 'week.ndjson');
  assert.ok(status.downloadUrl);
  assert.deepEqual(status.lastUpload, { otaId: upload.otaId, status: 'succeeded' });
  const stored = await cloud.uploadTimetable(RELAY, 'lan.ndjson', Buffer.from(content), { deliver: false });
  assert.deepEqual([stored.status, stored.otaId], ['STORED', null]);
});

test('a refused timetable', async () => {
  const error = await cloud.uploadTimetable(RELAY, 'week.ndjson', '{"UTC":[2026,11,30,8,0,0,0]}\n').catch((e) => e);
  assert.ok(error instanceof InvalidRequestError);
  assert.equal(error.status, 400);
  assert.equal(error.detail, "Line 1: needs exactly one of 'groupOn', 'groupOff' or 'groupAuto'");
  await assert.rejects(cloud.uploadTimetable(RELAY, 'week.txt', ''), /File must be .ndjson/);
});

// -- errors -------------------------------------------------------------------------------

test('401 without a usable token', async () => {
  const error = await new IonCloud(new StaticToken('not-a-token'), { baseUrl: fake.baseUrl }).relayGroups(RELAY).catch((e) => e);
  assert.ok(error instanceof AuthenticationError);
  assert.equal(error.status, 401);
  assert.match(error.detail, /Token verification failed/);
  assert.equal((await fake.requests()).length, 1); // a static token isn't sent twice
});

test('403 and 404', async () => {
  const denied = await cloud.state('smart-relay', OTHER_RELAY, 'relays').catch((e) => e);
  assert.ok(denied instanceof PermissionDeniedError);
  assert.equal(denied.detail, 'User is not authorized to access this device');
  const unassigned = await cloud.state('smart-relay', UNASSIGNED_RELAY, 'relays').catch((e) => e);
  assert.ok(unassigned instanceof NotFoundError);
  assert.equal(unassigned.detail, 'smart-relay device not found or unassigned');
  await assert.rejects(cloud.state('hanblue', RELAY, 'main'), NotFoundError);
  await assert.rejects(cloud.state('hanblue', CENTRAL, 'relays'), /Shadow not found/);
});

test('429 with and without Retry-After', async () => {
  await fake.control({ settings: { rate_limit: 2 } });
  await cloud.state('smart-relay', RELAY, 'main');
  await cloud.state('smart-relay', RELAY, 'main');
  let limited = await cloud.state('smart-relay', RELAY, 'main').catch((e) => e);
  assert.ok(limited instanceof RateLimitError);
  assert.equal(limited.status, 429);
  assert.equal(limited.retryAfter, null);
  assert.equal(limited.detail, 'Too Many Requests. Please try again later.');
  await fake.control({ settings: { retry_after: 7 } });
  limited = await cloud.state('smart-relay', RELAY, 'main').catch((e) => e);
  assert.equal(limited.retryAfter, 7);
});

test('422 detail is kept', async () => {
  const problems = [{ type: 'missing', loc: ['query', 'start_time'], msg: 'Field required', input: null }];
  await fake.control({ settings: { fail_next: [{ status: 422, body: { detail: problems } }] } });
  const error = await cloud.state('smart-relay', RELAY, 'main').catch((e) => e);
  assert.ok(error instanceof InvalidRequestError);
  assert.match(error.message, /query\.start_time: Field required/);
  assert.equal(error.status, 422);
  assert.deepEqual(error.detail, problems);
});

test('5xx', async () => {
  for (const [status, body] of [
    [502, { detail: 'IoT error: boom' }],
    [500, 'Internal Server Error'],
    [503, { message: 'Service Unavailable' }],
  ]) {
    await fake.control({ settings: { fail_next: [{ status, body }] } });
    const error = await cloud.state('smart-relay', RELAY, 'main').catch((e) => e);
    assert.ok(error instanceof ServerError, String(status));
    assert.equal(error.status, status);
    if (status === 502) assert.equal(error.detail, 'IoT error: boom');
  }
  await fake.control({ settings: { iot_error: true } });
  const iot = await cloud.relayGroups(RELAY).catch((e) => e);
  assert.ok(iot instanceof ServerError);
  assert.match(iot.detail, /^IoT error/);
});

test('other answers', async () => {
  await fake.control({
    settings: {
      fail_next: [
        { status: 307, headers: { Location: '/elsewhere' } },
        { status: 200, body: 'not json' },
      ],
    },
  });
  const redirected = await cloud.state('smart-relay', RELAY, 'main').catch((e) => e);
  assert.equal(redirected.constructor, ApiError);
  assert.equal(redirected.status, 307);
  await assert.rejects(cloud.state('smart-relay', RELAY, 'main'), /not valid JSON/);
});

test('transport errors and timeouts', async () => {
  await fake.control({ settings: { slow: 0.5 } });
  const slow = new IonCloud(new StaticToken(TOKEN), { baseUrl: fake.baseUrl, timeoutSeconds: 0.1 });
  await assert.rejects(slow.state('smart-relay', RELAY, 'main'), (e) => e instanceof CloudConnectionError && /didn't answer/.test(e.message));
  await fake.stop();
  const error = await cloud.state('smart-relay', RELAY, 'main').catch((e) => e);
  assert.ok(error instanceof CloudConnectionError);
  assert.ok(error instanceof IonCloudError);
  assert.equal(error.status, null);
  assert.equal(error.detail, null);
});

test('an injected fetch is used', async () => {
  const seen = [];
  const traced = (url, init) => {
    seen.push(new URL(url).pathname);
    return fetch(url, init);
  };
  await new IonCloud(new StaticToken(TOKEN), { baseUrl: fake.baseUrl, fetch: traced }).state('smart-relay', RELAY, 'main');
  assert.deepEqual(seen, [`/v4/smart-relay/${RELAY}/state/main`]);
});

test('a provider with a new token after a 401', async () => {
  const tokens = ['expired-token', TOKEN];
  const renewing = new IonCloud(() => tokens.shift(), { baseUrl: fake.baseUrl });
  assert.equal((await renewing.state('smart-relay', RELAY, 'main')).firmwareVersion, '1.4.2');
  assert.deepEqual(
    (await fake.requests()).map((r) => r.status),
    [401, 200],
  );
  const invalidated = [];
  const provider = {
    token: 'stale-token',
    getToken: async () => provider.token,
    invalidate: async (token) => {
      invalidated.push(token);
      provider.token = TOKEN;
    },
  };
  await new IonCloud(provider, { baseUrl: fake.baseUrl }).relayGroups(RELAY);
  assert.deepEqual(invalidated, ['stale-token']);
});

test('the provider must give a string, and the token stays hidden', async () => {
  await assert.rejects(new IonCloud(() => null, { baseUrl: fake.baseUrl }).relayGroups(RELAY), /non-empty string/);
  assert.throws(() => new IonCloud('a-token'), /token provider/);
  const token = new StaticToken('secret-token-value');
  assert.equal(String(token), 'StaticToken(***)');
  assert.equal(require('node:util').inspect(token), 'StaticToken(***)');
  assert.equal(JSON.stringify({ token }), '{"token":"StaticToken(***)"}');
});

test('bad pages', async () => {
  const repeated = { status: 200, body: { items: [], next_token: 'same' } };
  await fake.control({ settings: { fail_next: [repeated, repeated] } });
  await assert.rejects(all(cloud.telemetry('smart-relay', RELAY, START, END)), (e) => e instanceof ApiError && /same next_token twice/.test(e.message));
  await fake.control({ settings: { fail_next: [{ status: 200, body: { rows: [] } }] } });
  await assert.rejects(all(cloud.events('smart-relay', RELAY, START, END)), /isn't a page of rows/);
});
