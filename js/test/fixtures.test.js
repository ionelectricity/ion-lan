'use strict';
// Decoding the shared fixtures in the repository's fixtures/ folder. The Python
// package decodes the same cases, so the two packages agree on every field.

const { test } = require('node:test');
const assert = require('node:assert/strict');

const decode = require('../dist/decode.js');
const { IonLanError, TimetableModeError, RelayMode } = require('../dist/index.js');
const { assertSame, canonical, fixtureCases } = require('./helpers.js');

for (const c of fixtureCases('relay-info.json')) {
  test(`relay info: ${c.name}`, () => {
    assertSame(canonical(decode.relayInfo(c.device_info, c.page_info)), c.expected);
  });
}

for (const c of fixtureCases('relay-readings.json')) {
  test(`relay reading: ${c.name}`, () => {
    assertSame(canonical(decode.relayReading(c.page, c.variant)), c.expected);
  });
}

for (const c of fixtureCases('relay-harmonics.json')) {
  test(`relay harmonics: ${c.name}`, () => {
    if (c.expected_error) {
      assert.throws(() => decode.relayHarmonics(c.page), (error) => error.name === c.expected_error);
      return;
    }
    assertSame(canonical(decode.relayHarmonics(c.page)), c.expected);
  });
}

for (const c of fixtureCases('relay-events.json')) {
  test(`relay event: ${c.name}`, () => {
    assertSame(canonical(decode.relayEvent(c.log, c.record)), c.expected);
  });
}

for (const c of fixtureCases('relay-errors.json')) {
  test(`answer: ${c.name}`, () => {
    if (c.error === null) {
      assert.deepEqual(decode.parseAnswer(c.status, c.body), JSON.parse(c.body));
      return;
    }
    assert.throws(
      () => decode.parseAnswer(c.status, c.body),
      (error) => error instanceof IonLanError && error.name === c.error,
    );
  });
}

for (const c of fixtureCases('hanblue-readings.json')) {
  test(`meter reading: ${c.name}`, () => {
    if (c.expected_error) {
      assert.throws(() => decode.meterReading(c.snapshot), (error) => error.name === c.expected_error);
      return;
    }
    assertSame(canonical(decode.meterReading(c.snapshot)), c.expected);
  });
}

for (const c of fixtureCases('hanblue-info.json')) {
  test(`HANblue info: ${c.name}`, () => {
    assertSame(canonical(decode.hanblueInfo(c.cloud_status)), c.expected);
  });
}

test('errors read like the Python package', () => {
  assert.match(new TimetableModeError([2]).message, /^Channel 2 follows the timetable/);
  assert.match(new TimetableModeError([1, 3]).message, /^Channels 1, 3 follow the timetable/);
  assert.deepEqual(new TimetableModeError([1, 3]).channels, [1, 3]);
  assert.equal(new TimetableModeError([1]).name, 'TimetableModeError');
  assert.equal(RelayMode.MANUAL, 'manual');
});

test('times out of range are device errors', () => {
  assert.throws(() => decode.fromMs(2 ** 64), (error) => error.name === 'DeviceError');
  assert.equal(decode.fromMs(1793383522765).toISOString(), '2026-10-30T18:05:22.765Z');
});
