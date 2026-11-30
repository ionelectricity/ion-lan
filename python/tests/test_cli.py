"""python -m ion_lan against the simulator."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, Callable

import pytest

import ion_lan.relay
from ion_lan.cli import main

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")

Simulate = Callable[..., Any]


@pytest.fixture(autouse=True)
def quick_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorter pauses than a real relay needs."""
    monkeypatch.setattr(ion_lan.relay, "MODE_CHANGE_GAP", 0.1)
    monkeypatch.setattr(ion_lan.relay, "_CONFIRM_INTERVAL", 0.05)


def relay(simulate: Simulate, **options: Any) -> str:
    server = simulate(ion_sim.RelayDevice(**{"refresh": 0.1, "apply_delay": 0.05, **options}))
    return f"127.0.0.1:{server.port}"


def test_info_and_read(simulate: Simulate, capsys: pytest.CaptureFixture[str]) -> None:
    address = relay(simulate, groups=[1, 1, 2, 2])
    assert main(["info", address, "--http"]) == 0
    out = capsys.readouterr().out
    assert "serial number: SIM00001" in out and "controller version: 1.4.2" in out
    assert "interfaces: ethernet, wifi" in out
    assert main(["read", address]) == 0
    out = capsys.readouterr().out
    assert "Group 1: channels 1, 2, on, schedule" in out and "Group 2: channels 3, 4, off, schedule" in out
    assert "Channel 3 (group 2): off" in out
    assert main(["read", address, "--json"]) == 0
    reading = json.loads(capsys.readouterr().out)
    assert [g["channels"] for g in reading["groups"]] == [[1, 2], [3, 4]]


def test_mode_and_switch(simulate: Simulate, capsys: pytest.CaptureFixture[str]) -> None:
    address = relay(simulate)
    assert main(["switch", address, "off", "2"]) == 1  # group 2 follows its schedule
    assert "set_mode(RelayMode.MANUAL_OVERRIDE, 2)" in capsys.readouterr().err
    assert main(["mode", address, "manual_override", "2"]) == 0
    assert "Group 2: channel 2, on, manual_override" in capsys.readouterr().out
    assert main(["switch", address, "off", "2", "--json"]) == 0
    groups = json.loads(capsys.readouterr().out)["groups"]
    assert groups[1]["on"] is False and groups[0]["on"] is True
    assert main(["switch", address, "on", "7"]) == 1
    assert "no group 7" in capsys.readouterr().err


def test_watch_and_the_hanblue(simulate: Simulate, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["watch", relay(simulate), "--count", "1"]) == 0
    assert capsys.readouterr().out.count("Group ") == 4
    server = simulate(ion_sim.HANblueDevice(phases=3))
    address = f"127.0.0.1:{server.port}"
    assert main(["read", address, "--hanblue"]) == 0
    out = capsys.readouterr().out
    assert " W, " in out and "L3: " in out
    assert main(["info", address, "--hanblue", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["device_id"] == "sim-hanblue-0001"


def test_errors_and_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["read", "127.0.0.1:1", "--http"]) == 1
    assert capsys.readouterr().err.startswith("Error: ")
    assert main(["switch", "127.0.0.1:1", "sideways"]) == 2
    assert main(["mode", "127.0.0.1:1", "timetable"]) == 2  # the relay only reports it
    assert main(["watch", "127.0.0.1:1", "--count", "0"]) == 2
    command = [sys.executable, "-m", "ion_lan", "--help"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "switch" in done.stdout
