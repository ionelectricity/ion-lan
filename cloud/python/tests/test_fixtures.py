"""Decoding the shared cases in cloud/fixtures/api-*.json.

The JavaScript package decodes the same cases, so the two packages agree on
every field, unit and edge case.
"""

from __future__ import annotations

import json
import math
from typing import Any, List

import pytest

from ion_cloud import decode_meter_reading, decode_relay_events, decode_relay_groups, decode_relay_reading
from ion_cloud._decode import parse_time

from .conftest import FIXTURES

if not (FIXTURES / "api-relay-telemetry.json").is_file():
    pytest.skip("These tests need the repository's cloud/fixtures folder.", allow_module_level=True)


def cases(name: str) -> List[Any]:
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return [pytest.param(case, id=case["name"]) for case in data["cases"]]


def assert_same(actual: Any, expected: Any, path: str = "result") -> None:
    """A to_dict() result against a fixture: the same keys, the same values, numbers within 1e-9."""
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: expected an object, got {actual!r}"
        extra, missing = sorted(actual.keys() - expected.keys()), sorted(expected.keys() - actual.keys())
        assert not extra and not missing, f"{path}: unexpected keys {extra}, missing keys {missing}"
        for key, value in expected.items():
            assert_same(actual[key], value, f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: expected a list, got {actual!r}"
        assert len(actual) == len(expected), f"{path}: {len(actual)} items, expected {len(expected)}"
        for i, (a, e) in enumerate(zip(actual, expected)):
            assert_same(a, e, f"{path}[{i}]")
    elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
        assert isinstance(actual, (int, float)) and not isinstance(actual, bool), f"{path}: {actual!r}"
        assert math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9), (
            f"{path}: {actual!r}, expected {expected}"
        )
    else:
        assert actual == expected and type(actual) is type(expected), (
            f"{path}: {actual!r}, expected {expected!r}"
        )


def item_of(case: Any) -> Any:
    if "source" not in case:
        return case["item"]
    import fake_cloud  # cloud/simulator, on the path from conftest

    row = json.loads((FIXTURES / case["source"]).read_text(encoding="utf-8"))
    return fake_cloud.api_item({**row, "id": case["id"]}, "hanbreaker", "events")


@pytest.mark.parametrize("case", cases("api-relay-telemetry.json"))
def test_relay_telemetry(case: Any) -> None:
    assert_same(decode_relay_reading(case["item"]).to_dict(), case["expected"])


@pytest.mark.parametrize("case", cases("api-hanblue-telemetry.json"))
def test_hanblue_telemetry(case: Any) -> None:
    assert_same(decode_meter_reading(case["item"]).to_dict(), case["expected"])


@pytest.mark.parametrize("case", cases("api-relay-events.json"))
def test_relay_events(case: Any) -> None:
    if "source" in case:
        pytest.importorskip("fake_cloud", reason="needs the repository's cloud/simulator folder")
    assert_same([event.to_dict() for event in decode_relay_events(item_of(case))], case["expected"])


@pytest.mark.parametrize("case", cases("api-relay-groups.json"))
def test_relay_groups(case: Any) -> None:
    assert_same(decode_relay_groups(case["reported"], "HB4-59D9D8").to_dict(), case["expected"])


def test_source_fixtures_are_the_firmware_examples() -> None:
    """The event fixtures stay as copied from the firmware's documentation."""
    pqi = json.loads((FIXTURES / "cloud-hanbreaker-event-pqi.json").read_text(encoding="utf-8"))
    assert pqi["time"] == 1719000000 and len(pqi["channel_1"]) == 2


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2024-06-21T20:00:00+00:00", "2024-06-21T20:00:00.000Z"),  # what API v4 writes
        ("2024-06-21T20:00:00.123000+00:00", "2024-06-21T20:00:00.123Z"),
        ("2024-06-21T20:00:00.1239+00:00", "2024-06-21T20:00:00.123Z"),  # cut to the millisecond
        ("2024-06-21T22:00:00+02:00", "2024-06-21T20:00:00.000Z"),
        ("2024-06-21T20:00:00Z", "2024-06-21T20:00:00.000Z"),
        ("2024-06-21T20:00:00", "2024-06-21T20:00:00.000Z"),  # no zone: UTC, as API v4 means it
        (1719000000, "2024-06-21T20:00:00.000Z"),  # Unix seconds
        (1719000000123, "2024-06-21T20:00:00.123Z"),  # above 2e10: milliseconds
        (1719000000.0005, "2024-06-21T20:00:00.001Z"),  # rounded half up
    ],
)
def test_times(text: Any, expected: str) -> None:
    from ion_cloud.models import isoformat

    parsed = parse_time(text)
    assert parsed is not None and isoformat(parsed) == expected


@pytest.mark.parametrize("value", ["", "yesterday", "2024-13-01T00:00:00Z", None, True, [1]])
def test_not_times(value: Any) -> None:
    assert parse_time(value) is None
