# ion-lan for Python

Read and control iON devices over your local network, from Python 3.9 or newer:

- **iON Smart Relay**: four monitored circuits, each with a relay. It comes as a four-channel single-phase relay or as a three-phase relay.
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

`read()` returns a `RelayReading` with the four channels and some totals. The relay refreshes its measurements every 3 seconds.

```python
reading = relay.read()
print(reading.time)                      # when the relay measured (UTC)
print(reading.active_power, "W")         # the total over the channels
ch2 = reading.channel(2)                 # or reading.channels[1]
print(ch2.voltage, "V", ch2.current, "A", ch2.power_factor, ch2.energy_imported, "Wh")
print(ch2.relay_on, ch2.mode)            # True or False; RelayMode.MANUAL or RelayMode.TIMETABLE
```

Each `ChannelReading` has: `channel` (1 to 4), `relay_on`, `mode`, `voltage`, `current`, `active_power`, `apparent_power`, `power_factor`, `frequency`, `energy_imported`, `energy_exported`, `voltage_thd` and `current_thd`. Active power and power factor are negative while the circuit exports, for example behind a solar inverter.

`reading.stale` is True when the measurements are more than 30 seconds old, which points to a fault inside the relay.

`info()` returns the serial number, the variant, the firmware version, the network interfaces, whether a passcode is required, and the relay's clock.

### Harmonics

`read_harmonics()` returns the spectrum of each channel's voltage and current: 51 values each, the DC component and then harmonics 1 to 50.

```python
harmonics = relay.read_harmonics()
voltage = harmonics.channel(1).voltage   # index 1 is the fundamental, index 3 the third harmonic
print(voltage[3] / voltage[1])           # the third harmonic as a share of the fundamental
```

The values are magnitudes on the relay's own scale, from 0 to 1, as the relay reports them. Comparing them with each other, as above, doesn't depend on that scale. `harmonics.stale` is True when the relay's measurements are more than 30 seconds old.

### Three-phase relays

On a three-phase relay, channels 1 to 3 measure phases L1 to L3, channel 4 measures the neutral, and one relay switches all of them. `reading.active_power` and the energy totals add up L1 to L3, and `reading.neutral_current` is the current in the neutral. Switch it with `turn_on()` and `turn_off()` without channel numbers. `relay.variant()` tells the two kinds apart.

## Switching relays

Each channel either follows its **timetable** or takes **manual** commands. A channel that follows its timetable ignores switch commands, so put it in manual mode first:

```python
from ion_lan import RelayMode

relay.set_mode(RelayMode.MANUAL, 2)      # channel 2 now takes commands
relay.turn_on(2)                         # returns once the relay reports channel 2 on
relay.turn_off(2)
relay.set_mode(RelayMode.TIMETABLE, 2)   # back to the timetable, and to the timetable's state

relay.set_mode(RelayMode.MANUAL)         # all four channels
relay.turn_off(1, 3)                     # several channels
relay.switch({1: True, 4: False})        # some on and some off, on a four-channel relay
```

Without channel numbers, `turn_on()`, `turn_off()` and `set_mode()` apply to all four channels.

The relay needs 3 seconds between a mode change and a switch command. The library waits for them, so your code needs no pause of its own.

The switch methods wait until the relay reports the new state, and return that reading. If the relay doesn't report it within `timeout` seconds (10 by default), they raise `CommandTimeoutError`. The relay keeps trying, and `read()` shows when it gets there. A channel held off by its protection is one reason this can happen.

A switch command for a channel in timetable mode raises `TimetableModeError` and sends nothing. Its `channels` attribute names the channels that follow their timetable.

## Watching for changes

`watch()` yields a new reading every few seconds, for as long as you loop over it:

```python
for reading in relay.watch(interval=5):  # at least 3 seconds
    print(reading.time, reading.active_power)
```

`events()` yields what happens on the relay, as it happens:

- `RelayChanged`: relays switched, for whatever reason: a command, the timetable or the protection. `changes` lists each channel that switched and its new state, and `before` and `after` hold all four states.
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
| `NoDataError` | The device has no data for this request yet. |
| `DeviceError` | The device reported an error or sent an answer the library can't read, or it isn't the kind of device the client is for. |
| `TimetableModeError` | A switch command for a channel that follows its timetable. Nothing was sent. |
| `CommandTimeoutError` | The relay accepted a command but didn't report the change in time. |
| `ChannelError` | A channel number that doesn't exist, or channel numbers for a three-phase relay. Also a `ValueError`. |

The messages say what went wrong and, where it helps, what to pass instead.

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

Channels, phases and tariffs are numbered from 1. Every result is a frozen data class; `to_dict()` turns it into JSON-ready values (times as ISO 8601 text, enums as text). The JavaScript package returns the same values, with camelCase names.

## Trying it without a device

The repository has a simulator of both devices, which the tests use. From a checkout of the repository, with only Python installed:

```
python3 simulator/ion_sim.py relay --port 8080
python3 python/examples/read_relay.py 127.0.0.1:8080
```

`python3 simulator/ion_sim.py --help` lists its options: the three-phase variant, a passcode, HTTPS, mTLS and the HANblue. It imitates the devices' firmware closely enough for the tests, but it is a test tool, not a description of the devices.

## Examples

[examples/](https://github.com/ionelectricity/ion-lan/tree/main/python/examples) has small programs that run as they are:

| Example | What it does |
|---|---|
| [read_relay.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/read_relay.py) | Prints the relay's details and a table of its channels |
| [switch_channel.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/switch_channel.py) | Puts a channel in manual mode and switches it on or off |
| [log_events.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/log_events.py) | Prints the relay's events, and carries on where it stopped after a restart |
| [watch_hanblue.py](https://github.com/ionelectricity/ion-lan/blob/main/python/examples/watch_hanblue.py) | Prints each new meter reading of a HANblue |

## What the library covers

It reads measurements and events, and switches relays. It leaves out what belongs to installation and maintenance: Wi-Fi and Bluetooth setup, firmware updates, resets, protection thresholds, timetables and cloud settings. Use the iON app or the device's own web page for those.

The library follows the devices' current firmware. When the firmware's API changes, a new version of the library will speak it, and code written for this one keeps working.

## Development

```
cd python
python3 -m venv .venv && .venv/bin/pip install -e . pytest anyio
.venv/bin/python -m pytest
```

The tests start the simulator on local ports and make throwaway certificates with the `openssl` command. They also check the shared fixtures in the [fixtures](https://github.com/ionelectricity/ion-lan/tree/main/fixtures) folder at the repository root, which the JavaScript package decodes the same way.

## Licence

MIT. See [LICENSE](https://github.com/ionelectricity/ion-lan/blob/main/python/LICENSE).
