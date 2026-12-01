# Device data in the iON cloud

## What this is

What the iON Smart Relay (HanBreaker firmware) and the HANblue Central publish to AWS IoT, and what API v4 serves from it: telemetry rows, event rows and named shadows, with the unit and scale of every field and the shadow commands the relay accepts. It comes from reading the firmware and backend source, not from watching devices. Every statement cites its source; what the source doesn't settle is marked **unverified**.

| Alias | Repository and branch | Commit | Date |
|---|---|---|---|
| HB | semitronica/HanBreaker, main | `c3af8d8953b6` | 2026-11-27 |
| HC | semitronica/HANBLUE_CENTRAL, main | `bcea0fb71924` | 2026-11-12 |
| CORE | semitronica/aws-iot-core, tag v1.0.9 (the version HB uses, HB main/idf_component.yml:7-9) | `61929463fd9b` | 2026-11-02 |
| HBL | sampaio96/han_blue, marathon/ion-cloud-chatgpt (API v4, IoT rules, Lambdas, app schemas) | `822fe91d2494` | 2026-11-30 |
| LAN | ion-intelligent-electricity/ion-lan, marathon/ion-cloud-chatgpt | `b20de6ef7b2e` | 2026-11-30 |

Sources are cited as `ALIAS path:line` at those commits. Build settings are those of the AWS build chains: `sdkconfig.defaults;…;sdkconfig.aws` for the relay (HB build.ps1:49,60-61) and `sdkconfig.defaults` for the central, whose Matter overlay changes no AWS setting (HC sdkconfig.defaults:15-34; sdkconfig.defaults.matter). Whether shipped units were built from exactly these is **unverified**.

## 1. The cloud pipeline (both devices)

| Step | What happens | Source |
|---|---|---|
| Telemetry rule | `SELECT *, topic(3) AS id, <ttl> FROM 'telemetry/hanbreaker/+' WHERE NOT isUndefined(time)` into DynamoDB `HanbreakerTelemetry`; the same for `telemetry/hanblue/+` into `HanblueCentralTelemetry` | HBL amplify/iot-migration-stack.ts:269-299 |
| Telemetry row | The device's JSON unchanged, plus `id` (the thing name, from the topic) and `ttl`. A message without a top-level `time` is not stored. | same |
| Retention | `ttl` is `time` + 315 360 000 s (10 years) when `time` falls in the first 60 s of an hour, otherwise `time` + 2 592 000 s (30 days). Past 30 days, about one row per hour remains (at a 60 s interval). Whether TTL deletion is on for these two tables, which HBL only imports by name, is **unverified**. | HBL amplify/iot-migration-stack.ts:274,290; amplify/backend.ts:91-92 |
| Event rule | `SELECT *, topic(3) AS id FROM 'events/hanbreaker/+'` (and `events/hanblue/+`) into a Lambda | HBL amplify/iot-migration-stack.ts:301-321 |
| Shadow rules | The `update/accepted` documents of the `hanbreaker`, `relays` and `hanblue` shadows go to the same two Lambdas | HBL amplify/iot-migration-stack.ts:323-354 |
| Event row | The Lambda writes the payload as it came (`Item: event`), plus `id`, no `ttl`. Table key: `id` (string) and `time` (number). | HBL amplify/lambdas/hanbreaker-handler.js:104-114; hanblue-handler.js:54-64; amplify/backend.ts:69-81 |
| Event or shadow | Both Lambdas take any payload with a truthy top-level `state` for a shadow update, and don't store it | HBL amplify/lambdas/hanbreaker-handler.js:98-102; hanblue-handler.js:48-52 |
| API v4 query | `id` is the device id; `time` between `start_time` and `end_time`, in Unix seconds | HBL amplify/lambdas/api_v4/main.py:133-146 |
| API v4 rewrite | At every nesting level: drops `_version` and `ttl` (and `isInitializing` in telemetry); converts every `time` to ISO 8601 in UTC, taking values above 2·10¹⁰ as milliseconds, and renames it `timestamp`; in relay telemetry also renames `v1`, `p1`, `ch1`, `ea1`, `er1`. Numbers without a fraction come back as JSON integers, so `230.00` reads `230`. | HBL amplify/lambdas/api_v4/mapper.py:21-29,73-115; schema.json:1-50 |
| API v4 shadows | `GET /v4/{type}/{id}/state/{main\|relays}` returns `state.reported` only. `PATCH` writes the body into `state.desired` unchanged and answers `{"state":{"desired":…}}`. `main` is the `hanbreaker` shadow of a `smart-relay` and the `hanblue` shadow of a `hanblue`; no other shadow is reachable. | HBL amplify/lambdas/api_v4/main.py:54-68,209-275 |

Consequences:

- Two events of one device logged in the same second have the same key, so the second write replaces the first. This follows from the key; it hasn't been observed.
- API v4 also rewrites the relay's per-channel `time`, so a relay row comes back as `{"id", "timestamp", "channel_1": {"timestamp": …, …}, …}`.
- `GET …/state/main` returns whatever `reported` holds, sensitive keys included (sections 2.6 and 3.2); API v4 filters nothing there (HBL amplify/lambdas/api_v4/schema.json:26-27,48-49).

## 2. iON Smart Relay (HanBreaker)

The thing name is `HB4-` and the last three bytes of the base MAC in upper-case hex, such as `HB4-59D9D8` (HB components/aws_iot_lib/aws_iot_thing_name.c:8-13; docs/aws-shadow-relay-en.md:390-414). All MQTT publishes here are QoS 1 (CORE src/aws_iot_core.c:1024,1211-1229).

### 2.1 Telemetry: `telemetry/hanbreaker/<thing>`

| Item | Value | Source |
|---|---|---|
| Topic | `telemetry/hanbreaker/` and the thing name | HB sdkconfig.aws:12; components/aws_iot_lib/aws_iot_task.c:366-379 |
| Interval | 60 s (`CONFIG_AWS_IOT_PUBLISH_INTERVAL_SEC`, 0 to 3600, 0 turns telemetry off). After boot, or once 60 s have passed since the last message, one goes out as soon as the connection is up; none goes out while an OTA runs or an event backlog is being sent. | HB sdkconfig.aws:9; components/aws_iot_lib/Kconfig:10-18; aws_iot_task.c:663-664,755-778,983-995 |
| Content | The latest sample the ESP has read from the measuring MCU (MSP), `PROFILES.m_data`; nothing is averaged over the minute. The ESP reads it every 3 s. | HB components/aws_iot_lib/aws_iot_task.c:325-364,470-486; components/poll_lib/poll.c:44,146-165,587-605 |
| Offline | No buffer: telemetry is built only while connected, and a failed publish is dropped. Backfill from the MSP's archive (`AWS_IOT_ARCHIVE_BACKFILL`) defaults to n and sdkconfig.aws doesn't set it; when on, archived samples go out in the same format. HB's docs say the default is y (docs/aws-telemetry-archive-en.md:142); Kconfig says n. | HB components/aws_iot_lib/aws_iot_task.c:459-464,781-829; Kconfig:20-28; include/aws_iot_archive.h:42-46; aws_iot_archive.c:450-493 |

Shape (the `time` value is from HB tests/aws_iot/main/test_archive_build_payload.c:21):

```json
{"time": 1780328987, "channel_1": {…}, "channel_2": {…}, "channel_3": {…}, "channel_4": {…}}
```

The top-level `time` is an integer, Unix seconds: channel 1's `time` divided by 1000, rounded down (HB components/aws_iot_lib/aws_iot_task.c:335-337). All four channels are always there (aws_iot_task.c:328-357).

Each channel object has these 24 keys, in this order (names and formatters: HB components/mb/datamodel.c:1003-1027; formatters: datamodel.c:678-745,823-831,879-885; object builder: datamodel.c:1050-1087; raw types: components/mb/include/datamodel.h:289-314):

| Key | JSON type | Unit and scale | Meaning | Raw field (datamodel.h) |
|---|---|---|---|---|
| `time` | integer | ms since 1970, UTC | When the channel was sampled | int64 `timestamp`, :289 |
| `eap` | integer | Wh | Imported active energy, counter | uint32 `eaImport`, :290 |
| `eam` | integer | Wh | Exported active energy, counter | uint32 `eaExport`, :291 |
| `freq` | number, 3 decimals | Hz | Frequency | uint16 ÷ 1000, :292 |
| `vrms` | number, 2 decimals | V | RMS voltage | uint16 ÷ 100, :293 |
| `irms` | number, 3 decimals | A | RMS current | uint16 ÷ 1000, :294 |
| `pactive` | integer, signed | W | Active power. HB says only "+/-"; ion-lan documents it as negative while exporting (LAN docs/data-model.md:85) | int16, :295 |
| `papparent` | integer | VA | Apparent power | uint16, :296 |
| `pfactor` | number, 3 decimals, signed | ratio, −1 to 1 | Power factor; negative while exporting per ion-lan (LAN docs/data-model.md:87) | int16 ÷ 1000, :297 |
| `pap` | integer | W | Active power, import direction (**unverified**, from the name) | uint16, :298 |
| `pam` | integer | W | Active power, export direction (**unverified**, from the name) | uint16, :299 |
| `phase` | number, 6 decimals | fraction of a cycle; × 360 gives degrees | Phase shift (`desf`); between which signals the source doesn't say (**unverified**) | int16 Q15 ÷ 32768, :300 |
| `vsgh1` | number, 2 decimals | V | Voltage, harmonic subgroup 1 (from the name, **unverified**) | uint16 ÷ 100, :301 |
| `vsgh2n` | number, 2 decimals | V | Voltage, harmonic subgroups 2 to n (from the name, **unverified**) | uint16 ÷ 100, :302 |
| `vthds` | number, 3 decimals | ratio: 0.025 is 2.5 % | Voltage THD | ÷ 1000, :303 |
| `isgh1` | number, 3 decimals | A | Current, harmonic subgroup 1 (from the name, **unverified**) | uint16 ÷ 1000, :304 |
| `isgh2n` | number, 3 decimals | A (**unverified**: the struct gives no unit) | Current, harmonic subgroups 2 to n (from the name, **unverified**) | uint16 ÷ 1000, :305 |
| `ithds` | number, 3 decimals | ratio | Current THD | ÷ 1000, :306 |
| `flag` | integer, 0 to 255 | | A status byte from the MSP; its meaning is **unverified** (HB only copies it) | uint8, :307 |
| `relay` | integer, 0 to 255 | bit field, see 2.2 | The channel's relay mode byte | uint8, :308 |
| `vh1_real`, `vh1_imag` | number, 2 decimals | V | Fundamental voltage phasor (from the name, **unverified**) | int16 ÷ 100, :309-310 |
| `ih1_real`, `ih1_imag` | number, 3 decimals | A | Fundamental current phasor (from the name, **unverified**) | int16 ÷ 1000, :311-312 |

Notes:

- The scales are those of the formatters; the struct comments agree ("0 - 650,00 V", "0 - 65,000 A", "+/- 0 – 1,000", "0 - 65 000 W", HB components/mb/include/datamodel.h:292-306), and so do HB's test fixture (`freq = 50000` is 50.000 Hz, `vrms = 23000` is 230.00 V, `irms = 1000` is 1.000 A, tests/aws_iot/main/test_archive_build_payload.c:22-24) and its web UI labels: V, A, W, VA, Hz (front/HANBreaker/src/components/CardLine.vue:37-44). The types bound the ranges: `pactive` ±32 767 W, `papparent`, `pap` and `pam` up to 65 535, `vrms` up to 655.35 V, `irms` up to 65.535 A.
- Wh for `eap` and `eam`: the struct gives no unit, but HB's web UI labels `eap` "Energy (Wh)" (HB front/HANBreaker/src/components/CardLine.vue:43), as does LAN docs/data-model.md:89.
- `eap` and `eam` are read from the MSP (channel 1: HB components/mb/datamodel.c:122-127); nothing in HB's ESP code writes or resets them. Since when they count, and whether they reset (power loss, MSP firmware update), is up to the MSP firmware, which isn't in HB: **unverified**. As uint32 they would wrap after 4 294 967 295 Wh.
- THD is a ratio: HB's web UI multiplies `vthds` by 100 to show percent (HB front/HANBreaker/src/components/CardLine.vue:35).
- UTC: HB prints the MSP's clock as UTC (HB components/mb/datamodel.c:812-816) and sets it through `rtc_sync_utc_millis` (datamodel.c:1100,1180). ion-lan reads the same field as milliseconds since 1970, UTC (LAN python/src/ion_lan/_decode.py:60-64,218).
- The sample struct is named `M_Data150c_t` (datamodel.h:314), which suggests one 150-cycle measurement (3 s at 50 Hz); from the name, **unverified**.
- ion-lan leaves `flag`, `phase`, the harmonic subgroups and the phasors undecoded for the same reason: their meaning isn't confirmed (LAN docs/WORKLOG.md:560).
- These are the LAN's values too: the LAN page `m_data` goes through the same formatter (`MDATAtoStr`, HB components/mb/datamodel.c:1194), and ion-lan reads these keys without scaling (LAN python/src/ion_lan/_decode.py:186-204).

Three-phase relays: nothing in the cloud payloads, the shadows or HB's ESP code says which variant a relay is. HB has no three-phase code, and its `/api/deviceInfo` sends only `interfaces`, `authEnabled`, `fwVersion` and `ctrlVersion` (HB components/network_lib/device_info.c:27-32). Older relay firmware (3f1956c) also sent `deviceMode`, `4F` or `3F+N` (LAN docs/WORKLOG.md:562,565), HB's Postman collection still describes it (HB postman/HanBreaker.postman_collection.json:29), and ion-lan takes the variant from it (LAN python/src/ion_lan/_decode.py:43,150-158). On the LAN, ion-lan documents that on a three-phase relay channel 4 is the neutral: its `vrms` reads neutral to earth and its `irms` is the neutral current (LAN docs/data-model.md:72,83; python/src/ion_lan/_decode.py:215-225). For the cloud this is **unverified**, though the values come from the same MSP data.

The compact keys `v1`, `p1`, `ch1`, `ea1` and `er1`: nothing in HB or HC produces them; neither tree contains them, nor `isInitializing`. In HBL they appear only in amplify/lambdas/api_v4/schema.json:10-14, added in commit `e20956ae` (2026-06-25) when the mapper replaced a response model that read `ea1`. Whether older firmware in the field still sends them is **unverified**.

The app's schema doesn't match: HBL schemas/awsHanbreakerTelemetry.json:6-33 names `utc`, `pActive`, `pApparent`, `powerFactor`, `desf` and `free1` to `free4`, while HB publishes `time`, `pactive`, `papparent`, `pfactor`, `phase` and no `free*` (HB components/mb/datamodel.c:1003-1027). HB's own schema matches the firmware (HB schemas/pgMdata.json:10-33).

### 2.2 The relay mode byte

`relay` in telemetry is the MSP's mode byte for the channel (HB components/mb/include/datamodel.h:171-222):

| Bits | Meaning |
|---|---|
| 0 | 1 when the relay is closed (ON), 0 when open (OFF) |
| 3 to 1 | The MSP mode: 0 AUTO, the DSM (reported `managed`); 2 TIMETABLE, the MSP's own (`timetable`); 4 EXTERN, driven by the ESP (`schedule`, `schedule_override` or `manual_override`); 5 FREE (`unlock`); 6 MANUAL, local control on the device (`local_control`); 7 FAULT (`fault`) |
| 7 to 4 | The cause, in FAULT or AUTO: 0x10 energy credit, 0x20 demand control, 0x30 high frequency, 0x40 low frequency, 0x50 high VE, 0x60 low VE, 0x70 overvoltage, 0x80 undervoltage, 0x90 current user limit, 0xA0 apparent power user limit, 0xB0 maximum current, 0xC0 maximum apparent power, 0xD0 maximum temperature; 0xE0 and 0xF0 have no name |

So 8 is EXTERN and OFF and 9 is EXTERN and ON, the usual values (HB components/mb/include/datamodel.h:176-179; the test fixture's `relay = 8; /* OFF */`, tests/aws_iot/main/test_archive_build_payload.c:25); 0 and 1 are AUTO OFF and ON. The byte is per channel, but the MSP drives each group as one, so HB assumes all channels of a group carry the same byte (HB components/relay_lib/relay.c:246-248). The cause names HB uses in mode strings are `energycredit`, `demandcontrol`, `highfrequency`, `lowfrequency`, `highve`, `lowve`, `overvoltage`, `undervoltage`, `currentuserlimit`, `apparentpoweruserlimit`, `maxcurrent`, `maxapparentpower` and `maxtemperature` (HB components/relay_lib/relay.c:272-303).

### 2.3 Events: `events/hanbreaker/<thing>`

Two streams share the topic `events/hanbreaker/<thing>` (HB components/aws_iot_lib/aws_iot_task.c:488-491), both on in the AWS chain (HB sdkconfig.aws:43,46; their Kconfig default is n, components/aws_iot_lib/Kconfig:49-67). Nothing is sent live: the ESP reads the MSP's two event logs and publishes new records while connected, and catches up after a reconnect within the same power cycle. After a cold boot it skips what was logged while it was off (`AWS_IOT_ARCHIVE_SNAP_ON_REBOOT`, sdkconfig.aws:10; docs/aws-events-archive-en.md:27,74-82,107-119).

**Power-quality events.** Records logged in the same second go out as one message, up to 32 (HB components/aws_iot_lib/aws_iot_pqi_archive.c:23,265-308,598-695). Example from HB docs/aws-events-archive-en.md:159-165 (also cloud/fixtures/cloud-hanbreaker-event-pqi.json):

```json
{
  "time": 1719000000,
  "channel_1": [
    {"index": 100, "type": "DIP", "duration": 120, "value": 85.50, "dvss": 12.30},
    {"index": 101, "type": "DIP", "duration": 80, "value": 90.00, "dvss": 10.00}
  ]
}
```

| Key | JSON type | Unit | Meaning | Source (aws_iot_pqi_archive.c) |
|---|---|---|---|---|
| `time` | integer | Unix s, UTC | When the MSP logged the records (record time ÷ 1000). On the LAN, ion-lan reads this as when the event ended (LAN docs/data-model.md:124); for the cloud, **unverified**. | :213-215,649 |
| `channel_N` | array of objects | | Only channels with events; N is the MSP's channel + 1 | :654-689 |
| `index` | integer | | Record number in the PQI log (1024 records) | :586-591; HB docs/aws-events-archive-en.md:129-135 |
| `type` | string | | `INT` interruption, `DIP`, `SWELL`, `RVC` rapid voltage change | :198-211 |
| `duration` | integer | ms | How long the event lasted | :590; HB docs/aws-events-archive-en.md:172; LAN python/src/ion_lan/_decode.py:315-324 |
| `value` | number, 2 decimals | V. HB says only "centi-units" (raw 19850 is 198.50, HB tests/aws_iot/main/test_archive_build_payload.c:78,121); the LAN log uses the same ÷ 100 (HB components/file_reader_lib/file_hanbreaker.c:236), and a real LAN history reads as volts: a swell of 266.93, dips of about 175 (LAN docs/WORKLOG.md:630) | Residual voltage of a dip or interruption, peak of a swell, largest change of an RVC (LAN docs/data-model.md:166) | :586-591; HB docs/aws-events-archive-en.md:173 |
| `dvss` | number, 2 decimals | V per ion-lan (same ÷ 100; not checked against real data) | Change of the steady-state voltage across the event (LAN docs/data-model.md:167) | same; HB components/file_reader_lib/file_hanbreaker.c:237 |

**System events.** One record per message (HB components/aws_iot_lib/aws_iot_logevents_archive.c:26-30,192-205,450-504). Examples from HB docs/aws-events-archive-en.md:210-248, shortened (in full: cloud/fixtures/cloud-hanbreaker-event-relaychanged.json and cloud-hanbreaker-event-powerup.json):

```json
{"time": 1719000000, "index": 789, "type": "RELAYCHANGED",
 "group_1": {"old": {"state": false, "mode": "manual_override"}, "new": {"state": true, "mode": "manual_override"}},
 "group_2": {…}, "group_3": {…}, "group_4": {…}}
{"time": 1719000000, "index": 790, "type": "POWERUP", "state": 0}
```

| Key | JSON type | Meaning | Source (aws_iot_logevents_archive.c) |
|---|---|---|---|
| `time` | integer | Unix s, UTC, when logged | :462-466 |
| `index` | integer | Record number in the system log (4096 records) | :463-466; HB docs/aws-events-archive-en.md:185-191 |
| `type` | string | `RELAYCHANGED` (MSP type 5), `SYNCHRONIZED` (10), `TIMECHANGED` (11), `POWERUP` (12). Other types aren't sent. | :26-30,192-205 |
| `group_1` to `group_4` | object | RELAYCHANGED only, always all four: `old` and `new`, each `{"state": true when ON, "mode": string}` | :471-488 |
| `state` | integer | The other types: the MSP's raw value; its meaning is **unverified** | :489-495 |

- `mode` uses the names of 2.4, except that ESP-driven groups always read `manual_override`: the log doesn't know about schedules (HB components/relay_lib/relay.c:308-345).
- Whether the four logged bytes are per group, as the cloud labels them, or per channel, as ion-lan decodes the same log on the LAN (LAN python/src/ion_lan/_decode.py:274-297), is **unverified**.
- The LAN log has the clock before and after a TIMECHANGED or SYNCHRONIZED (LAN python/src/ion_lan/_decode.py:286-307); the cloud message doesn't carry them.

How HBL's `hanbreaker-handler.js` handles them (HBL amplify/lambdas/hanbreaker-handler.js):

- It stores each message as published, plus `id` (:104-114): the row is `{"id": "HB4-…", "time": …, …}` with the keys above, and API v4 returns it with `time` turned into `timestamp`. Both kinds share one table keyed by `id` and `time` (HBL amplify/backend.ts:69-74), so a PQI batch and a system event of the same second overwrite each other.
- A system event with a non-zero `state` passes `if (event.state)` and is taken for a shadow update, so it is not stored (:98-102). In a real relay history all 37 system events had `state` 0 (LAN docs/WORKLOG.md:634), but HB's own test uses `"state": 3` for a POWERUP (HB tests/aws_iot/main/test_archive_build_payload.c:243-252).
- Its PQI push notifications test a top-level `type` of `INT`, `DIP`, `SWELL` or `RVC` (:150). HB's PQI messages have no top-level `type` (it is inside each `channel_N` item), so as written these notifications don't fire for HB's payloads.

### 2.4 The `relays` shadow

The shadow is named `relays` (HB sdkconfig.aws:18). The ESP subscribes to its `update/delta` (HB components/aws_iot_lib/aws_iot_task.c:217-239,427-433) and publishes:

- `reported` on every MQTT connect (aws_iot_task.c:234-236), and not periodically (`CONFIG_AWS_IOT_SHADOW_REPORT_INTERVAL_SEC=0`, sdkconfig.aws:19);
- `desired` and `reported` together, with the same values, once a command has settled or timed out, and after changes made over the LAN, by the ESP's timetable or to `relayConfig` or `groups` (components/aws_iot_lib/aws_iot_shadow_relay.c:470-520; relay.c:973-991; docs/aws-shadow-relay-en.md:251-262,362-382). So after each acknowledgement `desired` mirrors the device, and an older desired value from another client is gone.

Every call that publishes this shadow sits on one of those paths (HB components/relay_lib/relay.c:802,985,989,1070,1100,1413,1541,1623,1927; components/network_lib/rest_userconfig.c:304,646). A change the MSP makes by itself, such as a protection trip, local control on the device or a DSM switch, publishes nothing (from the code), so `reported` can lag until the next connect or command; telemetry's `relay` byte, every 60 s, is the live state.

The reported document (HB components/aws_iot_lib/aws_iot_shadow_relay.c:185-213; example shape in docs/aws-shadow-relay-en.md:35-70):

```json
{
  "groups": {"channel_1": "group_1", "channel_2": "group_2", "channel_3": "group_3", "channel_4": "group_4"},
  "group_1": {"relayMode": "manual_override", "relayState": false, "relayConfig": {…}}
}
```

| Key | JSON type | Meaning | Source |
|---|---|---|---|
| `groups` | object | `channel_N` to `group_M`, for every channel | HB components/network_lib/rest_userconfig.c:492-513 |
| `group_N` | object | Present only for a group with at least one channel | HB components/aws_iot_lib/aws_iot_shadow_relay.c:198-200 |
| `group_N.relayMode` | string | One of the reported modes below | HB components/relay_lib/relay.c:308-374 |
| `group_N.relayState` | boolean | The group's actual state, read from its lowest channel; true is ON | aws_iot_shadow_relay.c:422-431; relay.c:1686-1692 |
| `group_N.relayConfig` | object | Limits, see 2.5 | rest_userconfig.c:91-122 |

There are no other keys: no `causes` object. A cause shows only as the suffix of `managed_<cause>` and `fault_<cause>`.

| Reported `relayMode` | Meaning | Accepted as a command |
|---|---|---|
| `manual_override` | The ESP drives the group and follows `relayState` commands | yes |
| `schedule` | The ESP drives the group from its timetable | yes |
| `schedule_override` | A command on top of the schedule, until the schedule's next event; only in builds with `HB_TIMETABLE_OVERRIDES` | no |
| `managed`, `managed_<cause>` | The MSP's DSM (demand control, energy credit) drives the group | `managed` only |
| `timetable` | The MSP's own timetable. The ESP never writes this mode, can't command such a group and has no command that leaves it (datamodel.h:180-182; relay.c:376-394,566-621) | no |
| `local_control` | Switched by hand on the device; locked | no |
| `fault`, `fault_<cause>` | Tripped by a protection; locked | no |
| `unlock` | The MSP is in FREE, after an unlock | `unlock`, on a locked group only |

Source: HB components/relay_lib/relay.c:30-37,118-153,272-374. HB's docs also list `unknown` (docs/aws-shadow-relay-en.md:76), which the code gives only for a group without channels (relay.c:353-357), and the shadow leaves those out.

**Commands.** To switch group N on, or off:

```json
{"group_N": {"relayMode": "manual_override", "relayState": true}}
{"group_N": {"relayMode": "manual_override", "relayState": false}}
```

To change its mode, to one of `schedule`, `manual_override`, `managed` or `unlock`:

```json
{"group_N": {"relayMode": "schedule"}}
```

Through API v4, send that object as the body of `PATCH /v4/smart-relay/<thing>/state/relays`; directly on AWS IoT it is `{"state": {"desired": {…}}}`. The on/off form is what HB's own cloud tests send (HB tests/aws-e2e/lib/shadow_api.py:16-24,139-172; docs/aws-shadow-relay-en.md:192-211). Within one delta the firmware applies the mode before the state (HB components/aws_iot_lib/aws_iot_shadow_relay.c:642-691). `{"group_N": {"relayState": true}}` alone is enough when the group already reports `manual_override`.

The firmware's rules (HB components/aws_iot_lib/aws_iot_shadow_relay.c:522-736 unless noted):

1. `relayState` must be JSON `true` or `false` (HB components/json_light/json_light.c:87-109). A number is ignored, and nothing answers it, so it stays in `desired` until the firmware next publishes `desired` (:546-551,733-735). It goes to the group's lowest channel, and the MSP switches the whole group (:675-690; HB components/relay_lib/relay.c:1719-1776).
2. `relayMode` must be one of the four commands. Any other string, the reported-only names included, is rejected, and the firmware resets `desired` to `reported` (:642-659,712-720; relay.c:118-153). A `relayState` in the same delta is still applied.
3. A locked group (`fault…`, `local_control`) accepts only `unlock`, and `unlock` is accepted only on a locked group. While one mode change of a group is in flight, up to 10 s, a different one is rejected (relay.c:172,1172-1199,1222-1226,1257-1271). HBL's schemas say `manual_override` also releases a locked group (HBL schemas/relaysShadow.json:8; relayModes.json:12); HB `c3af8d8` rejects it (relay.c:1184-1193).
4. `unlock` sends the MSP its exit command, after which the group reports `unlock` (FREE); then set a mode (relay.c:589-603,1280-1283). What the relay does in FREE is up to the MSP firmware, which isn't in HB: **unverified**.
5. What `relayState` does depends on the group's mode (relay.c:376-394,439-483,511-558,1719-1776):
   - `manual_override`: it switches the group.
   - `schedule`: it is ignored, unless the build has `HB_TIMETABLE_OVERRIDES`. That option defaults to n and no build file sets it (HB components/time_table_lib/Kconfig:3-13). The firmware then writes `desired` back to `reported`, so the command disappears. With the option, the group switches and reports `schedule_override` until the schedule's next event.
   - `managed`: the ESP keeps no on/off target while the DSM drives a group, so a `relayState` alone has no effect and is reset to the actual state after at most 10 s (from the code; not tested).
   - `timetable`, `local_control`, `fault…`: the ESP doesn't send commands to these groups; the command waits, and after 10 s `desired` is reset to the actual state (relay.c:973-991,1784-1816). If the group was in `manual_override` on the ESP's side, the ESP keeps the target and sends it once the group can be commanded again (from the code; not tested).
   So always send `relayMode: "manual_override"` with `relayState`. Switching to `manual_override` keeps the load as it is until the state is applied (relay.c:1304-1331), and takes the group off its schedule or DSM until another mode is set.
6. The acknowledgement is deferred: the firmware publishes `desired` and `reported` once the hardware matches, or after 10 s (relay.c:961-993; HB docs/aws-shadow-relay-en.md:269-283). Meanwhile AWS may resend the delta, which the firmware applies again harmlessly (HB docs/aws-shadow-relay-en.md:280). The timeout can be turned off (`HB_RELAY_DISABLE_TIMEOUT`), but it defaults to n and no build file sets it (HB components/relay_lib/Kconfig:3-12).
7. Old keys: a top-level key other than `groups` and `group_1` to `group_4`, such as `channel_1`, `relay1` or a top-level array, is not applied; the firmware deletes it from `desired` by publishing `"key": null` (:69-71,283-358,693-731; HB tests/aws-e2e/tests/test_shadow_relay.py:123-148). `channel_N` is valid only inside `groups`.
8. A `group_N` object for a group without channels is ignored (:531-536).
9. To move channels between groups: `{"groups": {"channel_4": "group_1"}}`, with values `group_1` to `group_4`; only the channels present change. A bad value is rejected and `desired` reset (HB components/network_lib/rest_userconfig.c:537-616; aws_iot_shadow_relay.c:609-622).
10. Keep updates small: the firmware drops a delta of 3072 bytes or more, and ignores a `group_N` object of 384 bytes or more (:63-64,531-534,561-567). AWS sends only what differs from `reported`, so a single change stays small.
11. Send `groups` and `group_N` commands in separate updates. The firmware finds the `group_N` object by searching the delta's text for `"group_N"`, so a `"group_1"` value inside `groups` can hide the `group_1` object (:134-182; from the code).

From the factory, every channel is in `manual_override` and ON (relay.c:892-899).

### 2.5 `relayConfig`

All 16 fields are unsigned 16-bit integers, kept per group and written to the MSP (Modbus register 23 + group) (HB components/network_lib/rest_userconfig.c:91-122,124-217). Units from HB components/mb/include/datamodel.h:243-259 and HB schemas/relayConfig.json:8-23:

| Field | Unit | Off when | Meaning |
|---|---|---|---|
| `ieffMax` | 0.01 A | 65535 | Current limit; the comment gives 40.00 A as the default |
| `pappMax` | VA | 65535 | Apparent power limit; default 10000 VA per the comment |
| `vMax` | 0.01 V | 65535 | Overvoltage limit |
| `vMin` | 0.01 V | 0 | Undervoltage limit |
| `vpeMax` | 0.01 V | 65535 | VE (PE voltage) maximum: the relay opens above it |
| `vpeMin` | 0.01 V | | VE minimum |
| `fmax` | 0.01 Hz | 65535 | Maximum frequency |
| `fmin` | 0.01 Hz | 0 | Minimum frequency |
| `avgPowerMax` | W | 0 | DSM average power limit |
| `avgTimeWindow` | minutes | | DSM moving-average window |
| `eCredit` | Wh | | Energy credit to add; the MSP clears it after taking it ("anulado internamente"), so it likely reads back as 0 (**unverified**) |
| `eCreditEnable` | 0 or 1 | | Credit mode: use is taken off the credit, and the relay opens at 0 (default 0 per the comment) |
| `dsm_tsmax` | | | Not implemented |
| `dsm_tdmin` | s | | Minimum time the outputs stay open once opened |
| `dsm_lockout_n` | count | | Lockout after N operations |
| `dsm_lockout_time` | s | | Lockout window |

- Partial objects work: `{"group_1": {"relayConfig": {"vMax": 25300}}}` sets 253.00 V and leaves the rest (shape from HB docs/aws-shadow-relay-en.md:126-138).
- There is no range check: a value above 65535 wraps around, a negative one is ignored, and decimals are cut off (HB components/json_light/json_light.c:149-170).
- If the MSP write fails, the RAM copy is rolled back and nothing else in that delta is applied or acknowledged (rest_userconfig.c:197-216; aws_iot_shadow_relay.c:632-638).
- HB's docs disagree with the code: their example `"vMax": 250` (docs/aws-shadow-relay-en.md:133,166) would be 2.50 V at these scales, and their table lists a `pappReduced` field (:119) that the firmware doesn't have.

### 2.6 The `hanbreaker` shadow (API v4 `main`)

HB publishes `reported` only, with four strings, on MQTT connect and when the timetable's name or the MSP firmware changes, and it never reads this shadow's `desired` (HB components/aws_iot_lib/aws_iot_shadow_firmware.c:44-62; docs/aws-shadow-firmware-en.md:25-31,96-114; components/aws_iot_lib/aws_iot_task.c:93-99,421-425):

| Key | Meaning |
|---|---|
| `firmwareVersion` | ESP firmware version |
| `timetableFileName` | Name of the last timetable file deployed, or `unknown` |
| `mspFirmwareFileName` | Name of the last MSP firmware file flashed, or `unknown` |
| `mspFirmwareVersion` | MSP firmware version, or `unknown` |

So `PATCH /v4/smart-relay/<thing>/state/main` has no effect on the relay. The relay's other named shadows, `ota_esp`, `ota_ui`, `ota_msp` and `ota_timetable` (HB sdkconfig.aws:26-30), aren't reachable through API v4.

Sensitive keys: the app's schema for this shadow has `pin`, `deviceCode` and `ssid` (HBL schemas/hanbreakerShadow.json:3-10), and HBL's security notes say this shadow holds the relay's PIN (HBL docs/20261030 security audit/central shadow access.md:9). HB `c3af8d8` writes none of them, so they come from somewhere else, such as older firmware or tooling (**unverified**), and may sit in existing shadows, where `GET …/state/main` would return them. Never show `pin`, `deviceCode` or `ssid`; show only the four keys above.

The PIN matters because it is the relay's 8-digit factory passcode: the Matter setup code, the BLE passkey (its last 6 digits), and what the cloud checks before adding the relay to a house (HB docs/aws-factory-provisioning-en.md:3-5). In passcode builds, which both AWS variants are, it is also the `X-API-Key` of the relay's whole LAN API (HB components/network_lib/rest_server.c:61-72; sdkconfig.passcode:4-6,13; build.ps1:60-61). Outside the shadows it is kept as the `pin` attribute of the relay's AWS IoT thing and in its SiteHanbreakerLink rows (HBL amplify/data/resolvers/addHanbreaker/readThingPin.js:3-8,36-38; createHanbreakerLink.js:17); API v4 doesn't serve either.

## 3. HANblue Central

The thing name is the Wi-Fi STA MAC as 12 upper-case hex digits (HC components/aws_iot_lib/aws_iot_thing_name.c:18-38). HC's own notes say the app knows a central by its BLE name, `HANBLUE_CENTRAL-XXYYZZ`, which isn't the thing name yet (HC docs/aws-factory-provisioning.md:14-20).

### 3.1 Telemetry: `telemetry/hanblue/<thing>`

| Item | Value | Source |
|---|---|---|
| Topic | `telemetry/hanblue/` and the thing name; Basic Ingest is off | HC sdkconfig.defaults:16; components/aws_iot_lib/Kconfig:10-26; aws_iot_telemetry.c:99-123 |
| Interval | `publication_frequency_sec`: 60 s by default, at least 10 s, kept in NVS, set through the shadow | HC components/aws_iot_lib/aws_iot_thing_name.c:40-60; main/main.c:546-558 |
| When | Only while the clock is set (SNTP, or in Matter builds a controller's SetUTCTime) and the BLE link to the meter interface is up. Each publish follows a fresh read of the meter's registers 5 to 51; a chunk that times out leaves its previous values in place. | HC main/main.c:550-598; components/aws_iot_lib/aws_iot_telemetry.c:172-175 |
| Offline | Up to 60 messages are kept in RAM, the oldest dropped first, and sent after reconnecting, QoS 1; a reboot loses them | HC components/aws_iot_lib/aws_iot_telemetry.c:26,72-97,125-141,349-355; aws_iot_task.c:374-375,449 |

Every key is optional: a value the meter reports as all ones (0xFF, 0xFFFF, 0xFFFFFFFF) is left out, and empty objects are dropped (HC components/aws_iot_lib/aws_iot_telemetry.c:143-168,170-338). The full set of keys:

```text
time
dcp.onOff
total.activePower  total.apparentPower  total.reactivePower  total.activeCurrent  total.powerFactor
total.cumulativeEnergyImported  total.cumulativeEnergyExported
total.reactiveEnergyImported  total.reactiveEnergyExported
phases.l1|l2|l3.voltage  .activeCurrent  .activePower  .powerFactor
tariffs.activeTariff  tariffs.t1…t6.imported  .exported
```

Line numbers below are in HC components/aws_iot_lib/aws_iot_telemetry.c; registers are those of HC main/mb/datamodel.h. The units match HC's AsyncAPI (schemas/asyncapi.yaml:110-179,184-246,261-293).

| Key | JSON type | Unit and scale | Meaning | Source |
|---|---|---|---|---|
| `time` | integer | Unix s | The meter's clock (register 5), see the note | :48-64,179-181 |
| `dcp.onOff` | boolean | | The meter's disconnect control (register 11): true when its state is 1 | :183-187; HC schemas/asyncapi.yaml:81-88 |
| `total.activePower` | integer, signed | mW; positive importing, negative exporting | Import minus export (registers 45 and 46, in W) × 1000 | :190-195; datamodel.h:96-97; asyncapi.yaml:114-116 |
| `total.apparentPower` | integer | mVA | Computed by HC: the sum of V × I over the phases present; only with `total.activePower` | :197-222 |
| `total.reactivePower` | integer, never negative | mvar | Computed by HC: √(S² − P²), only when S > \|P\| | :223-229 |
| `total.activeCurrent` | integer | mA | Register 38 (0.1 A) × 100 | :233-235; datamodel.h:87 |
| `total.powerFactor` | integer, unsigned | 1/10000 (10000 is 1.0) | Register 47 (0.001) × 10. The AsyncAPI allows ±10000; HC's register is unsigned. | :236-238; datamodel.h:99-100; asyncapi.yaml:141-143 |
| `total.cumulativeEnergyImported` | integer | mWh | Register 12 (Wh) × 1000 | :240-242; datamodel.h:58-59 |
| `total.cumulativeEnergyExported` | integer | mWh | Register 13 (Wh) × 1000 | :243-245; datamodel.h:60 |
| `total.reactiveEnergyImported` | integer | mvarh (the register unit, varh, is **unverified**: datamodel.h says Wh for the whole block) | (Q1 + Q2) × 1000, registers 14 and 15 | :247-251; datamodel.h:58,61-62 |
| `total.reactiveEnergyExported` | integer | mvarh (same) | (Q3 + Q4) × 1000, registers 16 and 17 | :252-256; datamodel.h:63-64 |
| `phases.lN.voltage` | integer | mV | Registers 32, 34, 36 (0.1 V) × 100 | :147-148; datamodel.h:80-86 |
| `phases.lN.activeCurrent` | integer | mA | Registers 33, 35, 37 (0.1 A) × 100 | :149-150; datamodel.h:80-86 |
| `phases.lN.activePower` | integer, signed | mW | Import minus export (registers 39 to 44, in W) × 1000 | :151-154; datamodel.h:89-95 |
| `phases.lN.powerFactor` | integer, unsigned | 1/10000 | Registers 48 to 50 (0.001) × 10 | :155-156; datamodel.h:101-103 |
| `tariffs.activeTariff` | integer | | The tariff in force (register 10); 1 to 6 per HC schemas/asyncapi.yaml:264-268 | :294-295; datamodel.h:55 |
| `tariffs.tN.imported` | integer | mWh | The meter's import counter for tariff N (registers 18 to 23, in Wh) × 1000 | :161-168,297-333; datamodel.h:65-70 |
| `tariffs.tN.exported` | integer | mWh | Its export counter (registers 25 to 30) × 1000 | same; datamodel.h:72-77 |

Notes:

- `time`: HC turns the meter's date and time fields into seconds with `mktime()` (`tm_isdst = -1`), and its own code sets no time zone (there is no `setenv` or `tzset` in HC's main/, components/ or hanblue_matter/), so the fields are read as UTC (aws_iot_telemetry.c:54-63). If the meter's clock runs on local time, `time` is ahead of UTC by the meter's offset, one hour in Portuguese summer time: **unverified**. When the meter's year is outside 2020 to 2100, the message has no `time`, and the cloud doesn't store it (section 1).
- `dcp` is the meter's disconnect control; ion-lan reads it as whether the meter's own breaker lets power through (LAN docs/data-model.md:201). What register 11's values other than 1 mean (they all give false) is **unverified**.
- `t1` to `t6` are the meter's own tariff counters. Which named rate each number is depends on how the meter is programmed: **unverified**.
- The LAN snapshot has the same keys and scales (HC main/rest_server.c:957-1092, "matches aws_iot_telemetry.c"), so ion-lan's HANblue decoder applies unchanged: mV, mA, mW, mVA, mvar, mWh, mvarh and power factor in 1/10000 (LAN python/src/ion_lan/_decode.py:351-398). That decoder also reads `total.frequency` and `total.neutralCurrent`, which HC doesn't publish, so they come out as null.
- HC's AsyncAPI lists `frequency`, `neutralCurrent`, per-phase reactive and apparent values and `gridConditions` (HC schemas/asyncapi.yaml:104-151,184-256,295-309); HC publishes none of them. It doesn't send the meter's total registers 24 and 31 or registers 74 to 79 (last day, hour and minute) either. The AsyncAPI's topic is the Basic Ingest one (asyncapi.yaml:21), not what the default build uses.
- HBL's schema (schemas/hanblueCentralTelemetryPayload.json:1-66) matches, except that it lacks `phases.lN.powerFactor`.

### 3.2 The `hanblue` shadow (API v4 `main`)

HC publishes `reported` after the first telemetry following each connection and after it applies a desired change; it doesn't refresh it periodically (HC sdkconfig.defaults:23; components/aws_iot_lib/aws_iot_task.c:192-211,374-381; aws_iot_named_shadow.c:303-305). The document (HC components/aws_iot_lib/aws_iot_named_shadow.c:335-416):

| Key | JSON type | Meaning | Expose to third parties (recommendation) |
|---|---|---|---|
| `device_config.publication_frequency_sec` | integer | Telemetry interval, s | yes |
| `network_config.pin` | string, 6 digits | The BLE pairing passkey (`CONFIG_BLE_MGR_SECURITY_PASSKEY`, `555555` by default), the same for every unit of a build (HC docs/ble-provisioning.md:22-29; docs/aws-factory-provisioning.md:26) | **never** |
| `network_config.ssid` | string | The home Wi-Fi network | no |
| `network_config.ipv4` | string | The central's LAN address | no |
| `network_config.rssi` | integer | Wi-Fi signal strength, dBm | yes |
| `matter_metadata.meterType` | integer | Always 0 | yes |
| `matter_metadata.pointOfDelivery` | null | Unknown to the central | |
| `matter_metadata.meterSerialNumber` | string | The meter's serial number (register 6) | no |
| `matter_metadata.protocolVersion` | null | Unknown to the central | |
| `matter_metadata.powerThreshold.apparentPowerThreshold` | integer | The meter's apparent power limit (register 51, VA) × 1000, so mVA | yes |
| `matter_metadata.powerThreshold.powerThresholdSource` | integer | Always 0, the contract | yes |
| `matter_tariff_schedule` | object | Matter builds only: the tariff the central applied | yes |

HBL's schema for this shadow also lists `network_config.ipv6` and `mac_address` (HBL schemas/hanblueCentralShadow.json:9-18); HC doesn't write them.

`desired`: HC applies only `device_config.publication_frequency_sec` (a number; below 10 becomes 10) and, in Matter builds, `matter_tariff_schedule`. It deletes other keys under `device_config`, `network_config` and `matter_metadata`, and unknown top-level keys, by writing null; in a non-Matter build a desired `matter_tariff_schedule` stays, unapplied (HC components/aws_iot_lib/aws_iot_named_shadow.c:106-111,218-308; aws_iot_thing_name.c:52-60).

### 3.3 Events: `events/hanblue/<thing>`

HC `bcea0fb` publishes nothing on `events/hanblue/…`: no code in its main/, components/ or hanblue_matter/ builds that topic. HC's only other publisher, `aws_publish_error()`, which would send `{"time": <the ESP's clock, s>, "error": "<text>"}` to `hanblue/<thing>/errors`, is never called, and HC's notes say the account's policy refuses that topic (HC components/aws_iot_lib/aws_iot_telemetry.c:361-374; docs/aws-factory-provisioning.md:59). `hanblue-handler.js` stores whatever arrives (HBL amplify/lambdas/hanblue-handler.js:54-64), so for current centrals the events table stays empty. Whether other devices, such as older HANblue units, publish there is **unverified**.

## 4. Fixtures

Payloads copied verbatim from HB's docs, as the relay publishes them (before the IoT rule adds `id`):

| File | Source |
|---|---|
| cloud/fixtures/cloud-hanbreaker-event-pqi.json | HB docs/aws-events-archive-en.md:159-165 |
| cloud/fixtures/cloud-hanbreaker-event-relaychanged.json | HB docs/aws-events-archive-en.md:211-231; HB's test builds the same record and checks groups 1 to 3 (tests/aws_iot/main/test_archive_build_payload.c:183-241) |
| cloud/fixtures/cloud-hanbreaker-event-powerup.json | HB docs/aws-events-archive-en.md:243-248 |

Neither firmware tree has a complete telemetry or shadow example, so there are no fixtures for those.

## 5. Unverified

- The meaning of the relay's `flag` byte, of `pap` and `pam` (read here as the import and export parts of active power), of `phase`, the harmonic subgroups and the phasors, and the unit of `isgh2n`; the sign convention of `pactive` and `pfactor` comes from ion-lan, not HB.
- Since when the relay's `eap` and `eam` count and whether they reset.
- The three-phase relay's channel 4 being the neutral in the cloud data (documented for the LAN only), and how a client learns the variant now that `/api/deviceInfo` has no `deviceMode`.
- The unit of `dvss` in PQI events (V per ion-lan), whether a PQI event's `time` is when it ended, and the meaning of `state` in system events.
- Whether RELAYCHANGED's four slots are groups or channels.
- What the relay does in the MSP's FREE state, and the `managed`, `timetable`, `local_control` and `fault` cases of rule 5 in 2.4 (read from the code, not tested).
- Where the `hanbreaker` shadow's `pin`, `deviceCode` and `ssid` come from.
- Whether TTL deletion is on for the telemetry tables.
- Whether the HANblue meter's clock is local time or UTC, the reactive energy registers' unit, the meaning of `dcp` values other than 1, and which named rate each of `t1` to `t6` is.
- Whether older relay firmware still publishes `v1`, `p1`, `ch1`, `ea1` or `er1`, and whether anything publishes to `events/hanblue/…`.
- Whether shipped units were built from the AWS build files read here.
