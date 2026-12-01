"""HANblue meter readers against the simulator: scraped over HTTP and compared with ion-lan's own reading."""

from __future__ import annotations

import pytest
from conftest import FROZEN, Scrape, config, free_port, hanblue_config, status
from ion_lan import HANblue

TOTALS = {  # metric: (MeterReading field, factor)
    "ion_hanblue_active_power_watts": ("active_power", 1),
    "ion_hanblue_reactive_power_vars": ("reactive_power", 1),
    "ion_hanblue_apparent_power_voltamperes": ("apparent_power", 1),
    "ion_hanblue_current_amperes": ("current", 1),
    "ion_hanblue_neutral_current_amperes": ("neutral_current", 1),
    "ion_hanblue_power_factor_ratio": ("power_factor", 1),
    "ion_hanblue_frequency_hertz": ("frequency", 1),
    "ion_hanblue_energy_imported_joules_total": ("energy_imported", 3600),
    "ion_hanblue_energy_exported_joules_total": ("energy_exported", 3600),
    "ion_hanblue_reactive_energy_imported_var_seconds_total": ("reactive_energy_imported", 3600),
    "ion_hanblue_reactive_energy_exported_var_seconds_total": ("reactive_energy_exported", 3600),
}
PHASES = {
    "ion_hanblue_phase_voltage_volts": "voltage",
    "ion_hanblue_phase_current_amperes": "current",
    "ion_hanblue_phase_active_power_watts": "active_power",
    "ion_hanblue_phase_power_factor_ratio": "power_factor",
}
MEASUREMENTS = ("ion_hanblue_phase_", "ion_hanblue_tariff_", "ion_hanblue_active_power", "ion_hanblue_energy_",
                "ion_hanblue_supply_on", "ion_hanblue_cloud_connected", "ion_hanblue_meter_")


def up(scrape: Scrape) -> bool:
    return scrape.get("ion_hanblue_up", device="meter") == 1


def test_the_metrics_are_the_meters_reading(simulate, export) -> None:
    simulator = simulate("hanblue", "--refresh", FROZEN)
    exporter = export(config(hanblue_config(simulator.port)))
    scrape = exporter.scrape_until(up)
    with HANblue("127.0.0.1", port=simulator.port) as hanblue:
        reading, info = hanblue.read(), hanblue.info()

    assert status(scrape, "hanblue", "meter") == "ok"
    assert scrape.series("ion_hanblue_info") == [{"device": "meter", "device_id": "sim-hanblue-0001"}]
    assert scrape.value("ion_hanblue_cloud_connected") == 1
    assert scrape.value("ion_hanblue_meter_read_interval_seconds") == info.read_interval == 60
    assert reading.time is not None
    assert scrape.value("ion_hanblue_meter_time_seconds") == reading.time.timestamp()
    assert scrape.value("ion_hanblue_supply_on") == 1
    for metric, (field, factor) in TOTALS.items():
        value = getattr(reading, field)
        if value is None:  # the simulated meter reports no frequency and no neutral current
            assert scrape.get(metric) is None, metric
        else:
            assert scrape.value(metric) == pytest.approx(value * factor), metric
    assert [phase.phase for phase in reading.phases] == [1, 2, 3]
    for phase in reading.phases:
        for metric, field in PHASES.items():
            assert scrape.value(metric, phase=str(phase.phase)) == pytest.approx(getattr(phase, field)), metric
    assert len(reading.tariffs) == 6
    for tariff in reading.tariffs:
        labels = {"tariff": str(tariff.tariff)}
        assert scrape.value("ion_hanblue_tariff_energy_imported_joules_total", **labels) == pytest.approx(
            tariff.energy_imported * 3600)
        assert scrape.value("ion_hanblue_tariff_energy_exported_joules_total", **labels) == pytest.approx(
            tariff.energy_exported * 3600)
        assert scrape.value("ion_hanblue_tariff_active", **labels) == (tariff.tariff == reading.active_tariff)


def test_cloud_link_and_supply(simulate, export) -> None:
    simulator = simulate("hanblue", "--refresh", FROZEN)
    exporter = export(config(hanblue_config(simulator.port)))
    exporter.scrape_until(up)
    simulator.control(mqtt_connected=False, supply_on=False)
    scrape = exporter.scrape_until(lambda s: s.get("ion_hanblue_supply_on") == 0)
    assert scrape.value("ion_hanblue_cloud_connected") == 0
    assert scrape.value("ion_hanblue_active_power_watts") == 0
    assert up(scrape)


def test_a_single_phase_meter(simulate, export) -> None:
    simulator = simulate("hanblue", "--phases", "1", "--refresh", FROZEN)
    exporter = export(config(hanblue_config(simulator.port)))
    scrape = exporter.scrape_until(up)
    assert {labels["phase"] for labels in scrape.series("ion_hanblue_phase_voltage_volts")} == {"1"}


def test_values_the_meter_doesnt_report(simulate, export) -> None:
    simulator = simulate("hanblue", "--refresh", FROZEN)
    simulator.control(snapshot={"time": 1796000000, "total": {"activePower": 1500000},
                                "phases": {"l1": {"voltage": 231500}}, "tariffs": {"activeTariff": 2}})
    exporter = export(config(hanblue_config(simulator.port)))
    scrape = exporter.scrape_until(up)
    assert scrape.value("ion_hanblue_active_power_watts") == 1500
    assert scrape.value("ion_hanblue_phase_voltage_volts", phase="1") == 231.5
    assert scrape.value("ion_hanblue_meter_time_seconds") == 1796000000
    assert scrape.series("ion_hanblue_tariff_active") == [{"device": "meter", "tariff": "2"}]
    assert scrape.value("ion_hanblue_tariff_active") == 1
    for absent in ("ion_hanblue_phase_current_amperes", "ion_hanblue_reactive_power_vars", "ion_hanblue_supply_on",
                   "ion_hanblue_energy_imported_joules_total", "ion_hanblue_tariff_energy_imported_joules_total"):
        assert scrape.get(absent) is None, absent


def test_no_meter_reading_yet(simulate, export) -> None:
    simulator = simulate("hanblue", "--refresh", FROZEN)
    exporter = export(config(hanblue_config(simulator.port)))
    exporter.scrape_until(up)
    simulator.control(snapshot={})  # what a HANblue answers before it has read the meter
    scrape = exporter.scrape_until(lambda s: status(s, "hanblue", "meter") == "no_data")
    assert scrape.value("ion_hanblue_up") == 0
    assert scrape.value("ion_hanblue_poll_errors_total", error="no_data") >= 1
    assert not any(scrape.has(prefix) for prefix in MEASUREMENTS)
    assert scrape.series("ion_hanblue_info")  # kept from the polls before
    assert scrape.get("ion_hanblue_last_reading_timestamp_seconds") is not None


def test_a_hanblue_that_doesnt_answer(export) -> None:
    exporter = export(config(hanblue_config(free_port())))
    scrape = exporter.scrape_until(lambda s: status(s, "hanblue", "meter") == "connection")
    assert scrape.value("ion_hanblue_up") == 0
    assert scrape.value("ion_hanblue_poll_errors_total", error="connection") >= 1
    assert not any(scrape.has(prefix) for prefix in (*MEASUREMENTS, "ion_hanblue_info", "ion_hanblue_last_reading"))
