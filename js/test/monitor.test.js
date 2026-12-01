'use strict';
// monitor(): the clients' streams as an EventEmitter.

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { once } = require('node:events');
const { test } = require('node:test');

const { AuthenticationError, HANblue, RelayMode, SmartRelay } = require('../dist/index.js');
const { sleep, until, within } = require('./async');
const { HOST, freePort, simulate } = require('./sim');

const TICK = 0.05; // seconds: the polling interval in these tests, shortened from 3 s
const AFTER_BOOT = { system: 2, powerQuality: 0 }; // a simulated relay starts with two system records

async function device(t, options = {}) {
  const sim = await simulate({ refresh: 0.1, applyDelay: 0.1, ...options });
  t.after(() => sim.stop());
  return sim;
}

function connect(t, sim, options = {}) {
  const relay = new SmartRelay(HOST, { port: sim.port, https: false, logger: null, ...options });
  Object.assign(relay, { minIntervalSeconds: TICK, confirmIntervalMs: TICK * 1000, modeChangeGapMs: 100 });
  t.after(() => relay.close());
  return relay;
}

/** Everything a monitor emits, by event name. */
function record(monitor, names) {
  const seen = Object.fromEntries(names.map((name) => [name, []]));
  for (const name of names) monitor.on(name, (value) => seen[name].push(value));
  return seen;
}

const counts = (seen) => Object.values(seen).map((list) => list.length);

test('a relay monitor emits readings, events and relay changes until it stops', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  const monitor = relay.monitor({ intervalSeconds: TICK, start: AFTER_BOOT });
  const seen = record(monitor, ['reading', 'event', 'relayChanged', 'error']);
  await until(() => seen.reading.length >= 2);
  await relay.setMode(RelayMode.MANUAL_OVERRIDE, 3);
  await relay.turnOn(3);
  await sim.control({ pq_event: { channel: 2, type: 'DIP' } });
  await until(() => seen.event.length >= 2);
  await within(monitor.stop());
  const before = counts(seen);
  await sleep(200);
  assert.deepEqual(counts(seen), before); // nothing after stop()
  assert.deepEqual(seen.event.map((e) => e.type).sort(), ['power_quality_event', 'relay_changed']);
  assert.equal(seen.relayChanged.length, 1);
  assert.deepEqual(seen.relayChanged[0].changes, [{ channel: 3, on: true }]);
  assert.deepEqual(seen.error, []);
  const times = seen.reading.map((r) => r.time.getTime());
  assert.equal(new Set(times).size, times.length); // each reading once
});

test('a monitor of readings only, or events only', async (t) => {
  const sim = await device(t);
  const relay = connect(t, sim);
  const readings = relay.monitor({ intervalSeconds: TICK, events: false });
  const [reading] = await within(once(readings, 'reading'));
  assert.ok(reading.time instanceof Date);
  await within(readings.stop());
  const events = relay.monitor({ intervalSeconds: TICK, readings: false, start: { system: 0, powerQuality: 0 } });
  const seen = record(events, ['reading', 'event']);
  await until(() => seen.event.length >= 2);
  await within(events.stop());
  assert.deepEqual(seen.event.map((e) => e.kind), ['power_up', 'clock_synchronized']);
  assert.deepEqual(seen.reading, []);
});

test('monitor() checks its options', () => {
  const relay = new SmartRelay('10.0.0.2');
  assert.throws(() => relay.monitor({ readings: false, events: false }), /readings, events or both/);
  assert.throws(() => relay.monitor({ intervalSeconds: 1 }), /at least 3 seconds/);
  assert.throws(() => relay.monitor({ start: { system: -1, powerQuality: 0 } }), /start must be an EventCursor/);
  assert.throws(() => new HANblue('10.0.0.3').monitor({ intervalSeconds: 5 }), /at least 10 seconds/);
});

test('an error that waiting will not fix stops the monitor, and is emitted once', async (t) => {
  const sim = await device(t, { passcode: '01234567' });
  const relay = connect(t, sim, { passcode: '76543210' });
  const monitor = relay.monitor({ intervalSeconds: TICK });
  const seen = record(monitor, ['reading', 'event', 'error']);
  await until(() => seen.error.length > 0);
  await within(monitor.stop());
  await sleep(100);
  assert.equal(seen.error.length, 1); // both polls failed, but the monitor stopped at the first
  assert.ok(seen.error[0] instanceof AuthenticationError);
  assert.deepEqual([seen.reading.length, seen.event.length], [0, 0]);
});

test('a listener that throws stops the monitor, and its error comes back as error', async (t) => {
  const relay = connect(t, await device(t));
  const monitor = relay.monitor({ intervalSeconds: TICK, events: false });
  monitor.on('reading', () => {
    throw new Error('a bug in the listener');
  });
  const [error] = await within(once(monitor, 'error'));
  assert.equal(error.message, 'a bug in the listener');
  await within(monitor.stop());
});

test('an error nobody listens for ends the process, as with any EventEmitter', async () => {
  const port = await freePort();
  const script = `
    const { SmartRelay } = require(${JSON.stringify(require.resolve('../dist/index.js'))});
    const relay = new SmartRelay('127.0.0.1', { port: ${port}, https: false, logger: null });
    relay.monitor({ retry: false, events: false });
    setTimeout(() => console.log('still running'), 5000);
  `;
  const child = spawnSync(process.execPath, ['-e', script], { encoding: 'utf8', timeout: 15000 });
  assert.notEqual(child.status, 0);
  assert.match(child.stderr, /refused the connection/);
  assert.doesNotMatch(child.stdout, /still running/);
});

test('a HANblue monitor emits meter readings', async (t) => {
  const sim = await simulate({ device: 'hanblue', refresh: 1 });
  t.after(() => sim.stop());
  const hanblue = new HANblue(HOST, { port: sim.port, logger: null });
  hanblue.minIntervalSeconds = TICK;
  t.after(() => hanblue.close());
  const monitor = hanblue.monitor({ intervalSeconds: TICK });
  const [reading] = await within(once(monitor, 'reading'));
  assert.ok(reading.activePower > 0);
  await within(monitor.stop());
});
