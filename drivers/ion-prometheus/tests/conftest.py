"""Test fixtures: simulated devices from the ion-lan repository, and exporters to scrape.

The tests that need a device use the simulator of the ion-lan repository,
simulator/ion_sim.py. Inside that repository they find it on their own; elsewhere
(after the driver moved to a repository of its own) give its path:

    ION_LAN_SIMULATOR=../ion-lan/simulator/ion_sim.py python -m pytest
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from prometheus_client.parser import text_string_to_metric_families

from ion_prometheus.config import Config, HANblueConfig, RelayConfig
from ion_prometheus.exporter import Exporter

DRIVER = Path(__file__).resolve().parents[1]
_IN_ION_LAN = DRIVER.parents[1] / "simulator" / "ion_sim.py"
SIMULATOR = os.environ.get("ION_LAN_SIMULATOR") or (str(_IN_ION_LAN) if _IN_ION_LAN.is_file() else None)
FROZEN = "1000000"  # seconds between a simulated device's new readings: none during a test, so values compare


class Simulator:
    """A simulated device in a process of its own, on a free local port."""

    def __init__(self, *args: str) -> None:
        assert SIMULATOR
        self.process = subprocess.Popen(
            [sys.executable, SIMULATOR, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        assert self.process.stdout is not None
        line = self.process.stdout.readline()
        if not line:
            self.process.wait(timeout=5)
            raise RuntimeError(f"the simulator didn't start: {' '.join(args)}")
        self.port = int(json.loads(line)["port"])

    def control(self, **actions: Any) -> dict[str, Any]:
        """Change the simulated device through its test interface (see the simulator's control())."""
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/__sim/control", data=json.dumps(actions).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as answer:
            return json.loads(answer.read())

    def state(self) -> dict[str, Any]:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/__sim/state", timeout=5) as answer:
            return json.loads(answer.read())

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        if self.process.stdout is not None:
            self.process.stdout.close()


@pytest.fixture
def simulate() -> Iterator[Callable[..., Simulator]]:
    """simulate("relay", "--groups", "1,1,2,2") starts a simulated device; every one stops after the test."""
    if not SIMULATOR:
        pytest.skip("no simulator: set ION_LAN_SIMULATOR to simulator/ion_sim.py of the ion-lan repository")
    started: list[Simulator] = []

    def start(*args: str) -> Simulator:
        simulator = Simulator(*args)
        started.append(simulator)
        return simulator

    yield start
    for simulator in started:
        simulator.stop()


def free_port() -> int:
    """A local port that nothing listens on (unless something takes it meanwhile)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def relay_config(port: int, name: str = "kitchen", **options: Any) -> RelayConfig:
    """A [relay N] section for a simulated relay on `port`, over plain HTTP."""
    options.setdefault("https", False)
    return RelayConfig(section=f"relay {name}", name=name, address="127.0.0.1", port=port, **options)


def hanblue_config(port: int, name: str = "meter") -> HANblueConfig:
    return HANblueConfig(section=f"hanblue {name}", name=name, address="127.0.0.1", port=port)


def config(*devices: RelayConfig | HANblueConfig, interval: float = 0.2) -> Config:
    """A configuration for the tests: a free port, and devices polled every `interval` seconds
    (shorter than a configuration file allows, so the tests needn't wait)."""
    return Config(
        listen_address="127.0.0.1", port=0, relay_interval=interval, hanblue_interval=interval,
        relays=tuple(d for d in devices if isinstance(d, RelayConfig)),
        hanblues=tuple(d for d in devices if isinstance(d, HANblueConfig)),
    )


class Scrape:
    """The samples of one scrape of /metrics, parsed with prometheus_client's parser."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.families = list(text_string_to_metric_families(text))
        self.samples = [sample for family in self.families for sample in family.samples]

    def names(self) -> set[str]:
        """The names of every sample, as queries use them (counters with _total)."""
        return {sample.name for sample in self.samples}

    def series(self, name: str, **labels: str) -> list[dict[str, str]]:
        """The label sets of the samples named `name` that have `labels`."""
        return [s.labels for s in self.samples if s.name == name and labels.items() <= s.labels.items()]

    def get(self, name: str, **labels: str) -> float | None:
        """The value of the one sample named `name` with `labels`, or None when there is none."""
        found = [s.value for s in self.samples if s.name == name and labels.items() <= s.labels.items()]
        assert len(found) <= 1, f"{len(found)} samples of {name} with {labels}"
        return found[0] if found else None

    def value(self, name: str, **labels: str) -> float:
        value = self.get(name, **labels)
        assert value is not None, f"no sample of {name} with {labels}"
        return value

    def has(self, prefix: str) -> bool:
        """Whether any sample's name starts with `prefix`."""
        return any(sample.name.startswith(prefix) for sample in self.samples)


class Running:
    """An exporter running in a thread of its own, on a free local port."""

    def __init__(self, exporter_config: Config) -> None:
        self.exporter = Exporter(exporter_config)
        self.exporter.listen()
        self.thread = threading.Thread(target=asyncio.run, args=(self.exporter.run(),), daemon=True)
        self.thread.start()
        assert self.exporter.started.wait(5), "the exporter didn't start"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.exporter.port}/metrics"

    def get(self, accept: str | None = None) -> tuple[str, str]:
        """The body and the content type of a GET of /metrics."""
        request = urllib.request.Request(self.url, headers={"Accept": accept} if accept else {})
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.read().decode(), answer.headers.get("Content-Type", "")

    def scrape(self) -> Scrape:
        return Scrape(self.get()[0])

    def scrape_until(self, condition: Callable[[Scrape], bool], timeout: float = 10.0) -> Scrape:
        """Scrape until `condition` holds for a scrape, and return that scrape."""
        deadline = time.monotonic() + timeout
        while True:
            scrape = self.scrape()
            if condition(scrape):
                return scrape
            if time.monotonic() > deadline:
                status = [s.labels for s in scrape.samples if s.name.endswith("_status") and s.value == 1]
                raise AssertionError(f"not within {timeout:g} s; statuses: {status}")
            time.sleep(0.05)

    def stop(self) -> None:
        self.exporter.stop()
        self.thread.join(timeout=10)
        assert not self.thread.is_alive(), "the exporter didn't stop"


@pytest.fixture
def export() -> Iterator[Callable[..., Running]]:
    """export(config(...)) starts an exporter; every one stops after the test."""
    started: list[Running] = []

    def start(exporter_config: Config) -> Running:
        running = Running(exporter_config)
        started.append(running)
        return running

    yield start
    for running in started:
        running.stop()


def status(scrape: Scrape, kind: str, device: str) -> str | None:
    """The status of `device` ("ok", "stale", "connection", ...), from ion_<kind>_status."""
    current = [labels["status"] for labels in scrape.series(f"ion_{kind}_status", device=device)
               if scrape.value(f"ion_{kind}_status", **labels) == 1]
    assert len(current) <= 1, current
    return current[0] if current else None
