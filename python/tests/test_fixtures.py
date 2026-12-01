"""Decoding the shared fixtures in the repository's fixtures/ folder.

The JavaScript package decodes the same cases, so the two packages agree on
every field, unit and edge case.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, List

import pytest

from ion_lan import _decode, errors

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"

if not FIXTURES.is_dir():
    pytest.skip("These tests need the repository's fixtures/ folder.", allow_module_level=True)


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
    elif isinstance(expected, bool) or expected is None:
        assert actual is expected, f"{path}: {actual!r}, expected {expected!r}"
    elif isinstance(expected, (int, float)):
        number = isinstance(actual, (int, float)) and not isinstance(actual, bool)
        close = number and math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9)
        assert close, f"{path}: {actual!r}, expected {expected!r}"
    else:
        assert actual == expected, f"{path}: {actual!r}, expected {expected!r}"


@pytest.mark.parametrize("case", cases("relay-info.json"))
def test_relay_info(case: Any) -> None:
    info = _decode.relay_info(case["device_info"], case["page_info"])
    assert_same(info.to_dict(), case["expected"])


def decode_reading(case: Any) -> Any:
    groups = _decode.group_map(case["groups"])
    return _decode.relay_reading(case["page"], groups, case["relays"], case["modes"])


@pytest.mark.parametrize("case", cases("relay-readings.json"))
def test_relay_reading(case: Any) -> None:
    if "expected_error" in case:
        with pytest.raises(errors.IonLanError) as raised:
            decode_reading(case)
        assert type(raised.value).__name__ == case["expected_error"]
        return
    reading = decode_reading(case)
    assert_same(reading.to_dict(), case["expected"])
    groups = _decode.relay_groups(_decode.group_map(case["groups"]), case["relays"], case["modes"])
    assert [g.to_dict() for g in groups] == [g.to_dict() for g in reading.groups]


@pytest.mark.parametrize("case", cases("relay-harmonics.json"))
def test_relay_harmonics(case: Any) -> None:
    if "expected_error" in case:
        with pytest.raises(errors.IonLanError) as raised:
            _decode.relay_harmonics(case["page"])
        assert type(raised.value).__name__ == case["expected_error"]
        return
    assert_same(_decode.relay_harmonics(case["page"]).to_dict(), case["expected"])


@pytest.mark.parametrize("case", cases("relay-events.json"))
def test_relay_event(case: Any) -> None:
    event = _decode.relay_event(case["log"], case["record"])
    assert_same(event.to_dict(), case["expected"])


@pytest.mark.parametrize("case", cases("relay-errors.json"))
def test_answer(case: Any) -> None:
    body = case["body"].encode()
    if case["error"] is None:
        assert _decode.parse_answer(case["status"], body) == json.loads(body)
        return
    with pytest.raises(errors.IonLanError) as raised:
        _decode.parse_answer(case["status"], body)
    assert type(raised.value).__name__ == case["error"]


@pytest.mark.parametrize("case", cases("hanblue-readings.json"))
def test_meter_reading(case: Any) -> None:
    if "expected_error" in case:
        with pytest.raises(errors.IonLanError) as raised:
            _decode.meter_reading(case["snapshot"])
        assert type(raised.value).__name__ == case["expected_error"]
        return
    assert_same(_decode.meter_reading(case["snapshot"]).to_dict(), case["expected"])


@pytest.mark.parametrize("case", cases("hanblue-info.json"))
def test_hanblue_info(case: Any) -> None:
    assert_same(_decode.hanblue_info(case["cloud_status"]).to_dict(), case["expected"])
