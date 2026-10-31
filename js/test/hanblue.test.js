'use strict';
// HANblue against the simulator: readings, info and watch().

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { DeviceError, HANblue, NoDataError } = require('../dist/index.js');
const { sleep, take, watched, within } = require('./async');
const { HOST, simulate } = require('./sim');

const TICK = 0.05; // seconds: the polling interval in these tests, shortened from 10 s or more

async function meter(t, options = {}) {
  const sim = await simulate({ device: 'hanblue', ...options });
  t.after(() => sim.stop());
  return sim;
}

/** A HANblue client with a short minimum interval, and the messages it logs. */
function connect(t, sim) {
  const messages = [];
  const logger = { warn: (m) => messages.push(m), info: (m) => messages.push(m) };
  const hanblue = new HANblue(HOST, { port: sim.port, logger });
  hanblue.minIntervalSeconds = TICK;
  t.after(() => hanblue.close());
  return { hanblue, messages };
}

test('a reading and info', async (t) => {
  const { hanblue } = connect(t, await meter(t, { phases: 3 }));
  const reading = await hanblue.read();
  assert.deepEqual(reading.phases.map((p) => p.phase), [1, 2, 3]);
  assert.equal(reading.supplyOn, true);
  assert.ok(reading.time instanceof Date);
  assert.ok(reading.activePower > 0);
  assert.ok(reading.energyImported > 4_000_000); // Wh
  assert.deepEqual(reading.tariffs.map((tariff) => tariff.tariff), [1, 2, 3, 4, 5, 6]);
  const info = await hanblue.info();
  assert.deepEqual([info.deviceId, info.cloudConnected, info.readInterval], ['sim-hanblue-0001', true, 60]);
  assert.match(require('node:util').inspect(hanblue), /^HANblue\("http:\/\/127\.0\.0\.1:\d+"\)$/);
});

test('a single-phase meter', async (t) => {
  const { hanblue } = connect(t, await meter(t, { phases: 1 }));
  const reading = await hanblue.read();
  assert.deepEqual(reading.phases.map((p) => p.phase), [1]);
  assert.ok(reading.phases[0].voltage > 225 && reading.phases[0].voltage < 240);
});

test('no reading yet', async (t) => {
  const sim = await meter(t);
  await sim.control({ snapshot: {} }); // what the HANblue sends before its first meter read
  const { hanblue } = connect(t, sim);
  await assert.rejects(hanblue.read(), NoDataError);
});

test('watch() yields each meter reading once', async (t) => {
  const { hanblue } = connect(t, await meter(t, { refresh: 1 })); // the simulated meter's time moves in whole seconds
  const stream = hanblue.watch({ intervalSeconds: TICK });
  const readings = await take(stream, 2, 3500);
  await stream.return();
  assert.equal(readings.length, 2);
  assert.ok(readings[0].time < readings[1].time);
});

test('watch() waits for the first reading', async (t) => {
  const sim = await meter(t);
  await sim.control({ snapshot: {} });
  const { hanblue, messages } = connect(t, sim);
  const stream = hanblue.watch({ intervalSeconds: TICK });
  const [pending, settled] = watched(stream.next());
  await sleep(200);
  assert.equal(settled(), false);
  await sim.control({ snapshot: null }); // the HANblue reads the meter
  const { value: reading } = await within(pending);
  await stream.return();
  assert.notEqual(reading.activePower, null);
  assert.ok(messages.some((m) => m.includes("can't get meter readings") && m.includes('no meter reading yet')), messages);
  assert.ok(messages.some((m) => m.includes('getting meter readings again')), messages);
});

test('watch() without a meter clock compares values', async (t) => {
  const sim = await meter(t);
  await sim.control({ snapshot: { total: { activePower: 1000000 } } }); // a meter without a clock
  const { hanblue } = connect(t, sim);
  const stream = hanblue.watch({ intervalSeconds: TICK });
  const { value: first } = await within(stream.next());
  const [second, settled] = watched(stream.next());
  await sleep(300); // several polls of the same values
  assert.equal(settled(), false); // the same values again are not a new reading
  await sim.control({ snapshot: { total: { activePower: 2000000 } } });
  const { value: changed } = await within(second);
  await stream.return();
  assert.equal(first.time, null);
  assert.deepEqual([first.activePower, changed.activePower], [1000, 2000]);
});

test('watch() interval, and settings', () => {
  const hanblue = new HANblue('10.0.0.2');
  for (const intervalSeconds of [9.9, 0, NaN, true]) {
    assert.throws(() => hanblue.watch({ intervalSeconds }), /at least 10 seconds/);
  }
  hanblue.watch({ intervalSeconds: 10 });
  assert.equal(hanblue.url, 'http://10.0.0.2:80');
  assert.equal(new HANblue('10.0.0.2:8081').url, 'http://10.0.0.2:8081');
  assert.throws(() => new HANblue('https://10.0.0.2'), /plain HTTP only/);
});

test('the wrong kind of device', async (t) => {
  const relay = await simulate();
  t.after(() => relay.stop());
  const hanblue = new HANblue(HOST, { port: relay.port });
  t.after(() => hanblue.close());
  await assert.rejects(hanblue.read(), (error) => error instanceof DeviceError && /doesn't support/.test(error.message));
});
