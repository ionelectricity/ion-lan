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
  const sim = await device(t, { groups: [1, 1, 1, 2] });
  await sim.control({ fault: { 2: 'overvoltage' } });
  const { code, stdout, stderr } = await run('read-relay', [address(sim)]);
  assert.equal(code, 0, stderr);
  assert.ok(stdout.includes('Relay SIM00001 (firmware 2.3.0, measuring chip 1.4.2)'), stdout);
  assert.ok(stdout.includes('Group 1: channels 1, 2, 3, on, schedule'), stdout);
  assert.ok(stdout.includes('Group 2: channel 4, off, fault (overvoltage) [locked]'), stdout);
  assert.equal(stdout.split(' on ').length - 1, 3, stdout);
});

test('switch-group', async (t) => {
  // A real relay's pauses: 3 s after the mode change, then checks every second until it moves.
  const sim = await device(t, { groups: [1, 2, 2, 3], applyDelay: 0.05, refresh: 0.05 });
  const { code, stdout, stderr } = await run('switch-group', [address(sim), '2', 'off', '--back-to-schedule']);
  assert.equal(code, 0, stderr);
  assert.deepEqual(stdout.trim().split('\n'), [
    'Group 2 (channels 2, 3) is in schedule.',
    'Group 2 is off.',
    'Group 2 follows its schedule again.',
  ]);
  assert.deepEqual((await sim.state()).modes, { group_1: 'schedule', group_2: 'schedule', group_3: 'schedule' });
});

test('switch-group leaves a locked group alone', async (t) => {
  const sim = await device(t, { applyDelay: 0.05, refresh: 0.05 });
  await sim.control({ local_control: { 1: false } });
  const locked = await run('switch-group', [address(sim), '1', 'on']);
  assert.equal(locked.code, 1, locked.stderr);
  assert.ok(locked.stdout.includes('It is locked.'), locked.stdout);
  const released = await run('switch-group', [address(sim), '1', 'on', '--release']);
  assert.equal(released.code, 0, released.stderr);
  assert.equal(released.stdout.trim().split('\n').at(-1), 'Group 1 is on.');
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
