"""iON Smart Relays against the simulator: scraped over HTTP, compared with ion-lan's own reading
and with the simulator's state."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FROZEN, SIMULATOR, Scrape, config, free_port, relay_config, status
from ion_lan import RelayMode, SmartRelay
from prometheus_client.openmetrics.parser import text_string_to_metric_families as openmetrics_families

from ion_prometheus.config import load_config
from ion_prometheus.pollers import ERRORS, RelayPoller

CHANNEL_VALUES = {  # metric: (ChannelReading field, factor)
    "ion_relay_channel_voltage_volts": ("voltage", 1),
    "ion_relay_channel_current_amperes": ("current", 1),
    "ion_relay_channel_active_power_watts": ("active_power", 1),
    "ion_relay_channel_apparent_power_voltamperes": ("apparent_power", 1),
    "ion_relay_channel_power_factor_ratio": ("power_factor", 1),
    "ion_relay_channel_frequency_hertz": ("frequency", 1),
    "ion_relay_channel_energy_imported_joules_total": ("energy_imported", 3600),
    "ion_relay_channel_energy_exported_joules_total": ("energy_exported", 3600),
    "ion_relay_channel_voltage_thd_ratio": ("voltage_thd", 1),
    "ion_relay_channel_current_thd_ratio": ("current_thd", 1),
    "ion_relay_channel_relay_closed": ("relay_on", 1),
}
MEASUREMENTS = ("ion_relay_channel_", "ion_relay_group_", "ion_relay_active_power", "ion_relay_energy_")


def up(scrape: Scrape, device: str = "kitchen") -> bool:
    return scrape.get("ion_relay_up", device=device) == 1


def groups(scrape: Scrape) -> set[tuple[str, str]]:
    """The (group, channels) label pairs of ion_relay_group_on."""
    return {(labels["group"], labels["channels"]) for labels in scrape.series("ion_relay_group_on")}


def mode(scrape: Scrape, group: str) -> str:
    current = [labels["mode"] for labels in scrape.series("ion_relay_group_mode", group=group)
               if scrape.value("ion_relay_group_mode", **labels) == 1]
    assert len(current) == 1, current
    return current[0]


def test_the_metrics_are_the_relays_reading(simulate, export) -> None:
    simulator = simulate("relay", "--groups", "1,1,2,2", "--refresh", FROZEN)
    started = time.time()
    exporter = export(config(relay_config(simulator.port)))
    scrape = exporter.scrape_until(up)
    with SmartRelay("127.0.0.1", port=simulator.port, https=False) as relay:
        reading, info = relay.read(), relay.info()
    state = simulator.state()

    assert status(scrape, "relay", "kitchen") == "ok"
    assert {labels["status"] for labels in scrape.series("ion_relay_status")} == set(RelayPoller.statuses)
    assert {labels["error"]: scrape.value("ion_relay_poll_errors_total", **labels)
            for labels in scrape.series("ion_relay_poll_errors_total")} == dict.fromkeys(ERRORS, 0)
    assert started <= scrape.value("ion_relay_last_reading_timestamp_seconds", device="kitchen") <= time.time()
    assert scrape.series("ion_relay_info") == [{
        "device": "kitchen", "serial_number": info.serial_number, "firmware_version": "2.3.0",
        "controller_version": "1.4.2",
    }]
    assert scrape.value("ion_relay_stale", device="kitchen") == 0

    for channel in reading.channels:
        labels = {"device": "kitchen", "channel": str(channel.channel), "group": str(channel.group)}
        for metric, (field, factor) in CHANNEL_VALUES.items():
            assert scrape.value(metric, **labels) == pytest.approx(float(getattr(channel, field)) * factor), metric
    assert scrape.value("ion_relay_active_power_watts") == pytest.approx(reading.active_power)
    assert scrape.value("ion_relay_energy_imported_joules_total") == pytest.approx(reading.energy_imported * 3600)
    assert scrape.value("ion_relay_energy_exported_joules_total") == pytest.approx(reading.energy_exported * 3600)

    assert state["groups"] == [1, 1, 2, 2]
    assert groups(scrape) == {("1", "1,2"), ("2", "3,4")}
    for group, channels in (("1", "1,2"), ("2", "3,4")):
        lead = int(channels[0]) - 1
        assert scrape.value("ion_relay_group_on", group=group, channels=channels) == state["on"][lead]
        assert mode(scrape, group) == state["modes"][f"group_{group}"] == "schedule"
        assert len(scrape.series("ion_relay_group_mode", group=group)) == len(RelayMode)
        assert scrape.value("ion_relay_group_locked", group=group) == 0
        assert scrape.value("ion_relay_group_switchable", group=group) == 0
    assert scrape.series("ion_relay_group_mode_cause") == []


def test_a_fault_and_demand_management(simulate, export) -> None:
    simulator = simulate("relay", "--groups", "1,1,2,2", "--refresh", FROZEN)
    exporter = export(config(relay_config(simulator.port)))
    exporter.scrape_until(up)
    simulator.control(fault={"2": "overvoltage"}, chip_mode={"1": "managed_demandcontrol"})

    scrape = exporter.scrape_until(lambda s: s.get("ion_relay_group_locked", group="2") == 1)
    assert mode(scrape, "2") == "fault"
    assert scrape.series("ion_relay_group_mode_cause", group="2") == [
        {"device": "kitchen", "group": "2", "channels": "3,4", "cause": "overvoltage"}]
    assert scrape.value("ion_relay_group_on", group="2") == 0  # a protection trip opens the relays
    assert scrape.value("ion_relay_channel_relay_closed", channel="3") == 0
    assert mode(scrape, "1") == "managed"
    assert scrape.value("ion_relay_group_mode_cause", group="1", cause="demandcontrol") == 1
    assert (scrape.value("ion_relay_group_locked", group="1"), scrape.value("ion_relay_group_switchable", group="1")) \
        == (0, 0)
    assert up(scrape)  # a fault is the relay's news, not the exporter's failure


def test_regrouped_channels(simulate, export) -> None:
    simulator = simulate("relay", "--groups", "1,1,2,2", "--refresh", FROZEN)
    exporter = export(config(relay_config(simulator.port)))
    assert groups(exporter.scrape_until(up)) == {("1", "1,2"), ("2", "3,4")}

    simulator.control(groups=[1, 2, 2, 3])  # an installer regroups the channels
    scrape = exporter.scrape_until(lambda s: groups(s) == {("1", "1"), ("2", "2,3"), ("3", "4")})
    assert scrape.series("ion_relay_group_mode", channels="3,4") == []  # the old group's series are gone
    assert {labels["channel"]: labels["group"] for labels in scrape.series("ion_relay_channel_voltage_volts")} == {
        "1": "1", "2": "2", "3": "2", "4": "3"}
    assert {labels["group"] for labels in scrape.series("ion_relay_group_mode", mode="schedule")} == {"1", "2", "3"}


def test_stale_measurements_are_left_out(simulate, export) -> None:
    simulator = simulate("relay", "--refresh", FROZEN)
    exporter = export(config(relay_config(simulator.port)))
    last = exporter.scrape_until(up).value("ion_relay_last_reading_timestamp_seconds")

    simulator.control(data_state="very_old")  # the relay's measurements are more than 30 s old
    scrape = exporter.scrape_until(lambda s: status(s, "relay", "kitchen") == "stale")
    assert scrape.value("ion_relay_up") == 0
    assert scrape.value("ion_relay_stale") == 1
    assert not any(scrape.has(prefix) for prefix in MEASUREMENTS)
    assert scrape.series("ion_relay_info")  # who the relay is doesn't go stale
    assert scrape.value("ion_relay_last_reading_timestamp_seconds") >= last  # the last fresh one
    assert scrape.value("ion_relay_poll_errors_total", error="device_error") == 0  # it answered

    simulator.control(data_state="fresh")
    scrape = exporter.scrape_until(up)
    assert scrape.value("ion_relay_stale") == 0
    assert scrape.has("ion_relay_channel_")


def test_a_relay_that_doesnt_answer(export) -> None:
    exporter = export(config(relay_config(free_port())))  # nothing listens there
    scrape = exporter.scrape_until(lambda s: s.get("ion_relay_poll_errors_total", error="connection", device="kitchen")
                                   >= 2)
    assert status(scrape, "relay", "kitchen") == "connection"
    assert scrape.value("ion_relay_up") == 0
    assert not any(scrape.has(prefix) for prefix in (*MEASUREMENTS, "ion_relay_info", "ion_relay_stale",
                                                     "ion_relay_last_reading"))


def test_a_wrong_passcode(simulate, export) -> None:
    simulator = simulate("relay", "--refresh", FROZEN, "--passcode", "12345678")
    exporter = export(config(relay_config(simulator.port, passcode="87654321")))
    scrape = exporter.scrape_until(lambda s: s.get("ion_relay_poll_errors_total", error="authentication") >= 1)
    assert status(scrape, "relay", "kitchen") == "authentication"
    assert scrape.value("ion_relay_up") == 0
    assert not any(scrape.has(prefix) for prefix in MEASUREMENTS)

    simulator.control(passcode="87654321")  # someone gives the relay the passcode the exporter has
    scrape = exporter.scrape_until(up)
    assert scrape.value("ion_relay_poll_errors_total", error="authentication") >= 1  # counted, not forgotten
    assert scrape.has("ion_relay_channel_") and scrape.series("ion_relay_info")


def test_a_relay_that_is_starting(simulate, export) -> None:
    simulator = simulate("relay", "--refresh", FROZEN, "--not-ready", "600")
    exporter = export(config(relay_config(simulator.port)))
    # ion-lan asks a starting relay three more times, over 3.5 s, before it gives up.
    scrape = exporter.scrape_until(lambda s: status(s, "relay", "kitchen") == "not_ready", timeout=15)
    assert scrape.value("ion_relay_poll_errors_total", error="not_ready") == 1
    assert not any(scrape.has(prefix) for prefix in MEASUREMENTS)


def test_a_scrape_doesnt_wait_for_the_relay(simulate, export) -> None:
    simulator = simulate("relay", "--refresh", FROZEN)
    exporter = export(config(relay_config(simulator.port)))
    exporter.scrape_until(up)
    simulator.control(delay=3)  # every answer now takes 3 s
    deadline = time.monotonic() + 5
    while simulator.state()["in_flight"] == 0:  # until a poll waits for an answer
        assert time.monotonic() < deadline
        time.sleep(0.05)
    began = time.monotonic()
    scrape = exporter.scrape()
    assert time.monotonic() - began < 0.5
    assert up(scrape)  # the latest poll's values, until a poll fails
    simulator.control(delay=0)


def test_mutual_tls(simulate, export, tmp_path: Path) -> None:
    make_certs = Path(SIMULATOR or "").with_name("make_certs.py")
    done = subprocess.run([sys.executable, str(make_certs), str(tmp_path)], capture_output=True, text=True)
    if done.returncode != 0:
        pytest.skip(f"no test certificates (make_certs.py needs openssl or the cryptography package): {done.stderr}")
    simulator = simulate("relay", "--refresh", FROZEN, "--cert", str(tmp_path / "server.pem"),
                         "--key", str(tmp_path / "server.key"), "--client-ca", str(tmp_path / "ca.pem"))
    (tmp_path / "config.ini").write_text(f"""
[relay 1]
name = with-certificate
address = 127.0.0.1
port = {simulator.port}
https = on
ca_cert = ca.pem
client_cert = client.pem
client_key = client.key

[relay 2]
name = without-certificate
address = 127.0.0.1
port = {simulator.port}
https = on
ca_cert = ca.pem
""")
    loaded = load_config(tmp_path / "config.ini")  # the certificates' paths are relative to its folder
    exporter = export(config(*loaded.relays))
    scrape = exporter.scrape_until(lambda s: up(s, "with-certificate")
                                   and status(s, "relay", "without-certificate") == "authentication")
    assert scrape.series("ion_relay_info", device="with-certificate")


def test_openmetrics(simulate, export) -> None:
    simulator = simulate("relay", "--refresh", FROZEN)
    exporter = export(config(relay_config(simulator.port)))
    exporter.scrape_until(up)
    text, content_type = exporter.get(accept="application/openmetrics-text; version=1.0.0")
    assert content_type.startswith("application/openmetrics-text")
    families = {family.name: family for family in openmetrics_families(text)}  # a strict parser
    assert families["ion_relay"].type == "info"  # OpenMetrics names an info family without "_info"
    assert families["ion_relay_channel_energy_imported_joules"].type == "counter"
    assert families["ion_relay_channel_energy_imported_joules"].unit == "joules"
    assert families["ion_relay_channel_voltage_thd_ratio"].unit == "ratio"
