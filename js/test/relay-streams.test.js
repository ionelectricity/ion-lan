'use strict';
// SmartRelay.watch() and .events() against the simulator.

const assert = require('node:assert/strict');
const { performance } = require('node:perf_hooks');
const { test } = require('node:test');

const { DeviceConnectionError, RelayMode, SmartRelay } = require('../dist/index.js');
const { LOG_SIZE } = require('../dist/v1.js');
const { loggerOf } = require('../dist/polling.js');
const { HOST, simulate } = require('./sim');

const TICK = 0.05; // seconds: the polling interval in these tests, shortened from 3 s
const TIMEOUT = Symbol('timeout');

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function device(t, options = {}) {
  const sim = await simulate({ refresh: 0.1, applyDelay: 0.1, ...options });
  t.after(() => sim.stop());
  return sim;
}

/** A relay with short pauses, and the messages it logs. */
function connect(t, sim) {
  const messages = [];
  const logger = { warn: (m) => messages.push(m), info: (m) => messages.push(m) };
  const relay = new SmartRelay(HOST, { port: sim.port, https: false, logger });
  Object.assign(relay, { minIntervalSeconds: TICK, confirmIntervalMs: TICK * 1000, modeChangeGapMs: 100 });
  relay.recordRetryDelayMs = 10;
  t.after(() => relay.close());
  return { relay, messages };
}

/** A promise, or a rejection after `ms`. */
async function within(promise, ms = 3000) {
  let timer;
  const late = new Promise((resolve) => (timer = setTimeout(resolve, ms, TIMEOUT)));
  const result = await Promise.race([promise, late]);
  clearTimeout(timer);
  if (result === TIMEOUT) throw new Error(`nothing within ${ms} ms`);
  return result;
}

/** The next `count` items of a stream, or fewer if `ms` pass first. A timeout ends the stream. */
async function take(stream, count, ms = 3000) {
  const items = [];
  const deadline = performance.now() + ms;
  while (items.length < count) {
    let result;
    try {
      result = await within(stream.next(), Math.max(deadline - performance.now(), 0));
    } catch {
      await stream.return();
      break;
    }
    if (result.done) break;
    items.push(result.value);
  }
  return items;
}

async function until(condition, ms = 3000) {
  const deadline = performance.now() + ms;
  while (!(await condition())) {
    assert.ok(performance.now() < deadline, 'timed out');
    await sleep(10);
  }
}

const where = (events) => events.map((e) => [e.log, e.index]);

test('watch() yields each new reading once', async (t) => {
  const { relay } = connect(t, await device(t));
  const stream = relay.watch({ intervalSeconds: TICK }); // polls twice for every refresh of the simulated relay
  const readings = await take(stream, 3);
  await stream.return();
  const times = readings.map((r) => r.time.getTime());
  assert.equal(new Set(times).size, 3);
  assert.deepEqual(times, [...times].sort((a, b) => a - b));
});

test('watch() repeats stale readings', async (t) => {
  const sim = await device(t);
  await sim.control({ refresh: 1e9 }); // the measurements stop changing
  const { relay } = connect(t, sim);
  assert.equal((await take(relay.watch({ intervalSeconds: TICK }), 3, 500)).length, 1);
  await sim.control({ data_state: 'very_old' });
  const stream = relay.watch({ intervalSeconds: TICK });
  const stale = await take(stream, 3);
  await stream.return();
  assert.equal(stale.length, 3);
  assert.ok(stale.every((r) => r.stale));
});

test('watch() rides out an outage', async (t) => {
  const sim = await device(t);
  const { relay, messages } = connect(t, sim);
  await relay.variant(); // asked once, before the outage
  await sim.control({ drop: 2 }); // the next reading fails, and so does its retry
  const stream = relay.watch({ intervalSeconds: TICK });
  assert.equal((await take(stream, 1)).length, 1);
  await stream.return();
  assert.ok(messages.some((m) => m.includes("can't get readings") && m.includes('Trying again every 0.05 s')), messages);
  assert.ok(messages.some((m) => m.includes('getting readings again')), messages);
});

test('streams without retry reject', async (t) => {
  const sim = await device(t);
  const { relay } = connect(t, sim);
  await relay.variant();
  for (const stream of [relay.watch({ intervalSeconds: TICK, retry: false }), relay.events({ intervalSeconds: TICK, retry: false })]) {
    await sim.control({ drop: 2 });
    await assert.rejects(stream.next(), DeviceConnectionError);
  }
});

test('intervals and cursors are checked', () => {
  const relay = new SmartRelay('10.0.0.2');
  for (const intervalSeconds of [2.9, 0, -3, NaN, Infinity, true, '3']) {
    assert.throws(() => relay.watch({ intervalSeconds }), /at least 3 seconds/);
    assert.throws(() => relay.events({ intervalSeconds }), /at least 3 seconds/);
  }
  const bad = [[1], { system: 1 }, { system: 1, powerQuality: -1 }, { system: 1.5, powerQuality: 2 }, { system: true, powerQuality: 0 }, [1, 2], null, 'x'];
  for (const start of bad) assert.throws(() => relay.events({ start }), /start must be an EventCursor/);
  relay.events({ start: JSON.parse('{"system":5,"powerQuality":6}') }); // a cursor saved as JSON works
});

test('events() from now on', async (t) => {
  const sim = await device(t);
  const { relay } = connect(t, sim);
  await sim.control({ pq_event: { channel: 1, type: 'SWELL' } }); // earlier: not reported
  const stream = relay.events({ intervalSeconds: TICK });
  const first = stream.next();
  await until(async () => {
    const state = await sim.state();
    return state.max_in_flight > 0 && state.in_flight === 0; // the stream has counted the records
  });
  await sim.control({ pq_event: { channel: 2, type: 'DIP', duration: 80, value: 190.5 } });
  const { value: event } = await within(first);
  await stream.return();
  assert.equal(event.type, 'power_quality_event');
  assert.deepEqual([event.channel, event.kind, event.duration, event.voltage], [2, 'dip', 0.08, 190.5]);
  assert.deepEqual(event.cursor, { system: 2, powerQuality: 2 });
});

test('events() from both logs, in order, and resumable', async (t) => {
  const sim = await device(t);
  const { relay } = connect(t, sim);
  await relay.setMode(RelayMode.MANUAL, 3);
  await sim.control({ pq_event: { channel: 1, type: 'INTERRUPT', duration: 1500, value: 0 } });
  await sleep(20);
  await relay.turnOn(3);
  await sleep(20);
  await sim.control({ system_event: 'TIMECHANGED' });
  await sleep(20);
  await sim.control({ pq_event: { channel: 4, type: 'SWELL', value: 255 } });

  const stream = relay.events({ start: { system: 0, powerQuality: 0 }, intervalSeconds: TICK });
  const events = await take(stream, 6);
  await stream.return();
  const later = relay.events({ start: events[2].cursor, intervalSeconds: TICK }); // as after a restart
  const resumed = await take(later, 3);
  await later.return();

  assert.equal(events.length, 6);
  const times = events.map((e) => e.time.getTime());
  assert.deepEqual(times, [...times].sort((a, b) => a - b));
  const order = (a, b) => (a[0] === b[0] ? a[1] - b[1] : a[0] < b[0] ? -1 : 1);
  assert.deepEqual(where(events).sort(order), [
    ['power_quality', 0],
    ['power_quality', 1],
    ['system', 0],
    ['system', 1],
    ['system', 2],
    ['system', 3],
  ]);
  const change = events.find((e) => e.type === 'relay_changed');
  assert.deepEqual(change.changes, [{ channel: 3, on: true }]);
  assert.deepEqual([change.before, change.after], [[true, true, false, false], [true, true, true, false]]);
  const kinds = events.filter((e) => e.type === 'device_event').map((e) => e.kind);
  assert.deepEqual(kinds, ['power_up', 'clock_synchronized', 'clock_changed']);
  assert.deepEqual(events.at(-1).cursor, { system: 4, powerQuality: 2 });
  assert.deepEqual(where(resumed), where(events.slice(3)));
});

test('events() resume after an outage without repeats', async (t) => {
  const sim = await device(t);
  const { relay, messages } = connect(t, sim);
  const stream = relay.events({ start: { system: 0, powerQuality: 0 }, intervalSeconds: TICK });
  const events = await take(stream, 1); // the next record is already read ahead
  await sim.control({ drop: 2, system_event: 'TIMECHANGED' }); // the next poll fails
  events.push(...(await take(stream, 2)));
  await stream.return();
  assert.deepEqual(where(events), [['system', 0], ['system', 1], ['system', 2]]);
  assert.ok(messages.some((m) => m.includes("can't get events")), messages);
});

test('unreadable records are skipped', async (t) => {
  const sim = await device(t);
  await sim.control({ damage: [{ log: 'EVENTS', index: 1 }], system_event: 'TIMECHANGED' });
  const { relay, messages } = connect(t, sim);
  const stream = relay.events({ start: { system: 0, powerQuality: 0 }, intervalSeconds: TICK });
  const events = await take(stream, 2);
  await stream.return();
  assert.deepEqual(events.map((e) => e.index), [0, 2]);
  assert.deepEqual(events.at(-1).cursor, { system: 3, powerQuality: 0 });
  assert.ok(messages.some((m) => m.includes('skipped record 1 of the system event log')), messages);
});

test('overwritten records are reported', async (t) => {
  LOG_SIZE.EVEPQI = 4; // a small log, so it wraps around
  t.after(() => (LOG_SIZE.EVEPQI = 1024));
  const sim = await device(t);
  await sim.control({ log_sizes: { EVEPQI: 4 }, pq_burst: 10 });
  const { relay, messages } = connect(t, sim);
  const stream = relay.events({ start: { system: 2, powerQuality: 3 }, intervalSeconds: TICK });
  const events = await take(stream, 4);
  await stream.return();
  assert.deepEqual(events.map((e) => e.index), [6, 7, 8, 9]);
  assert.ok(messages.some((m) => m.includes('3 records of the power-quality log were overwritten')), messages);
});

test('a cursor from another relay starts over', async (t) => {
  const { relay, messages } = connect(t, await device(t));
  const stream = relay.events({ start: { system: 500, powerQuality: 0 }, intervalSeconds: TICK });
  const events = await take(stream, 2);
  await stream.return();
  assert.deepEqual(where(events), [['system', 0], ['system', 1]]);
  assert.ok(messages.some((m) => m.includes('fewer than the cursor expects (500)')), messages);
});

test('a log that does not answer is tried again, not skipped', async (t) => {
  const sim = await device(t);
  await sim.control({ unanswered: 4 }); // more failures than one poll's three tries
  const { relay, messages } = connect(t, sim);
  const stream = relay.events({ start: { system: 0, powerQuality: 0 }, intervalSeconds: TICK });
  const events = await take(stream, 2);
  await stream.return();
  assert.deepEqual(events.map((e) => e.index), [0, 1]); // nothing lost
  assert.ok(messages.some((m) => m.includes("can't get events") && m.includes("couldn't read record 0")), messages);
  assert.ok(!messages.some((m) => m.includes('skipped')), messages);
});

test('a stream stops at once, even while it waits for the next poll', async (t) => {
  const { relay } = connect(t, await device(t));
  relay.minIntervalSeconds = 3;
  const stream = relay.watch();
  assert.equal((await stream.next()).done, false);
  const pending = stream.next(); // waits 3 s for the next poll
  const started = performance.now();
  await stream.return();
  assert.deepEqual(await pending, { value: undefined, done: true });
  assert.ok(performance.now() - started < 500);
});

test('the logger', () => {
  const printed = [];
  const original = console.warn;
  console.warn = (message) => printed.push(message);
  try {
    loggerOf({}).warn('a warning');
    loggerOf({ logger: null }).warn('not shown');
  } finally {
    console.warn = original;
  }
  assert.deepEqual(printed, ['ion-lan: a warning']);
  assert.throws(() => new SmartRelay('10.0.0.2', { logger: {} }), /warn\(\)/);
});
