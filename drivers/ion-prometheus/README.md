# ion-prometheus

A [Prometheus](https://prometheus.io/) exporter for the iON Smart Relay and the HANblue meter reader, over your local network, with a [Grafana](https://grafana.com/) dashboard.

The exporter reads each device every few seconds through the [ion-lan](https://github.com/ionelectricity/ion-lan) Python package, and serves the latest values at `/metrics`: the relay's channels, relay groups and totals, and the meter's totals, phases and tariffs. It needs no cloud account. It only reads: it never switches a relay or changes a relay group's mode.

Each device has a polling loop of its own, and a scrape returns what the loops got last, so a scrape never waits for a device. When a device doesn't answer, or a relay's measurements are stale, its measurements leave the scrape instead of showing old values as new ones, and `ion_relay_up` or `ion_hanblue_up` turns 0 while `ion_relay_status` or `ion_hanblue_status` says why. The series of a relay group that no longer exists simply disappear.

## Requirements

- Python 3.10 or newer. The example service is for Linux with systemd.
- The ion-lan package, version 0.2. It isn't on PyPI, so it is installed from its repository.
- iON Smart Relays with relay groups in their firmware, and HANblues, that the computer can reach. Use their IP addresses: names that end in `.local` don't resolve on every network.
- Prometheus, and Grafana 10 or newer for the dashboard.

## Install

These steps put the exporter and its own Python environment in `/opt/ion-prometheus`:

```sh
git clone https://github.com/ionelectricity/ion-lan
git clone https://github.com/ionelectricity/ion-prometheus
sudo python3 -m venv /opt/ion-prometheus/venv
sudo /opt/ion-prometheus/venv/bin/pip install ./ion-lan/python ./ion-prometheus
/opt/ion-prometheus/venv/bin/ion-prometheus --version
```

Neither package is on PyPI. Until ion-prometheus has a repository of its own, it is the folder `drivers/ion-prometheus` of the ion-lan repository: install `./ion-lan/drivers/ion-prometheus` instead of `./ion-prometheus`.

## Configure

The configuration is an INI file. [config.example.ini](config.example.ini) explains every setting. Give the exporter a user of its own, and make the file readable only by root and that user's group, since it may hold the relays' passcodes:

```sh
sudo useradd --system --no-create-home --shell /usr/sbin/nologin ion-prometheus
sudo install -d -m 750 -g ion-prometheus /etc/ion-prometheus
sudo install -m 640 -g ion-prometheus ion-prometheus/config.example.ini /etc/ion-prometheus/config.ini
sudoedit /etc/ion-prometheus/config.ini
/opt/ion-prometheus/venv/bin/ion-prometheus --check /etc/ion-prometheus/config.ini
```

```ini
[exporter]
listen_address = 127.0.0.1
port = 10064

[relay 1]
name = kitchen
address = 192.168.1.50
passcode = 01234567

[hanblue 1]
name = meter
address = 192.168.1.60
```

| Section | Setting | Default | What it is |
|---|---|---|---|
| `[exporter]` | `listen_address` | `127.0.0.1` | The address the metrics are served on. See [Security](#security) before you change it. |
| | `port` | `10064` | The port of `http://ADDRESS:PORT/metrics` |
| | `relay_interval` | `10` | Seconds between two readings of each relay; at least 3, since a relay refreshes its measurements every 3 seconds |
| | `hanblue_interval` | `30` | Seconds between two readings of each HANblue; at least 10. A HANblue reads its meter every 60 seconds unless it was set otherwise. |
| `[relay N]`, one per relay | `name` | (required) | The `device` label of the relay's metrics, unique among the relays |
| | `address` | (required) | The relay's IP address. A port or a scheme can go in it: `192.168.1.50:8080`, `https://192.168.1.50`. |
| | `port` | 443 or 80 | The port, when it isn't the usual one |
| | `https` | `auto` | `auto` uses HTTPS, or plain HTTP when nothing answers on the HTTPS port; `on` only HTTPS; `off` only plain HTTP |
| | `passcode` | | The relay's 8-digit passcode, if it asks for one |
| | `ca_cert` | | The certificate authority that signed the relay's HTTPS certificate, a PEM file |
| | `verify` | `yes` | `no` accepts any HTTPS certificate: for a test bench only |
| | `client_cert`, `client_key` | | A client certificate and its key, PEM files, for a relay that only accepts clients with a certificate (mutual TLS). Leave out `client_key` when the key is in the certificate's file. |
| `[hanblue N]`, one per HANblue | `name`, `address`, `port` | | As for a relay. A HANblue serves plain HTTP and asks for no passcode. |

`N` is anything that makes the section's name unique, such as `[relay 1]` or `[relay garage]`. A relay and a HANblue may share a name. Relative paths of certificate files start from the configuration file's folder.

A mistake in the file stops the exporter with a message that names the section, and exit status 2:

```text
ion-prometheus: [relay 1]: https must be auto, on or off, not 'sometimes'.
```

## Run

```sh
/opt/ion-prometheus/venv/bin/ion-prometheus /etc/ion-prometheus/config.ini
curl -s http://127.0.0.1:10064/metrics | grep _up
```

`python -m ion_prometheus CONFIG` does the same. `--check` checks the configuration and exits, `--log-level debug` logs every request to the devices, and `--version` shows the exporter's and ion-lan's versions. The exporter logs to standard error: once when a device stops answering, with the reason, and once when it answers again.

To run it as a service, with [deploy/ion-prometheus.service](deploy/ion-prometheus.service):

```sh
sudo cp ion-prometheus/deploy/ion-prometheus.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ion-prometheus
journalctl -u ion-prometheus -f
```

## Prometheus

One exporter serves every device of its configuration, and the `device` label tells them apart. Add a job to `prometheus.yml`:

```yaml
scrape_configs:
  - job_name: ion
    scrape_interval: 15s
    static_configs:
      - targets: ["127.0.0.1:10064"]
```

A scrape doesn't wait for the devices, so any interval works. Scraping more often than `relay_interval` or `hanblue_interval` returns the same values again.

Some queries:

```promql
# Energy each relay imported today, in kWh (energy counters are in joules)
increase(ion_relay_energy_imported_joules_total[1d]) / 3.6e6

# A channel's power with the relay's serial number
ion_relay_channel_active_power_watts * on (device) group_left (serial_number) ion_relay_info

# For alerts: a relay without fresh readings, and a locked relay group (a protection tripped)
ion_relay_up == 0
ion_relay_group_locked == 1
```

## Metrics

The names follow [Prometheus' conventions](https://prometheus.io/docs/practices/naming/): an `ion_` prefix, base units (V, A, W, VA, var, Hz, seconds, and joules for energy: 1 kWh is 3.6e6 J), `_total` for counters, `_ratio` for power factor and harmonic distortion, `_info` for metrics whose labels carry text and whose value is always 1. States such as a group's mode come as one series per possible state, 1 for the current one and 0 for the others. Flags are 1 or 0.

Every `ion_relay_` and `ion_hanblue_` metric has the label `device`, the device's `name` in the configuration.

### Devices and polls

| Metric | Type | Labels | What it is |
|---|---|---|---|
| `ion_relay_up`, `ion_hanblue_up` | gauge | | 1 while the latest poll got a fresh reading, 0 otherwise |
| `ion_relay_status`, `ion_hanblue_status` | gauge | `status` | 1 for the device's status, 0 for the others: see below |
| `ion_relay_poll_errors_total`, `ion_hanblue_poll_errors_total` | counter | `error` | Polls that failed since the exporter started, by the error's kind (the statuses below from `connection` on) |
| `ion_relay_last_reading_timestamp_seconds`, `ion_hanblue_last_reading_timestamp_seconds` | gauge | | When the exporter last got a fresh reading, as a Unix time. Kept while the device doesn't answer, so `time() - ion_relay_last_reading_timestamp_seconds` says for how long. |
| `ion_relay_info` | gauge | `serial_number`, `firmware_version`, `controller_version` | The relay's serial number, the version of the firmware that runs its LAN API, and that of its measuring chip. Kept while the relay doesn't answer. |
| `ion_hanblue_info` | gauge | `device_id` | The HANblue's ID in the iON cloud, usually its MAC address. Kept while the HANblue doesn't answer. |
| `ion_exporter_build_info` | gauge | `version`, `ion_lan_version` | The versions of the exporter and of ion-lan. Without `device`. |

| Status | Means |
|---|---|
| `ok` | The latest poll got a fresh reading. |
| `stale` | The relay answered, but its measurements are more than 30 seconds old, which points to a fault inside it. Relays only. |
| `waiting` | The exporter has just started: no poll has finished yet. |
| `connection` | The device can't be reached, didn't answer in time, or closed the connection. |
| `tls` | HTTPS couldn't be set up, for example because the relay's certificate isn't trusted: see `ca_cert`. |
| `authentication` | The relay refused the passcode, or wants a client certificate or refused it. |
| `not_ready` | The relay is still starting: it hasn't read its relays since it powered up. |
| `busy` | The device stayed busy with other requests. |
| `no_data` | The HANblue hasn't read the meter yet. |
| `device_error` | The device answered with an error, or with an answer ion-lan can't read, as from firmware it doesn't speak. |
| `other` | An error in the exporter itself, logged with its details. |

### iON Smart Relay

The relay measures four channels. Its relays switch in relay groups: each channel is in one group, the channels of a group switch together, and each group has a mode that says what drives it. An installer sets the groups up.

| Metric | Type | Labels | What it is |
|---|---|---|---|
| `ion_relay_stale` | gauge | | 1 when the relay's measurements are more than 30 seconds old, 0 while they're fresh |
| `ion_relay_active_power_watts` | gauge | | Active power summed over the four channels, in W. Negative while exporting. |
| `ion_relay_energy_imported_joules_total`, `ion_relay_energy_exported_joules_total` | counter | | The four channels' energy counters summed, in J |
| `ion_relay_channel_voltage_volts` | gauge | `channel`, `group` | RMS voltage, in V |
| `ion_relay_channel_current_amperes` | gauge | `channel`, `group` | RMS current, in A |
| `ion_relay_channel_active_power_watts` | gauge | `channel`, `group` | Active power, in W. Negative while the circuit exports, for example behind a solar inverter. |
| `ion_relay_channel_apparent_power_voltamperes` | gauge | `channel`, `group` | Apparent power, in VA |
| `ion_relay_channel_power_factor_ratio` | gauge | `channel`, `group` | Power factor, from -1 to 1; negative while exporting |
| `ion_relay_channel_frequency_hertz` | gauge | `channel`, `group` | Frequency, in Hz |
| `ion_relay_channel_energy_imported_joules_total`, `ion_relay_channel_energy_exported_joules_total` | counter | `channel`, `group` | The channel's energy counters, in J |
| `ion_relay_channel_voltage_thd_ratio`, `ion_relay_channel_current_thd_ratio` | gauge | `channel`, `group` | Total harmonic distortion of the voltage and of the current: 0.03 is 3 % |
| `ion_relay_channel_relay_closed` | gauge | `channel`, `group` | 1 while the channel's relay is closed, so power flows; 0 while it's open |
| `ion_relay_group_on` | gauge | `group`, `channels` | 1 while the group's relays are on, 0 while they're off |
| `ion_relay_group_locked` | gauge | `group`, `channels` | 1 while the group is locked: a protection tripped (mode `fault`), or someone switched it by hand on the panel (mode `local_control`). It takes no command until it is released. |
| `ion_relay_group_switchable` | gauge | `group`, `channels` | 1 while the group takes switch commands (modes `manual_override` and `schedule_override`) |
| `ion_relay_group_mode` | gauge | `group`, `channels`, `mode` | 1 for the group's mode, 0 for the others: see below |
| `ion_relay_group_mode_cause` | gauge | `group`, `channels`, `cause` | Why demand management acted, or which protection tripped, as the relay names it, such as `demandcontrol` or `overvoltage`. 1, and only there while the relay names a cause. |

`channel` and `group` are numbers from 1 to 4, and `channels` lists a group's channels, such as `1,2`.

| `mode` | What drives the group |
|---|---|
| `schedule` | The relay's schedule |
| `manual_override` | Switch commands, from the iON app or another client |
| `managed` | The relay's demand management, within the limits it was given |
| `schedule_override` | A switch command on top of the schedule, until the schedule's next event (only on firmware built for it) |
| `timetable` | The measuring chip's own timetable |
| `local_control` | Someone switched the group by hand on the panel. Locked. |
| `fault` | A protection tripped. Locked. |
| `unknown` | A mode the ion-lan package doesn't know |

When an installer regroups the channels, the new groups show at the next reading if the set of groups changed, and within a minute if a channel only moved between two groups that both stay. A channel's series then carry another `group` label, which starts new series: sum them `by (device, channel)` for an unbroken line. A group that no longer has channels has no more series.

### HANblue

Each value is there only when the meter reports it.

| Metric | Type | Labels | What it is |
|---|---|---|---|
| `ion_hanblue_cloud_connected` | gauge | | 1 while the HANblue is connected to the iON cloud |
| `ion_hanblue_meter_read_interval_seconds` | gauge | | How often the HANblue reads the meter, in seconds |
| `ion_hanblue_meter_time_seconds` | gauge | | The meter's clock when the HANblue last read it, as a Unix time. It stops moving while the HANblue gets no readings from the meter, which the exporter can't tell otherwise. |
| `ion_hanblue_supply_on` | gauge | | 1 while the meter's own breaker lets power through, 0 while it's open |
| `ion_hanblue_active_power_watts` | gauge | | Active power of the whole installation, in W. Negative while exporting. |
| `ion_hanblue_reactive_power_vars` | gauge | | Reactive power, in var |
| `ion_hanblue_apparent_power_voltamperes` | gauge | | Apparent power, in VA |
| `ion_hanblue_current_amperes` | gauge | | Current summed over the phases, in A |
| `ion_hanblue_neutral_current_amperes` | gauge | | Neutral current, in A |
| `ion_hanblue_power_factor_ratio` | gauge | | Power factor, from 0 to 1 |
| `ion_hanblue_frequency_hertz` | gauge | | Frequency, in Hz |
| `ion_hanblue_energy_imported_joules_total`, `ion_hanblue_energy_exported_joules_total` | counter | | The meter's energy counters over all tariffs, in J |
| `ion_hanblue_reactive_energy_imported_var_seconds_total`, `ion_hanblue_reactive_energy_exported_var_seconds_total` | counter | | The meter's reactive energy counters, in var·s: the joule's counterpart, so 3.6e6 is 1 kvarh |
| `ion_hanblue_phase_voltage_volts` | gauge | `phase` | The phase's voltage, in V |
| `ion_hanblue_phase_current_amperes` | gauge | `phase` | The phase's current, in A |
| `ion_hanblue_phase_active_power_watts` | gauge | `phase` | The phase's active power, in W. Negative while exporting. |
| `ion_hanblue_phase_power_factor_ratio` | gauge | `phase` | The phase's power factor, from 0 to 1 |
| `ion_hanblue_tariff_energy_imported_joules_total`, `ion_hanblue_tariff_energy_exported_joules_total` | counter | `tariff` | The meter's energy counters of each tariff (rate), in J |
| `ion_hanblue_tariff_active` | gauge | `tariff` | 1 for the tariff in force, 0 for the others |

`phase` is 1 to 3 (L1 to L3) and `tariff` is numbered from 1, as on the meter.

### When series leave the scrape

- The latest poll of a device failed: all its series but `_up`, `_status`, `_poll_errors_total`, `_last_reading_timestamp_seconds` and `_info`.
- A relay's measurements are stale: its channel, group and total series. The groups' states may be as old as the measurements. `ion_relay_stale` is 1.
- A relay group lost its last channel: its series.
- The meter doesn't report a value: that value's series.

The exporter also serves prometheus_client's own metrics about itself: `process_*` (its memory, CPU time and open files) and `python_*`.

## Grafana dashboard

[dashboards/ion.json](dashboards/ion.json) shows the relays and the HANblues. To add it to Grafana, go to Dashboards, then New, then Import, and upload the file. It uses the default Prometheus data source; the drop-downs at the top choose another, and the relays, relay groups and HANblues to show. Choosing relay groups narrows the channel and group panels to those groups' channels; the panels per relay always show the whole relay.

- **Devices**: whether each device is up and its status, the relays' serial numbers and firmware versions, the HANblues' IDs.
- **Relay power and energy**: active power per relay and per channel, energy per channel in bars of 15 minutes or more (imports up, exports down), and each relay's energy over the dashboard's time range.
- **Relay voltage and current**: voltage and current per channel, frequency, power factor, harmonic distortion.
- **Relay groups**: each group's relays on or off and its mode over time, and a table of the groups now: their channels, mode, cause, and whether they are on, locked and switchable.
- **HANblue**: the meter's power, supply, cloud link and tariff in force; active power and voltage per phase; energy per tariff in bars of 15 minutes or more, and over the dashboard's time range.

## Security

- The `/metrics` endpoint has no authentication and no TLS: anyone who can reach it reads every device's metrics. Keep `listen_address = 127.0.0.1` when Prometheus runs on the same computer. Otherwise either listen on the LAN address and let only the Prometheus server reach the port (with a firewall), or keep the exporter on 127.0.0.1 behind a reverse proxy, such as nginx or Caddy, that adds TLS and a password.
- The metrics show when power is used, and so when people are at home.
- The configuration file holds the relays' passcodes: keep it readable only by root and the exporter's group, as above.
- The exporter only reads the devices. It never switches a relay group or changes its mode, and it sends the devices nothing but ion-lan's read requests.

## Development

From the ion-lan repository's `drivers/ion-prometheus` folder:

```sh
python3 -m venv .venv
.venv/bin/pip install -e ../../python -e . pytest ruff
.venv/bin/python -m pytest
.venv/bin/ruff check .
```

The tests start simulated relays and HANblues (`simulator/ion_sim.py` in the ion-lan repository) on local ports, and exporters that scrape them. Outside the ion-lan repository, set `ION_LAN_SIMULATOR` to the simulator's path. The tests of `tests/test_prometheus.py` also run a real Prometheus against the exporter, and every query of the dashboard, when `PROMETHEUS` names the folder of a [Prometheus release](https://prometheus.io/download/):

```sh
PROMETHEUS=~/prometheus-3.16.0.linux-amd64 .venv/bin/python -m pytest
```

The mutual-TLS test makes throwaway certificates with the `openssl` command, or with the `cryptography` package where that command is missing, and is skipped without either.

## Licence

AGPL-3.0-only. See [LICENSE](LICENSE).
