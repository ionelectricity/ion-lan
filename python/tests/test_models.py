"""Models and errors: behaviour the fixtures don't cover."""

from __future__ import annotations

import json
import pickle
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ion_lan import (
    ChannelError,
    CommandTimeoutError,
    DeviceBusyError,
    DeviceError,
    DeviceNotReadyError,
    GroupError,
    IonLanError,
    NotSupportedError,
    RelayLockedError,
    RelayModeError,
    RelayReading,
    _decode,
)
from ion_lan.models import EventCursor, RelayMode, isoformat

READINGS = Path(__file__).resolve().parents[2] / "fixtures" / "relay-readings.json"


def a_reading(number: int = 0) -> RelayReading:
    case = json.loads(READINGS.read_text(encoding="utf-8"))["cases"][number]
    groups = _decode.group_map(case["groups"])
    return _decode.relay_reading(case["page"], groups, case["relays"], case["modes"])


def test_channel_lookup() -> None:
    reading = a_reading()
    assert reading.channel(2).active_power == -1398
    for bad in (0, 5, True, "1", 1.0):
        with pytest.raises(ChannelError):
            reading.channel(bad)  # type: ignore[arg-type]
    assert issubclass(ChannelError, ValueError)


def test_group_lookup() -> None:
    reading = a_reading(1)  # channels 1 to 3 in group 1, channel 4 in group 2
    assert reading.group(1).channels == (1, 2, 3) and reading.group(2).channels == (4,)
    assert [c.group for c in reading.channels] == [1, 1, 1, 2]
    with pytest.raises(GroupError, match="Group 3 has no channels"):
        reading.group(3)
    for bad in (0, 5, True, "1"):
        with pytest.raises(GroupError, match="numbered 1 to 4"):
            reading.group(bad)  # type: ignore[arg-type]
    assert issubclass(GroupError, ValueError)


def test_group_properties() -> None:
    managed, tripped = a_reading(1).groups
    assert (managed.mode, managed.mode_cause, managed.locked, managed.switchable) == (
        RelayMode.MANAGED, "demandcontrol", False, False,
    )
    assert (tripped.mode, tripped.mode_cause, tripped.locked, tripped.on) == (
        RelayMode.FAULT, "overvoltage", True, False,
    )
    assert tripped.to_dict()["locked"] is True


def test_modes() -> None:
    assert RelayMode.COMMANDABLE == (RelayMode.SCHEDULE, RelayMode.MANUAL_OVERRIDE, RelayMode.MANAGED)
    assert RelayMode.MANUAL_OVERRIDE == "manual_override"
    assert str(RelayMode.MANAGED) == f"{RelayMode.MANAGED}" == "managed"
    assert len(RelayMode) == 8 and "COMMANDABLE" not in RelayMode.__members__
    assert _decode.parse_mode("managed_energycredit") == (RelayMode.MANAGED, "energycredit")
    assert _decode.parse_mode("fault") == (RelayMode.FAULT, None)
    assert _decode.parse_mode("fault_") == (RelayMode.UNKNOWN, None)
    assert _decode.parse_mode("unlock") == (RelayMode.UNKNOWN, None)  # the firmware's old name
    assert _decode.parse_mode(None) == (RelayMode.UNKNOWN, None)


def test_error_classes_and_pickling() -> None:
    assert issubclass(DeviceNotReadyError, DeviceBusyError)
    assert issubclass(RelayLockedError, RelayModeError) and issubclass(RelayModeError, IonLanError)
    assert issubclass(NotSupportedError, IonLanError)
    locked = pickle.loads(pickle.dumps(RelayLockedError("held", [2, 3])))
    assert type(locked) is RelayLockedError and locked.groups == (2, 3) and str(locked) == "held"
    timeout = pickle.loads(pickle.dumps(CommandTimeoutError("late", [4])))
    assert timeout.groups == (4,) and str(timeout) == "late"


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
    groups = (1, 2, 3, 4)
    with pytest.raises(DeviceError):
        _decode.relay_reading({"m_data": [{}, {}, {}, {}]}, groups, {"reported": {}}, {})
    with pytest.raises(DeviceError):
        _decode.relay_info([], {})
    with pytest.raises(DeviceError):
        _decode.relay_states({"reported": {"group_1": "on"}})
    with pytest.raises(DeviceError):
        _decode.group_map({"channel_1": "group_0", "channel_2": "group_1", "channel_3": "group_1"})


def test_regroup_detection() -> None:
    groups = (1, 1, 2, 2)
    relays = {"desired": {"group_1": None, "group_2": None}, "reported": {"group_1": True, "group_2": False}}
    schedule = {"reported": "schedule", "desired": None}
    modes = {"group_1": schedule, "group_2": schedule}
    assert _decode.answers_agree(groups, relays, modes)
    assert not _decode.answers_agree((1, 2, 3, 4), relays, modes)
    assert not _decode.answers_agree(groups, relays, {"group_1": modes["group_1"]})
