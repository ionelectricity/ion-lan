# Data model

What the Python package `ion-lan` and the npm package `@ionelectricity/lan` return, field by field, for both languages at once. From the same device answer, both packages return the same values: the [fixtures](../fixtures) check this in both test suites. Later versions may add fields and values, as [compatibility.md](compatibility.md) explains.

## Conventions

- **Names**: Python uses snake_case and JavaScript camelCase. Otherwise the names are the same: `active_power` in Python is `activePower` in JavaScript. The tables below give both.
- **Units**: SI, with energy in watt-hours: V, A, W, VA, var, Wh, varh and Hz. Power factor and harmonic distortion are ratios: 0.03 is 3 %. Durations are in seconds.
- **Signs**: active power and power factor are negative while a circuit exports, for example behind a solar inverter.
- **Numbering**: channels (1 to 4), phases (1 to 3) and tariffs start at 1, as on the devices.
- **Times**: in UTC. Python returns a timezone-aware `datetime`, JavaScript a `Date`.
- **Missing values**: `None` in Python, `null` in JavaScript. The tables say "or null" where a value can be missing.
- **Lists**: tuples in Python, read-only arrays in JavaScript.
- **Immutability**: Python results are frozen data classes. JavaScript results are plain objects, typed read-only.

## As JSON

`to_dict()` in Python and `JSON.stringify()` in JavaScript give JSON with the same values; only the case of the keys differs. Times become ISO 8601 text in UTC with milliseconds, and fixed-set values become their strings. An event's `cursor` is there only on events that came from `events()`. A relay change, from Python's `json.dumps(event.to_dict())`:

```json
{"type": "relay_changed", "log": "system", "index": 3, "time": "2026-10-31T09:15:03.000Z",
 "before": [true, false, false, false], "after": [true, true, false, false],
 "changes": [{"channel": 2, "on": true}], "cursor": {"system": 4, "power_quality": 0}}
```

JavaScript writes the same, with `"powerQuality"` in the cursor.

## Fixed sets

Some fields take one of a few strings:

| Set | Values |
|---|---|
| `RelayVariant` | `four_single_phase`, `three_phase` |
| `RelayMode` | `timetable`, `manual` |
| `EventLog` | `system`, `power_quality` |
| `DeviceEventKind` | `power_up`, `clock_changed`, `clock_synchronized`, `other` |
| `PowerQualityKind` | `interruption`, `dip`, `swell`, `rapid_voltage_change`, `other` |

Both packages export each set under the same name, with the same member names: `RelayMode.MANUAL` is `"manual"` in both. In Python each set is a `str` enum, so `RelayMode.MANUAL == "manual"` is true. In JavaScript each is a constant object, and TypeScript types the field as a union of the strings.

`other` stands for a kind this version of the package doesn't know, such as an event type added by newer firmware. The event's `raw_type` (`rawType`) then holds the device's own name for it.

## iON Smart Relay

### RelayInfo

What `info()` returns.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `serial_number` | `serialNumber` | string | As printed on the device |
| `variant` | `variant` | `RelayVariant` | Four single-phase channels, or three-phase |
| `firmware_version` | `firmwareVersion` | string | The version of the measuring firmware |
| `interfaces` | `interfaces` | list of strings | The network interfaces the firmware supports: `ethernet`, `wifi` |
| `passcode_required` | `passcodeRequired` | boolean | Whether requests need the passcode |
| `clock` | `clock` | time or null | The relay's clock when it answered; null when it isn't set |

### RelayReading

What `read()` and `watch()` return, and what the switch methods return once the relay reports the change. The relay refreshes its measurements every 3 seconds.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `time` | `time` | time | When the relay measured |
| `variant` | `variant` | `RelayVariant` | The relay's variant |
| `stale` | `stale` | boolean | True when the measurements are more than 30 seconds old, which points to a fault inside the relay |
| `channels` | `channels` | list of 4 `ChannelReading` | In order: the first is channel 1. Python also has `reading.channel(n)` |
| `active_power` | `activePower` | number (W) | The sum over the channels; on a three-phase relay, over L1 to L3 |
| `energy_imported` | `energyImported` | number (Wh) | Summed the same way |
| `energy_exported` | `energyExported` | number (Wh) | Summed the same way |
| `neutral_current` | `neutralCurrent` | number (A) or null | On a three-phase relay, the current in the neutral (channel 4); null on a four-channel relay |

### ChannelReading

One of a reading's four `channels`.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `channel` | `channel` | integer | 1 to 4 |
| `relay_on` | `relayOn` | boolean | Whether the channel's relay is closed, so power flows |
| `mode` | `mode` | `RelayMode` or null | Whether the channel follows its timetable or takes switch commands; null if the firmware doesn't say |
| `voltage` | `voltage` | number (V) | RMS. On a three-phase relay, channel 4 reads neutral to earth |
| `current` | `current` | number (A) | RMS |
| `active_power` | `activePower` | number (W) | Negative while exporting |
| `apparent_power` | `apparentPower` | number (VA) | |
| `power_factor` | `powerFactor` | number | -1 to 1, negative while exporting |
| `frequency` | `frequency` | number (Hz) | |
| `energy_imported` | `energyImported` | number (Wh) | The channel's import counter |
| `energy_exported` | `energyExported` | number (Wh) | The channel's export counter |
| `voltage_thd` | `voltageThd` | number | Total harmonic distortion of the voltage, as a ratio |
| `current_thd` | `currentThd` | number | Total harmonic distortion of the current, as a ratio |

### RelayHarmonics

What `read_harmonics()` (`readHarmonics()` in JavaScript) returns: the spectrum of each channel's voltage and current.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `stale` | `stale` | boolean | True when the relay's measurements are more than 30 seconds old, which points to a fault inside the relay |
| `channels` | `channels` | list of 4 `ChannelHarmonics` | In order: the first is channel 1. Python also has `harmonics.channel(n)` |

### ChannelHarmonics

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `channel` | `channel` | integer | 1 to 4 |
| `voltage` | `voltage` | list of 51 numbers | The voltage's spectrum |
| `current` | `current` | list of 51 numbers | The current's spectrum |

Index 0 of each list is the DC component, and index n is harmonic n, so index 1 is the fundamental. The values are magnitudes on the relay's own scale, from 0 to 1, as the relay reports them. Divide by index 1 to get each harmonic as a share of the fundamental, the way limits for harmonics are usually given.

<!-- TODO(sampaio96): say what the relay's spectrum scale is relative to, and give the values in V and A if it allows. -->

### Events

What `events()` yields, in the order the relay logged them. In JavaScript, `monitor()` emits them too. There are three kinds, told apart by `type`; in Python, `isinstance()` works as well. Every event has these fields:

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `type` | `type` | string | `relay_changed`, `device_event` or `power_quality_event` |
| `log` | `log` | `EventLog` | The log the record came from: `power_quality` for a power-quality event, `system` for the others |
| `index` | `index` | integer | The record's number in that log |
| `time` | `time` | time | When it happened. For a power-quality event: when the event ended and the relay logged it |
| `cursor` | `cursor` | `EventCursor` | Where `events()` resumes after this event. On an event that didn't come from `events()`, it is `None` in Python and absent in JavaScript |

### RelayChanged

Relays switched, for whatever reason: a command, the timetable or the protection. `type` is `relay_changed`.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `before` | `before` | list of 4 booleans | Each channel's relay before the change: true is on |
| `after` | `after` | list of 4 booleans | Each channel's relay after the change |
| `changes` | `changes` | list of `RelayChange` | The channels that switched |

### RelayChange

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `channel` | `channel` | integer | 1 to 4 |
| `on` | `on` | boolean | The channel's new state |

### DeviceEvent

The relay powered up, or its clock was set or synchronised. `type` is `device_event`.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `kind` | `kind` | `DeviceEventKind` | What happened |
| `raw_type` | `rawType` | string | The event's type as the relay names it |
| `clock_before` | `clockBefore` | time or null | The relay's clock before the event, if the relay logged it |
| `clock_after` | `clockAfter` | time or null | The relay's clock after the event, if the relay logged it |

### PowerQualityEvent

A voltage event on one channel. `type` is `power_quality_event`. The kinds are named as in IEC 61000-4-30.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `start` | `start` | time | When the event started: `time` minus `duration` |
| `channel` | `channel` | integer | 1 to 4 |
| `kind` | `kind` | `PowerQualityKind` | What happened |
| `raw_type` | `rawType` | string | The event's type as the relay names it |
| `duration` | `duration` | number (s) | How long the event lasted |
| `voltage` | `voltage` | number (V) | The residual voltage of a dip or an interruption, the peak of a swell, the largest change of a rapid voltage change |
| `steady_state_change` | `steadyStateChange` | number (V) | The difference between the steady voltages before and after the event |

### EventCursor

A position in the relay's two event logs: the next record to read from each. Save an event's cursor, and pass it back as `start` to resume `events()` after a restart.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `system` | `system` | integer | The next record of the system log |
| `power_quality` | `powerQuality` | integer | The next record of the power-quality log |

In Python the cursor is a named tuple: `cursor._asdict()` gives a dict to save as JSON, and `EventCursor(**data)` loads it back. In JavaScript it is a plain object, which `JSON.stringify()` saves and `JSON.parse()` loads. A cursor of zeros starts with the oldest records the relay keeps: up to 4096 system events and 1024 power-quality events.

The two packages spell the second key differently. A cursor saved by one package needs `power_quality` renamed to `powerQuality`, or the other way round, before the other package can load it.

## HANblue

### HANblueInfo

What `info()` returns.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `device_id` | `deviceId` | string | The HANblue's ID in the iON cloud, usually its MAC address |
| `cloud_connected` | `cloudConnected` | boolean | Whether it is connected to the iON cloud right now |
| `read_interval` | `readInterval` | number (s) or null | How often the HANblue reads the meter; null if it doesn't say |

### MeterReading

What `read()` and `watch()` return: what the meter reported when the HANblue last read it. A value is null when the meter doesn't report it.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `time` | `time` | time or null | The meter's own clock when it was read; null when it isn't set |
| `supply_on` | `supplyOn` | boolean or null | Whether the meter's own breaker lets power through |
| `active_power` | `activePower` | number (W) or null | The whole installation; negative while exporting |
| `reactive_power` | `reactivePower` | number (var) or null | |
| `apparent_power` | `apparentPower` | number (VA) or null | |
| `current` | `current` | number (A) or null | Summed over the phases |
| `power_factor` | `powerFactor` | number or null | 0 to 1 |
| `frequency` | `frequency` | number (Hz) or null | |
| `neutral_current` | `neutralCurrent` | number (A) or null | |
| `energy_imported` | `energyImported` | number (Wh) or null | The meter's import counter, over all tariffs |
| `energy_exported` | `energyExported` | number (Wh) or null | The meter's export counter, over all tariffs |
| `reactive_energy_imported` | `reactiveEnergyImported` | number (varh) or null | |
| `reactive_energy_exported` | `reactiveEnergyExported` | number (varh) or null | |
| `phases` | `phases` | list of `PhaseReading` | The phases the meter reports, in order |
| `active_tariff` | `activeTariff` | integer or null | The tariff (rate) in force, numbered from 1 |
| `tariffs` | `tariffs` | list of `TariffReading` | The counters of each tariff the meter reports |

### PhaseReading

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `phase` | `phase` | integer | 1 to 3: L1 to L3 |
| `voltage` | `voltage` | number (V) or null | |
| `current` | `current` | number (A) or null | |
| `active_power` | `activePower` | number (W) or null | Negative while exporting |

### TariffReading

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `tariff` | `tariff` | integer | Numbered from 1 |
| `energy_imported` | `energyImported` | number (Wh) or null | This tariff's import counter |
| `energy_exported` | `energyExported` | number (Wh) or null | This tariff's export counter |
