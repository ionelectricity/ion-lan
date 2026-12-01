"""Fixtures: an asyncio backend for anyio's pytest plugin, and simulated devices (see helpers.py)."""

from __future__ import annotations

from typing import Callable, Iterator, List

import pytest
from helpers import Simulator


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"  # pymodbus runs on asyncio only


@pytest.fixture
def simulate() -> Iterator[Callable[..., Simulator]]:
    """simulate("relay", "--groups", "1,1,2,2") starts a simulator; each stops after the test."""
    started: List[Simulator] = []

    def start(device: str = "relay", *options: str) -> Simulator:
        if device == "relay":
            options = ("--refresh", "0.2", "--apply-delay", "0.2", *options)
        simulator = Simulator(device, *options)
        started.append(simulator)
        return simulator

    yield start
    for simulator in started:
        simulator.stop()
