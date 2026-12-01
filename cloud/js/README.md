# @ionelectricity/cloud

Read and control iON devices through the iON cloud (API v4), with the user's iON account, from Node.js:

- **iON Smart Relay** (`'smart-relay'`): telemetry once a minute, the relay's event logs, its relay groups, its timetable.
- **HANblue Central** (`'hanblue'`): the readings of the electricity meter it is plugged into.

Results are typed (TypeScript declarations included), in SI units. The Python package `ion-cloud` does the same under the same names, in snake_case.

## Install

The package isn't on npm, and is marked private so it can't be published by mistake. Build it from a checkout of the repository (private, so this needs access to it):

```
cd cloud/js && npm install && npm run build
npm install /path/to/ion-lan/cloud/js     # in your project
```

Node.js 18 or newer. It has no runtime dependencies: it uses the global `fetch`.

## Signing in

API v4 takes an access token of the iON account. `OAuthSession` gets one through the browser (OAuth 2.1, authorization code with PKCE) and renews it; [../docs/auth.md](../docs/auth.md) explains the flow and the scopes.

```js
import { FileTokenStore, IonCloud, OAuthSession, SCOPE_CONTROL, SCOPE_READ } from '@ionelectricity/cloud';

const session = new OAuthSession('<app client id>', {   // required: see docs/auth.md
  scopes: ['openid', SCOPE_READ, SCOPE_CONTROL],
  store: new FileTokenStore('~/.config/ion/tokens.json'), // mode 0600; shared with the Python package
});
if (!(await session.signedIn())) await session.signIn(); // prints the sign-in address and waits up to 5 minutes
const cloud = new IonCloud(session);
```

- `signIn()` prints the sign-in address on stderr and listens on `http://localhost:8765/callback` for the browser's redirect. `openBrowser: true` also opens the address in the default browser; a function gets the address instead. The callback URL must be one of the app client's; `redirectPort` picks another port, which must be registered too.
- The session renews the access token shortly before it expires, and once more if API v4 refuses it; concurrent requests share one renewal. When the refresh token no longer works, it clears the store and throws `SignInRequiredError`: call `signIn()` again.
- `session.revoke()` signs out: it revokes the refresh token and clears the store.
- `clientSecret` is for a confidential app client. There is no public app client yet: the client id is required.

With a token obtained some other way, use `new IonCloud(new StaticToken('eyJ...'))`. A function that returns the token, or a promise of it, works as well, and so does any object with `getToken()`. If that object also has `invalidate(token)`, a request API v4 refuses with 401 calls it, asks for a token again and is sent once more with the new one.

## Telemetry

```js
const end = new Date();
const start = new Date(end.getTime() - 86400e3);
for await (const reading of cloud.telemetry('smart-relay', 'HB4-59D9D8', start, end)) {
  const channel = reading.channels[0];
  console.log(reading.time, channel.voltage, 'V', channel.activePower, 'W', channel.relayOn ? 'on' : 'off');
}

const meter = await cloud.latestTelemetry('hanblue', 'A0B1C2D3E4F5'); // the newest message, or null
if (meter) console.log(meter.time, meter.activePower, 'W', meter.energyImported, 'Wh');
```

- `telemetry()` yields one `RelayReading` (relay) or `MeterReading` (HANblue Central) per message, oldest first; `{ order: 'desc' }` gives newest first. It fetches pages as the loop needs them, following API v4's `next_token`; leaving the loop stops it.
- `start` and `end` are `Date`s, or ISO 8601 text with a time zone. Both are included; API v4 compares whole seconds.
- `limit` is the number of rows in each request, 1 to 5000 (1000 by default). API v4 allows 100 requests a minute per user, so fewer, larger pages go further.
- The cloud keeps a month at full rate (one message a minute) and about one an hour for longer.
- A relay reading has no totals, because the cloud data doesn't say whether a relay is the four-channel or the three-phase variant (whose channel 4 is the neutral).
- What the firmware sources don't confirm stays in `raw`, untouched: `reading.channels[0].raw.pap`.

[../docs/data-model.md](../docs/data-model.md) lists every field and its unit.

## Events

```js
for await (const event of cloud.events('smart-relay', 'HB4-59D9D8', start, end)) {
  if (event.type === 'relay_changed') {
    for (const change of event.changes) console.log(event.time, 'group', change.group, change.on ? 'on' : 'off');
  } else if (event.type === 'power_quality_event') {
    console.log(event.time, event.kind, 'on channel', event.channel, event.voltage, 'V for', event.duration, 's');
  }
}
```

Events are `relay_changed`, `device_event` (power-up, clock changes), `power_quality_event` (interruptions, dips, swells, rapid voltage changes) and `raw_event`, for anything else, including every HANblue event. One power-quality message holds all the records of one second, so it gives several events.

## Relay groups

The relay switches its channels in groups (by default, one channel per group). Each group has a mode: what drives it.

```js
const groups = await cloud.relayGroups('HB4-59D9D8');
for (const group of groups.groups) console.log(group.group, group.channels, group.rawMode, group.on);

await cloud.setGroup('HB4-59D9D8', 2, true);                     // resolves once API v4 has taken the command
await cloud.setGroup('HB4-59D9D8', 2, false, { wait: true });    // resolves once the relay reports it
await cloud.setGroupMode('HB4-59D9D8', 2, 'schedule');           // back on the relay's schedule
```

- `setGroup()` sends `{"group_N": {"relayMode": "manual_override", "relayState": true}}`: the group leaves its schedule or demand-side management and follows commands until another mode is set.
- `setGroupMode()` sends `{"group_N": {"relayMode": mode}}`, for the four modes a command can set: `'schedule'`, `'manual_override'`, `'managed'` and `'unlock'`. Any other mode is a `RangeError`.
- Both read the groups first and refuse, with `GroupModeError`, what the relay would refuse: a locked group (`fault…`, `local_control`) takes only `'unlock'`, `'unlock'` is only for a locked group, and a group on the relay's own `timetable` takes no command. A group with no channels is a `GroupError`. Nothing is sent then.
- With `{ wait: true }`, they read the relay's groups every second until it reports the change, and throw `CommandTimeoutError` after `timeoutSeconds` (15 by default). The relay answers within about 10 seconds. A read that fails meanwhile (429, 5xx, no answer) doesn't stop the wait: the command is already out.
- The relays shadow can lag behind what the relay does by itself, such as a protection trip; telemetry shows each channel's relay every minute.

`state(type, id, 'main' | 'relays')` resolves to a shadow's reported state as sent, and `updateState()` writes a desired state as it is. The main shadows can hold the device's PIN and Wi-Fi name: never show those. For the relays shadow, `updateState()` refuses top-level `channel_N` keys, which the relay never applies, and a `groups` change in the same update as `group_N` commands.

## Timetables

```js
import { readFile } from 'node:fs/promises';

const status = await cloud.timetable('HB4-59D9D8');
console.log(status.status, status.activeFilename, status.downloadUrl, status.lastUpload);
const upload = await cloud.uploadTimetable('HB4-59D9D8', 'week.ndjson', await readFile('week.ndjson'));
console.log(upload.status, upload.entries, upload.otaId);
```

API v4 checks the file as the relay would and refuses a bad one with `InvalidRequestError`, whose `detail` names the line. The relay then downloads it; `timetable()`'s `lastUpload` shows how that went. `ConflictError` means the relay is still downloading an earlier one. `{ deliver: false }` only stores a copy in the cloud, for a timetable already set over the LAN.

## Options

`new IonCloud(tokenProvider, { baseUrl, timeoutSeconds, fetch })`: API v4's address (an `https://` URL; `http://` only for localhost), the seconds to wait for each answer (30 by default; in JavaScript it bounds the whole answer), and a `fetch` function to send the requests with (the global one by default). `OAuthSession` takes `fetch` and `timeoutSeconds` too.

## Errors

Every error is an `IonCloudError` with `status` (the HTTP status, or null) and `detail` (API v4's `detail`, or null):

| Error | When |
|---|---|
| `AuthenticationError` | 401: API v4 refused the token, after one renewal |
| `PermissionDeniedError` | 403: the device isn't in one of the user's sites |
| `NotFoundError` | 404: unknown or unassigned device, or no such shadow |
| `ConflictError` | 409: the relay is still downloading a timetable |
| `RateLimitError` | 429: more than 100 requests a minute; `retryAfter` when the answer says |
| `InvalidRequestError` | 400 or 422: refused parameters or timetable file |
| `ServerError` | 5xx: 502 when AWS IoT failed |
| `ApiError` | Any other answer, or one the library can't read (the base of the classes above) |
| `CloudConnectionError` | No answer: network down, timeout |
| `OAuthError`, `SignInRequiredError` | Signing in or renewing failed; sign in again |
| `CommandTimeoutError`, `GroupError`, `GroupModeError` | Relay commands, see above |

Wrong arguments throw `TypeError` or `RangeError`.

## Decoders

`decodeRelayReading(item)`, `decodeMeterReading(item)`, `decodeRelayEvents(item)` and `decodeRelayGroups(reported)` decode items you got some other way: as API v4 returns them, or as the device published them.

## Development

```
npm install
npm test
```

`npm test` builds the package, checks the published typings (`test/typings.ts`), and runs the tests with `node --test`. They start `cloud/simulator/fake_cloud.py`, a fake of API v4 and of the user pool's sign-in endpoints, so they need `python3`, and decode the cases in `cloud/fixtures`. See [../README.md](../README.md).
