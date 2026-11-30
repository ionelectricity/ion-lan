'use strict';
// Relay group commands: the exact JSON the relay takes (cloud/docs/device-data.md 2.4), the
// refusals the relay would make, and waiting for its acknowledgement.

const assert = require('node:assert/strict');
const { afterEach, beforeEach, test } = require('node:test');

const { CommandTimeoutError, GroupError, GroupModeError, IonCloud, StaticToken } = require('..');
const { RELAY, TOKEN, startFake } = require('./fake');

let fake;
let cloud;
beforeEach(async () => {
  fake = await startFake();
  cloud = new IonCloud(new StaticToken(TOKEN), { baseUrl: fake.baseUrl });
  cloud.pollIntervalMs = 20;
});
afterEach(() => fake.stop());

async function patches() {
  return (await fake.requests()).filter((r) => r.method === 'PATCH').map((r) => r.body);
}

function setGroupState(group, relayMode, relayState = false) {
  return fake.control({ groups: [{ id: RELAY, group, relayMode, relayState }] });
}

test('switch commands', async () => {
  assert.equal(await cloud.setGroup(RELAY, 2, true), null);
  await cloud.setGroup(RELAY, 2, false);
  assert.deepEqual(await patches(), [
    '{"group_2":{"relayMode":"manual_override","relayState":true}}',
    '{"group_2":{"relayMode":"manual_override","relayState":false}}',
  ]);
  const request = (await fake.requests()).find((r) => r.method === 'PATCH');
  assert.equal(request.path, `/v4/smart-relay/${RELAY}/state/relays`);
});

test('mode commands', async () => {
  for (const mode of ['schedule', 'manual_override', 'managed']) await cloud.setGroupMode(RELAY, 3, mode);
  assert.deepEqual(await patches(), [
    '{"group_3":{"relayMode":"schedule"}}',
    '{"group_3":{"relayMode":"manual_override"}}',
    '{"group_3":{"relayMode":"managed"}}',
  ]);
});

test('unlock on a locked group, waiting for the relay', async () => {
  await setGroupState(1, 'fault_overvoltage');
  const groups = await cloud.setGroupMode(RELAY, 1, 'unlock', { wait: true });
  assert.deepEqual(await patches(), ['{"group_1":{"relayMode":"unlock"}}']);
  const group = groups.groups.find((g) => g.group === 1);
  assert.equal(group.mode, 'unlock');
  assert.equal(group.locked, false);
});

test('switching waits for the relay', async () => {
  await setGroupState(4, 'schedule', true);
  const groups = await cloud.setGroup(RELAY, 4, false, { wait: true });
  const group = groups.groups.find((g) => g.group === 4);
  assert.equal(group.mode, 'manual_override');
  assert.equal(group.on, false);
  const managed = await cloud.setGroupMode(RELAY, 2, 'managed', { wait: true });
  assert.equal(managed.groups[1].mode, 'managed');
});

test('waiting times out when the relay is offline', async () => {
  await fake.control({ settings: { relay_online: false } });
  const error = await cloud.setGroup(RELAY, 1, false, { wait: true, timeoutSeconds: 0.2 }).catch((e) => e);
  assert.ok(error instanceof CommandTimeoutError);
  assert.equal(error.relayId, RELAY);
  assert.equal(error.group, 1);
  assert.match(error.message, /manual_override, on/);
});

test('a locked group takes only unlock', async () => {
  for (const mode of ['fault', 'fault_maxtemperature', 'local_control']) {
    await setGroupState(2, mode);
    const error = await cloud.setGroup(RELAY, 2, true).catch((e) => e);
    assert.ok(error instanceof GroupModeError, mode);
    assert.equal(error.group, 2);
    assert.equal(error.mode, mode);
    assert.match(error.message, /unlock/);
    await assert.rejects(cloud.setGroupMode(RELAY, 2, 'manual_override'), GroupModeError);
  }
  assert.deepEqual(await patches(), []);
});

test('unlock only on a locked group; a timetable group takes no command', async () => {
  await assert.rejects(cloud.setGroupMode(RELAY, 1, 'unlock'), /isn't locked/);
  await setGroupState(3, 'timetable');
  await assert.rejects(cloud.setGroup(RELAY, 3, true), (e) => e instanceof GroupModeError && /timetable/.test(e.message));
  await assert.rejects(cloud.setGroupMode(RELAY, 3, 'schedule'), GroupModeError);
  assert.deepEqual(await patches(), []);
});

test('other modes can be switched', async () => {
  for (const mode of ['schedule', 'managed_demandcontrol', 'unlock', 'schedule_override']) {
    await setGroupState(1, mode);
    await cloud.setGroup(RELAY, 1, true, { wait: true });
  }
  assert.equal((await patches()).length, 4);
  assert.ok((await patches()).every((body) => body === '{"group_1":{"relayMode":"manual_override","relayState":true}}'));
});

test('reported-only modes are not commands', async () => {
  for (const mode of ['timetable', 'fault', 'local_control', 'schedule_override', 'auto', '']) {
    await assert.rejects(cloud.setGroupMode(RELAY, 1, mode), (e) => e instanceof RangeError && /schedule, manual_override, managed, unlock/.test(e.message));
  }
  assert.deepEqual(await fake.requests(), []);
});

test('groups without channels and bad numbers', async () => {
  const one = { relayMode: 'manual_override', relayState: true };
  await fake.control({
    shadows: [
      {
        type: 'smart-relay',
        id: RELAY,
        name: 'relays',
        reported: { groups: { channel_1: 'group_1', channel_2: 'group_1', channel_3: 'group_1', channel_4: 'group_1' }, group_1: one },
      },
    ],
  });
  await assert.rejects(cloud.setGroup(RELAY, 2, true), (e) => e instanceof GroupError && /no channels/.test(e.message));
  for (const number of [0, 5, true, '1', 1.5]) {
    await assert.rejects(cloud.setGroup(RELAY, number, true), (e) => e instanceof GroupError && /numbered 1 to 4/.test(e.message));
  }
  await assert.rejects(cloud.setGroup(RELAY, 1, 1), TypeError);
  assert.deepEqual(await patches(), []);
});

test('relay groups', async () => {
  const groups = await cloud.relayGroups(RELAY);
  assert.equal(groups.deviceId, RELAY);
  assert.deepEqual(groups.channelGroups, [1, 2, 3, 4]);
  assert.deepEqual(
    groups.groups.map((g) => [g.group, g.mode, g.on]),
    [
      [1, 'manual_override', true],
      [2, 'manual_override', true],
      [3, 'manual_override', true],
      [4, 'manual_override', true],
    ],
  );
  assert.equal(groups.groups[0].config.vMax, 25300);
});

test('updateState refuses what the relay never applies', async () => {
  await assert.rejects(cloud.updateState('smart-relay', RELAY, 'relays', { channel_1: { relayState: true } }), /channel_1/);
  await assert.rejects(
    cloud.updateState('smart-relay', RELAY, 'relays', { groups: { channel_4: 'group_1' }, group_1: { relayMode: 'schedule' } }),
    /separate updates/,
  );
  assert.deepEqual(await fake.requests(), []);
  const confirmed = await cloud.updateState('smart-relay', RELAY, 'relays', { groups: { channel_4: 'group_1' } });
  assert.deepEqual(confirmed, { groups: { channel_4: 'group_1' } });
  assert.deepEqual(await patches(), ['{"groups":{"channel_4":"group_1"}}']);
});

test('waiting rides out a failed read', async () => {
  const limited = { status: 429, body: { detail: 'Too Many Requests. Please try again later.' } };
  await fake.control({ settings: { fail_next: [{ pass: true }, { pass: true }, limited, { status: 502, body: {} }] } });
  const groups = await cloud.setGroup(RELAY, 1, false, { wait: true }); // the first two reads after the command fail
  assert.equal(groups.groups[0].on, false);
});

test('waiting times out when every read fails', async () => {
  await fake.control({ settings: { rate_limit: 2 } }); // the read and the command, then nothing
  await assert.rejects(cloud.setGroup(RELAY, 1, false, { wait: true, timeoutSeconds: 0.2 }), (e) => e instanceof CommandTimeoutError && /the last read failed/.test(e.message));
});
