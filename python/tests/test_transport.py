"""The transport against the simulator: HTTP, HTTPS, mTLS, passcodes, retries and failures."""

from __future__ import annotations

import asyncio
import errno
import socket
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from ion_lan import AuthenticationError, DeviceBusyError, DeviceConnectionError, IonLanError, TLSError
from ion_lan._transport import Transport, _classify, split_address

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")

INFO = ("GET", "/api/deviceInfo")
PAGE_INFO = ("POST", "/api/readInfo", {"page": "pageInfo"})
HOST = "127.0.0.1"
Simulate = Callable[..., Any]


def free_port() -> int:
    """A local port nothing listens on."""
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


@pytest.mark.anyio
async def test_plain_http(simulate: Simulate) -> None:
    server = simulate()
    async with Transport(HOST, port=server.port, https=False) as transport:
        assert (await transport.request(*INFO))["fwVersion"] == "2.3.0"
        assert transport.url == f"http://{HOST}:{server.port}"


@pytest.mark.anyio
async def test_finds_plain_http(simulate: Simulate) -> None:
    server = simulate()
    async with Transport(HOST, port=server.port) as transport:
        assert transport.scheme is None
        assert "serial_number" in await transport.request(*PAGE_INFO)
        assert (transport.scheme, transport.port) == ("http", server.port)


@pytest.mark.anyio
async def test_finds_https(simulate: Simulate, certs: Path) -> None:
    server = simulate(tls=True)
    async with Transport(HOST, port=server.port, ca_cert=certs / "ca.pem") as transport:
        assert (await transport.request(*INFO))["authEnabled"] is False
        assert transport.scheme == "https"
    pem = (certs / "ca.pem").read_text()  # the CA given as text works too
    async with Transport(f"https://{HOST}:{server.port}", ca_cert=pem) as transport:
        assert "serial_number" in await transport.request(*PAGE_INFO)


@pytest.mark.anyio
async def test_untrusted_certificate_is_an_error_not_a_fallback(simulate: Simulate) -> None:
    server = simulate(tls=True)
    for https in (None, True):
        async with Transport(HOST, port=server.port, https=https) as transport:
            with pytest.raises(TLSError, match="ca_cert="):
                await transport.request(*INFO)
            assert transport.scheme != "http"


@pytest.mark.anyio
async def test_verification_can_be_turned_off(simulate: Simulate) -> None:
    server = simulate(tls=True)
    async with Transport(HOST, port=server.port, verify=False) as transport:
        assert (await transport.request(*INFO))["fwVersion"] == "2.3.0"


@pytest.mark.anyio
async def test_https_required_but_the_device_serves_http(simulate: Simulate) -> None:
    server = simulate()
    async with Transport(HOST, port=server.port, https=True) as transport:
        with pytest.raises(TLSError, match="doesn't use HTTPS"):
            await transport.request(*INFO)


@pytest.mark.anyio
async def test_client_certificate(simulate: Simulate, certs: Path) -> None:
    server = simulate(mtls=True)
    ca, cert, key = certs / "ca.pem", certs / "client.pem", certs / "client.key"
    async with Transport(HOST, port=server.port, ca_cert=ca, client_cert=cert, client_key=key) as transport:
        assert "serial_number" in await transport.request(*PAGE_INFO)
    pem = {"client_cert": cert.read_text(), "client_key": key.read_bytes()}  # as text and as bytes
    async with Transport(HOST, port=server.port, https=True, ca_cert=ca, **pem) as transport:
        assert "serial_number" in await transport.request(*PAGE_INFO)


@pytest.mark.anyio
async def test_client_certificate_missing_or_refused(simulate: Simulate, certs: Path) -> None:
    server = simulate(mtls=True)
    ca = certs / "ca.pem"
    async with Transport(HOST, port=server.port, ca_cert=ca) as transport:
        with pytest.raises(AuthenticationError, match="client certificate"):
            await transport.request(*INFO)
    stranger = {"client_cert": certs / "stranger.pem", "client_key": certs / "stranger.key"}
    async with Transport(HOST, port=server.port, ca_cert=ca, **stranger) as transport:
        with pytest.raises(AuthenticationError, match="refused the client certificate"):
            await transport.request(*INFO)


@pytest.mark.anyio
async def test_client_certificate_missing_with_tls13(simulate: Simulate, certs: Path) -> None:
    server = simulate(mtls=True, tls13=True)  # refuses after the handshake, often by just closing
    async with Transport(HOST, port=server.port, ca_cert=certs / "ca.pem") as transport:
        with pytest.raises(IonLanError, match="client_cert="):
            await transport.request(*INFO)


def test_bad_certificate_settings(certs: Path, tmp_path: Path) -> None:
    with pytest.raises(TLSError, match="CA certificate"):
        Transport(HOST, ca_cert=tmp_path / "missing.pem")
    with pytest.raises(TLSError, match="client certificate"):
        Transport(HOST, client_cert=certs / "client.pem", client_key=certs / "stranger.key")
    with pytest.raises(ValueError):
        Transport(HOST, ca_cert=certs / "ca.pem", verify=False)
    with pytest.raises(ValueError):
        Transport(HOST, client_key=certs / "client.key")


@pytest.mark.anyio
async def test_passcode(simulate: Simulate) -> None:
    server = simulate(ion_sim.RelayDevice(passcode="01234567"))
    for passcode, message in ((None, "requires a passcode"), ("76543210", "refused the passcode")):
        async with Transport(HOST, port=server.port, https=False, passcode=passcode) as transport:
            assert (await transport.request(*INFO))["authEnabled"] is True  # this route stays open
            with pytest.raises(AuthenticationError, match=message):
                await transport.request(*PAGE_INFO)
    async with Transport(HOST, port=server.port, https=False, passcode="01234567") as transport:
        assert "serial_number" in await transport.request(*PAGE_INFO)


@pytest.mark.anyio
async def test_busy_device_is_asked_again(simulate: Simulate) -> None:
    server = simulate()
    async with Transport(HOST, port=server.port, https=False, busy_delay=0.01) as transport:
        server.device.control({"busy": 3})
        assert "serial_number" in await transport.request(*PAGE_INFO)
        server.device.control({"busy": 10})
        with pytest.raises(DeviceBusyError, match="after 4 tries"):
            await transport.request(*PAGE_INFO)


@pytest.mark.anyio
async def test_dropped_connection_is_retried_once(simulate: Simulate) -> None:
    server = simulate()
    async with Transport(HOST, port=server.port) as transport:  # also while it looks for HTTPS
        server.device.control({"drop": 1})
        assert "serial_number" in await transport.request(*PAGE_INFO)
        server.device.control({"drop": 2})
        with pytest.raises(DeviceConnectionError, match="closed the connection"):
            await transport.request(*PAGE_INFO)
        assert "serial_number" in await transport.request(*PAGE_INFO)


@pytest.mark.anyio
async def test_refused_connections(simulate: Simulate) -> None:
    async with Transport(HOST, port=free_port(), https=False) as transport:
        with pytest.raises(DeviceConnectionError, match="refused the connection"):
            await transport.request(*INFO)
    async with Transport(HOST) as transport:
        transport._tls_port, transport._plain_port = free_port(), free_port()
        with pytest.raises(DeviceConnectionError, match=r"\(HTTPS\) and port \d+ \(HTTP\)"):
            await transport.request(*INFO)


@pytest.mark.anyio
async def test_falls_back_from_https_on_443_to_http_on_80(simulate: Simulate) -> None:
    server = simulate()
    async with Transport(HOST) as transport:
        transport._tls_port, transport._plain_port = free_port(), server.port  # stand-ins for 443 and 80
        assert "serial_number" in await transport.request(*PAGE_INFO)
        assert (transport.scheme, transport.port) == ("http", server.port)


@pytest.mark.anyio
async def test_timeout(simulate: Simulate) -> None:
    server = simulate()
    server.device.control({"delay": 0.6})
    async with Transport(HOST, port=server.port, https=False, timeout=0.2) as transport:
        with pytest.raises(DeviceConnectionError, match=r"didn't answer within 0\.2 s"):
            await transport.request(*INFO)


@pytest.mark.anyio
async def test_one_request_at_a_time(simulate: Simulate) -> None:
    server = simulate()
    server.device.control({"delay": 0.03})
    async with Transport(HOST, port=server.port, https=False) as transport:
        answers = await asyncio.gather(*(transport.request(*PAGE_INFO) for _ in range(6)))
    assert all("serial_number" in a for a in answers)
    assert server.device.max_in_flight == 1


def test_works_across_event_loops(simulate: Simulate) -> None:
    server = simulate()
    transport = Transport(HOST, port=server.port, https=False)
    for _ in range(2):  # asyncio.run() makes a new event loop each time
        assert asyncio.run(transport.request(*INFO))["fwVersion"] == "2.3.0"
    asyncio.run(transport.aclose())


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("192.168.1.50", (None, "192.168.1.50", None)),
        ("192.168.1.50:8080", (None, "192.168.1.50", 8080)),
        ("https://10.0.0.2", ("https", "10.0.0.2", None)),
        ("HTTP://device.local:81/", ("http", "device.local", 81)),
        ("[fe80::1]:443", (None, "fe80::1", 443)),
        ("fe80::1", (None, "fe80::1", None)),
        ("  10.0.0.3  ", (None, "10.0.0.3", None)),
    ],
)
def test_split_address(address: str, expected: Any) -> None:
    assert split_address(address) == expected


@pytest.mark.parametrize(
    "address", ["", "10.0.0.2:0", "10.0.0.2:http", "http://10.0.0.2/api", "[fe80::1", "[fe80::1]x", ":80"]
)
def test_bad_address(address: str) -> None:
    with pytest.raises(ValueError):
        split_address(address)


def test_settings_that_disagree() -> None:
    with pytest.raises(ValueError):
        Transport("https://10.0.0.2", https=False)
    with pytest.raises(ValueError):
        Transport("10.0.0.2:80", port=81)
    with pytest.raises(TypeError, match="leading zeros"):
        Transport("10.0.0.2", passcode=1234567)  # type: ignore[arg-type]
    assert Transport("https://10.0.0.2").url == "https://10.0.0.2:443"
    assert Transport("10.0.0.2", https=False).url == "http://10.0.0.2:80"
    assert Transport("fe80::1", port=8443).url == "[fe80::1]:8443"


class _Group(Exception):
    """Stands in for an ExceptionGroup, which Python 3.9 and 3.10 don't have."""

    def __init__(self, *members: BaseException) -> None:
        super().__init__("multiple connection attempts failed")
        self.exceptions = members


def _raised(outer: Exception, inner: BaseException) -> Exception:
    """outer, raised from inner, as httpx and anyio chain them."""
    try:
        try:
            raise inner
        except BaseException as exc:
            raise outer from exc
    except Exception as exc:
        return exc
    raise AssertionError("unreachable")


_REFUSED_TWICE = (ConnectionRefusedError(), ConnectionRefusedError())  # IPv6 and IPv4, as anyio groups them


@pytest.mark.parametrize(
    ("inner", "kind"),
    [
        (socket.gaierror(8, "nodename nor servname provided"), "dns"),
        (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "refused"),
        (OSError(errno.EHOSTUNREACH, "no route to host"), "unreachable"),
        (ConnectionResetError(errno.ECONNRESET, "reset"), "closed"),
        (_raised(OSError("All connection attempts failed"), _Group(*_REFUSED_TWICE)), "refused"),
    ],
)
def test_classify(inner: BaseException, kind: str) -> None:
    assert _classify(_raised(httpx.ConnectError("failed"), inner)) == kind


def test_classify_httpx_errors() -> None:
    assert _classify(httpx.ConnectTimeout("slow")) == "connect_timeout"
    assert _classify(httpx.ReadTimeout("slow")) == "timeout"
    assert _classify(httpx.RemoteProtocolError("Server disconnected without sending a response.")) == "closed"
    assert _classify(ValueError("something else")) == "other"
