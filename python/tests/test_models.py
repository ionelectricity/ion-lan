"""Models and errors: behaviour the fixtures don't cover."""

from __future__ import annotations

import json
import pickle
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ion_lan import ChannelError, CommandTimeoutError, DeviceError, RelayReading, TimetableModeError, _decode
from ion_lan.models import EventCursor, RelayMode, RelayVariant, isoformat

READINGS = Path(__file__).resolve().parents[2] / "fixtures" / "relay-readings.json"


def a_reading() -> RelayReading:
    case = json.loads(READINGS.read_text(encoding="utf-8"))["cases"][0]
    return _decode.relay_reading(case["page"], RelayVariant(case["variant"]))


def test_channel_lookup() -> None:
    reading = a_reading()
    assert reading.channel(2).active_power == -1398
    for bad in (0, 5, True, "1", 1.0):
        with pytest.raises(ChannelError):
            reading.channel(bad)  # type: ignore[arg-type]
    assert issubclass(ChannelError, ValueError)


def test_error_messages_and_pickling() -> None:
    one, two = TimetableModeError([2]), TimetableModeError([1, 3])
    assert str(one).startswith("Channel 2 follows the timetable")
    assert str(two).startswith("Channels 1, 3 follow the timetable")
    copy = pickle.loads(pickle.dumps(two))
    assert copy.channels == (1, 3) and str(copy) == str(two)
    timeout = pickle.loads(pickle.dumps(CommandTimeoutError("late", [4])))
    assert timeout.channels == (4,) and str(timeout) == "late"


def test_enums_read_as_strings() -> None:
    assert RelayMode.MANUAL == "manual"
    assert str(RelayMode.MANUAL) == f"{RelayMode.MANUAL}" == "manual"
    assert RelayVariant("three_phase") is RelayVariant.THREE_PHASE


def test_times() -> None:
    moment = datetime(2026, 10, 30, 18, 5, 22, 765432, tzinfo=timezone.utc)
    assert isoformat(moment) == "2026-10-30T18:05:22.765Z"
    assert _decode.from_ms(1793383522765) == datetime(2026, 10, 30, 18, 5, 22, 765000, tzinfo=timezone.utc)
    with pytest.raises(DeviceError):
        _decode.from_ms(2**64)


def test_cursor_round_trip() -> None:
    cursor = EventCursor(system=130, power_quality=57)
    assert EventCursor(**json.loads(json.dumps(cursor._asdict()))) == cursor


def test_malformed_answers() -> None:
    with pytest.raises(DeviceError):
        _decode.relay_reading({"m_data": [{}, {}, {}]}, RelayVariant.FOUR_SINGLE_PHASE)
    with pytest.raises(DeviceError):
        _decode.relay_info({"deviceMode": "2F"}, {})
