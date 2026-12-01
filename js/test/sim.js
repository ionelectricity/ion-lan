'use strict';
// Starts the repository's Python simulator (simulator/ion_sim.py) as a child process, for the
// tests. It needs python3, and openssl for the HTTPS tests. PYTHON picks another interpreter.

const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const https = require('node:https');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');

const { ROOT } = require('./helpers');

const PYTHON = process.env.PYTHON || 'python3';
const HOST = '127.0.0.1';
const running = new Set();
process.on('exit', () => {
  for (const child of running) child.kill('SIGKILL');
});

let certDir = null;

/** Paths of the test certificates (made once per test file): ca, server, client and stranger. */
function certs() {
  if (certDir === null) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ion-lan-certs-'));
    const made = spawnSync(PYTHON, [path.join(ROOT, 'simulator', 'make_certs.py'), dir], { encoding: 'utf8' });
    if (made.status !== 0) throw new Error(`make_certs.py failed: ${made.stderr || made.error}`);
    process.on('exit', () => fs.rmSync(dir, { recursive: true, force: true }));
    certDir = dir;
  }
  const file = (name) => path.join(certDir, name);
  return {
    ca: file('ca.pem'),
    server: file('server.pem'),
    serverKey: file('server.key'),
    client: file('client.pem'),
    clientKey: file('client.key'),
    stranger: file('stranger.pem'),
    strangerKey: file('stranger.key'),
  };
}

/** A local port nothing listens on. */
function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.on('error', reject);
    server.listen(0, HOST, () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

/** One request to the simulator's own test routes, on a fresh connection. */
function call(sim, method, route, body) {
  const data = body === undefined ? null : Buffer.from(JSON.stringify(body));
  const options = { host: HOST, port: sim.port, method, path: route, agent: false, headers: {} };
  if (data !== null) options.headers = { 'Content-Type': 'application/json', 'Content-Length': data.length };
  if (sim.secure) {
    options.rejectUnauthorized = false;
    if (sim.mtls) Object.assign(options, { cert: fs.readFileSync(certs().client), key: fs.readFileSync(certs().clientKey) });
  }
  return new Promise((resolve, reject) => {
    const request = (sim.secure ? https : http).request(options, (response) => {
      let text = '';
      response.setEncoding('utf8');
      response.on('data', (chunk) => (text += chunk));
      response.on('end', () => resolve(JSON.parse(text)));
    });
    request.on('error', reject);
    request.end(data ?? undefined);
  });
}

/**
 * Start a simulated device and wait until it listens. Options: device ("relay" or "hanblue"),
 * groups (the group of each channel, such as [1, 1, 1, 2]), timetableOverrides, notReady
 * (seconds of 503 answers), passcode, phases, refresh, applyDelay (seconds), tls (HTTPS), mtls (HTTPS that
 * requires a client certificate), tls13. The result has url, port, control(actions), state()
 * and stop().
 */
async function simulate(options = {}) {
  const args = [path.join(ROOT, 'simulator', 'ion_sim.py'), options.device ?? 'relay'];
  if (options.groups) args.push('--groups', options.groups.join(','));
  if (options.timetableOverrides) args.push('--timetable-overrides');
  if (options.notReady !== undefined) args.push('--not-ready', String(options.notReady));
  if (options.passcode) args.push('--passcode', options.passcode);
  if (options.phases) args.push('--phases', String(options.phases));
  if (options.refresh !== undefined) args.push('--refresh', String(options.refresh));
  if (options.applyDelay !== undefined) args.push('--apply-delay', String(options.applyDelay));
  const secure = Boolean(options.tls || options.mtls);
  if (secure) args.push('--cert', certs().server, '--key', certs().serverKey);
  if (options.mtls) args.push('--client-ca', certs().ca);
  if (options.tls13) args.push('--tls13');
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
    child.on('exit', (code) => reject(new Error(`The simulator exited with ${code}: ${errors}`)));
  });
  const sim = {
    url: ready.url,
    port: ready.port,
    secure,
    mtls: Boolean(options.mtls),
    control: (actions) => call(sim, 'POST', '/__sim/control', actions),
    state: () => call(sim, 'GET', '/__sim/state'),
    stop: () =>
      new Promise((resolve) => {
        if (child.exitCode !== null || child.signalCode !== null) return resolve();
        child.once('exit', () => resolve());
        child.kill('SIGTERM');
      }).finally(() => running.delete(child)),
  };
  return sim;
}

module.exports = { HOST, certs, freePort, simulate };
