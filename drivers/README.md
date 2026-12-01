# Drivers

New drivers built on this repository's packages. Each folder stands alone (its own package files, licence, README, notes and tests) so that it can move to its own repository with `git subtree split --prefix=drivers/<name>` once that repository exists. Its CI workflow is `.github/workflows/<name>.yml`, which has to move by hand. Nothing here is published.

| Folder | What it is | State |
|---|---|---|
| [`ion-modbus/`](ion-modbus/README.md) | Modbus TCP server (Python): each relay or HANblue is a Modbus unit, with a documented register map; switching and modes only with `writes = on` | Tested against the simulator (89 tests, CI) |
| [`ion-prometheus/`](ion-prometheus/README.md) | Prometheus exporter (Python) and a Grafana dashboard; read only | Tested against the simulator (63 tests, CI, one Prometheus scrape) |

Planned, not started (their repositories don't exist yet either):

| Name | What it would be | Needs first |
|---|---|---|
| `homebridge-ion` | Homebridge plugin (TypeScript): a switch per relay group in Apple Home | Nothing; next in line |
| `n8n-nodes-ion` | n8n community nodes (TypeScript): read, switch, set modes, trigger on events | Nothing |
| `ion-homey` | Homey Pro app (JavaScript) | A Homey developer account to test on a Homey |
| `ion-bacnet` | BACnet/IP device (Python) | An ASHRAE BACnet vendor ID for the company |

Every driver follows the same rules as the ones in their own repositories: relay groups only (never channel keys), switching only in manual override, a locked group takes nothing but an explicit release, and regrouping at runtime never stops the driver.
