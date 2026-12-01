# ion-cloud for Python

Read and control iON devices through the iON cloud (API v4), with the user's iON account:

- **iON Smart Relay** (`"smart-relay"`): telemetry once a minute, the relay's event logs, its relay groups, its timetable.
- **HANblue Central** (`"hanblue"`): the readings of the electricity meter it is plugged into.

Results are typed, in SI units. There is a synchronous client, `IonCloud`, and an asyncio one, `AsyncIonCloud`, with the same methods. The JavaScript package `@ionelectricity/cloud` does the same under the same names.

## Install

The package isn't on PyPI. Install it from the repository (it is private, so this needs access to it):

```
pip install "git+https://github.com/ion-intelligent-electricity/ion-lan#subdirectory=cloud/python"
```

or from a checkout: `pip install -e cloud/python`. Its only dependency is [httpx](https://www.python-httpx.org/). Python 3.9 or newer.

## Signing in

API v4 takes an access token of the iON account. `OAuthSession` gets one through the browser (OAuth 2.1, authorization code with PKCE) and renews it; [../docs/auth.md](../docs/auth.md) explains the flow and the scopes.

```python
from ion_cloud import SCOPE_CONTROL, SCOPE_READ, FileTokenStore, IonCloud, OAuthSession

session = OAuthSession(
    "<app client id>",                                   # required: see docs/auth.md
    scopes=["openid", SCOPE_READ, SCOPE_CONTROL],
    store=FileTokenStore("~/.config/ion/tokens.json"),   # mode 0600; shared with the JavaScript package
)
if not session.signed_in:
    session.sign_in()     # opens the iON sign-in page in the browser and waits up to 5 minutes

with IonCloud(session) as cloud:
    ...
```

- `sign_in()` listens on `http://localhost:8765/callback` for the browser's redirect. That URL must be a callback URL of the app client; `redirect_port=` picks another port, which must be registered too.
- `open_browser=False` only prints the sign-in address, for a computer without a browser; a function gets the address instead.
- The session renews the access token shortly before it expires, and once more if API v4 refuses it. When the refresh token no longer works, it clears the store and raises `SignInRequiredError`: call `sign_in()` again.
- `session.revoke()` signs out: it revokes the refresh token and clears the store.
- `client_secret=` is for a confidential app client. There is no public app client yet: `client_id` is required.

With a token obtained some other way, use `StaticToken`:

```python
from ion_cloud import IonCloud, StaticToken

cloud = IonCloud(StaticToken("eyJ..."))
```

Any function that returns the token works as well. If it also has `invalidate(token)`, a request that API v4 refuses with 401 calls it, asks for a token again and is sent once more with the new one.

## Telemetry

```python
from datetime import datetime, timedelta, timezone

end = datetime.now(timezone.utc)
for reading in cloud.telemetry("smart-relay", "HB4-59D9D8", end - timedelta(days=1), end):
    channel = reading.channel(1)
    print(reading.time, channel.voltage, "V", channel.active_power, "W", "on" if channel.relay_on else "off")

meter = cloud.latest_telemetry("hanblue", "A0B1C2D3E4F5")   # the newest message, or None
if meter is not None:
    print(meter.time, meter.active_power, "W", meter.energy_imported, "Wh")
```

- `telemetry()` yields one `RelayReading` (relay) or `MeterReading` (HANblue Central) per message, oldest first; `order="desc"` gives newest first. It fetches pages as the loop needs them, following API v4's `next_token`.
- `start` and `end` are timezone-aware datetimes, or ISO 8601 text with a time zone. Both are included; API v4 compares whole seconds.
- `limit=` is the number of rows in each request, 1 to 5000 (1000 by default). API v4 allows 100 requests a minute per user, so fewer, larger pages go further.
- The cloud keeps a month at full rate (one message a minute) and about one an hour for longer.
- A relay reading has no totals, because the cloud data doesn't say whether a relay is the four-channel or the three-phase variant (whose channel 4 is the neutral).
- What the firmware sources don't confirm stays in `raw`, untouched: `reading.channel(1).raw["pap"]`.

[../docs/data-model.md](../docs/data-model.md) lists every field and its unit.

## Events

```python
from ion_cloud import PowerQualityEvent, RelayChanged

for event in cloud.events("smart-relay", "HB4-59D9D8", end - timedelta(days=7), end):
    if isinstance(event, RelayChanged):
        for change in event.changes:
            print(event.time, "group", change.group, "on" if change.on else "off")
    elif isinstance(event, PowerQualityEvent):
        print(event.time, event.kind, "on channel", event.channel, event.voltage, "V for", event.duration, "s")
```

Events are `RelayChanged`, `DeviceEvent` (power-up, clock changes), `PowerQualityEvent` (interruptions, dips, swells, rapid voltage changes) and `RawEvent`, for anything else, including every HANblue event. One power-quality message holds all the records of one second, so it gives several events.

## Relay groups

The relay switches its channels in groups (by default, one channel per group). Each group has a mode: what drives it.

```python
from ion_cloud import GroupMode

groups = cloud.relay_groups("HB4-59D9D8")
for group in groups.groups:
    print(group.group, group.channels, group.raw_mode, group.on)

cloud.set_group("HB4-59D9D8", 2, True)                        # returns once API v4 has taken the command
groups = cloud.set_group("HB4-59D9D8", 2, False, wait=True)   # returns once the relay reports it
cloud.set_group_mode("HB4-59D9D8", 2, GroupMode.SCHEDULE)     # back on the relay's schedule
```

- `set_group()` sends `{"group_N": {"relayMode": "manual_override", "relayState": true}}`: the group leaves its schedule or demand-side management and follows commands until another mode is set.
- `set_group_mode()` sends `{"group_N": {"relayMode": mode}}`, for the four modes a command can set: `schedule`, `manual_override`, `managed` and `unlock`. Any other mode is a `ValueError`.
- Both read the groups first and refuse, with `GroupModeError`, what the relay would refuse: a locked group (`fault…`, `local_control`) takes only `unlock`, `unlock` is only for a locked group, and a group on the relay's own `timetable` takes no command. A group with no channels is a `GroupError`. Nothing is sent then.
- With `wait=True`, they read the relay's groups every second until it reports the change, and raise `CommandTimeoutError` after `timeout` seconds (15 by default). The relay answers within about 10 seconds. A read that fails meanwhile (429, 5xx, no answer) doesn't stop the wait: the command is already out.
- The relays shadow can lag behind what the relay does by itself, such as a protection trip; telemetry shows each channel's relay every minute.

`state(type, id, "main" | "relays")` returns a shadow's reported state as sent, and `update_state()` writes a desired state as it is. The main shadows can hold the device's PIN and Wi-Fi name: never show those. For the relays shadow, `update_state()` refuses top-level `channel_N` keys, which the relay never applies, and a `groups` change in the same update as `group_N` commands.

## Timetables

```python
status = cloud.timetable("HB4-59D9D8")
print(status.status, status.active_filename, status.download_url, status.last_upload)

with open("week.ndjson", "rb") as file:
    upload = cloud.upload_timetable("HB4-59D9D8", "week.ndjson", file.read())
print(upload.status, upload.entries, upload.ota_id)
```

API v4 checks the file as the relay would and refuses a bad one with `InvalidRequestError`, whose `detail` names the line. The relay then downloads it; `timetable().last_upload` shows how that went. `ConflictError` means the relay is still downloading an earlier one. `deliver=False` only stores a copy in the cloud, for a timetable already set over the LAN.

## asyncio

`AsyncIonCloud` and `AsyncOAuthSession` take the same arguments; `telemetry()` and `events()` are async iterators:

```python
from ion_cloud import AsyncIonCloud, AsyncOAuthSession, FileTokenStore

session = AsyncOAuthSession("<app client id>", store=FileTokenStore("~/.config/ion/tokens.json"))
if not session.signed_in:
    await session.sign_in()
async with AsyncIonCloud(session) as cloud:
    async for reading in cloud.telemetry("hanblue", "A0B1C2D3E4F5", "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z"):
        print(reading.active_power)
```

Both clients take `base_url=` (an `https://` URL; `http://` only for localhost), `timeout=` (seconds for each answer, 30 by default) and `http_client=`, an `httpx.Client` (or `httpx.AsyncClient`) to send the requests with, which they don't close.

## Errors

Every error is an `IonCloudError` with `status` (the HTTP status, or None) and `detail` (API v4's `detail`, or None):

| Error | When |
|---|---|
| `AuthenticationError` | 401: API v4 refused the token, after one renewal |
| `PermissionDeniedError` | 403: the device isn't in one of the user's sites |
| `NotFoundError` | 404: unknown or unassigned device, or no such shadow |
| `ConflictError` | 409: the relay is still downloading a timetable |
| `RateLimitError` | 429: more than 100 requests a minute; `retry_after` when the answer says |
| `InvalidRequestError` | 400 or 422: refused parameters or timetable file |
| `ServerError` | 5xx: 502 when AWS IoT failed |
| `ApiError` | Any other answer, or one the library can't read (the base of the classes above) |
| `CloudConnectionError` | No answer: network down, timeout |
| `OAuthError`, `SignInRequiredError` | Signing in or renewing failed; sign in again |
| `CommandTimeoutError`, `GroupError`, `GroupModeError` | Relay commands, see above |

## Decoders

`decode_relay_reading(item)`, `decode_meter_reading(item)`, `decode_relay_events(item)` and `decode_relay_groups(reported)` decode items you got some other way: as API v4 returns them, or as the device published them.

## Development

```
python3 -m venv .venv && .venv/bin/pip install -e . pytest anyio
.venv/bin/python -m pytest
```

The tests start `cloud/simulator/fake_cloud.py`, a fake of API v4 and of the user pool's sign-in endpoints, and decode the cases in `cloud/fixtures`. See [../README.md](../README.md).
