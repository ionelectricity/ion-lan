'use strict';
// The programs in examples/ run against the simulator, so they keep working as the library changes.
// Each runs in its own process, as a user would run it.

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');

const { simulate } = require('./sim');

const EXAMPLES = path.join(__dirname, '..', 'examples');

/** Run an example; resolves to its exit code and output. */
function run(name, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [path.join(EXAMPLES, `${name}.js`), ...args], { stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    child.stdout.setEncoding('utf8').on('data', (chunk) => (stdout += chunk));
    child.stderr.setEncoding('utf8').on('data', (chunk) => (stderr += chunk));
    const timer = setTimeout(() => child.kill('SIGKILL'), 20000);
    child.on('error', reject);
    child.on('close', (code) => {
      clearTimeout(timer);
      resolve({ code, stdout, stderr });
    });
  });
}

async function device(t, options) {
  const sim = await simulate(options);
  t.after(() => sim.stop());
  return sim;
}

const address = (sim) => `127.0.0.1:${sim.port}`;

test('read-relay', async (t) => {
  const sim = await device(t, { variant: 'three_phase' });
  const { code, stdout, stderr } = await run('read-relay', [address(sim)]);
  assert.equal(code, 0, stderr);
  assert.ok(stdout.includes('Relay SIM00001 (three_phase, firmware 1.4.2)'), stdout);
  assert.equal(stdout.split(' on ').length - 1, 4, stdout);
  assert.ok(stdout.includes('Neutral current'), stdout);
});

test('switch-channel', async (t) => {
  // A real relay's pauses: 3 s after the mode change, then readings every second until it moves.
  const sim = await device(t, { applyDelay: 0.05, refresh: 0.05 });
  const { code, stdout, stderr } = await run('switch-channel', [address(sim), '3', 'on', '--back-to-timetable']);
  assert.equal(code, 0, stderr);
  assert.deepEqual(stdout.trim().split('\n'), ['Channel 3 is on.', 'Channel 3 follows its timetable again.']);
  assert.deepEqual((await sim.state()).modes, [0, 0, 0, 0]);
});

test('log-events resumes where it stopped', async (t) => {
  const sim = await device(t);
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'ion-lan-example-'));
  t.after(() => fs.rmSync(folder, { recursive: true, force: true }));
  const cursor = path.join(folder, 'cursor.json');
  const first = await run('log-events', [address(sim), '--from-oldest', '--count', '1', '--cursor', cursor]);
  assert.equal(first.code, 0, first.stderr);
  assert.ok(first.stdout.includes('power up'), first.stdout);
  assert.deepEqual(JSON.parse(fs.readFileSync(cursor, 'utf8')), { system: 1, powerQuality: 0 });
  const second = await run('log-events', [address(sim), '--count', '1', '--cursor', cursor]); // resumes
  assert.equal(second.code, 0, second.stderr);
  assert.ok(second.stdout.includes('clock synchronized'), second.stdout);
});

test('watch-hanblue', async (t) => {
  const sim = await device(t, { device: 'hanblue', phases: 3 });
  const { code, stdout, stderr } = await run('watch-hanblue', [address(sim), '--count', '1']);
  assert.equal(code, 0, stderr);
  const lines = stdout.trim().split('\n');
  assert.equal(lines[0], 'The HANblue reads the meter every 60 s.');
  assert.ok(lines[1].includes(' W  imported ') && lines[1].includes('L3 '), lines[1]);
});

test('errors are reported, not thrown', async () => {
  const { code, stdout } = await run('read-relay', ['127.0.0.1:1']);
  assert.equal(code, 1);
  assert.ok(stdout.startsWith('Error: '), stdout);
  assert.equal((await run('read-relay', [])).code, 2); // usage
});
