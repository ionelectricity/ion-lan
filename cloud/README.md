# ion-cloud

Clients for the iON cloud API (API v4, `https://api.ionelectricity.com/v4`), from Python or JavaScript. They are the cloud counterparts of `ion-lan` in this repository: the same devices, reached through the user's iON account instead of the local network.

- **iON Smart Relay** (`smart-relay`, thing names such as `HB4-59D9D8`): telemetry once a minute, its event logs, its relay groups, and its timetable.
- **HANblue Central** (`hanblue`, thing names of 12 hex digits): the meter readings it sends.

| Package | For | Folder |
|---|---|---|
| `ion-cloud` (imported as `ion_cloud`) | Python 3.9 or newer, synchronous and asyncio | [python/](python/) |
| `@ionelectricity/cloud` | Node.js 18 or newer, with TypeScript types | [js/](js/) |

Neither package is published. They live in this folder until they get their own repository (`git subtree split --prefix=cloud`).

## A first look

Python:

```python
from datetime import datetime, timedelta, timezone
from ion_cloud import SCOPE_CONTROL, SCOPE_READ, FileTokenStore, IonCloud, OAuthSession

session = OAuthSession("<app client id>", scopes=["openid", SCOPE_READ, SCOPE_CONTROL],
                       store=FileTokenStore("~/.config/ion/tokens.json"))
if not session.signed_in:
    session.sign_in()                      # opens the browser

end = datetime.now(timezone.utc)
with IonCloud(session) as cloud:
    for reading in cloud.telemetry("smart-relay", "HB4-59D9D8", end - timedelta(hours=1), end):
        print(reading.time, reading.channel(1).active_power, "W")
    cloud.set_group("HB4-59D9D8", 2, True, wait=True)   # returns once the relay reports it
```

JavaScript:

```js
import { FileTokenStore, IonCloud, OAuthSession, SCOPE_CONTROL, SCOPE_READ } from '@ionelectricity/cloud';

const session = new OAuthSession('<app client id>', {
  scopes: ['openid', SCOPE_READ, SCOPE_CONTROL],
  store: new FileTokenStore('~/.config/ion/tokens.json'),
});
if (!(await session.signedIn())) await session.signIn(); // prints the sign-in address

const cloud = new IonCloud(session);
const end = new Date();
for await (const reading of cloud.telemetry('smart-relay', 'HB4-59D9D8', new Date(end.getTime() - 3600e3), end)) {
  console.log(reading.time, reading.channels[0].activePower, 'W');
}
await cloud.setGroup('HB4-59D9D8', 2, true, { wait: true });
```

There is no public app client yet, so `<app client id>` has to be one you create: see [docs/auth.md](docs/auth.md).

## What they do

The two packages have the same methods under the same names, each in its language's style (`latest_telemetry` is `latestTelemetry`):

| Method | API v4 | Returns |
|---|---|---|
| `telemetry(type, id, start, end, order=, limit=)` | `GET /{type}/{id}/telemetry/`, every page | RelayReading or MeterReading, one per message |
| `latest_telemetry(type, id)` | the same, newest first, one row | The newest message, or none |
| `events(type, id, start, end, order=, limit=)` | `GET /{type}/{id}/events/`, every page | RelayChanged, DeviceEvent, PowerQualityEvent or RawEvent |
| `state(type, id, name)` | `GET /{type}/{id}/state/{main or relays}` | The shadow's reported state, as sent |
| `update_state(type, id, name, desired)` | `PATCH` the same | The desired state API v4 confirms |
| `relay_groups(relay_id)` | `GET .../state/relays` | RelayGroups: each group's mode, state, channels and limits |
| `set_group(relay_id, group, on, wait=)` | `PATCH .../state/relays` with `{"group_N": {"relayMode": "manual_override", "relayState": on}}` | With `wait`, the groups once the relay reports the change |
| `set_group_mode(relay_id, group, mode, wait=)` | `PATCH .../state/relays` with `{"group_N": {"relayMode": mode}}` | The same |
| `timetable(relay_id)` | `GET /smart-relay/{id}/timetable/` | Which timetable the relay runs, and the last upload |
| `upload_timetable(relay_id, filename, content, deliver=)` | `POST /smart-relay/{id}/timetable/` | What API v4 did with the file |

- Results are typed and in SI units; [docs/data-model.md](docs/data-model.md) lists every field in both languages. What the firmware sources don't confirm stays raw, as [docs/device-data.md](docs/device-data.md) explains.
- Relay commands follow the firmware's rules: only `schedule`, `manual_override`, `managed` and `unlock` are modes a command can set; a locked group (`fault…`, `local_control`) takes only `unlock`; a group on the relay's own `timetable` takes no command. The packages refuse such commands before sending them (`GroupModeError`). They never send `channel_N` keys, and `update_state()` refuses them and a `groups` change mixed with `group_N` commands.
- Errors have one class per kind, each with the answer's `status` and API v4's `detail`: `AuthenticationError` (401), `PermissionDeniedError` (403), `NotFoundError` (404), `ConflictError` (409), `RateLimitError` (429, with `retry_after`), `InvalidRequestError` (400, 422), `ServerError` (5xx), `CloudConnectionError` (no answer), `OAuthError` and `SignInRequiredError` (sign-in), `CommandTimeoutError`, `GroupError` and `GroupModeError` (relay commands). All are `IonCloudError`s.
- API v4 allows 100 requests a minute per user. `telemetry()` and `events()` ask for 1000 rows a request by default.

## What's in this folder

| Folder | What it holds |
|---|---|
| [python/](python/) | The Python package, with its tests |
| [js/](js/) | The npm package, written in TypeScript, with its tests |
| [simulator/](simulator/) | `fake_cloud.py`, a fake of API v4 and of the user pool's OAuth endpoints, on Python's standard library, which both test suites use |
| [fixtures/](fixtures/) | Device messages and API v4 items, with the values both packages must decode from them |
| [docs/](docs/) | [auth.md](docs/auth.md) (sign-in), [data-model.md](docs/data-model.md) (results), [device-data.md](docs/device-data.md) (what the devices send, from the firmware), [WORKLOG.md](docs/WORKLOG.md) |

## Trying it without an account

`python3 simulator/fake_cloud.py --port 8000` serves a fake API v4 at `http://127.0.0.1:8000/v4`, with a relay `HB4-59D9D8` and a HANblue Central `A0B1C2D3E4F5` that accept the token `token-user-1`, and a fake user pool at `http://127.0.0.1:8000/eu-central-1_Fzbfyp34o` with the public client `test-client`:

```python
from ion_cloud import IonCloud, StaticToken

with IonCloud(StaticToken("token-user-1"), base_url="http://127.0.0.1:8000/v4") as cloud:
    print(cloud.relay_groups("HB4-59D9D8"))
```

The fake imitates API v4 closely enough for the tests (its routes, errors, pages and rewriting of rows, and a relay that applies commands with the firmware's rules), but it is a test tool, not a description of the cloud.

## Development

```
cd python
python3 -m venv .venv && .venv/bin/pip install -e . pytest anyio
.venv/bin/python -m pytest

cd ../js
npm install
npm test
```

Both suites start the fake cloud on local ports, so the JavaScript suite needs `python3` too. Both read [fixtures/](fixtures/), so the two packages decode every item to the same values: a change to what the devices send, or to what the packages return, starts with a case there. [.github/workflows/cloud.yml](../.github/workflows/cloud.yml) runs both suites on Python 3.9 to 3.13 and Node.js 18 to 24, and ruff.

## Licence

MIT. See [python/LICENSE](python/LICENSE).
