# Inventory: drivers and LAN APIs for the iON Smart Relay and HANblue

Written by Claude on 2026-10-31. It covers step 1 of [../dc-digital-current/04-open-source-drivers.md](../dc-digital-current/04-open-source-drivers.md) and step 16 of [WORKLOG.md](WORKLOG.md).

This file is internal. It names private repos and firmware routes, so don't copy it into a public repo.

Each repo below was found both on GitHub (`gh repo list ionelectricity`) and as a local clone on 2026-10-31.

## Existing drivers

The GitHub org ionelectricity holds four drivers. All four read the iON Smart Relay over its v1 LAN API, and none reads the HANblue. None has changed since July 2026.

| Driver | Repo | Visibility | Language | Licence | Last commit |
|---|---|---|---|---|---|
| Node-RED nodes | ion-smart-relay-node-red-driver | private | JavaScript | AGPL-3.0 | ae68db7, 2026-07-22 |
| FUXA device and scripts | ion-smart-relay-fuxa-driver | private | FUXA JSON (device and scripts) | AGPL-3.0 | ab4fe40, 2026-07-23 |
| OPC UA server | ion-smart-contactor-opc-ua-driver | public | Python (asyncua, aiohttp) | AGPL-3.0 | 9c52143, 2026-07-23 |
| Ignition 8.3 | ion-smart-contactor-ignition-83-driver | private | Java | no licence file | d0bc7fa, 2026-07-23 |

Local clones:

- `/Users/gsampaio/Programming/WebstormProjects/ion-smart-relay-node-red-driver`
- `/Users/gsampaio/Programming/WebstormProjects/ion-smart-relay-fuxa`
- `/Users/gsampaio/Programming/PyCharm/ion-smart-contactor-opc-ua-driver`
- `/Users/gsampaio/Programming/Java/ion-smart-contactor-ignition-83-driver`

Notes on the table:

- `gh` reports no detected licence for any of the four repos, although three hold the AGPL-3.0 text (`LICENSE.md`, or `LICENSE` in the OPC UA driver).
- The Node-RED package is `node-red-contrib-hanbreaker` 1.0.3 and isn't on npm. The FUXA repo's two files are `hanbreaker-device.json` and `hanbreaker-scripts.json`. These names carry the codename, so they need new names before either repo goes public.
- The Ignition repo commits five compiled `.class` files next to its four `.java` files.
- The 04 plan's notes say the Ignition driver is on the official Ignition store. Its README links no store page, and this pass didn't check the store.

## LAN calls each driver makes

Found by searching each repo's code for the firmware's route and page names.

| Route | Node-RED | FUXA | OPC UA | Ignition |
|---|---|---|---|---|
| `/api/deviceInfo` | yes | no | no | no |
| `/api/readInfo`, pages `pageInfo` and `pageMData` | yes | yes | yes | yes |
| `/api/readFile` (event logs) | yes | yes | yes | yes |
| `/api/enableRelayComand` (channel mode) | yes | yes | yes | yes |
| `/api/relayComand` (switching) | yes | yes | yes | yes |

None of the four reads `pageData10min` or `pageEventInfo`.

No file in the four repos mentions an API key, a passcode or X-API-Key. The Node-RED nodes send their requests through Node's `http` module, and the other three build `http://` URLs. So none of them can send the passcode or use HTTPS.

The codename appears in all four repos, in 4 to 15 files each. One of them is the public OPC UA driver, where a semitronica.pt URL in the code also contains it.

## What moving each driver onto ion-lan would take

- **OPC UA server (Python).** `src/esp_client.py`, its own aiohttp client, would give way to `ion_lan.AsyncSmartRelay`, and asyncua stays. The driver would gain HTTPS, mTLS and the passcode, and would share the library's switching rules and event handling. An AGPL-3.0 project can use MIT code.
- **Node-RED nodes (JavaScript).** The nodes' HTTP calls would give way to `@ionelectricity/lan`, and `monitor()` maps onto node messages. The package needs a new name first.
- **FUXA (scripts in JSON).** This pass didn't check whether FUXA scripts can load an npm package. If they can't, the scripts keep their own calls and should copy the library's rules: the timetable check, the 3 s pause after a mode change, and waiting for the relay to confirm.
- **Ignition 8.3 (Java).** Neither package runs on Java. Ignition can connect to OPC UA servers, so once the OPC UA driver runs on ion-lan it could serve Ignition users too. Otherwise the Java module needs its own port of the same rules.

## The app's LAN client

`/Users/gsampaio/Programming/HAN/han_blue/lib/lan/lan_client.dart` is the han_blue app's client (last changed in 255764b7, 2026-10-26). It sends the passcode as X-API-Key. Its routes:

- Also called by ion-lan: `/api/readInfo`, `/api/readFile`, `/api/enableRelayComand`, `/api/relayComand`, `/api/meter/snapshot` and `/api/cloud/status`.
- Left out of ion-lan for now: the HANblue status route, `/api/chartPqiEvent` (`fetchPqiChartEvents`, data for the app's power-quality chart) and `/api/fileDownload` (`downloadSpiffsFile`, a raw file from the device's flash file system).
- Kept out of the packages by the brief, because they set a device up or maintain it: `/api/wifi`, `/api/scan`, `/api/sntp/config`, `/api/relay_config`, `/api/pqi_config`, `/api/fileUpload` and `/api/login`, the older cookie login.
- Not looked into in this pass: `/api/connect`, at line 601.

## Firmware routes: covered and left out

ion-lan calls these routes (checked in `_v1.py` and `_hanblue_v1.py`):

- iON Smart Relay: `/api/deviceInfo`, `/api/readInfo` with `pageInfo` and `pageMData`, `/api/readFile` for the `EVENTS` and `EVEPQI` logs, `/api/enableRelayComand` and `/api/relayComand`.
- HANblue: `/api/meter/snapshot` and `/api/cloud/status`.

It leaves these out:

- The relay pages `pageData10min` and `pageEventInfo`. No driver reads them either; they could come in a later minor release.
- `/api/chartPqiEvent` and `/api/fileDownload`, which the app uses. The packages read power-quality events from the `EVEPQI` log instead.
- The HANblue status route, whose path contains a word the brief bans, until the user decides (see WORKLOG). It reports the gateway's Bluetooth link to the meter.
- The HANblue `/ws` push, about every 60 s. `watch()` polls the snapshot instead.
- Setup and maintenance, per the brief: Wi-Fi provisioning and scans, relay, power-quality and clock settings, firmware upload, `/api/login`, MBRQ, MQTT settings and keys.

Issues #42 (Relays API V2) and #43 (WebSocket API) plan the next LAN APIs. They are internal references only. `docs/compatibility.md` in ion-lan says how a later API would be added per device without changing user code, and names neither issue.

## Packages and docs

- **ion-lan (this work):** `/Users/gsampaio/Programming/WebstormProjects/ion-lan`, local only, MIT. PyPI `ion-lan` (import `ion_lan`) and npm `@ionelectricity/lan` read both devices. Nothing is published.
- **Registries:** the PyPI name `ion-lan` was free on 2026-10-30. npm's bare `ion-lan` is taken, and npm reports the `@ionelectricity` scope as not found, so the org must be created before a first publish.
- **Docs:** the sampaio96 account has two private repos, `ion-mintlify-docs` and `ion-docs`. This pass didn't open them. A docs page per package is step 3 of the 04 plan.
