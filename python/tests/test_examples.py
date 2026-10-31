"""The programs in examples/ run against the simulator, so they keep working as the library changes."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

import pytest

import ion_lan.relay

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
Simulate = Callable[..., Any]


def example(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def quick_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorter pauses than a real relay needs, so the switching example runs in well under a second."""
    monkeypatch.setattr(ion_lan.relay, "MODE_CHANGE_GAP", 0.1)
    monkeypatch.setattr(ion_lan.relay, "_CONFIRM_INTERVAL", 0.05)


def address(server: Any) -> str:
    return f"127.0.0.1:{server.port}"


def test_read_relay(simulate: Simulate, capsys: pytest.CaptureFixture[str]) -> None:
    server = simulate(ion_sim.RelayDevice(variant="three_phase"))
    assert example("read_relay").main([address(server)]) == 0
    out = capsys.readouterr().out
    assert "Relay SIM00001 (three_phase, firmware 1.4.2)" in out
    assert out.count(" on ") == 4 and "Neutral current" in out


def test_switch_channel(simulate: Simulate, quick_relay: None, capsys: pytest.CaptureFixture[str]) -> None:
    server = simulate(ion_sim.RelayDevice(apply_delay=0.05, refresh=0.05))
    assert example("switch_channel").main([address(server), "3", "on", "--back-to-timetable"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Channel 3 is on.",
        "Channel 3 follows its timetable again.",
    ]
    assert server.device.state()["modes"] == [0, 0, 0, 0]


def test_log_events_resumes(simulate: Simulate, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    server = simulate(ion_sim.RelayDevice())
    cursor = tmp_path / "cursor.json"
    log_events = example("log_events")
    assert log_events.main([address(server), "--from-oldest", "--count", "1", "--cursor", str(cursor)]) == 0
    assert "power up" in capsys.readouterr().out
    assert json.loads(cursor.read_text()) == {"system": 1, "power_quality": 0}
    assert log_events.main([address(server), "--count", "1", "--cursor", str(cursor)]) == 0  # resumes
    assert "clock synchronized" in capsys.readouterr().out


def test_watch_hanblue(simulate: Simulate, capsys: pytest.CaptureFixture[str]) -> None:
    server = simulate(ion_sim.HANblueDevice(phases=3))
    assert example("watch_hanblue").main([address(server), "--count", "1"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "The HANblue reads the meter every 60 s."
    assert " W  imported " in lines[1] and "L3 " in lines[1]


def test_errors_are_reported_not_raised(capsys: pytest.CaptureFixture[str]) -> None:
    assert example("read_relay").main(["127.0.0.1:1"]) == 1
    assert capsys.readouterr().out.startswith("Error: ")
