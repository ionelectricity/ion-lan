'use strict';
// The transport against the simulator: HTTP, HTTPS, mTLS, passcodes, retries and failures.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const { test } = require('node:test');

const {
  AuthenticationError,
  DeviceBusyError,
  DeviceConnectionError,
  IonLanError,
  TLSError,
} = require('../dist/index.js');
const { Transport, classify, splitAddress } = require('../dist/transport.js');
const { HOST, certs, freePort, simulate } = require('./sim');

const PAGE_INFO = ['POST', '/api/readInfo', { page: 'pageInfo' }];
const INFO = ['GET', '/api/deviceInfo'];

/** A simulated device that stops when the test ends. */
async function device(t, options) {
  const sim = await simulate(options);
  t.after(() => sim.stop());
  return sim;
}

/** A transport that closes its connection when the test ends. */
function connect(t, address, options) {
  const transport = new Transport(address, options);
  t.after(() => transport.close());
  return transport;
}

async function rejectsWith(promise, ErrorClass, pattern) {
  await assert.rejects(promise, (error) => {
    assert.ok(error instanceof ErrorClass, `expected a ${ErrorClass.name}, got ${error?.name}: ${error?.message}`);
    if (pattern) assert.match(error.message, pattern);
    return true;
  });
}

test('plain HTTP', async (t) => {
  const sim = await device(t);
  const transport = connect(t, HOST, { port: sim.port, https: false });
  assert.equal((await transport.request(...INFO)).fwVersion, '2.3.0');
  assert.equal(transport.url, `http://${HOST}:${sim.port}`);
});

test('finds plain HTTP', async (t) => {
  const sim = await device(t);
  const transport = connect(t, HOST, { port: sim.port });
  assert.equal(transport.scheme, null);
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
  assert.deepEqual([transport.scheme, transport.port], ['http', sim.port]);
});

test('finds HTTPS; the CA as a path, PEM text or a Buffer', async (t) => {
  const sim = await device(t, { tls: true });
  const transport = connect(t, HOST, { port: sim.port, caCert: certs().ca });
  assert.equal((await transport.request(...INFO)).authEnabled, false);
  assert.equal(transport.scheme, 'https');
  for (const caCert of [fs.readFileSync(certs().ca, 'utf8'), fs.readFileSync(certs().ca)]) {
    const again = connect(t, `https://${HOST}:${sim.port}`, { caCert });
    assert.ok('serial_number' in (await again.request(...PAGE_INFO)));
  }
});

test('an untrusted certificate is an error, not a reason to fall back to HTTP', async (t) => {
  const sim = await device(t, { tls: true });
  for (const https of [undefined, true]) {
    const transport = connect(t, HOST, { port: sim.port, https });
    await rejectsWith(transport.request(...INFO), TLSError, /caCert/);
    assert.notEqual(transport.scheme, 'http');
  }
});

test('verification can be turned off', async (t) => {
  const sim = await device(t, { tls: true });
  const transport = connect(t, HOST, { port: sim.port, verify: false });
  assert.equal((await transport.request(...INFO)).fwVersion, '2.3.0');
});

test('HTTPS required, but the device serves plain HTTP', async (t) => {
  const sim = await device(t);
  const transport = connect(t, HOST, { port: sim.port, https: true });
  await rejectsWith(transport.request(...INFO), TLSError, /doesn't use HTTPS/);
});

test('client certificate, as paths, PEM text or Buffers', async (t) => {
  const sim = await device(t, { mtls: true });
  const { ca, client, clientKey } = certs();
  const transport = connect(t, HOST, { port: sim.port, caCert: ca, clientCert: client, clientKey });
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
  const pem = { clientCert: fs.readFileSync(client, 'utf8'), clientKey: fs.readFileSync(clientKey) };
  const again = connect(t, HOST, { port: sim.port, https: true, caCert: ca, ...pem });
  assert.ok('serial_number' in (await again.request(...PAGE_INFO)));
});

test('client certificate missing or refused', async (t) => {
  const sim = await device(t, { mtls: true });
  const { ca, stranger, strangerKey } = certs();
  const missing = connect(t, HOST, { port: sim.port, caCert: ca });
  await rejectsWith(missing.request(...INFO), AuthenticationError, /client certificate/);
  const refused = connect(t, HOST, { port: sim.port, caCert: ca, clientCert: stranger, clientKey: strangerKey });
  await rejectsWith(refused.request(...INFO), AuthenticationError, /refused the client certificate/);
});

test('client certificate missing, with TLS 1.3', async (t) => {
  const sim = await device(t, { mtls: true, tls13: true }); // refuses after the handshake, often by just closing
  const transport = connect(t, HOST, { port: sim.port, caCert: certs().ca });
  await rejectsWith(transport.request(...INFO), IonLanError, /clientCert/);
});

test('bad certificate settings', () => {
  const { ca, client, clientKey, strangerKey } = certs();
  assert.throws(() => new Transport(HOST, { caCert: `${ca}.missing` }), TLSError);
  assert.throws(() => new Transport(HOST, { caCert: 'not a certificate' }), TLSError);
  assert.throws(() => new Transport(HOST, { clientCert: client, clientKey: strangerKey }), /client certificate/);
  assert.throws(() => new Transport(HOST, { caCert: ca, verify: false }), TypeError);
  assert.throws(() => new Transport(HOST, { clientKey }), TypeError);
});

test('passcode', async (t) => {
  const sim = await device(t, { passcode: '01234567' });
  for (const [passcode, message] of [[undefined, /requires a passcode/], ['76543210', /refused the passcode/]]) {
    const transport = connect(t, HOST, { port: sim.port, https: false, passcode });
    assert.equal((await transport.request(...INFO)).authEnabled, true); // this route stays open
    await rejectsWith(transport.request(...PAGE_INFO), AuthenticationError, message);
  }
  const transport = connect(t, HOST, { port: sim.port, https: false, passcode: '01234567' });
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
});

test('a busy device is asked again', async (t) => {
  const sim = await device(t);
  const transport = connect(t, HOST, { port: sim.port, https: false, busyDelaySeconds: 0.01 });
  await sim.control({ busy: 3 });
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
  await sim.control({ busy: 10 });
  await rejectsWith(transport.request(...PAGE_INFO), DeviceBusyError, /after 4 tries/);
});

test('a dropped connection is retried once', async (t) => {
  const sim = await device(t);
  const transport = connect(t, HOST, { port: sim.port }); // also while it looks for HTTPS
  await sim.control({ drop: 1 });
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
  await sim.control({ drop: 2 });
  await rejectsWith(transport.request(...PAGE_INFO), DeviceConnectionError, /closed the connection/);
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
});

test('refused connections', async (t) => {
  const plain = connect(t, HOST, { port: await freePort(), https: false });
  await rejectsWith(plain.request(...INFO), DeviceConnectionError, /refused the connection/);
  const both = connect(t, HOST);
  both.tlsPort = await freePort(); // stand-ins for 443 and 80
  both.plainPort = await freePort();
  await rejectsWith(both.request(...INFO), DeviceConnectionError, /\(HTTPS\) and port \d+ \(HTTP\)/);
});

test('falls back from HTTPS on 443 to HTTP on 80', async (t) => {
  const sim = await device(t);
  const transport = connect(t, HOST);
  transport.tlsPort = await freePort(); // stand-ins for 443 and 80
  transport.plainPort = sim.port;
  assert.ok('serial_number' in (await transport.request(...PAGE_INFO)));
  assert.deepEqual([transport.scheme, transport.port], ['http', sim.port]);
});

test('timeout', async (t) => {
  const sim = await device(t);
  await sim.control({ delay: 0.6 });
  const transport = connect(t, HOST, { port: sim.port, https: false, timeoutSeconds: 0.2 });
  await rejectsWith(transport.request(...INFO), DeviceConnectionError, /didn't answer within 0\.2 s/);
});

test('one request at a time, on one connection', async (t) => {
  const sim = await device(t);
  await sim.control({ delay: 0.03 });
  const transport = connect(t, HOST, { port: sim.port, https: false });
  const answers = await Promise.all(Array.from({ length: 6 }, () => transport.request(...PAGE_INFO)));
  assert.ok(answers.every((answer) => 'serial_number' in answer));
  assert.equal((await sim.state()).max_in_flight, 1);
  transport.close(); // the next request opens a new connection
  assert.equal((await transport.request(...INFO)).fwVersion, '2.3.0');
});

test('splitAddress', () => {
  const cases = [
    ['192.168.1.50', [null, '192.168.1.50', null]],
    ['192.168.1.50:8080', [null, '192.168.1.50', 8080]],
    ['https://10.0.0.2', ['https', '10.0.0.2', null]],
    ['HTTP://device.local:81/', ['http', 'device.local', 81]],
    ['[fe80::1]:443', [null, 'fe80::1', 443]],
    ['fe80::1', [null, 'fe80::1', null]],
    ['  10.0.0.3  ', [null, '10.0.0.3', null]],
  ];
  for (const [address, expected] of cases) assert.deepEqual(splitAddress(address), expected, address);
  for (const address of ['', '10.0.0.2:0', '10.0.0.2:http', 'http://10.0.0.2/api', '[fe80::1', '[fe80::1]x', ':80']) {
    assert.throws(() => splitAddress(address), TypeError, address);
  }
});

test('settings that disagree', () => {
  assert.throws(() => new Transport('https://10.0.0.2', { https: false }), TypeError);
  assert.throws(() => new Transport('10.0.0.2:80', { port: 81 }), TypeError);
  assert.throws(() => new Transport('10.0.0.2', { port: 70000 }), RangeError);
  assert.throws(() => new Transport('10.0.0.2', { passcode: 1234567 }), /leading zeros/);
  assert.throws(() => new Transport('10.0.0.2', { timeoutSeconds: 0 }), RangeError);
  assert.equal(new Transport('https://10.0.0.2').url, 'https://10.0.0.2:443');
  assert.equal(new Transport('10.0.0.2', { https: false }).url, 'http://10.0.0.2:80');
  assert.equal(new Transport('fe80::1', { port: 8443 }).url, '[fe80::1]:8443');
});

function coded(message, code, extra = {}) {
  return Object.assign(new Error(message), { code }, extra);
}

test('classify', () => {
  const refused = () => coded('connect ECONNREFUSED 127.0.0.1:80', 'ECONNREFUSED');
  const cases = [
    [coded('getaddrinfo ENOTFOUND device.invalid', 'ENOTFOUND'), 'dns'],
    [refused(), 'refused'],
    [coded('connect EHOSTUNREACH 10.9.9.9:80', 'EHOSTUNREACH'), 'unreachable'],
    [coded('read ECONNRESET', 'ECONNRESET'), 'closed'],
    [coded('socket hang up', 'ECONNRESET'), 'closed'],
    [Object.assign(new AggregateError([refused(), refused()]), { code: 'ECONNREFUSED' }), 'refused'],
    [new AggregateError([refused(), refused()]), 'refused'],
    [coded('connect timeout', 'ERR_SOCKET_CONNECTION_TIMEOUT'), 'connect_timeout'],
    [coded('ssl', 'ERR_SSL_WRONG_VERSION_NUMBER', { reason: 'wrong version number' }), 'not_tls'],
    [coded('error:0A000139:SSL routines::record layer failure', 'ERR_SSL_RECORD_LAYER_FAILURE'), 'not_tls'],
    [coded('ssl', 'ERR_SSL_TLSV13_ALERT_CERTIFICATE_REQUIRED'), 'cert_required'],
    [coded('ssl', 'ERR_SSL_TLSV1_ALERT_UNKNOWN_CA'), 'cert_refused'],
    [coded('ssl', 'ERR_SSL_SSLV3_ALERT_HANDSHAKE_FAILURE'), 'tls'],
    [coded('self-signed certificate in certificate chain', 'SELF_SIGNED_CERT_IN_CHAIN'), 'untrusted'],
    [new Error('something else'), 'other'],
  ];
  for (const [error, kind] of cases) assert.equal(classify(error, true), kind, error.message);
  assert.equal(classify(coded('slow', 'ION_LAN_TIMEOUT'), true), 'timeout');
  assert.equal(classify(coded('slow', 'ION_LAN_TIMEOUT'), false), 'connect_timeout');
});
