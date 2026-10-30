"""Shared test fixtures: simulated devices and throwaway certificates.

The simulator lives in the repository's simulator/ folder. Tests that need it
are skipped when it's missing (for example when testing an sdist).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional

import pytest

SIMULATOR = Path(__file__).resolve().parents[2] / "simulator"
if SIMULATOR.is_dir():
    sys.path.insert(0, str(SIMULATOR))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with ca.pem, server.pem/.key, client.pem/.key and stranger.pem/.key."""
    make_certs = pytest.importorskip("make_certs", reason="needs the repository's simulator/ folder")
    return make_certs.make_certs(tmp_path_factory.mktemp("certs"))


@pytest.fixture
def simulate(request: pytest.FixtureRequest) -> Iterator[Callable[..., Any]]:
    """Start simulated devices: simulate(device=None, tls=False, mtls=False, tls13=False)
    returns a running server; its .port and .device are what tests use. HTTPS is TLS 1.2
    only, like the devices, unless tls13. The default device is a relay whose relays
    move 0.2 s after a command. Every server stops after the test."""
    ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")
    servers: List[Any] = []

    def start(
        device: Optional[Any] = None, *, tls: bool = False, mtls: bool = False, tls13: bool = False
    ) -> Any:
        context = None
        if tls or mtls:
            certs = request.getfixturevalue("certs")
            server_cert, server_key = str(certs / "server.pem"), str(certs / "server.key")
            client_ca = str(certs / "ca.pem") if mtls else None
            context = ion_sim.tls_context(server_cert, server_key, client_ca, tls13)
        if device is None:
            device = ion_sim.RelayDevice(apply_delay=0.2)
        server = ion_sim.SimServer(device, tls=context).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()
