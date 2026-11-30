'use strict';
// Decoding the shared fixtures in the repository's fixtures/ folder. The Python
// package decodes the same cases, so the two packages agree on every field.

const { test } = require('node:test');
const assert = require('node:assert/strict');

const decode = require('../dist/decode.js');
const {
  CommandTimeoutError,
  DeviceBusyError,
  DeviceNotReadyError,
  GroupError,
  IonLanError,
  NotSupportedError,
  RelayLockedError,
  RelayMode,
  RelayModeError,
} = require('../dist/index.js');
const { assertSame, canonical, fixtureCases } = require('./helpers.js');

for (const c of fixtureCases('relay-info.json')) {
  test(`relay info: ${c.name}`, () => {
    assertSame(canonical(decode.relayInfo(c.device_info, c.page_info)), c.expected);
  });
}

for (const c of fixtureCases('relay-readings.json')) {
  test(`relay reading: ${c.name}`, () => {
    const read = () => decode.relayReading(c.page, decode.groupMap(c.groups), c.relays, c.modes);
    if (c.expected_error) {
      assert.throws(read, (error) => error.name === c.expected_error);
      return;
    }
    const reading = read();
    assertSame(canonical(reading), c.expected);
    const groups = decode.relayGroups(decode.groupMap(c.groups), c.relays, c.modes);
    assert.deepEqual(canonical(groups), canonical(reading.groups));
    assert.equal(reading.channel(1), reading.channels[0]);
    assert.equal(reading.group(reading.groups[0].group), reading.groups[0]);
    assert.deepEqual(Object.keys(reading), ['time', 'stale', 'channels', 'groups', 'activePower', 'energyImported', 'energyExported']);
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

test('errors and modes as in the Python package', () => {
  const locked = new RelayLockedError('held', [2, 3]);
  assert.ok(locked instanceof RelayModeError && locked instanceof IonLanError);
  assert.deepEqual([locked.name, locked.message, locked.groups], ['RelayLockedError', 'held', [2, 3]]);
  assert.deepEqual(new CommandTimeoutError('late', [4]).groups, [4]);
  assert.ok(new DeviceNotReadyError('starting') instanceof DeviceBusyError);
  assert.ok(new NotSupportedError('not yet') instanceof IonLanError);
  assert.equal(new GroupError('no').name, 'GroupError');
  assert.equal(RelayMode.MANUAL_OVERRIDE, 'manual_override');
  assert.deepEqual(RelayMode.COMMANDABLE, ['schedule', 'manual_override', 'managed']);
  assert.ok(Object.isFrozen(RelayMode) && Object.isFrozen(RelayMode.COMMANDABLE));
  assert.deepEqual(decode.parseMode('managed_energycredit'), ['managed', 'energycredit']);
  assert.deepEqual(decode.parseMode('fault'), ['fault', null]);
  assert.deepEqual(decode.parseMode('fault_'), ['unknown', null]);
  assert.deepEqual(decode.parseMode('unlock'), ['unknown', null]); // the firmware's old name
});

test('a reading looks groups and channels up', () => {
  const c = fixtureCases('relay-readings.json')[1]; // channels 1 to 3 in group 1, channel 4 in group 2
  const reading = decode.relayReading(c.page, decode.groupMap(c.groups), c.relays, c.modes);
  assert.deepEqual(reading.group(1).channels, [1, 2, 3]);
  assert.throws(() => reading.group(3), (error) => error instanceof GroupError && /Group 3 has no channels/.test(error.message));
  for (const bad of [0, 5, true, '1']) {
    assert.throws(() => reading.group(bad), GroupError);
    assert.throws(() => reading.channel(bad), (error) => error.name === 'ChannelError');
  }
  assert.equal(JSON.parse(JSON.stringify(reading)).groups[1].locked, true);
});

test('regroups are noticed', () => {
  const relays = { desired: { group_1: null, group_2: null }, reported: { group_1: true, group_2: false } };
  const schedule = { reported: 'schedule', desired: null };
  const modes = { group_1: schedule, group_2: schedule };
  assert.equal(decode.answersAgree([1, 1, 2, 2], relays, modes), true);
  assert.equal(decode.answersAgree([1, 2, 3, 4], relays, modes), false);
  assert.equal(decode.answersAgree([1, 1, 2, 2], relays, { group_1: schedule }), false);
});

test('times out of range are device errors', () => {
  assert.throws(() => decode.fromMs(2 ** 64), (error) => error.name === 'DeviceError');
  assert.equal(decode.fromMs(1793383522765).toISOString(), '2026-10-30T18:05:22.765Z');
});
