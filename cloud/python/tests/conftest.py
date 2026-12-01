"""Shared test fixtures: the fake cloud (cloud/simulator/fake_cloud.py) and clients of it.

Tests that need the fake are skipped when the simulator folder is missing (for
example when testing an sdist).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx
import pytest

from ion_cloud import IonCloud, StaticToken

CLOUD = Path(__file__).resolve().parents[2]
SIMULATOR = CLOUD / "simulator"
FIXTURES = CLOUD / "fixtures"
if SIMULATOR.is_dir():
    sys.path.insert(0, str(SIMULATOR))

RELAY = "HB4-59D9D8"  # user-1's relay in the fake
OTHER_RELAY = "HB4-000002"  # user-2's relay
UNASSIGNED_RELAY = "HB4-000003"  # in no site
CENTRAL = "A0B1C2D3E4F5"  # user-1's HANblue Central
TOKEN = "token-user-1"  # a token the fake always accepts for user-1


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def fake() -> Iterator[Any]:
    """The fake cloud on a free local port, with its default data. Its simulated relay
    acts on commands 0.05 s after they arrive."""
    fake_cloud = pytest.importorskip("fake_cloud", reason="needs the repository's cloud/simulator folder")
    server = fake_cloud.FakeCloud(apply_delay=0.05).start()
    yield server
    server.stop()


@pytest.fixture
def cloud(fake: Any) -> Iterator[IonCloud]:
    client = IonCloud(StaticToken(TOKEN), base_url=fake.base_url)
    client._poll_interval = 0.02
    yield client
    client.close()


def browser(tamper: Callable[[str], str] = lambda location: location) -> Callable[[str], None]:
    """A stand-in for the user's browser: it opens the sign-in page, which the fake answers
    with a redirect at once, and follows the redirect to the program's local server."""

    def open_page(url: str) -> None:
        page = httpx.get(url, follow_redirects=False)
        assert page.status_code == 302, page.text
        httpx.get(tamper(page.headers["location"]))

    return open_page


def api_requests(fake: Any, method: str = "") -> list:
    return [r for r in fake.requests() if not method or r["method"] == method]
