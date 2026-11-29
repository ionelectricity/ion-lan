# Drivers

New drivers built on this repository's packages. Each folder stands alone (its own package files, licence, README and tests) so that it can move to its own repository with `git subtree split --prefix=drivers/<name>` once that repository exists.

| Folder | What it is |
|---|---|
| `ion-modbus/` | Modbus TCP server (Python) |
| `ion-bacnet/` | BACnet/IP device (Python) |
| `ion-prometheus/` | Prometheus exporter and Grafana dashboard (Python) |
| `homebridge-ion/` | Homebridge plugin (TypeScript) |
| `ion-homey/` | Homey Pro app (JavaScript) |
| `n8n-nodes-ion/` | n8n community nodes (TypeScript) |
