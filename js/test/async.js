'use strict';
// Helpers for tests of streams and other things that take time.

const assert = require('node:assert/strict');
const { performance } = require('node:perf_hooks');

const TIMEOUT = Symbol('timeout');

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** A promise's value, or an error after `ms`. */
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
    } catch (error) {
      if (!/^nothing within/.test(error.message)) throw error;
      await stream.return();
      break;
    }
    if (result.done) break;
    items.push(result.value);
  }
  return items;
}

/** Wait until `condition()` (which may be async) is true. */
async function until(condition, ms = 3000) {
  const deadline = performance.now() + ms;
  while (!(await condition())) {
    assert.ok(performance.now() < deadline, 'timed out');
    await sleep(10);
  }
}

/** A promise, and a function that tells whether it has settled yet. */
function watched(promise) {
  let done = false;
  promise.then(
    () => (done = true),
    () => (done = true),
  );
  return [promise, () => done];
}

module.exports = { sleep, take, until, watched, within };
