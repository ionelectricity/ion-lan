"""End to end with a real Prometheus: promtool's lint of a scrape, Prometheus scraping the exporter, and
every query of the dashboard run by Prometheus. Skipped unless PROMETHEUS names the folder of an
official Prometheus release (with its prometheus and promtool programs):

    PROMETHEUS=~/prometheus-3.16.0.linux-amd64 python -m pytest tests/test_prometheus.py
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import FROZEN, config, free_port, hanblue_config, relay_config
from test_dashboard import load, queries

FOLDER = Path(os.environ["PROMETHEUS"]).expanduser() if os.environ.get("PROMETHEUS") else None
pytestmark = pytest.mark.skipif(
    FOLDER is None or not (FOLDER / "prometheus").is_file(),
    reason="PROMETHEUS doesn't name the folder of a Prometheus release",
)
# What Grafana puts in place of the dashboard's variables.
GRAFANA = {"$relay": ".*", "$group": ".*", "$hanblue": ".*", "$__interval": "1m", "$__range": "5m"}


@pytest.fixture
def exporter(simulate, export) -> Any:
    relay = simulate("relay", "--groups", "1,1,2,2", "--refresh", FROZEN)
    relay.control(fault={"2": "overvoltage"})
    hanblue = simulate("hanblue", "--refresh", FROZEN)
    running = export(config(relay_config(relay.port), hanblue_config(hanblue.port)))
    running.scrape_until(lambda s: s.get("ion_relay_up") == 1 and s.get("ion_hanblue_up") == 1
                         and bool(s.series("ion_relay_group_mode_cause")))
    return running


def test_promtool_finds_nothing_to_lint(exporter) -> None:
    assert FOLDER is not None
    text, _ = exporter.get()
    done = subprocess.run([str(FOLDER / "promtool"), "check", "metrics"], input=text, capture_output=True,
                          text=True, timeout=30)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


class Prometheus:
    def __init__(self, folder: Path, data: Path, target: str) -> None:
        self.port = free_port()
        (data / "prometheus.yml").write_text(
            "global:\n  scrape_interval: 1s\n  evaluation_interval: 1s\n"
            f"scrape_configs:\n  - job_name: ion\n    static_configs:\n      - targets: ['{target}']\n"
        )
        self.process = subprocess.Popen(
            [str(folder / "prometheus"), f"--config.file={data / 'prometheus.yml'}",
             f"--storage.tsdb.path={data / 'tsdb'}", f"--web.listen-address=127.0.0.1:{self.port}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def api(self, path: str, **params: str) -> Any:
        url = f"http://127.0.0.1:{self.port}/api/v1/{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=10) as answer:
            body = json.loads(answer.read())
        assert body["status"] == "success", body
        return body["data"]

    def query(self, expression: str) -> list[dict[str, Any]]:
        return self.api("query", query=expression)["result"]

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=20)


@pytest.fixture
def prometheus(exporter, tmp_path: Path) -> Iterator[Prometheus]:
    assert FOLDER is not None
    server = Prometheus(FOLDER, tmp_path, f"127.0.0.1:{exporter.exporter.port}")
    try:
        deadline = time.monotonic() + 30
        while True:  # until Prometheus has scraped the exporter a few times
            try:
                scrapes = server.query('count_over_time(ion_relay_up{job="ion"}[1m])')
                if scrapes and float(scrapes[0]["value"][1]) >= 3:
                    break
            except OSError:
                pass  # not started yet
            assert time.monotonic() < deadline, "Prometheus didn't scrape the exporter"
            time.sleep(0.5)
        yield server
    finally:
        server.stop()


def test_prometheus_scrapes_the_exporter(prometheus) -> None:
    targets = prometheus.api("targets")["activeTargets"]
    assert [(t["health"], t["lastError"]) for t in targets] == [("up", "")]
    assert prometheus.query("ion_relay_up")[0]["value"][1] == "1"
    assert prometheus.query("ion_hanblue_up")[0]["value"][1] == "1"
    assert prometheus.api("label/device/values", **{"match[]": "ion_relay_up"}) == ["kitchen"]
    assert prometheus.api("label/device/values", **{"match[]": "ion_hanblue_up"}) == ["meter"]
    metadata = prometheus.api("metadata")
    # Units come only with OpenMetrics, which Prometheus asks for and the exporter serves.
    assert {"type": "gauge", "unit": "volts"} in [
        {"type": entry["type"], "unit": entry["unit"]} for entry in metadata["ion_relay_channel_voltage_volts"]]


def test_every_dashboard_query_runs(prometheus) -> None:
    dashboard = load()
    variables = [v["query"]["query"] for v in dashboard["templating"]["list"] if v["type"] == "query"]
    for expression in queries(dashboard):
        if expression in variables:  # Grafana's label_values(), which Prometheus answers with its label API
            continue
        for variable, value in GRAFANA.items():
            expression = expression.replace(variable, value)
        assert prometheus.query(expression), f"no result for {expression}"
