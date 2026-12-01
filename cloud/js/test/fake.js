'use strict';
// Starts the fake cloud (cloud/simulator/fake_cloud.py) as a child process, for the tests.
// It needs python3; PYTHON picks another interpreter.

const { spawn } = require('node:child_process');
const path = require('node:path');

const CLOUD = path.resolve(__dirname, '..', '..');
const PYTHON = process.env.PYTHON || 'python3';
const running = new Set();
process.on('exit', () => {
  for (const child of running) child.kill('SIGKILL');
});

async function call(base, method, route, body) {
  const response = await fetch(`${base}${route}`, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${method} ${route}: ${response.status} ${await response.text()}`);
  return response.json();
}

/**
 * Start the fake cloud and wait until it listens. Its simulated relay acts on commands
 * after `applyDelay` seconds (0.05 by default). The result has url, baseUrl, issuer,
 * control(actions), state(), requests(), oauth(), map(type, kind, row) and stop().
 */
async function startFake(options = {}) {
  const args = [path.join(CLOUD, 'simulator', 'fake_cloud.py'), '--port', '0', '--apply-delay', String(options.applyDelay ?? 0.05)];
  const child = spawn(PYTHON, args, { stdio: ['ignore', 'pipe', 'pipe'] });
  running.add(child);
  const ready = await new Promise((resolve, reject) => {
    let out = '';
    let errors = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      out += chunk;
      if (out.includes('\n')) resolve(JSON.parse(out.slice(0, out.indexOf('\n'))));
    });
    child.stderr.on('data', (chunk) => (errors += chunk));
    child.on('error', reject);
    child.on('exit', (code) => reject(new Error(`The fake cloud exited with ${code}: ${errors}`)));
  });
  const url = ready.url;
  return {
    url,
    port: ready.port,
    baseUrl: ready.base_url,
    issuer: ready.issuer,
    control: (actions) => call(url, 'POST', '/__fake/control', actions),
    state: () => call(url, 'GET', '/__fake/state'),
    requests: () => call(url, 'GET', '/__fake/requests'),
    oauth: () => call(url, 'GET', '/__fake/oauth'),
    map: (type, kind, row) => call(url, 'POST', '/__fake/map', { type, kind, row }),
    stop: () =>
      new Promise((resolve) => {
        if (child.exitCode !== null || child.signalCode !== null) return resolve();
        child.once('exit', () => resolve());
        child.kill('SIGTERM');
      }).finally(() => running.delete(child)),
  };
}

const RELAY = 'HB4-59D9D8'; // user-1's relay in the fake
const OTHER_RELAY = 'HB4-000002'; // user-2's relay
const UNASSIGNED_RELAY = 'HB4-000003'; // in no site
const CENTRAL = 'A0B1C2D3E4F5'; // user-1's HANblue Central
const TOKEN = 'token-user-1'; // a token the fake always accepts for user-1

/** A stand-in for the user's browser: it opens the sign-in page, which the fake answers
 * with a redirect at once, and follows the redirect to the program's local server. */
function browser(tamper = (location) => location) {
  return async (url) => {
    const page = await fetch(url, { redirect: 'manual' });
    if (page.status !== 302) throw new Error(`sign-in page: ${page.status} ${await page.text()}`);
    await (await fetch(tamper(page.headers.get('location')))).text();
  };
}

module.exports = { CENTRAL, CLOUD, OTHER_RELAY, RELAY, TOKEN, UNASSIGNED_RELAY, browser, startFake };
