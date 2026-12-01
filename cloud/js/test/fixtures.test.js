'use strict';
// Decoding the shared cases in cloud/fixtures/api-*.json. The Python package decodes the
// same cases, so the two packages agree on every field, unit and edge case.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { after, before, test } = require('node:test');

const { decodeMeterReading, decodeRelayEvents, decodeRelayGroups, decodeRelayReading } = require('..');
const { parseTime } = require('../dist/decode');
const { CLOUD, startFake } = require('./fake');

const FIXTURES = path.join(CLOUD, 'fixtures');
const RAW_KEYS = new Set(['raw', 'config', 'last_upload']); // JSON kept as the API sent it

function cases(name) {
  return JSON.parse(fs.readFileSync(path.join(FIXTURES, name), 'utf8')).cases;
}

function snake(key) {
  return key.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
}

/** A result as the fixtures write it: snake_case names (but not inside raw values), times as ISO text. */
function canonical(value) {
  if (value instanceof Date) return value.toISOString();
  if (Array.isArray(value)) return value.map(canonical);
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value).map(([key, v]) => [snake(key), RAW_KEYS.has(snake(key)) ? v : canonical(v)]),
    );
  }
  return value;
}

/** A canonical result against a fixture: the same keys, the same values, numbers within 1e-9. */
function assertSame(actual, expected, where = 'result') {
  const show = (v) => JSON.stringify(v);
  if (Array.isArray(expected)) {
    assert.ok(Array.isArray(actual), `${where}: expected a list, got ${show(actual)}`);
    assert.equal(actual.length, expected.length, `${where}: ${actual.length} items, expected ${expected.length}`);
    expected.forEach((item, i) => assertSame(actual[i], item, `${where}[${i}]`));
  } else if (expected !== null && typeof expected === 'object') {
    assert.ok(actual !== null && typeof actual === 'object' && !Array.isArray(actual), `${where}: expected an object, got ${show(actual)}`);
    const extra = Object.keys(actual).filter((k) => !(k in expected)).sort();
    const missing = Object.keys(expected).filter((k) => !(k in actual)).sort();
    assert.ok(extra.length === 0 && missing.length === 0, `${where}: unexpected keys ${extra}, missing keys ${missing}`);
    for (const [key, value] of Object.entries(expected)) assertSame(actual[key], value, `${where}.${key}`);
  } else if (typeof expected === 'number') {
    const close = typeof actual === 'number' && Math.abs(actual - expected) <= Math.max(1e-9, Math.abs(expected) * 1e-12);
    assert.ok(close, `${where}: ${show(actual)}, expected ${expected}`);
  } else {
    assert.equal(actual, expected, `${where}: ${show(actual)}, expected ${show(expected)}`);
  }
}

let fake;
before(async () => {
  fake = await startFake();
});
after(() => fake.stop());

for (const c of cases('api-relay-telemetry.json')) {
  test(`relay telemetry: ${c.name}`, () => assertSame(canonical(decodeRelayReading(c.item)), c.expected));
}

for (const c of cases('api-hanblue-telemetry.json')) {
  test(`HANblue telemetry: ${c.name}`, () => assertSame(canonical(decodeMeterReading(c.item)), c.expected));
}

for (const c of cases('api-relay-events.json')) {
  test(`relay events: ${c.name}`, async () => {
    let item = c.item;
    if (c.source) {
      const row = JSON.parse(fs.readFileSync(path.join(FIXTURES, c.source), 'utf8'));
      item = await fake.map('smart-relay', 'events', { ...row, id: c.id }); // API v4's rewriting, in the fake
    }
    assertSame(canonical(decodeRelayEvents(item)), c.expected);
  });
}

for (const c of cases('api-relay-groups.json')) {
  test(`relay groups: ${c.name}`, () => assertSame(canonical(decodeRelayGroups(c.reported, 'HB4-59D9D8')), c.expected));
}

test('times as API v4 and the devices write them', () => {
  const cases = [
    ['2024-06-21T20:00:00+00:00', '2024-06-21T20:00:00.000Z'],
    ['2024-06-21T20:00:00.123000+00:00', '2024-06-21T20:00:00.123Z'],
    ['2024-06-21T20:00:00.1239+00:00', '2024-06-21T20:00:00.123Z'],
    ['2024-06-21T22:00:00+02:00', '2024-06-21T20:00:00.000Z'],
    ['2024-06-21T20:00:00Z', '2024-06-21T20:00:00.000Z'],
    ['2024-06-21T20:00:00', '2024-06-21T20:00:00.000Z'],
    [1719000000, '2024-06-21T20:00:00.000Z'],
    [1719000000123, '2024-06-21T20:00:00.123Z'],
    [1719000000.0005, '2024-06-21T20:00:00.001Z'],
  ];
  for (const [input, expected] of cases) assert.equal(parseTime(input)?.toISOString(), expected, String(input));
  for (const input of ['', 'yesterday', '2024-13-01T00:00:00Z', '2024-02-30T00:00:00Z', null, true, [1]]) {
    assert.equal(parseTime(input), null, String(input));
  }
});
