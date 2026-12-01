"""The README documents every metric the exporter has, and no other."""

from __future__ import annotations

import re

from conftest import DRIVER

from ion_prometheus.collector import METRICS
from ion_prometheus.pollers import ERRORS, HANbluePoller, RelayPoller

README = (DRIVER / "README.md").read_text(encoding="utf-8")


def test_every_metric_is_in_the_readme() -> None:
    documented = set(re.findall(r"`(ion_[a-z0-9_]*[a-z0-9])`", README))
    assert {spec.name for spec in METRICS} - documented == set()


def test_the_readme_names_no_other_metric() -> None:
    mentioned = set(re.findall(r"\bion_(?:relay|hanblue|exporter)_[a-z0-9_]*[a-z0-9]\b", README))
    assert mentioned - {spec.name for spec in METRICS} == set()


def test_every_status_is_in_the_readme() -> None:
    documented = set(re.findall(r"^\| `([a-z_]+)` \|", README, re.MULTILINE))
    assert {*RelayPoller.statuses, *HANbluePoller.statuses, *ERRORS} <= documented
