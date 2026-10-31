'use strict';
// SmartRelay against the simulator: readings, modes, switching and its rules.

const assert = require('node:assert/strict');
const { performance } = require('node:perf_hooks');
const { test } = require('node:test');

const {
  ChannelError,
  CommandTimeoutError,
  DeviceError,
  RelayMode,
  RelayVariant,
  SmartRelay,
  TimetableModeError,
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
  const relay = new SmartRelay(HOST, { port: sim.port, https: false });
  relay.confirmIntervalMs = 50;
  relay.modeChangeGapMs = GAP * 1000;
  t.after(() => relay.close());
  return relay;
}

async function commands(sim) {
  return (await sim.state()).commands.map((command) => command.body);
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
  assert.deepEqual([info.serialNumber, info.variant, info.firmwareVersion], ['SIM00001', 'four_single_phase', '1.4.2']);
  assert.ok(info.clock instanceof Date);
  assert.equal(info.passcodeRequired, false);
  const reading = await relay.read();
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [true, true, false, false]);
  assert.deepEqual(new Set(reading.channels.map((c) => c.mode)), new Set([RelayMode.TIMETABLE]));
  assert.ok(reading.channels[1].activePower < 0); // the simulated inverter exports
  assert.equal(reading.neutralCurrent, null);
  assert.equal(reading.stale, false);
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

test('switching a channel on its timetable sends nothing', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  const error = await rejectsWith(relay.turnOn(3), TimetableModeError, /setMode\('manual'/);
  assert.deepEqual(error.channels, [3]);
  assert.deepEqual(await commands(sim), []);
});

test('manual mode, then a switch with the pause between', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL, 3);
  const started = performance.now();
  const reading = await relay.turnOn(3);
  assert.ok(performance.now() - started >= GAP * 900);
  assert.equal(reading.channels[2].relayOn, true);
  assert.equal(reading.channels[2].mode, 'manual');
  assert.equal(reading.channels[3].relayOn, false); // untouched
  const sent = (await sim.state()).commands;
  assert.deepEqual(sent.map((c) => c.body), [{ relayMode: [255, 255, 1, 255] }, { setRelay: [0, 0, 1, 0] }]);
  assert.ok(sent[1].at - sent[0].at >= GAP * 0.9);
});

test('a mixed switch, and no pause without a mode change', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode('manual');
  await relay.setMode('manual'); // already manual: nothing sent
  const reading = await relay.switch({ 1: false, 3: true });
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [false, true, true, false]);
  assert.deepEqual((await commands(sim)).slice(1), [{ setRelay: [0, 0, 1, 0] }, { resetRelay: [1, 0, 0, 0] }]);
  const before = (await sim.state()).now; // the simulator's clock, which also times its commands
  await relay.switch(new Map([[3, false]])); // long after the mode change, so the command goes out at once
  const sent = (await sim.state()).commands;
  assert.deepEqual(sent.at(-1).body, { resetRelay: [0, 0, 1, 0] });
  assert.ok(sent.at(-1).at - before < GAP / 2);
});

test('a relay that does not switch', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL, 2);
  await sim.control({ lock: [2] }); // like a channel held off by its protection
  const pattern = /Channel 2 didn't switch off within 0\.5 s/;
  const error = await rejectsWith(relay.turnOff(2, { timeoutSeconds: 0.5 }), CommandTimeoutError, pattern);
  assert.deepEqual(error.channels, [2]);
});

test('back to the timetable', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL, 1);
  await sim.control({ timetable: { 1: false } }); // the timetable now wants channel 1 off
  assert.equal((await relay.read()).channels[0].relayOn, true); // manual mode ignores it
  await relay.setMode(RelayMode.TIMETABLE, 1);
  await sleep(400);
  const reading = await relay.read();
  assert.equal(reading.channels[0].relayOn, false);
  assert.equal(reading.channels[0].mode, RelayMode.TIMETABLE);
});

test('a three-phase relay switches all its channels together', async (t) => {
  const sim = await device(t, { variant: 'three_phase' });
  const relay = connect(t, sim);
  assert.equal(await relay.variant(), RelayVariant.THREE_PHASE);
  for (const call of [() => relay.turnOn(1), () => relay.setMode('manual', 2), () => relay.switch({ 1: true })]) {
    await rejectsWith(call(), ChannelError, /three-phase/);
  }
  await relay.setMode(RelayMode.MANUAL);
  const reading = await relay.turnOff();
  assert.deepEqual(reading.channels.map((c) => c.relayOn), [false, false, false, false]);
  assert.notEqual(reading.neutralCurrent, null);
  assert.deepEqual(await commands(sim), [{ relayMode: [1, 1, 1, 1] }, { resetRelay: [1, 1, 1, 1] }]);
  await relay.turnOn([1, 2, 3, 4]); // all four, said out loud, is fine too
});

test('bad arguments', async (t) => {
  const relay = connect(t, await device(t));
  for (const channel of [0, 5, 1.5, true, '1', [1, 7]]) {
    await rejectsWith(relay.turnOn(channel), ChannelError);
  }
  await rejectsWith(relay.switch({ 1: 'on' }), TypeError, /true or false/);
  await rejectsWith(relay.switch({}), ChannelError);
  await rejectsWith(relay.switch({ 9: true }), ChannelError);
  await rejectsWith(relay.setMode('automatic', 1), TypeError);
  await rejectsWith(relay.turnOn(1, { timeoutSeconds: 0 }), RangeError);
});

test('a device that is not a relay', async (t) => {
  const sim = await simulate({ device: 'hanblue' });
  t.after(() => sim.stop());
  const relay = new SmartRelay(HOST, { port: sim.port, https: false });
  t.after(() => relay.close());
  await rejectsWith(relay.info(), DeviceError, /redirected/);
});
