# Data model

What the Python package `ion-cloud` and the npm package `@ionelectricity/cloud` return, field by field, for both languages at once. From the same API v4 item both return the same values: the cases in [../fixtures](../fixtures) check this in both test suites. Where each value comes from in the firmware, and its unit there, is in [device-data.md](device-data.md).

## Conventions

- **Names**: Python uses snake_case and JavaScript camelCase; otherwise the names are the same (`active_power` is `activePower`).
- **Units**: SI, with energy in watt-hours: V, A, W, VA, var, Wh, Hz, seconds. Power factor and harmonic distortion are ratios: 0.025 is 2.5 %.
- **Times**: UTC, to the millisecond. Python returns timezone-aware `datetime`s, JavaScript `Date`s.
- **Missing values**: `None` / `null`, when the device didn't send the value or sent it in a form the packages can't read. Every measured value can be missing.
- **Raw values**: what the packages don't decode, because device-data.md marks its meaning or unit unverified, stays in `raw` exactly as API v4 sent it (keys as the device names them).
- **Results**: frozen data classes in Python, with `to_dict()` giving JSON-ready values; plain objects in JavaScript, typed read-only, which `JSON.stringify()` turns into the same JSON with camelCase keys.
- **Fixed sets**: a `str` enum in Python and a constant object in JavaScript, with the same members: `GroupMode.MANUAL_OVERRIDE` is `"manual_override"` in both. `other` stands for a value this version doesn't know.

## Telemetry

`telemetry()` and `latest_telemetry()` (`latestTelemetry()`) return a `RelayReading` for `smart-relay` and a `MeterReading` for `hanblue`.

### RelayReading

One message of an iON Smart Relay: the latest sample of each channel, sent once a minute while it is connected. There are no totals: the cloud data doesn't say whether a relay is the four-channel or the three-phase variant, and on a three-phase relay channel 4 measures the neutral.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `device_id` | `deviceId` | string | The relay's thing name, such as `HB4-59D9D8` |
| `time` | `time` | time | When the relay sampled channel 1, to the second |
| `channels` | `channels` | list of ChannelReading | The channels in the message, in order (the relay sends all four) |
| `raw` | `raw` | object | The message's other keys |

Python's `reading.channel(n)` returns channel `n`.

### ChannelReading

| Python | JavaScript | Type | Unit | From |
|---|---|---|---|---|
| `channel` | `channel` | number | 1 to 4 | `channel_N` |
| `time` | `time` | time or null | | `time` (ms) |
| `relay_on` | `relayOn` | boolean or null | | `relay`, bit 0 |
| `mode` | `mode` | ChannelMode or null | | `relay`, bits 3 to 1 |
| `cause` | `cause` | string or null | | `relay`, bits 7 to 4, in managed and fault modes |
| `voltage` | `voltage` | number or null | V RMS | `vrms` |
| `current` | `current` | number or null | A RMS | `irms` |
| `active_power` | `activePower` | number or null | W | `pactive` |
| `apparent_power` | `apparentPower` | number or null | VA | `papparent` |
| `power_factor` | `powerFactor` | number or null | −1 to 1 | `pfactor` |
| `frequency` | `frequency` | number or null | Hz | `freq` |
| `energy_imported` | `energyImported` | number or null | Wh | `eap` |
| `energy_exported` | `energyExported` | number or null | Wh | `eam` |
| `voltage_thd` | `voltageThd` | number or null | ratio | `vthds` |
| `current_thd` | `currentThd` | number or null | ratio | `ithds` |
| `raw` | `raw` | object | | `flag`, `pap`, `pam`, `phase`, `vsgh1`, `vsgh2n`, `isgh1`, `isgh2n`, `vh1_real`, `vh1_imag`, `ih1_real`, `ih1_imag` |

ion-lan reads `pactive` and `pfactor` as negative while a circuit exports; for the cloud data the sign convention is unverified. `cause` is the relay's own spelling: `energycredit`, `demandcontrol`, `highfrequency`, `lowfrequency`, `highve`, `lowve`, `overvoltage`, `undervoltage`, `currentuserlimit`, `apparentpoweruserlimit`, `maxcurrent`, `maxapparentpower` or `maxtemperature`.

`ChannelMode`: `managed` (demand-side management), `timetable` (the measuring board's own timetable), `external` (the relay's main processor, which follows commands and its schedule; the shadow says `schedule`, `schedule_override` or `manual_override`), `unlock`, `local_control`, `fault`, `other`.

### MeterReading

One message of a HANblue Central: a reading of the meter. The central leaves out what the meter doesn't report.

| Python | JavaScript | Type | Unit | From |
|---|---|---|---|---|
| `device_id` | `deviceId` | string | | `id` |
| `time` | `time` | time | | `time`, the meter's clock (whether meters keep UTC is unverified) |
| `supply_on` | `supplyOn` | boolean or null | | `dcp.onOff` |
| `active_power` | `activePower` | number or null | W, negative while exporting | `total.activePower` (mW) |
| `apparent_power` | `apparentPower` | number or null | VA | `total.apparentPower` (mVA) |
| `reactive_power` | `reactivePower` | number or null | var | `total.reactivePower` (mvar) |
| `current` | `current` | number or null | A | `total.activeCurrent` (mA) |
| `power_factor` | `powerFactor` | number or null | 0 to 1 | `total.powerFactor` (1/10000) |
| `energy_imported` | `energyImported` | number or null | Wh | `total.cumulativeEnergyImported` (mWh) |
| `energy_exported` | `energyExported` | number or null | Wh | `total.cumulativeEnergyExported` (mWh) |
| `phases` | `phases` | list of PhaseReading | | `phases.l1` to `l3` |
| `active_tariff` | `activeTariff` | number or null | from 1 | `tariffs.activeTariff` |
| `tariffs` | `tariffs` | list of TariffReading | | `tariffs.t1` to `t6` |
| `raw` | `raw` | object | | Everything else, such as `total.reactiveEnergyImported` and `total.reactiveEnergyExported`, whose unit is unverified |

PhaseReading: `phase` (1 to 3), `voltage` (V, from mV), `current` (A, from mA), `active_power` / `activePower` (W, from mW), `power_factor` / `powerFactor` (from 1/10000). TariffReading: `tariff`, `energy_imported` / `energyImported` and `energy_exported` / `energyExported` (Wh, from mWh). Which named rate each tariff number is depends on how the meter is programmed. Python's `reading.phase(n)` returns phase `n`.

## Events

`events()` yields one result per event. A relay's power-quality message holds every record of one second, so it gives several. Every event has `type`, `device_id` / `deviceId`, `time` (when the relay logged it, to the second) and `raw`.

| `type` | Class | Fields |
|---|---|---|
| `relay_changed` | RelayChanged | `index`, `before`, `after` (lists of GroupState: `group`, `on`, `mode`), `changes` (GroupChange: `group`, `on`, the groups whose relay switched) |
| `device_event` | DeviceEvent | `index`, `kind` (DeviceEventKind: `power_up`, `clock_changed`, `clock_synchronized`, `other`), `raw_type` / `rawType`; `raw` holds `state`, whose meaning is unverified |
| `power_quality_event` | PowerQualityEvent | `index`, `channel`, `kind` (PowerQualityKind: `interruption`, `dip`, `swell`, `rapid_voltage_change`, `other`), `raw_type` / `rawType`, `duration` (s, from ms), `voltage` (V); `raw` holds `dvss`, whose unit is unverified |
| `raw_event` | RawEvent | Only `raw`: any HANblue event, and any message the packages can't decode |

A relay change's message calls its four slots groups; whether they are groups or channels is unverified. Its modes are the relay's strings; groups the relay's main processor drives always read `manual_override` there. Whether a power-quality event's time is when it ended, as on the LAN, is unverified.

## Relay groups

`relay_groups()` (`relayGroups()`), and `set_group()` and `set_group_mode()` with `wait`, return RelayGroups, decoded from the relays shadow.

| Python | JavaScript | Type | Meaning |
|---|---|---|---|
| `device_id` | `deviceId` | string | The relay's thing name |
| `groups` | `groups` | list of RelayGroup | The groups in the shadow, in order |
| `channel_groups` | `channelGroups` | list of 4 numbers or null | The group of channels 1 to 4 |
| `raw` | `raw` | object | The shadow's other keys |

RelayGroup: `group` (1 to 4), `mode` (GroupMode), `raw_mode` / `rawMode` (as reported, such as `fault_overvoltage`), `cause` (the part after `managed_` or `fault_`), `on` (the relay state last reported), `locked` (true in `fault` and `local_control`), `channels`, and `config`, the group's relayConfig as reported (integers in the units of device-data.md section 2.5). Python's `groups.group(n)` returns group `n` or raises `GroupError`.

`GroupMode`: `manual_override`, `schedule`, `schedule_override`, `managed`, `timetable`, `local_control`, `fault`, `unlock`, `other`. A command can set `schedule`, `manual_override`, `managed` and `unlock`.

## Timetables

TimetableStatus, from `timetable()`: `status` (`ACTIVE`, `NO_TIMETABLE_ACTIVE` or `NO_DATA`), `device_id` / `deviceId`, `active_filename` / `activeFilename`, `download_url` / `downloadUrl` (a link valid for an hour, only for a file that came through the cloud) and `last_upload` / `lastUpload` (the relay's report on the last upload, as sent: `otaId`, `status` and, after a failure, `error`).

TimetableUpload, from `upload_timetable()` (`uploadTimetable()`): `status` (`SENT` or `STORED`), `device_id` / `deviceId`, `file_name` / `fileName`, `entries` and `ota_id` / `otaId`.

## Shadows

`state()` returns a shadow's reported state as API v4 sends it, undecoded, and `update_state()` (`updateState()`) the desired state API v4 confirms. The main shadow of either device can hold its PIN and Wi-Fi network name (device-data.md sections 2.6 and 3.2): never show those.
