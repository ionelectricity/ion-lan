"""The Grafana dashboard: its variables, and every metric its queries use is one the exporter exports."""

from __future__ import annotations

import json
import re
from typing import Any

from conftest import DRIVER, FROZEN, config, hanblue_config, relay_config

from ion_prometheus.collector import METRICS

DASHBOARD = DRIVER / "dashboards" / "ion.json"
METRIC_NAME = re.compile(r"\bion_[a-z0-9_]+")


def load() -> dict[str, Any]:
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))


def panels(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    """The panels with queries, also those inside collapsed rows."""
    found = []
    for panel in dashboard["panels"]:
        if panel["type"] == "row":
            found.extend(panel.get("panels", []))
        else:
            found.append(panel)
    return found


def queries(dashboard: dict[str, Any]) -> list[str]:
    """Every PromQL expression: the panels' and the variables'."""
    expressions = [target["expr"] for panel in panels(dashboard) for target in panel["targets"]]
    for variable in dashboard["templating"]["list"]:
        if variable["type"] == "query":
            expressions.append(variable["query"]["query"])
    return expressions


def used_metrics(dashboard: dict[str, Any]) -> set[str]:
    return {name for expression in queries(dashboard) for name in METRIC_NAME.findall(expression)}


def test_variables_and_data_source() -> None:
    dashboard = load()
    variables = {variable["name"]: variable for variable in dashboard["templating"]["list"]}
    assert list(variables) == ["datasource", "relay", "group", "hanblue"]
    assert (variables["datasource"]["type"], variables["datasource"]["query"]) == ("datasource", "prometheus")
    for name in ("relay", "group", "hanblue"):
        assert variables[name]["datasource"] == {"type": "prometheus", "uid": "${datasource}"}
        assert (variables[name]["multi"], variables[name]["includeAll"]) == (True, True)
    assert "$relay" in variables["group"]["query"]["query"]  # the groups of the chosen relays
    ids = [panel["id"] for panel in dashboard["panels"]]
    assert len(ids) == len(set(ids))
    for panel in panels(dashboard):
        assert panel["datasource"] == {"type": "prometheus", "uid": "${datasource}"}, panel["title"]
        assert panel["targets"], panel["title"]
        for target in panel["targets"]:
            assert target["datasource"] == {"type": "prometheus", "uid": "${datasource}"}, panel["title"]
            assert "$relay" in target["expr"] or "$hanblue" in target["expr"], panel["title"]


def test_the_panels_cover_power_energy_voltage_groups_and_the_hanblue() -> None:
    used = used_metrics(load())
    assert {
        "ion_relay_active_power_watts", "ion_relay_channel_active_power_watts",  # power
        "ion_relay_channel_energy_imported_joules_total", "ion_relay_energy_exported_joules_total",  # energy
        "ion_relay_channel_voltage_volts",  # voltage
        "ion_relay_group_on", "ion_relay_group_mode", "ion_relay_group_mode_cause",  # group state and mode
        "ion_hanblue_active_power_watts", "ion_hanblue_phase_voltage_volts",  # the HANblue
        "ion_hanblue_tariff_energy_imported_joules_total",
    } <= used


def test_counters_only_go_through_increase() -> None:
    for expression in queries(load()):
        for match in re.finditer(r"ion_[a-z0-9_]+_total", expression):
            assert expression[: match.start()].endswith(("increase(", "rate(")), expression


def test_every_metric_in_the_queries_is_exported(simulate, export) -> None:
    relay = simulate("relay", "--groups", "1,1,2,2", "--refresh", FROZEN)
    relay.control(fault={"2": "overvoltage"})  # so that a group has a cause
    hanblue = simulate("hanblue", "--refresh", FROZEN)
    exporter = export(config(relay_config(relay.port), hanblue_config(hanblue.port)))
    scrape = exporter.scrape_until(lambda s: s.get("ion_relay_up") == 1 and s.get("ion_hanblue_up") == 1
                                   and bool(s.series("ion_relay_group_mode_cause")))
    used = used_metrics(load())
    assert used <= {spec.name for spec in METRICS}
    assert used - scrape.names() == set()
