# ion-lan for Python

Read and control iON devices over your local network, from Python 3.9 or newer:

- **iON Smart Relay**: four monitored circuits, whose relays switch in relay groups.
- **HANblue**: a reader for the electricity meter's customer port.

The library talks to the device directly. It needs no cloud account and no internet connection, and it returns typed results in SI units.

```python
from ion_lan import SmartRelay

with SmartRelay("192.168.1.50") as relay:
    for channel in relay.read().channels:
        print(channel.channel, "on" if channel.relay_on else "off", channel.active_power, "W")
```

## Install

```
pip install ion-lan
```

The package isn't on PyPI yet. Until it is, install it from the repository:

```
pip install "git+https://github.com/ionelectricity/ion-lan#subdirectory=python"
```

Its only dependency is [httpx](https://www.python-httpx.org/).

## Connecting

Give the device's IP address. Its mDNS name (`something.local`) works too, but mDNS doesn't work on every network, and an address doesn't depend on it. A port or a scheme can go in the address: `"192.168.1.50:8080"`, `"https://192.168.1.50"`.

The relay serves its API over HTTP or HTTPS, depending on how it was set up. By default the client tries HTTPS first and uses plain HTTP when nothing on the HTTPS port answers. Pass `https=True` or `https=False` to skip that check, and `port=` for a port other than 443 or 80. With `https=True` the client never falls back to plain HTTP.

```python
from ion_lan import SmartRelay

relay = SmartRelay("192.168.1.50")                        # HTTP or HTTPS, whichever the relay uses
relay = SmartRelay("192.168.1.50", passcode="01234567")   # a relay that requires its passcode
relay = SmartRelay("192.168.1.50", ca_cert="ca.pem")       # HTTPS, checking the relay's certificate
relay = SmartRelay("192.168.1.50", ca_cert="ca.pem",       # HTTPS with a client certificate (mTLS)
                   client_cert="client.pem", client_key="client.key")
relay = SmartRelay("192.168.1.50", verify=False)          # HTTPS without checking: test benches only
```

- **Passcode**: the relay's 8-digit passcode, as a string, so leading zeros are kept.
- **ca_cert**: the certificate authority that signed the relay's HTTPS certificate, as a file path or as PEM text. The client checks the relay's certificate against it. It doesn't check the host name, because the relay is reached by its IP address. Without `ca_cert`, the certificate must be trusted by your computer, and a relay with its factory certificate isn't: the error message then says what to pass. TODO(sampaio96): say where installers get the CA file and client certificates.
- **client_cert** and **client_key**: a client certificate and its private key, as file paths or PEM text, for a relay that only accepts clients with a certificate (mutual TLS). Leave out `client_key` when the key is in the certificate's file.
- **timeout**: seconds to wait for each answer, 10 by default.

The HANblue serves plain HTTP and asks for no passcode, so it only takes `port=` and `timeout=`.

A client opens one connection and sends one request at a time. Close it when you're done, or use `with`. A client can be shared by several threads.

## Reading the relay

`read()` returns a `RelayReading`: the four channels' measurements, the state of each relay group, and some totals. The relay refreshes its measurements every 3 seconds.

```python
reading = relay.read()
print(reading.time)                      # when the relay measured (UTC)
print(reading.active_power, "W")         # the total over the four channels
ch2 = reading.channel(2)                 # or reading.channels[1]
print(ch2.voltage, "V", ch2.current, "A", ch2.power_factor, ch2.energy_imported, "Wh")
print(ch2.relay_on, ch2.group)           # True or False; the group channel 2 is in
for group in reading.groups:             # the groups that exist
    print(group.group, group.channels, group.on, group.mode, group.mode_cause)
```

Each `ChannelReading` has: `channel` (1 to 4), `group`, `relay_on`, `voltage`, `current`, `active_power`, `apparent_power`, `power_factor`, `frequency`, `energy_imported`, `energy_exported`, `voltage_thd` and `current_thd`. Active power and power factor are negative while the circuit exports, for example behind a solar inverter.

`reading.stale` is True when the measurements are more than 30 seconds old, which points to a fault inside the relay. `read_groups()` returns only the groups, without the measurements, and is quicker.

`info()` returns the serial number, the version of the firmware (`firmware_version`) and of the measuring chip (`controller_version`), the network interfaces, whether a passcode is required, and the relay's clock.

### Relay groups

The relay switches its channels in groups. Each channel is in one group, the channels of a group switch together, and each group has one mode. An installer sets the groups up; as the relay leaves the factory, each channel is a group of its own. A group exists while at least one channel is in it, so a relay has one to four groups, numbered 1 to 4.

A `RelayGroup` has: `group`, `channels` (in order), `on`, `pending` (the state a switch command is still moving it to, or None), `mode`, `mode_cause`, `mode_pending` (the mode a mode change is on its way to, or None), and the properties `locked` and `switchable`. `reading.group(n)` raises `GroupError` for a group without channels.

The mode says what drives the group:

| `RelayMode` | What drives the group |
|---|---|
| `SCHEDULE` | The relay's schedule. |
| `MANUAL_OVERRIDE` | Switch commands: `turn_on()`, `turn_off()`, `switch()`. |
| `MANAGED` | The relay's demand management, within the limits it was given. `mode_cause` says why it acted, such as `"demandcontrol"`. |
| `SCHEDULE_OVERRIDE` | A switch command on top of the schedule, until the schedule's next event. Only on firmware built for it. Takes switch commands. |
| `TIMETABLE` | The measuring chip's own timetable. |
| `LOCAL_CONTROL` | Someone switched the group by hand on the panel. Locked. |
| `FAULT` | A protection tripped; `mode_cause` says which, such as `"overvoltage"`. Locked. |
| `UNKNOWN` | A mode this library doesn't know. |

`set_mode()` chooses one of the first three, `RelayMode.COMMANDABLE`. The relay only reports the others.

When an installer regroups the channels, the next reading shows the new groups if the set of groups changed; a channel moved between two groups that both stay shows in its new group within a minute.

### Harmonics

`read_harmonics()` returns the spectrum of each channel's voltage and current: 51 values each, the DC component and then harmonics 1 to 50.

```python
harmonics = relay.read_harmonics()
voltage = harmonics.channel(1).voltage   # index 1 is the fundamental, index 3 the third harmonic
print(voltage[3] / voltage[1])           # the third harmonic as a share of the fundamental
```

The values are magnitudes on the relay's own scale, from 0 to 1, as the relay reports them. Comparing them with each other, as above, doesn't depend on that scale. `harmonics.stale` is True when the relay's measurements are more than 30 seconds old.

## Switching relay groups

A group takes switch commands only in manual override, so give it that mode first:

```python
from ion_lan import RelayMode

relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)   # group 2 now takes commands
relay.turn_on(2)                               # returns once the relay reports group 2 on
relay.turn_off(2)
relay.set_mode(RelayMode.SCHEDULE, 2)          # back to its schedule, and to the schedule's state
relay.set_mode(RelayMode.MANAGED, 2)           # or under demand management

relay.set_mode(RelayMode.MANUAL_OVERRIDE)      # every group
relay.turn_off(1, 3)                           # several groups
relay.switch({1: True, 2: False})              # some on and some off
```

Without group numbers, `turn_on()`, `turn_off()` and `set_mode()` apply to every group, so check a list you built before unpacking it: `turn_on(*chosen)` with an empty `chosen` switches everything.

`set_mode()` waits until the relay reports the new mode, and returns a reading. It sends nothing when the groups have the mode already. The relay needs 3 seconds between a mode change and a switch command; the library waits for them, so your code needs no pause of its own.

The switch methods check the groups first, and send nothing when one of them can't take the command:

- `GroupError`: the group doesn't exist (no channel is in it).
- `RelayLockedError`: the group is locked (see below).
- `RelayModeError`: the group's mode doesn't take switch commands: its schedule or demand management drives it, or a mode change is still under way. The message names the groups and their modes, and `groups` lists them. Use `set_mode(RelayMode.MANUAL_OVERRIDE, ...)` first.

Then they send one command and wait until the relay reports each group in its new state, with no command pending, and return a reading. A command for a group that another command is still moving the other way waits for that one first. If all this doesn't happen within `timeout` seconds (10 by default), they raise `CommandTimeoutError`, whose `groups` are the groups that didn't get there; the relay keeps the command and may still carry it out.

### Releasing a locked group

A group is locked when a protection tripped (`FAULT`) or when someone switched it by hand on the panel (`LOCAL_CONTROL`). A locked group takes no switch command and no other mode. `set_mode(RelayMode.MANUAL_OVERRIDE, group)` releases it, leaving its relays as they are:

```python
group = relay.read().group(2)
if group.locked:
    print("Group 2 is locked:", group.mode, group.mode_cause)   # fault overvoltage
    relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)                # the release, once the cause is dealt with
relay.turn_on(2)
```

Check why the group locked before releasing it: a protection trips for a reason. Once released, the group is in manual override, and `set_mode()` can give it another mode.

When the relay refuses a mode change, for example while another one is still under way, `set_mode()` raises `RelayModeError` with the relay's reason.

## Watching for changes

`watch()` yields a new reading every few seconds, for as long as you loop over it:

```python
for reading in relay.watch(interval=5):  # at least 3 seconds
    print(reading.time, reading.active_power)
```

`events()` yields what happens on the relay, as it happens:

- `RelayChanged`: relays switched, for whatever reason: a command, the schedule, demand management or a protection. `changes` lists each channel that switched and its new state, and `before` and `after` hold all four states.
- `PowerQualityEvent`: a voltage event on one channel: an interruption, a dip, a swell or a rapid voltage change, with its start, its duration in seconds and its voltage.
- `DeviceEvent`: the relay powered up, or its clock was set or synchronised.

The relay keeps a log of its events, so none is lost between two checks, or while your program isn't running. Every event carries a `cursor`. Save the last one, and pass it back as `start` to carry on after a restart:

```python
import json
from pathlib import Path

from ion_lan import EventCursor, RelayChanged, SmartRelay

saved = Path("cursor.json")
start = EventCursor(**json.loads(saved.read_text())) if saved.exists() else None

with SmartRelay("192.168.1.50") as relay:
    for event in relay.events(start):
        if isinstance(event, RelayChanged):
            for change in event.changes:
                print(event.time, "channel", change.channel, "on" if change.on else "off")
        saved.write_text(json.dumps(event.cursor._asdict()))
```

Without `start`, `events()` begins with the events that happen from now on. `start=EventCursor(0, 0)` begins with the oldest events the relay still keeps: up to 4096 system events and 1024 power-quality events.

When the device can't be reached, `watch()` and `events()` log a warning on the `ion_lan` logger and try again at the next interval. Pass `retry=False` to get the error instead. Leaving the loop stops the stream.

## The HANblue

```python
from ion_lan import HANblue

with HANblue("192.168.1.60") as hanblue:
    reading = hanblue.read()
    print(reading.active_power, "W")             # the whole installation, negative while exporting
    print(reading.energy_imported, "Wh")         # the meter's import counter
    for phase in reading.phases:
        print("L%d" % phase.phase, phase.voltage, "V", phase.current, "A")
    for tariff in reading.tariffs:
        print("tariff", tariff.tariff, tariff.energy_imported, "Wh")
```

A `MeterReading` holds what the meter reports: power, current, power factor, the energy counters, each phase, the tariff in force and the counters of each tariff. A value the meter doesn't report is `None`. `reading.time` is the meter's own clock.

The HANblue reads the meter every 60 seconds unless it was set otherwise; `info().read_interval` says how often. `read()` returns the latest reading, and raises `NoDataError` until the HANblue has read the meter once. `watch()` yields each new reading:

```python
for reading in hanblue.watch():              # checks every 60 seconds; at least 10
    print(reading.time, reading.active_power)
```

## asyncio

Every client has an asyncio twin with the same methods: `AsyncSmartRelay` and `AsyncHANblue`.

```python
import asyncio

from ion_lan import AsyncSmartRelay

async def main() -> None:
    async with AsyncSmartRelay("192.168.1.50") as relay:
        print(await relay.read())
        async for event in relay.events():
            print(event)

asyncio.run(main())
```

The synchronous clients run their twin on an event loop in a background thread, so Ctrl+C stops a waiting call in both.

## Errors

Every error is an `IonLanError`, so one `except IonLanError` catches them all.

| Error | When |
|---|---|
| `DeviceConnectionError` | The device can't be reached, didn't answer in time, or closed the connection. Often temporary. |
| `TLSError` | HTTPS couldn't be set up: the device's certificate isn't trusted, or `https=True` was passed for a device without HTTPS. |
| `AuthenticationError` | The passcode is wrong or missing, or the client certificate is missing or refused. |
| `DeviceBusyError` | The device was still busy after a few retries. |
| `DeviceNotReadyError` | The relay is still starting: it hasn't read its relays since it powered up. Also a `DeviceBusyError`. Try again in a few seconds. |
| `NoDataError` | The device has no data for this request yet. |
| `DeviceError` | The device reported an error or sent an answer the library can't read, or it isn't the kind of device the client is for. |
| `GroupError` | A relay group that doesn't exist. Also a `ValueError`. |
| `RelayModeError` | A switch command for a group whose mode doesn't take it, or a mode change the relay refused. `groups` names the groups. |
| `RelayLockedError` | A command for a locked group, other than its release. Also a `RelayModeError`. |
| `CommandTimeoutError` | The relay accepted a command but didn't report the change in time. `groups` names the groups. |
| `ChannelError` | A channel number that doesn't exist. Also a `ValueError`. |
| `NotSupportedError` | Something the relay's firmware doesn't offer over the local network yet. |

The messages say what went wrong and, where it helps, what to pass instead:

```python
from ion_lan import IonLanError, RelayLockedError, RelayModeError

try:
    relay.turn_on(2)
except RelayLockedError as error:        # first: it is also a RelayModeError
    print("locked:", error.groups)
except RelayModeError as error:
    print(error)                         # names the groups' modes and what to call first
except IonLanError as error:
    print("failed:", error)
```

## Command line

`python -m ion_lan` reads and switches a relay from a shell, with the same connection options (`--passcode`, `--https` or `--http`, `--ca-cert`, `--client-cert`, `--client-key`, `--insecure`, `--timeout`):

```
python -m ion_lan info 192.168.1.50
python -m ion_lan read 192.168.1.50 --json             # one JSON object, as to_dict() gives it
python -m ion_lan watch 192.168.1.50 --interval 5      # until Ctrl+C, or --count N readings
python -m ion_lan mode 192.168.1.50 manual_override 2  # also releases a locked group
python -m ion_lan switch 192.168.1.50 on 2             # no group numbers: every group
python -m ion_lan read 192.168.1.60 --hanblue          # info, read and watch work for a HANblue too
```

It exits with 0 when the command worked, 1 when the device or the library refused it (the message goes to stderr), and 2 for wrong arguments.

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
| Times | timezone-aware `datetime` in UTC |
| Durations, intervals, timeouts | seconds |

Channels, relay groups, phases and tariffs are numbered from 1. Every result is a frozen data class; `to_dict()` turns it into JSON-ready values (times as ISO 8601 text, enums as text). The JavaScript package returns the same values, with camelCase names.

## Trying it without a device

The repository has a simulator of both devices, which the tests use. From a checkout of the repository, with only Python installed:

```
python3 simulator/ion_sim.py relay --port 8080
python3 python/examples/read_relay.py 127.0.0.1:8080
```

`python3 simulator/ion_sim.py --help` lists its options: the relay groups (`--groups 1,1,1,2`), schedule overrides, a relay that is starting, a passcode, HTTPS, mTLS and the HANblue. It imitates the devices' firmware closely enough for the tests, but it is a test tool, not a description of the devices.

## Examples

[examples/](https://github.com/ionelectricity/ion-lan/tree/main/python/examples) has small programs that run as they are:

| Example | What it does |
|---|---|
| [read_relay.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/read_relay.py) | Prints the relay's details and a table of its channels |
| [switch_group.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/switch_group.py) | Puts a relay group in manual override and switches it on or off; releases a locked group when asked |
| [log_events.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/log_events.py) | Prints the relay's events, and carries on where it stopped after a restart |
| [watch_hanblue.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/watch_hanblue.py) | Prints each new meter reading of a HANblue |

## What the library covers

It reads measurements and events, switches relay groups and sets their modes. It leaves out what belongs to installation and maintenance: grouping the channels, Wi-Fi and Bluetooth setup, firmware updates, resets, protection thresholds, timetables and cloud settings. Use the iON app or the device's own web page for those.

Some methods are there already for what the relay's firmware doesn't offer over the local network yet. They raise `NotSupportedError` until it does: `upload_https_certificate()`, `https_certificate()` and `reset_https_certificate()` (the relay's own HTTPS certificate), `upload_mqtt_certificate()` (a client certificate for an MQTT broker of your own), and `discover()`, which will find the devices on the network.

The library follows the devices' current firmware. When the firmware's API changes, a new version of the library will speak it, and code written for this one keeps working.

## Development

```
cd python
python3 -m venv .venv && .venv/bin/pip install -e . pytest anyio
.venv/bin/python -m pytest
```

The tests start the simulator on local ports and make throwaway certificates with the `openssl` command, or with the `cryptography` package where that command is missing. They also check the shared fixtures in the [fixtures](https://github.com/ionelectricity/ion-lan/tree/main/fixtures) folder at the repository root, which the JavaScript package decodes the same way.

## Licence

MIT. See [LICENSE](https://github.com/ionelectricity/ion-lan/blob/main/python/LICENSE).
