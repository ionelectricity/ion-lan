# ion-modbus

A Modbus TCP server for iON Smart Relays and HANblue meter readers, for PLCs, SCADA systems and energy managers. Each device is a Modbus unit. The server reads the devices over the local network with [ion-lan](https://github.com/ion-intelligent-electricity/ion-lan) and answers every Modbus request from the latest reading; with writes turned on, Modbus clients switch the relay groups and set their modes.

> **Modbus TCP has no authentication and no encryption.** Anyone who can reach the server's port can read every value and, with `writes = on`, switch the relays. So the server listens on 127.0.0.1 and refuses every write until you change that; even then, every program and user on this computer can reach the port. Listen on a network interface (or 0.0.0.0) only on a network that just trusted machines can reach, such as a separate VLAN for the controls or a firewall that admits only the PLC, and turn writes on only where a client must switch. The configuration file holds relay passcodes in plain text: let only the user the server runs as read it (`chmod 600`).

## Install

Neither ion-modbus nor ion-lan is on PyPI. Install both from a clone of the ion-lan repository, ion-lan first, so that pip doesn't look for it on PyPI:

```sh
git clone -b marathon/pip-npm-drivers https://github.com/ion-intelligent-electricity/ion-lan.git
cd ion-lan/drivers/ion-modbus
python3 -m venv .venv
.venv/bin/pip install -e ../../python    # ion-lan
.venv/bin/pip install -e .               # ion-modbus, with pymodbus 3.16 from PyPI
```

It needs Python 3.10 or newer, as pymodbus does.

## Run

```sh
cp config.example.ini ion-modbus.ini         # then change the devices in it
.venv/bin/ion-modbus --check ion-modbus.ini  # says what it sets up, and loads the certificates
.venv/bin/ion-modbus ion-modbus.ini          # or: .venv/bin/python -m ion_modbus ion-modbus.ini
```

`--check` contacts no device and opens no port. The server logs to stderr and runs until Ctrl+C or SIGTERM, so a service manager such as systemd can run it. `--log-level` takes `debug`, `info` (the default), `warning` or `error`; `--map` prints the register map below. It exits with 0 after a clean stop, 1 when it can't start (its port is taken, say) and 2 for a configuration it can't use.

## Configuration

An INI file: a `[server]` section, and a section per device, `[relay <name>]` or `[hanblue <name>]`. The name is yours and shows in the logs. [config.example.ini](config.example.ini) has every option. A mistake stops the server with a message that names the file, the section and what to change.

| `[server]` | Default | |
|---|---|---|
| `bind` | `127.0.0.1` | The address to listen on: 127.0.0.1 for this computer only, the address of one network interface, or 0.0.0.0 for all of them. |
| `port` | `5020` | Modbus's own port, 502, needs root or the CAP_NET_BIND_SERVICE capability. |
| `writes` | `off` | `on` lets Modbus clients switch relay groups and set their modes. `off` answers every write with ILLEGAL FUNCTION. |
| `relay_interval` | `3` | Seconds between readings of each relay, at least 3: the relay refreshes its measurements every 3 s. |
| `hanblue_interval` | `10` | Seconds between readings of each HANblue, at least 10. A HANblue reads the meter every 60 s unless it was set otherwise (register `read_interval`). |

| `[relay <name>]` | |
|---|---|
| `unit` | The Modbus unit id (slave id) of the relay, 1 to 247. Required, and different for each device. |
| `address` | The relay's IP address. Required. Its mDNS name (`something.local`) works too, but mDNS doesn't work on every network. |
| `port` | When it isn't 443 (HTTPS) or 80 (HTTP). |
| `https` | `auto` (the default) tries HTTPS, then plain HTTP; `on` or `off` skips that. |
| `passcode` | The relay's 8-digit passcode, if it asks for one. It never shows in the logs. |
| `ca_cert` | The certificate authority that signed the relay's HTTPS certificate (a PEM file). |
| `verify` | `on` by default; `off` accepts any HTTPS certificate, for a test bench only, and can't go with `ca_cert`. |
| `client_cert`, `client_key` | A client certificate and its key (PEM files), for a relay that requires one (mutual TLS). Leave out `client_key` when the key is in the certificate's file. |

Certificate paths are relative to the configuration file's folder. ion-lan's README says more about [connecting to a relay](https://github.com/ion-intelligent-electricity/ion-lan/tree/main/python#connecting). Each device has one section: two sections with the same address and port are refused, as their commands wouldn't wait for each other.

| `[hanblue <name>]` | |
|---|---|
| `unit`, `address` | As for a relay. |
| `port` | When it isn't 80. A HANblue serves plain HTTP and asks for no passcode. |

## How it works

**Reading.** Each device has a polling loop of its own, which reads it at once when the server starts and then every `relay_interval` or `hanblue_interval` seconds. A Modbus read never waits for the network: it gets the latest reading. While a device can't be read (it is off, or the passcode is wrong), its unit still answers: discrete input `reachable` reads 0, the measurements NaN, the flags 0 and the codes `none`; the serial number, firmware versions and HANblue ID keep the last values read. A relay whose measurements are stale (more than 30 s old, which points to a fault inside it) has `stale` set and its measurements read NaN, while its relay groups stay current. The log says once when a device stops answering, and once when it answers again.

**Writing.** With `writes = on`, each relay group has three points to write: coil `on`, coil `release` and holding register `mode`. A write is checked at once, against the latest reading and the commands still waiting, and a write that can't be carried out gets a Modbus exception (see [Exception codes](#exception-codes)) and sends nothing to the relay. Otherwise it is answered at once, which a PLC's timeout of a second or two needs, and the relay unit carries the command out with ion-lan in the background, one command after the other, in the order they were written. The group's `command_result` register says how it went: `running`, then `done`, `refused`, `timeout` or `failed`. While a command waits or runs, coil `on` and register `mode` read what was written. A write of what a point reads already sends nothing and sets `command_result` to `done`, so a PLC can write its outputs on every cycle; a write that the rules refuse, such as a switch for a group on its schedule, is refused all the same. Up to 16 commands can wait for a relay, and more answer SERVER DEVICE BUSY.

The rules that every iON driver follows:

- A group takes switch commands only in `manual_override`, or in a `schedule_override` that another app started. Write 2 (manual_override) to `mode` first: the switch can follow at once, as it waits for the mode change, and ion-lan keeps the 3 s the relay needs between the two. `schedule` and `managed` groups refuse switch commands.
- A locked group (`fault`: a protection tripped; `local_control`: someone switched it by hand on the panel) takes no switch command and no mode, not even `manual_override`. Only coil `release` releases it: the group goes to `manual_override`, with its relays as they are. Check why it locked first; a protection trips for a reason. On a group that isn't locked, `release` does nothing, and writing 0 to it never does anything.
- A group exists while a channel is in it, and one that doesn't exist takes no command (ILLEGAL DATA ADDRESS).
- Installers can regroup the channels at any time. The next reading shows the new groups in `exists`, `channels` and each channel's `group` (a channel moved between two groups that both stay shows within a minute).

A protection can trip between two readings, so a write can be taken for a group that locked meanwhile. When the command's turn comes, the groups are read again: a switch or a mode for a group that is locked by then is refused (`command_result` `refused`) and not sent, and so is a release for a group that locked again, another way, since the release was written. One gap remains. ion-lan reads the groups once more right before it sends a mode, and the relay's firmware takes `manual_override` for a locked group as its release, so a protection that trips in the few milliseconds between the driver's read and ion-lan's would be released by a `mode` write of 2. Closing it needs ion-lan or the firmware: see [docs/NOTES.md](docs/NOTES.md).

Each refusal is logged once while it stays the same for its address, so a PLC that writes every cycle doesn't fill the log.

## Register map

- Addresses are the protocol's, counted from 0. Tools that number from 1 (30001 for input register 0, 40001 for holding register 0, 10001 for discrete input 0, 1 for coil 0) add 1 to them; modpoll uses them as they are with `-0`.
- Every relay unit has the map of a relay, and every HANblue unit that of a HANblue. Register 0 (`map_version`) holds the map's version, which changes only if an address changes meaning; register 1 tells the two kinds apart.
- Each relay group *n* starts at 100 + 10 × (*n* − 1) in every table, and each channel at 200 + 30 × (*n* − 1).
- float32 (IEEE 754, 2 registers), float64 (4 registers) and uint32 (2 registers) come high word first: big-endian word order, "ABCD", as in pymodbus's default and modpoll's `-f`. They start at even addresses.
- A value that isn't there reads NaN: the device can't be read, the relay's measurements are stale, or the meter doesn't report it. uint16 values say what they read instead.
- Energy counters are float64, in Wh (varh for reactive energy): a float32 has 24 bits of precision, so above 16,777,216 Wh (about 16.8 MWh) it can't hold every watt-hour.
- Texts are ASCII, two characters per register, the first in the high byte, padded with NUL bytes.
- Addresses between the documented ones read 0. Reading past the end of a table answers ILLEGAL DATA ADDRESS, and so does writing anything but the three points of each relay group.
- Units are SI, as in ion-lan: V, A, W, VA, var, Hz, Wh, varh, seconds; power factor and harmonic distortion are ratios. Active power is negative while exporting.

`python -m ion_modbus --map` prints the tables below, which come from the code, and a test checks that they match.

<!-- register map: start -->

### iON Smart Relay

#### Discrete inputs (function code 2)

| Address | Name | Description |
|---|---|---|
| 0 | `reachable` | 1 while the driver gets readings from the relay. While it is 0, the other bits read 0 and the measurements NaN. |
| 1 | `stale` | 1 when the relay says its measurements are more than 30 s old, which points to a fault inside it. The measurements then read NaN. |

Group *n* (1 to 4) starts at 100 + 10 × (*n* − 1); the addresses are those of groups 1, 2, 3, 4.

| Address | Name | Description |
|---|---|---|
| 100, 110, 120, 130 | `exists` | 1 while at least one channel is in the group. Only then does the group exist and take commands. |
| 101, 111, 121, 131 | `on` | The group's relays are on (closed), as the relay reports them. |
| 102, 112, 122, 132 | `locked` | A protection tripped (`fault`) or someone switched the group by hand on the panel (`local_control`). It takes no command until it is released. |
| 103, 113, 123, 133 | `switchable` | The group takes switch commands: its mode is manual_override or schedule_override. |
| 104, 114, 124, 134 | `switch_pending` | A switch command is still moving the group's relays. |

Channel *n* (1 to 4) starts at 200 + 30 × (*n* − 1); the addresses are those of channels 1, 2, 3, 4.

| Address | Name | Description |
|---|---|---|
| 200, 230, 260, 290 | `relay_on` | The channel's relay is on (closed). |

#### Coils (function codes 1, 5 and 15)

Group *n* (1 to 4) starts at 100 + 10 × (*n* − 1); the addresses are those of groups 1, 2, 3, 4.

| Address | Name | Description |
|---|---|---|
| 100, 110, 120, 130 | `on` | Write 1 to switch the group on, 0 to switch it off. Reads the state the group is switched to: that of the latest command while one is waiting or under way, else the one the relay reports. |
| 101, 111, 121, 131 | `release` | Write 1 to release a locked group: it goes to manual_override with its relays as they are. 1 does nothing for a group that isn't locked, and 0 nothing at all. Reads 0. |

#### Input registers (function code 4)

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 0 | `map_version` | uint16 |  | 1: the version of this register map. |
| 1 | `device_kind` | uint16 |  | 1: an iON Smart Relay. |
| 2 | `serial_number` | ASCII, 32 characters (16 registers) |  | As printed on the relay. Empty until the driver has read it; kept while the relay can't be reached. |
| 18 | `firmware_version` | ASCII, 32 characters (16 registers) |  | The firmware that runs the relay's LAN API. |
| 34 | `controller_version` | ASCII, 32 characters (16 registers) |  | The firmware of the relay's measuring chip. |
| 50 | `reading_time` | uint32 (2 registers) | s | When the relay measured, as Unix time (seconds since 1970-01-01 UTC); 0 without a reading. |
| 52 | `active_power` | float32 (2 registers) | W | Sum over the four channels; negative while exporting. |
| 54 | `energy_imported` | float64 (4 registers) | Wh | Sum of the channels' import counters. |
| 58 | `energy_exported` | float64 (4 registers) | Wh | Sum of the channels' export counters. |

Group *n* (1 to 4) starts at 100 + 10 × (*n* − 1); the addresses are those of groups 1, 2, 3, 4.

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 100, 110, 120, 130 | `reported_mode` | uint16 |  | What drives the group, as the relay reports it: a mode code. |
| 101, 111, 121, 131 | `mode_cause` | uint16 |  | Why demand management acted or which protection tripped: a cause code, 0 for none. |
| 102, 112, 122, 132 | `pending_mode` | uint16 |  | The mode a mode change is on its way to: a mode code, 0 when none is under way. |
| 103, 113, 123, 133 | `channels` | uint16 |  | The group's channels, as bits: bit 0 is channel 1, bit 3 channel 4. 0 when the group doesn't exist. |
| 104, 114, 124, 134 | `command_result` | uint16 |  | The outcome of the latest command written for the group: a command result. |

Channel *n* (1 to 4) starts at 200 + 30 × (*n* − 1); the addresses are those of channels 1, 2, 3, 4.

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 200, 230, 260, 290 | `group` | uint16 |  | The relay group the channel is in, 1 to 4; 0 without a reading. |
| 202, 232, 262, 292 | `voltage` | float32 (2 registers) | V | RMS. |
| 204, 234, 264, 294 | `current` | float32 (2 registers) | A | RMS. |
| 206, 236, 266, 296 | `active_power` | float32 (2 registers) | W | Negative while the circuit exports, behind a solar inverter for example. |
| 208, 238, 268, 298 | `apparent_power` | float32 (2 registers) | VA | — |
| 210, 240, 270, 300 | `power_factor` | float32 (2 registers) |  | -1 to 1, negative while exporting. |
| 212, 242, 272, 302 | `frequency` | float32 (2 registers) | Hz | — |
| 214, 244, 274, 304 | `voltage_thd` | float32 (2 registers) |  | Total harmonic distortion of the voltage, as a ratio: 0.03 is 3 %. |
| 216, 246, 276, 306 | `current_thd` | float32 (2 registers) |  | Total harmonic distortion of the current, as a ratio. |
| 218, 248, 278, 308 | `energy_imported` | float64 (4 registers) | Wh | The channel's import counter. |
| 222, 252, 282, 312 | `energy_exported` | float64 (4 registers) | Wh | The channel's export counter. |

#### Holding registers (function codes 3, 6 and 16)

Group *n* (1 to 4) starts at 100 + 10 × (*n* − 1); the addresses are those of groups 1, 2, 3, 4.

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 100, 110, 120, 130 | `mode` | uint16 |  | Write 1 (schedule), 2 (manual_override) or 3 (managed) to give the group that mode. Reads the mode it is set to, 1, 2 or 3 (the one on its way while a change is waiting or under way), or 0 when its mode is none of them. |

### HANblue

#### Discrete inputs (function code 2)

| Address | Name | Description |
|---|---|---|
| 0 | `reachable` | 1 while the driver gets answers from the HANblue. While it is 0, the other bits read 0 and the values NaN. |
| 1 | `supply_on` | The meter's own breaker lets power through. 0 when it doesn't, or when the meter doesn't say: input register `supply_on` tells them apart. |
| 2 | `cloud_connected` | The HANblue is connected to the iON cloud. |

#### Input registers (function code 4)

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 0 | `map_version` | uint16 |  | 1: the version of this register map. |
| 1 | `device_kind` | uint16 |  | 2: a HANblue. |
| 2 | `device_id` | ASCII, 32 characters (16 registers) |  | The HANblue's ID in the iON cloud, usually its MAC address. Empty until the driver has read it; kept while the HANblue can't be reached. |
| 18 | `read_interval` | float32 (2 registers) | s | How often the HANblue reads the meter. |
| 20 | `reading_time` | uint32 (2 registers) | s | The meter's clock when the HANblue read it, as Unix time; 0 when there's no reading or the meter's clock isn't set. |
| 22 | `active_tariff` | uint16 |  | The tariff (rate) in force, numbered from 1; 0 when the meter doesn't say. |
| 23 | `supply_on` | uint16 |  | 1 when the meter's own breaker lets power through, 0 when it doesn't, 65535 when the meter doesn't say. |
| 24 | `cloud_connected` | uint16 |  | 1 while the HANblue is connected to the iON cloud, 0 when it isn't, 65535 while it can't be reached. |
| 50 | `active_power` | float32 (2 registers) | W | The whole installation; negative while exporting. |
| 52 | `reactive_power` | float32 (2 registers) | var | — |
| 54 | `apparent_power` | float32 (2 registers) | VA | — |
| 56 | `current` | float32 (2 registers) | A | Summed over the phases. |
| 58 | `power_factor` | float32 (2 registers) |  | 0 to 1. |
| 60 | `frequency` | float32 (2 registers) | Hz | — |
| 62 | `neutral_current` | float32 (2 registers) | A | — |
| 64 | `energy_imported` | float64 (4 registers) | Wh | The meter's import counter, over all tariffs. |
| 68 | `energy_exported` | float64 (4 registers) | Wh | The meter's export counter, over all tariffs. |
| 72 | `reactive_energy_imported` | float64 (4 registers) | varh | — |
| 76 | `reactive_energy_exported` | float64 (4 registers) | varh | — |

Phase *n* (1 to 3) starts at 100 + 10 × (*n* − 1); the addresses are those of phases 1, 2, 3.

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 100, 110, 120 | `voltage` | float32 (2 registers) | V | — |
| 102, 112, 122 | `current` | float32 (2 registers) | A | — |
| 104, 114, 124 | `active_power` | float32 (2 registers) | W | Negative while exporting. |
| 106, 116, 126 | `power_factor` | float32 (2 registers) |  | 0 to 1. |

Tariff *n* (1 to 6) starts at 200 + 10 × (*n* − 1); the addresses are those of tariffs 1, 2, 3, 4, 5, 6.

| Address | Name | Type | Unit | Description |
|---|---|---|---|---|
| 200, 210, 220, 230, 240, 250 | `energy_imported` | float64 (4 registers) | Wh | — |
| 204, 214, 224, 234, 244, 254 | `energy_exported` | float64 (4 registers) | Wh | — |

A HANblue has no coils and no holding registers: reading them answers ILLEGAL DATA ADDRESS.

### Codes

#### Mode codes

| Code | Mode | Meaning |
|---|---|---|
| 0 | `none` | No mode: the group doesn't exist or the driver has no reading of the relay. In `pending_mode`: no change under way. In the holding register `mode`: the group's mode is none of the three you can write. |
| 1 | `schedule` | The relay's schedule drives the group. |
| 2 | `manual_override` | Switch commands drive the group (coil `on`). Writing it to a locked group is refused: only coil `release` releases a lock. |
| 3 | `managed` | The relay's demand management drives the group, within the limits it was given. `mode_cause` says why it acted. |
| 4 | `schedule_override` | A switch command on top of the schedule, until the schedule's next event (firmware built for it). Takes switch commands. Reported only. |
| 5 | `local_control` | Someone switched the group by hand on the panel. Locked. Reported only. |
| 6 | `timetable` | The measuring chip's own timetable. Reported only. |
| 7 | `fault` | A protection tripped; `mode_cause` says which. Locked. Reported only. |
| 255 | `unknown` | A mode this version of the driver doesn't know. Takes no switch command. |

#### Cause codes, with the relay's names for the causes

| Code | Cause |
|---|---|
| 0 | none: no cause, or a mode without one |
| 1 | `energycredit` |
| 2 | `demandcontrol` |
| 3 | `highfrequency` |
| 4 | `lowfrequency` |
| 5 | `highve` |
| 6 | `lowve` |
| 7 | `overvoltage` |
| 8 | `undervoltage` |
| 9 | `currentuserlimit` |
| 10 | `apparentpoweruserlimit` |
| 11 | `maxcurrent` |
| 12 | `maxapparentpower` |
| 13 | `maxtemperature` |
| 255 | unknown: a cause this version of the driver doesn't know |

#### Command results

| Code | Result | Meaning |
|---|---|---|
| 0 | `idle` | No command for the group since the driver started. |
| 1 | `running` | A command written for the group is waiting or under way. |
| 2 | `done` | The relay carried out the latest command, or the latest write found what it asked for in effect already. |
| 3 | `refused` | The relay or the iON rules refused the latest command when its turn came: the group's mode, a lock, a mode change under way or a group that no longer exists. |
| 4 | `timeout` | The relay didn't report the change within 10 s. It may still carry the command out; or another command for the group was still under way, and this one wasn't sent. |
| 5 | `failed` | The latest command couldn't be carried out: the relay couldn't be reached or answered with an error. |

#### Device kinds

| Code | Device |
|---|---|
| 1 | iON Smart Relay |
| 2 | HANblue |

### Exception codes

| Code | Exception | When |
|---|---|---|
| 01 hex | ILLEGAL FUNCTION | Any write while `writes = off`, the default. |
| 02 hex | ILLEGAL DATA ADDRESS | An address outside the unit's map, a write to an address that can't be written (every address of a HANblue), or a command for a relay group that doesn't exist. |
| 03 hex | ILLEGAL DATA VALUE | A mode other than 1, 2 or 3 written to `mode`, or a malformed request. |
| 04 hex | SERVER DEVICE FAILURE (SLAVE DEVICE FAILURE in older documents) | The iON rules refuse the command in the group's present state: a switch for a group whose mode isn't manual_override or schedule_override, or a switch or a mode for a locked group, manual_override included. |
| 06 hex | SERVER DEVICE BUSY | Try again shortly: the relay has a mode change under way for the group that no command waiting in the driver will finish (another app started it, or an earlier command timed out), or 16 commands are already waiting for the device. |
| 0A hex | GATEWAY PATH UNAVAILABLE | A unit id that no device in the configuration has. |
| 0B hex | GATEWAY TARGET DEVICE FAILED TO RESPOND | A write for a device the driver has no current reading of: it can't be reached, or the driver has just started. Reads still answer, with `reachable` 0. |

<!-- register map: end -->

## Examples

With pymodbus, whose client comes with ion-modbus:

```python
import asyncio

from pymodbus.client import AsyncModbusTcpClient


async def main() -> None:
    client = AsyncModbusTcpClient("127.0.0.1", port=5020)
    await client.connect()
    relay = 1  # the relay's unit

    answer = await client.read_input_registers(202, count=6, device_id=relay)  # channel 1
    voltage, current, power = client.convert_from_registers(answer.registers, client.DATATYPE.FLOAT32)
    print(f"channel 1: {voltage:.1f} V, {current:.2f} A, {power:.0f} W")

    flags = (await client.read_discrete_inputs(110, count=4, device_id=relay)).bits  # group 2
    exists, on, locked, switchable = flags[:4]
    if exists and not locked:
        await client.write_register(110, 2, device_id=relay)  # mode: manual_override
        await client.write_coil(110, True, device_id=relay)  # on
        while (await client.read_input_registers(114, count=1, device_id=relay)).registers[0] == 1:
            await asyncio.sleep(0.5)  # command_result: running
    client.close()


asyncio.run(main())
```

With [modpoll](https://www.modbusdriver.com/modpoll.html), `-0` for addresses from 0 and `-f` for big-endian floats:

```sh
modpoll -m tcp -p 5020 -a 1 -0 -1 -t 3:f32 -f -r 202 -c 3 127.0.0.1   # channel 1: voltage, current, active power
modpoll -m tcp -p 5020 -a 1 -0 -1 -t 1 -r 110 -c 5 127.0.0.1          # group 2: exists, on, locked, switchable, switch_pending
modpoll -m tcp -p 5020 -a 1 -0 -1 -t 4 -r 110 -c 1 127.0.0.1 2        # group 2: mode manual_override (FC 6)
modpoll -m tcp -p 5020 -a 1 -0 -1 -t 0 -r 110 -c 1 127.0.0.1 1        # group 2: on (FC 5)
modpoll -m tcp -p 5020 -a 1 -0 -1 -t 3 -r 114 127.0.0.1               # group 2: command_result
modpoll -m tcp -p 5020 -a 10 -0 -1 -t 3:f64 -f -r 64 -c 2 127.0.0.1   # the HANblue at unit 10: energy imported, exported
```

## Development

```sh
.venv/bin/pip install pytest ruff
.venv/bin/python -m pytest
.venv/bin/ruff check .
```

The tests start ion-lan's simulator, `simulator/ion_sim.py` in the ion-lan repository, on free local ports; set `ION_LAN_SIMULATOR` to its path when this folder isn't inside an ion-lan clone. They use anyio's pytest plugin, which comes with ion-lan. After a change to the register map, paste the output of `python -m ion_modbus --map` between the markers in this README.

## Licence

AGPL-3.0-only. See [LICENSE](LICENSE).
