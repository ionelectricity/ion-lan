'use strict';
// SmartRelay against the simulator: readings, relay groups, modes, switching and its rules.

const assert = require('node:assert/strict');
const { performance } = require('node:perf_hooks');
const { test } = require('node:test');

const {
  CommandTimeoutError,
  DeviceBusyError,
  DeviceError,
  DeviceNotReadyError,
  GroupError,
  NotSupportedError,
  RelayLockedError,
  RelayMode,
  RelayModeError,
  SmartRelay,
  discover,
} = require('../dist/index.js');
const { HOST, simulate } = require('./sim');

const GAP = 0.3; // seconds: the pause after a mode change, shortened from 3 s for the tests

/** A simulated relay that refreshes its readings every 0.1 s and moves 0.2 s after a command. */
async function device(t, options = {}) {
  const sim = await simulate({ refresh: 0.1, applyDelay: 0.2, ...options });
  t.after(() => sim.stop());
  return sim;
}

function connect(t, sim) {
  const relay = new SmartRelay(HOST, { port: sim.port, https: false, notReadyDelaySeconds: 0.05 });
  relay.confirmIntervalMs = 50;
  relay.modeChangeGapMs = GAP * 1000;
  t.after(() => relay.close());
  return relay;
}

async function commands(sim) {
  return (await sim.state()).commands.map((command) => [command.method, command.path, command.body]);
}

/** A request to the simulator from outside the library, as another app would send it. */
async function send(sim, method, route, body) {
  const answer = await fetch(`${sim.url}${route}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return answer.json();
}

async function rejectsWith(promise, ErrorClass, pattern) {
  let caught;
  await assert.rejects(promise, (error) => {
    assert.ok(error instanceof ErrorClass, `expected a ${ErrorClass.name}, got ${error?.name}: ${error?.message}`);
    if (pattern) assert.match(error.message, pattern);
    caught = error;
    return true;
  });
  return caught;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('info and a reading', async (t) => {
  const relay = connect(t, await device(t));
  const info = await relay.info();
  assert.deepEqual(
    [info.serialNumber, info.firmwareVersion, info.controllerVersion, info.interfaces],
    ['SIM00001', '2.3.0', '1.4.2', ['ethernet', 'wifi']],
  );
  assert.ok(info.clock instanceof Date);
  assert.equal(info.passcodeRequired, false);
  const reading = await relay.read();
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [true, true, false, false]);
  assert.deepEqual(reading.channels.map((c) => c.group), [1, 2, 3, 4]);
  assert.deepEqual(
    reading.groups.map((g) => [g.group, g.channels, g.on, g.mode]),
    [
      [1, [1], true, 'schedule'],
      [2, [2], true, 'schedule'],
      [3, [3], false, 'schedule'],
      [4, [4], false, 'schedule'],
    ],
  );
  assert.ok(reading.channel(2).activePower < 0); // the simulated inverter exports
  assert.equal(reading.stale, false);
  assert.deepEqual(await relay.readGroups(), reading.groups);
  assert.match(require('node:util').inspect(relay), /^SmartRelay\("http:\/\/127\.0\.0\.1:\d+"\)$/);
});

test('harmonics', async (t) => {
  const relay = connect(t, await device(t));
  const harmonics = await relay.readHarmonics();
  const reading = await relay.read();
  assert.equal(harmonics.stale, false);
  assert.deepEqual(harmonics.channels.map((c) => c.channel), [1, 2, 3, 4]);
  for (const channel of harmonics.channels) {
    assert.equal(channel.voltage.length, 51);
    assert.equal(channel.current.length, 51);
    assert.equal(channel.voltage[0], 0); // the DC component
    assert.ok(channel.voltage[1] > 0.3 && channel.voltage[1] < 0.4, `fundamental ${channel.voltage[1]}`);
    assert.ok(channel.voltage[3] > 0 && channel.voltage[3] < channel.voltage[1]);
    assert.ok([...channel.voltage, ...channel.current].every((v) => v >= 0 && v < 1));
  }
  // Channels 3 and 4 carry no current, so their current spectrum is empty.
  assert.deepEqual(harmonics.channels.map((c) => c.current.some((v) => v > 0)), [true, true, false, false]);
  // The simulated spectrum carries the live page's total harmonic distortion.
  const first = harmonics.channels[0].voltage;
  const thd = Math.sqrt(first.slice(2).reduce((sum, v) => sum + v * v, 0)) / first[1];
  assert.ok(Math.abs(thd - reading.channels[0].voltageThd) < 0.002, `THD ${thd}`);
});

test('switching a group on its schedule sends nothing', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  const error = await rejectsWith(relay.turnOn(3), RelayModeError, /group 3 \(schedule\)/);
  assert.equal(error.name, 'RelayModeError');
  assert.match(error.message, /setMode\(RelayMode\.MANUAL_OVERRIDE, 3\)/);
  assert.deepEqual(error.groups, [3]);
  assert.deepEqual(await commands(sim), []);
});

test('manual override, then a switch with the pause between', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  let reading = await relay.setMode(RelayMode.MANUAL_OVERRIDE, 3);
  assert.equal(reading.group(3).mode, 'manual_override');
  assert.equal(reading.group(3).switchable, true);
  assert.equal(reading.group(4).mode, 'schedule'); // untouched
  const started = performance.now();
  reading = await relay.turnOn(3);
  assert.ok(performance.now() - started >= GAP * 900);
  assert.equal(reading.channel(3).relayOn, true);
  assert.deepEqual([reading.group(3).on, reading.group(3).pending], [true, null]);
  assert.equal(reading.channel(4).relayOn, false); // untouched
  assert.deepEqual(await commands(sim), [
    ['PATCH', '/api/relays/modes', { group_3: 'manual_override' }],
    ['PATCH', '/api/relays', { desired: { group_3: true } }],
  ]);
  const sent = (await sim.state()).commands;
  assert.ok(sent[1].at - sent[0].at >= GAP * 0.9);
});

test('a group switches all its channels', async (t) => {
  const sim = await device(t, { groups: [1, 1, 1, 2] });
  const relay = connect(t, sim);
  let reading = await relay.setMode(RelayMode.MANUAL_OVERRIDE); // every group
  assert.deepEqual(reading.groups.map((g) => g.group), [1, 2]);
  assert.deepEqual(reading.group(1).channels, [1, 2, 3]);
  reading = await relay.turnOff(1);
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [false, false, false, false]);
  reading = await relay.turnOn(); // every group
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [true, true, true, true]);
  assert.deepEqual((await commands(sim)).at(-1)[2], { desired: { group_1: true, group_2: true } });
  await rejectsWith(relay.turnOn(3), GroupError, /Group 3 has no channels/);
});

test('a mixed switch, and no pause without a mode change', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode('manual_override');
  await relay.setMode('manual_override'); // already in manual override: nothing sent
  assert.equal((await commands(sim)).length, 1);
  const reading = await relay.switch({ 1: false, 3: true });
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [false, true, true, false]);
  assert.deepEqual((await commands(sim)).slice(1), [['PATCH', '/api/relays', { desired: { group_1: false, group_3: true } }]]);
  const state = await sim.state();
  const started = state.now;
  await relay.switch(new Map([[3, false]])); // long after the mode change, so the command goes out at once
  const sentAt = (await sim.state()).commands.at(-1).at;
  assert.ok(sentAt - started < GAP / 2, `sent ${sentAt - started} s later`);
});

test('a relay that does not switch', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE, 2);
  await sim.control({ stuck: [2] }); // the measuring chip ignores every command for group 2
  const pattern = /^Group 2 didn't switch off within 0\.5 s/;
  const error = await rejectsWith(relay.turnOff(2, { timeoutSeconds: 0.5 }), CommandTimeoutError, pattern);
  assert.deepEqual(error.groups, [2]);
});

test('back to the schedule', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE, 1);
  await sim.control({ timetable: { 1: false } }); // the schedule now wants group 1 off
  assert.equal((await relay.read()).channel(1).relayOn, true); // manual override ignores it
  const reading = await relay.setMode(RelayMode.SCHEDULE, 1);
  assert.equal(reading.group(1).mode, 'schedule');
  await sleep(400);
  assert.equal((await relay.read()).group(1).on, false);
});

test('demand management and its transition', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  const started = performance.now();
  const reading = await relay.setMode(RelayMode.MANAGED, 2); // settles once the measuring chip takes it
  assert.ok(performance.now() - started >= 150);
  assert.deepEqual([reading.group(2).mode, reading.group(2).modePending], ['managed', null]);
  await sim.control({ chip_mode: { 2: 'managed_demandcontrol' } });
  const group = (await relay.read()).group(2);
  assert.deepEqual([group.mode, group.modeCause, group.switchable], ['managed', 'demandcontrol', false]);
  await relay.setMode(RelayMode.MANAGED, 2); // managed with a cause counts: nothing sent
  assert.equal((await commands(sim)).length, 1);
  await rejectsWith(relay.turnOff(2), RelayModeError, /group 2 \(managed_demandcontrol\)/);
});

test('a mode change that does not settle', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE, 1);
  await sim.control({ stuck: [1] });
  const pattern = /^Group 1 didn't reach the mode managed within 0\.5 s/;
  await rejectsWith(relay.setMode(RelayMode.MANAGED, 1, { timeoutSeconds: 0.5 }), CommandTimeoutError, pattern);
  // Still in manual override, but on its way to managed: no switch command until it gets there.
  await rejectsWith(relay.turnOn(1), RelayModeError, /still under way for group 1 \(to managed\)/);
  // The relay still has the change on its way, so another mode is refused, with its reason.
  const error = await rejectsWith(relay.setMode(RelayMode.MANUAL_OVERRIDE, 1), RelayModeError, /pending transition to 'managed'/);
  assert.equal(error.name, 'RelayModeError');
  assert.deepEqual(error.groups, [1]);
});

test('a switch waits for a command the other way', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE, 1); // group 1 is on
  await send(sim, 'PATCH', '/api/relays', { desired: { group_1: false } }); // another app switches it off
  const reading = await relay.turnOn(1); // waits for that, then switches it on again
  assert.equal(reading.group(1).on, true);
  await sleep(400);
  assert.equal((await relay.read()).group(1).on, true); // and on it stays
});

test('a group map that cannot be read again', async (t) => {
  const sim = await device(t);
  const relay = new SmartRelay(HOST, { port: sim.port, https: false, busyDelaySeconds: 0.01 });
  t.after(() => relay.close());
  await relay.readGroups(); // reads the map and keeps it
  relay.groupMapMaxAgeMs = 0; // every reading asks for the map again
  await sim.control({ busy: 4 }); // the map's request and its three retries are refused
  assert.equal((await relay.readGroups()).length, 4); // with the map it had
  assert.equal((await sim.state()).requests['GET /api/relays/groups'], 5);
  const fresh = new SmartRelay(HOST, { port: sim.port, https: false, busyDelaySeconds: 0.01 });
  t.after(() => fresh.close());
  await sim.control({ busy: 4 }); // without a map to fall back on, the error comes through
  await rejectsWith(fresh.readGroups(), DeviceBusyError);
});

test('locked groups and their release', async (t) => {
  const sim = await device(t, { groups: [1, 1, 2, 2] });
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE);
  await sim.control({ fault: { 2: 'overvoltage' }, local_control: { 1: true } });
  let reading = await relay.read();
  assert.deepEqual([reading.group(2).mode, reading.group(2).modeCause, reading.group(2).on], ['fault', 'overvoltage', false]);
  assert.deepEqual([reading.group(1).mode, reading.group(1).locked], ['local_control', true]);
  const sent = (await commands(sim)).length;
  const error = await rejectsWith(relay.turnOn(2), RelayLockedError, /a protection tripped/);
  assert.deepEqual(error.groups, [2]);
  assert.match(error.message, /setMode\(RelayMode\.MANUAL_OVERRIDE, 2\)/);
  await rejectsWith(relay.setMode(RelayMode.SCHEDULE, 1), RelayLockedError, /switched by hand on the panel/);
  assert.equal((await commands(sim)).length, sent); // nothing sent
  reading = await relay.setMode(RelayMode.MANUAL_OVERRIDE, 2); // the release
  assert.deepEqual([reading.group(2).mode, reading.group(2).locked, reading.group(2).on], ['manual_override', false, false]);
  assert.equal((await relay.turnOn(2)).group(2).on, true);
  assert.deepEqual((await commands(sim)).at(-2)[2], { group_2: 'manual_override' });
});

test('a schedule override takes switch commands', async (t) => {
  const sim = await device(t, { timetableOverrides: true });
  const relay = connect(t, sim);
  await send(sim, 'PATCH', '/api/relays', { desired: { group_1: false } }); // from another app
  await sleep(400);
  const group = (await relay.read()).group(1);
  assert.deepEqual([group.mode, group.on, group.switchable], ['schedule_override', false, true]);
  assert.equal((await relay.turnOn(1)).group(1).on, true);
});

test('groups changed by an installer', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  assert.equal((await relay.read()).groups.length, 4);
  await sim.control({ groups: [1, 1, 2, 2] });
  const reading = await relay.read(); // the relay's answers name other groups, so the map is read again
  assert.deepEqual(reading.groups.map((g) => [g.group, g.channels]), [[1, [1, 2]], [2, [3, 4]]]);
  assert.deepEqual(reading.channels.map((c) => c.group), [1, 1, 2, 2]);
});

test('a relay that is starting', async (t) => {
  const sim = await device(t, { notReady: 0.25 });
  const relay = connect(t, sim);
  assert.equal((await relay.read()).groups.length, 4); // asked again until it answers
  await sim.control({ not_ready: 30 });
  await rejectsWith(relay.readGroups(), DeviceNotReadyError, /still starting/);
});

test('the old command routes are never used', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE);
  await relay.turnOn();
  await relay.turnOff(1);
  await relay.info();
  const { requests } = await sim.state();
  assert.deepEqual(Object.keys(requests).filter((r) => r.includes('Comand') || r === 'POST /api/relays'), []);
  assert.deepEqual([requests['PATCH /api/relays'], requests['PATCH /api/relays/modes']], [2, 1]);
});

test('bad arguments', async (t) => {
  const relay = connect(t, await device(t));
  for (const group of [0, 5, true, '1']) await rejectsWith(relay.turnOn(group), GroupError);
  await rejectsWith(relay.switch({ 1: 'on' }), TypeError, /true or false/);
  await rejectsWith(relay.switch({}), GroupError);
  await rejectsWith(relay.switch({ 9: true }), GroupError);
  await rejectsWith(relay.turnOff([]), GroupError, /at least one group/); // an empty selection isn't "every group"
  await rejectsWith(relay.setMode(RelayMode.SCHEDULE, []), GroupError);
  for (const mode of ['automatic', 'fault', RelayMode.TIMETABLE, 'unlock']) {
    await rejectsWith(relay.setMode(mode, 1), TypeError, /setMode\(\) takes schedule, manual_override, managed/);
  }
  await rejectsWith(relay.turnOn(1, { timeoutSeconds: 0 }), RangeError);
});

test('what the firmware does not offer yet', async (t) => {
  const relay = connect(t, await device(t));
  const calls = [
    relay.uploadHttpsCertificate('cert', 'key'),
    relay.httpsCertificate(),
    relay.resetHttpsCertificate(),
    relay.uploadMqttCertificate('cert', 'key', 'ca'),
    discover(),
  ];
  for (const call of calls) await rejectsWith(call, NotSupportedError, /doesn't offer this over the local network yet/);
});

test('a device that is not a relay', async (t) => {
  const sim = await device(t, { device: 'hanblue' });
  const relay = new SmartRelay(HOST, { port: sim.port, https: false });
  t.after(() => relay.close());
  await rejectsWith(relay.info(), DeviceError, /redirected/);
});
