# @ionelectricity/lan

Read and control iON devices over your local network, from Node.js 18 or newer:

- **iON Smart Relay**: four monitored circuits, whose relays switch in relay groups.
- **HANblue**: a reader for the electricity meter's customer port.

The library talks to the device directly. It needs no cloud account and no internet connection, and it returns typed results in SI units. It has no dependencies, and its TypeScript types come with it.

```js
import { SmartRelay } from '@ionelectricity/lan';

const relay = new SmartRelay('192.168.1.50');
const reading = await relay.read();
for (const channel of reading.channels) {
  console.log(channel.channel, channel.relayOn ? 'on' : 'off', channel.activePower, 'W');
}
relay.close();
```

The snippets in this guide are ES modules, where `await` works at the top level. In CommonJS, `const { SmartRelay } = require('@ionelectricity/lan')` gives the same exports; put the code that awaits in an `async` function.

## Install

```
npm install @ionelectricity/lan
```

The package isn't on npm yet. Until it is, build it from a checkout of the repository and install the file that `npm pack` makes:

```
git clone https://github.com/ionelectricity/ion-lan
cd ion-lan/js && npm install && npm pack
cd /your/project && npm install /path/to/ion-lan/js/ionelectricity-lan-0.2.0.tgz
```

The library uses Node's own `http` and `https` modules, so it runs in Node.js, not in a browser.

## Connecting

Give the device's IP address. Its mDNS name (`something.local`) works too, but mDNS doesn't work on every network, and an address doesn't depend on it. A port or a scheme can go in the address: `'192.168.1.50:8080'`, `'https://192.168.1.50'`.

The relay serves its API over HTTP or HTTPS, depending on how it was set up. By default the client tries HTTPS first and uses plain HTTP when nothing on the HTTPS port answers. Pass `https: true` or `https: false` to skip that check, and `port` for a port other than 443 or 80. With `https: true` the client never falls back to plain HTTP.

```js
import { SmartRelay } from '@ionelectricity/lan';

new SmartRelay('192.168.1.50');                            // HTTP or HTTPS, whichever the relay uses
new SmartRelay('192.168.1.50', { passcode: '01234567' });  // a relay that requires its passcode
new SmartRelay('192.168.1.50', { caCert: 'ca.pem' });      // HTTPS, checking the relay's certificate
new SmartRelay('192.168.1.50', {                           // HTTPS with a client certificate (mTLS)
  caCert: 'ca.pem',
  clientCert: 'client.pem',
  clientKey: 'client.key',
});
new SmartRelay('192.168.1.50', { verify: false });         // HTTPS without checking: test benches only
```

- **passcode**: the relay's 8-digit passcode, as a string, so leading zeros are kept.
- **caCert**: the certificate authority that signed the relay's HTTPS certificate: a file path, PEM text or a `Buffer`. The client checks the relay's certificate against it. It doesn't check the host name, because the relay is reached by its IP address. Without `caCert`, the certificate must be signed by an authority Node.js trusts, and a relay with its factory certificate isn't: the error message then says what to pass. TODO(sampaio96): say where installers get the CA file and client certificates.
- **clientCert** and **clientKey**: a client certificate and its private key, each a file path, PEM text or a `Buffer`, for a relay that only accepts clients with a certificate (mutual TLS). Leave out `clientKey` when the key is in the certificate's file.
- **timeoutSeconds**: seconds to wait for each answer, 10 by default.
- **logger**: where to report problems the client works around. See [Logging](#logging).

The HANblue serves plain HTTP and asks for no passcode, so it only takes `port`, `timeoutSeconds` and `logger`.

A client keeps one connection open and sends one request at a time; requests made at the same time wait their turn. `close()` closes the connection. An idle connection doesn't keep Node.js running, and it closes by itself after 4 seconds.

## Reading the relay

`read()` resolves to a reading: the four channels' measurements, the state of each relay group, and some totals. The relay refreshes its measurements every 3 seconds.

```js
const reading = await relay.read();
console.log(reading.time);                // when the relay measured, as a Date
console.log(reading.activePower, 'W');    // the total over the four channels
const ch2 = reading.channel(2);           // or reading.channels[1]
console.log(ch2.voltage, 'V', ch2.current, 'A', ch2.powerFactor, ch2.energyImported, 'Wh');
console.log(ch2.relayOn, ch2.group);      // true or false; the group channel 2 is in
for (const group of reading.groups) {     // the groups that exist
  console.log(group.group, group.channels, group.on, group.mode, group.modeCause);
}
```

Each channel has: `channel` (1 to 4), `group`, `relayOn`, `voltage`, `current`, `activePower`, `apparentPower`, `powerFactor`, `frequency`, `energyImported`, `energyExported`, `voltageThd` and `currentThd`. Active power and power factor are negative while the circuit exports, for example behind a solar inverter.

`reading.stale` is true when the measurements are more than 30 seconds old, which points to a fault inside the relay. `readGroups()` resolves to the groups only, without the measurements, and is quicker.

`info()` resolves to the relay's `serialNumber`, the versions of its firmware (`firmwareVersion`) and of its measuring chip (`controllerVersion`), its network `interfaces`, whether a passcode is required (`passcodeRequired`), and its `clock`.

### Relay groups

The relay switches its channels in groups. Each channel is in one group, the channels of a group switch together, and each group has one mode. An installer sets the groups up; as the relay leaves the factory, each channel is a group of its own. A group exists while at least one channel is in it, so a relay has one to four groups, numbered 1 to 4.

A group has: `group`, `channels` (in order), `on`, `pending` (the state a switch command is still moving it to, or null), `mode`, `modeCause`, `modePending` (the mode a mode change is on its way to, or null), `locked` and `switchable`. `reading.group(n)` throws a `GroupError` for a group without channels.

The mode says what drives the group:

| `RelayMode` | Value | What drives the group |
|---|---|---|
| `SCHEDULE` | `'schedule'` | The relay's schedule. |
| `MANUAL_OVERRIDE` | `'manual_override'` | Switch commands: `turnOn()`, `turnOff()`, `switch()`. |
| `MANAGED` | `'managed'` | The relay's demand management, within the limits it was given. `modeCause` says why it acted, such as `'demandcontrol'`. |
| `SCHEDULE_OVERRIDE` | `'schedule_override'` | A switch command on top of the schedule, until the schedule's next event. Only on firmware built for it. Takes switch commands. |
| `TIMETABLE` | `'timetable'` | The measuring chip's own timetable. |
| `LOCAL_CONTROL` | `'local_control'` | Someone switched the group by hand on the panel. Locked. |
| `FAULT` | `'fault'` | A protection tripped; `modeCause` says which, such as `'overvoltage'`. Locked. |
| `UNKNOWN` | `'unknown'` | A mode this library doesn't know. |

`setMode()` chooses one of the first three, `RelayMode.COMMANDABLE`. The relay only reports the others.

When an installer regroups the channels, the next reading shows the new groups if the set of groups changed; a channel moved between two groups that both stay shows in its new group within a minute.

### Harmonics

`readHarmonics()` resolves to the spectrum of each channel's voltage and current: 51 values each, the DC component and then harmonics 1 to 50.

```js
const harmonics = await relay.readHarmonics();
const voltage = harmonics.channels[0].voltage;  // index 1 is the fundamental, index 3 the third harmonic
console.log(voltage[3] / voltage[1]);           // the third harmonic as a share of the fundamental
```

The values are magnitudes on the relay's own scale, from 0 to 1, as the relay reports them. Comparing them with each other, as above, doesn't depend on that scale. `harmonics.stale` is true when the relay's measurements are more than 30 seconds old.

## Switching relay groups

A group takes switch commands only in manual override, so give it that mode first:

```js
import { RelayMode } from '@ionelectricity/lan';

await relay.setMode(RelayMode.MANUAL_OVERRIDE, 2);  // group 2 now takes commands
await relay.turnOn(2);                              // resolves once the relay reports group 2 on
await relay.turnOff(2);
await relay.setMode(RelayMode.SCHEDULE, 2);         // back to its schedule, and to the schedule's state
await relay.setMode(RelayMode.MANAGED, 2);          // or under demand management

await relay.setMode(RelayMode.MANUAL_OVERRIDE);     // every group
await relay.turnOff([1, 3]);                        // a list of groups
await relay.switch({ 1: true, 2: false });          // some on and some off
```

Without group numbers, `turnOn()`, `turnOff()` and `setMode()` apply to every group; an empty list throws a `GroupError`, so a selection that came out empty doesn't switch everything. The modes' values work too: `setMode('manual_override', 2)`.

`setMode()` waits until the relay reports the new mode, and resolves to a reading. It sends nothing when the groups have the mode already. The relay needs 3 seconds between a mode change and a switch command; the library waits for them, so your code needs no pause of its own.

The switch methods check the groups first, and send nothing when one of them can't take the command:

- `GroupError`: the group doesn't exist (no channel is in it).
- `RelayLockedError`: the group is locked (see below).
- `RelayModeError`: the group's mode doesn't take switch commands: its schedule or demand management drives it, or a mode change is still under way. The message names the groups and their modes, and `groups` lists them. Use `setMode(RelayMode.MANUAL_OVERRIDE, ...)` first.

Then they send one command and wait until the relay reports each group in its new state, with no command pending, and resolve to a reading. A command for a group that another command is still moving the other way waits for that one first. If all this doesn't happen within `timeoutSeconds` (10 by default; `turnOn(2, { timeoutSeconds: 20 })` waits longer), they reject with a `CommandTimeoutError`, whose `groups` are the groups that didn't get there; the relay keeps the command and may still carry it out. `setMode()` takes the same option.

### Releasing a locked group

A group is locked when a protection tripped (`'fault'`) or when someone switched it by hand on the panel (`'local_control'`). A locked group takes no switch command and no other mode. `setMode(RelayMode.MANUAL_OVERRIDE, group)` releases it, leaving its relays as they are:

```js
const group = (await relay.read()).group(2);
if (group.locked) {
  console.log('Group 2 is locked:', group.mode, group.modeCause);  // fault overvoltage
  await relay.setMode(RelayMode.MANUAL_OVERRIDE, 2);               // the release, once the cause is dealt with
}
await relay.turnOn(2);
```

Check why the group locked before releasing it: a protection trips for a reason. Once released, the group is in manual override, and `setMode()` can give it another mode.

When the relay refuses a mode change, for example while another one is still under way, `setMode()` rejects with a `RelayModeError` with the relay's reason.

## Watching for changes

`watch()` yields a new reading every few seconds, for as long as you loop over it:

```js
for await (const reading of relay.watch({ intervalSeconds: 5 })) {  // at least 3 seconds
  console.log(reading.time, reading.activePower);
}
```

`events()` yields what happens on the relay, as it happens. Each event's `type` says what it is:

- `'relay_changed'`: relays switched, for whatever reason: a command, the schedule, demand management or a protection. `changes` lists each channel that switched and its new state, and `before` and `after` hold all four states.
- `'power_quality_event'`: a voltage event on one channel: an interruption, a dip, a swell or a rapid voltage change (`kind`), with its `start`, its `duration` in seconds and its `voltage`.
- `'device_event'`: the relay powered up, or its clock was set or synchronised (`kind`).

The relay keeps a log of its events, so none is lost between two checks, or while your program isn't running. Every event carries a `cursor`, a small plain object. Save the last one, and pass it back as `start` to carry on after a restart:

```js
import fs from 'node:fs';
import { SmartRelay } from '@ionelectricity/lan';

const saved = 'cursor.json';
const start = fs.existsSync(saved) ? JSON.parse(fs.readFileSync(saved, 'utf8')) : undefined;

const relay = new SmartRelay('192.168.1.50');
for await (const event of relay.events({ start })) {
  if (event.type === 'relay_changed') {
    for (const change of event.changes) {
      console.log(event.time, 'channel', change.channel, change.on ? 'on' : 'off');
    }
  }
  fs.writeFileSync(saved, JSON.stringify(event.cursor));
}
```

Without `start`, `events()` begins with the events that happen from now on. `start: { system: 0, powerQuality: 0 }` begins with the oldest events the relay still keeps: up to 4096 system events and 1024 power-quality events.

When the device can't be reached, `watch()` and `events()` log a warning and try again at the next interval. Pass `retry: false` to get the error instead. Leaving the loop (`break`, `return` or an exception) stops the stream. So does calling the stream's `return()` from elsewhere, a signal handler for example, even while it waits for the next check.

## Callbacks: monitor()

For code built on callbacks, `monitor()` runs `watch()` and `events()` in the background and emits what they yield:

```js
const monitor = relay.monitor();
monitor.on('relayChanged', (event) => console.log(event.time, event.changes));
monitor.on('reading', (reading) => console.log(reading.activePower, 'W'));
monitor.on('error', (error) => console.error(error.message));
// later:
await monitor.stop();
```

It emits `reading` (each new reading), `event` (every event), `relayChanged` (only the relay changes) and `error`. It takes the options of `watch()` and `events()` (`intervalSeconds`, `start` and `retry`), plus `readings: false` or `events: false` to leave one of the two out. A HANblue's `monitor()` emits `reading` and `error`.

Like the streams, a monitor logs problems that waiting fixes and carries on. An error that waiting won't fix, such as a wrong passcode, stops the monitor and is emitted as `error`, once. An exception thrown by one of your listeners stops it too, and comes back as `error`. As with any EventEmitter, an `error` that nothing listens for ends the process, so add a listener. `stop()` resolves once polling has ended; nothing is emitted after it.

## Logging

The clients report the problems they work around: a device that stopped answering for a while (and when it answers again), or an event record that can't be read. By default they print warnings with `console.warn`. The `logger` option sends them elsewhere: any object with a `warn(message)` method, and optionally `info(message)`, such as `console` or a pino or winston logger.

```js
new SmartRelay('192.168.1.50', { logger: console });  // warnings, and a line when the relay answers again
new SmartRelay('192.168.1.50', { logger: null });     // nothing
```

## The HANblue

```js
import { HANblue } from '@ionelectricity/lan';

const hanblue = new HANblue('192.168.1.60');
const reading = await hanblue.read();
console.log(reading.activePower, 'W');        // the whole installation, negative while exporting
console.log(reading.energyImported, 'Wh');    // the meter's import counter
for (const phase of reading.phases) {
  console.log(`L${phase.phase}`, phase.voltage, 'V', phase.current, 'A');
}
for (const tariff of reading.tariffs) {
  console.log('tariff', tariff.tariff, tariff.energyImported, 'Wh');
}
```

A meter reading holds what the meter reports: power, current, power factor, the energy counters, each phase, the tariff in force and the counters of each tariff. A value the meter doesn't report is `null`. `reading.time` is the meter's own clock.

The HANblue reads the meter every 60 seconds unless it was set otherwise; `(await hanblue.info()).readInterval` says how often. `read()` resolves to the latest reading, and rejects with a `NoDataError` until the HANblue has read the meter once. `watch()` yields each new reading:

```js
for await (const reading of hanblue.watch()) {  // checks every 60 seconds; at least 10
  console.log(reading.time, reading.activePower);
}
```

## Errors

Every error from the device, the network or the relay's rules is an `IonLanError`, so one `instanceof IonLanError` check catches them all. Where a Node.js error lies underneath, `error.cause` holds it.

| Error | When |
|---|---|
| `DeviceConnectionError` | The device can't be reached, didn't answer in time, or closed the connection. Often temporary. |
| `TLSError` | HTTPS couldn't be set up: the device's certificate isn't trusted, a certificate file can't be loaded, or `https: true` was passed for a device without HTTPS. |
| `AuthenticationError` | The passcode is wrong or missing, or the client certificate is missing or refused. |
| `DeviceBusyError` | The device was still busy after a few retries. |
| `DeviceNotReadyError` | The relay is still starting: it hasn't read its relays since it powered up. Also a `DeviceBusyError`. Try again in a few seconds. |
| `NoDataError` | The device has no data for this request yet. |
| `DeviceError` | The device reported an error or sent an answer the library can't read, or it isn't the kind of device the client is for. |
| `GroupError` | A relay group that doesn't exist. |
| `RelayModeError` | A switch command for a group whose mode doesn't take it, or a mode change the relay refused. `groups` names the groups. |
| `RelayLockedError` | A command for a locked group, other than its release. Also a `RelayModeError`. |
| `CommandTimeoutError` | The relay accepted a command but didn't report the change in time. `groups` names the groups. |
| `ChannelError` | A channel number that doesn't exist. |
| `NotSupportedError` | Something the relay's firmware doesn't offer over the local network yet. |

Other wrong arguments, such as a mode that doesn't exist or an interval below the minimum, throw the standard `TypeError` or `RangeError`. The messages say what went wrong and, where it helps, what to pass instead.

```js
import { IonLanError, RelayLockedError, RelayModeError } from '@ionelectricity/lan';

try {
  await relay.turnOn(2);
} catch (error) {
  if (error instanceof RelayLockedError) console.log('Locked:', error.groups);  // first: it is also a RelayModeError
  else if (error instanceof RelayModeError) console.log(error.message);          // names the modes and what to call first
  else if (error instanceof IonLanError) console.log('Failed:', error.message);
  else throw error;
}
```

## Units

| Quantity | Unit |
|---|---|
| Voltage | V |
| Current | A |
| Active power | W, negative while exporting |
| Apparent power | VA |
| Reactive power | var |
| Energy | Wh |
| Reactive energy | varh |
| Frequency | Hz |
| Power factor | -1 to 1 |
| Harmonic distortion | ratio: 0.03 is 3 % |
| Times | `Date` |
| Durations, intervals, timeouts | seconds; the options' names end in `Seconds` |

Channels, relay groups, phases and tariffs are numbered from 1. Every result is a plain object, typed read-only, and `JSON.stringify()` turns it into JSON, with times as ISO 8601 text; a reading's `channel()` and `group()` are methods, which JSON leaves out. Values from a fixed set, such as `mode` or `kind`, are strings: `'manual_override'`, `'dip'` and so on. The exported objects `RelayMode`, `EventLog`, `DeviceEventKind` and `PowerQualityKind` list them. The Python package returns the same values, with snake_case names.

## Trying it without a device

The repository has a simulator of both devices, which the tests use. In a checkout of the repository, with Python 3 installed, build the package and start a simulated relay in one terminal:

```
cd js && npm install && npm run build
python3 ../simulator/ion_sim.py relay --port 8080
```

Then run an example against it in another terminal, from the same `js` folder:

```
node examples/read-relay.js 127.0.0.1:8080
```

`python3 ../simulator/ion_sim.py --help` lists the simulator's options: the relay groups (`--groups 1,1,1,2`), schedule overrides, a relay that is starting, a passcode, HTTPS, mTLS and the HANblue. It imitates the devices' firmware closely enough for the tests, but it is a test tool, not a description of the devices.

## Examples

[examples/](https://github.com/ionelectricity/ion-lan/tree/main/js/examples) has small programs that run as they are: in a checkout after `npm run build`, or copied into a project that has the package installed.

| Example | What it does |
|---|---|
| [read-relay.js](https://github.com/ionelectricity/ion-lan/blob/main/js/examples/read-relay.js) | Prints the relay's details and a table of its channels |
| [switch-group.js](https://github.com/ionelectricity/ion-lan/blob/main/js/examples/switch-group.js) | Puts a relay group in manual override and switches it on or off; releases a locked group when asked |
| [log-events.js](https://github.com/ionelectricity/ion-lan/blob/main/js/examples/log-events.js) | Prints the relay's events, and carries on where it stopped after a restart |
| [watch-hanblue.js](https://github.com/ionelectricity/ion-lan/blob/main/js/examples/watch-hanblue.js) | Prints each new meter reading of a HANblue |

## What the library covers

It reads measurements and events, switches relay groups and sets their modes. It leaves out what belongs to installation and maintenance: grouping the channels, Wi-Fi and Bluetooth setup, firmware updates, resets, protection thresholds, timetables and cloud settings. Use the iON app or the device's own web page for those.

Some methods are there already for what the relay's firmware doesn't offer over the local network yet. They reject with a `NotSupportedError` until it does: `uploadHttpsCertificate()`, `httpsCertificate()` and `resetHttpsCertificate()` (the relay's own HTTPS certificate), `uploadMqttCertificate()` (a client certificate for an MQTT broker of your own), and `discover()`, which will find the devices on the network.

The library follows the devices' current firmware. When the firmware's API changes, a new version of the library will speak it, and code written for this one keeps working.

## Development

```
cd js
npm install
npm test
```

`npm test` builds the package, checks its type declarations against [test/typings.ts](https://github.com/ionelectricity/ion-lan/blob/main/js/test/typings.ts), and runs the tests with Node's test runner. The tests start the Python simulator on local ports (`python3`, or the interpreter named in the `PYTHON` environment variable) and make throwaway certificates with the `openssl` command, or with Python's `cryptography` package where that command is missing. They also check the shared fixtures in the [fixtures](https://github.com/ionelectricity/ion-lan/tree/main/fixtures) folder at the repository root, which the Python package decodes the same way.

## Licence

MIT. See [LICENSE](https://github.com/ionelectricity/ion-lan/blob/main/js/LICENSE).
