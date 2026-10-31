'use strict';
// Shared test helpers: the repository's fixtures, and comparing results with them.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..', '..');

/** The cases of one file in the repository's fixtures/ folder. */
function fixtureCases(name) {
  return JSON.parse(fs.readFileSync(path.join(ROOT, 'fixtures', name), 'utf8')).cases;
}

function snake(key) {
  return key.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
}

/** A result as the fixtures write it: snake_case names, times as ISO 8601 text. */
function canonical(value) {
  if (value instanceof Date) return value.toISOString();
  if (Array.isArray(value)) return value.map(canonical);
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, v]) => [snake(key), canonical(v)]));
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
    assert.ok(actual !== null && typeof actual === 'object', `${where}: expected an object, got ${show(actual)}`);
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

module.exports = { ROOT, assertSame, canonical, fixtureCases };
