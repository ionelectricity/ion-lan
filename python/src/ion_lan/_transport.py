"""HTTP or HTTPS to one device.

The transport finds out whether the device uses HTTPS, sets up TLS (a CA for
the device's certificate, a client certificate for mTLS), adds the passcode,
sends one request at a time, retries when the device is busy or drops a
connection, and turns every failure into one of ion_lan's errors.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import socket
import ssl
import tempfile
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

import httpx

from . import _decode
from ._version import __version__
from .errors import (
    AuthenticationError,
    DeviceBusyError,
    DeviceConnectionError,
    DeviceNotReadyError,
    IonLanError,
    TLSError,
)

CertSource = Union[str, bytes, "os.PathLike[str]"]
"""A certificate or key: the path of a PEM file, or the PEM text itself."""

DEFAULT_TIMEOUT = 10.0  # seconds for each request
KEEPALIVE = 4.0  # seconds an idle connection is kept; the devices close theirs after about 5
# One connection per device: the relay's HTTPS server takes only two clients at a time.
_LIMITS = httpx.Limits(max_connections=1, max_keepalive_connections=1, keepalive_expiry=KEEPALIVE)

# OpenSSL's reasons when the other side doesn't speak TLS at all. OpenSSL 3.5 gives no
# reason code for an HTTP answer to a TLS hello, only the message "record layer failure".
_NOT_TLS = {"WRONG_VERSION_NUMBER", "HTTP_REQUEST", "UNKNOWN_PROTOCOL", "PACKET_LENGTH_TOO_LONG"}
_NOT_TLS_TEXT = ("wrong version number", "record layer failure", "http request", "unknown protocol")
# The device wants a client certificate and got none.
_CERT_REQUIRED = {"TLSV13_ALERT_CERTIFICATE_REQUIRED", "SSLV3_ALERT_NO_CERTIFICATE"}
# The device got a client certificate and refused it.
_CERT_REFUSED = {
    "TLSV1_ALERT_UNKNOWN_CA",
    "TLSV1_ALERT_ACCESS_DENIED",
    "SSLV3_ALERT_BAD_CERTIFICATE",
    "SSLV3_ALERT_CERTIFICATE_UNKNOWN",
    "SSLV3_ALERT_CERTIFICATE_EXPIRED",
    "SSLV3_ALERT_CERTIFICATE_REVOKED",
    "SSLV3_ALERT_UNSUPPORTED_CERTIFICATE",
}
_UNREACHABLE = {
    getattr(errno, name)
    for name in ("EHOSTUNREACH", "ENETUNREACH", "EHOSTDOWN", "ENETDOWN", "EADDRNOTAVAIL")
    if hasattr(errno, name)
}


def _port_number(text: str, address: str) -> int:
    if not text.isdigit() or not 0 < int(text) < 65536:
        raise ValueError(f"{address!r} has no valid port number.")
    return int(text)


def split_address(address: str) -> Tuple[Optional[str], str, Optional[int]]:
    """Split "host", "host:port", "[IPv6]:port" or "http(s)://host:port" into scheme, host and port.

    The scheme is "http" or "https", or None when the address doesn't say.
    """
    if not isinstance(address, str) or not address.strip():
        raise ValueError('Give the device\'s address as a string, for example "192.168.1.50".')
    text, scheme = address.strip(), None
    for name in ("https", "http"):
        if text.lower().startswith(name + "://"):
            scheme, text = name, text[len(name) + 3 :]
            break
    text = text.rstrip("/")
    if any(c in text for c in "/?#@"):
        raise ValueError(f"{address!r}: give only the device's address, without a path.")
    port: Optional[int] = None
    if text.startswith("["):  # [IPv6] or [IPv6]:port
        end = text.find("]")
        host, rest = text[1:end], text[end + 1 :]
        if end < 0 or (rest and not rest.startswith(":")):
            raise ValueError(f"{address!r} is not a valid address.")
        if rest:
            port = _port_number(rest[1:], address)
    elif text.count(":") == 1:  # host:port
        host, port_text = text.split(":")
        port = _port_number(port_text, address)
    else:  # a name, an IPv4 address, or an IPv6 address without brackets
        host = text
    if not host:
        raise ValueError(f"{address!r} has no host.")
    return scheme, host, port


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _is_pem_text(source: CertSource) -> bool:
    return isinstance(source, bytes) or (isinstance(source, str) and "-----BEGIN" in source)


@contextmanager
def _as_file(source: CertSource) -> Iterator[str]:
    """A file path for a certificate or key given as a path or as PEM text."""
    if not _is_pem_text(source):
        yield os.fspath(source)
        return
    data = source if isinstance(source, bytes) else str(source).encode("ascii")
    handle, path = tempfile.mkstemp(suffix=".pem")  # only this user can read it
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        yield path
    finally:
        os.unlink(path)


def _load_ca(context: ssl.SSLContext, ca_cert: CertSource) -> None:
    try:
        if _is_pem_text(ca_cert):
            pem = ca_cert.decode("ascii") if isinstance(ca_cert, bytes) else str(ca_cert)
            context.load_verify_locations(cadata=pem)
        else:
            context.load_verify_locations(cafile=os.fspath(ca_cert))
    except (OSError, ValueError) as exc:  # ssl.SSLError is an OSError
        raise TLSError(f"Can't load the CA certificate: {exc}") from exc


def _load_client_cert(context: ssl.SSLContext, cert: CertSource, key: Optional[CertSource]) -> None:
    try:
        with _as_file(cert) as cert_file:
            if key is None:  # the key is in the certificate's file
                context.load_cert_chain(cert_file)
            else:
                with _as_file(key) as key_file:
                    context.load_cert_chain(cert_file, key_file)
    except (OSError, ValueError) as exc:
        raise TLSError(f"Can't load the client certificate or its key: {exc}") from exc


def tls_context(
    ca_cert: Optional[CertSource] = None,
    verify: bool = True,
    client_cert: Optional[CertSource] = None,
    client_key: Optional[CertSource] = None,
) -> ssl.SSLContext:
    """TLS settings for a device: what to trust, and the client certificate for mTLS.

    With ca_cert, the device's certificate must be signed by that CA. Its host
    name isn't checked: devices are reached by IP address, and their
    certificates name a .local wildcard that no address matches.
    """
    if ca_cert is not None and not verify:
        raise ValueError("Pass ca_cert to check the device's certificate, or verify=False to skip the check.")
    if client_key is not None and client_cert is None:
        raise ValueError("client_key needs client_cert.")
    if ca_cert is None and verify:
        context = ssl.create_default_context()  # the certificate authorities this computer trusts
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        if ca_cert is None:
            context.verify_mode = ssl.CERT_NONE
        else:
            _load_ca(context, ca_cert)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if client_cert is not None:
        _load_client_cert(context, client_cert, client_key)
    return context


def _causes(exc: BaseException) -> Iterator[BaseException]:
    """The exception, then what caused it, and so on, including the members of exception groups."""
    queue: List[BaseException] = [exc]
    seen = set()
    while queue and len(seen) < 32:
        current = queue.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        members = getattr(current, "exceptions", None)
        if isinstance(members, (list, tuple)):
            queue.extend(m for m in members if isinstance(m, BaseException))
        # httpcore wraps the original error as its argument, and its connection pool then
        # re-raises with "from None", so the argument is the only link left to it.
        queue.extend(a for a in current.args if isinstance(a, BaseException))
        cause = current.__cause__
        if cause is None and not current.__suppress_context__:
            cause = current.__context__
        if cause is not None:
            queue.append(cause)


def _classify(exc: BaseException) -> str:
    """Why a request failed, in one word the transport acts on."""
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    for cause in _causes(exc):
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "untrusted"
        if isinstance(cause, ssl.SSLError):
            reason = cause.reason or ""
            if reason in _NOT_TLS or any(text in str(cause).lower() for text in _NOT_TLS_TEXT):
                return "not_tls"
            if reason in _CERT_REQUIRED:
                return "cert_required"
            if reason in _CERT_REFUSED:
                return "cert_refused"
            if isinstance(cause, (ssl.SSLEOFError, ssl.SSLZeroReturnError)) or "EOF" in reason:
                return "closed"
            return "tls"
        if isinstance(cause, socket.gaierror):
            return "dns"
        if isinstance(cause, ConnectionRefusedError):
            return "refused"
        if isinstance(cause, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return "closed"
        if isinstance(cause, OSError) and cause.errno in _UNREACHABLE:
            return "unreachable"
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)):
        return "closed"
    return "other"


def _detail(exc: BaseException) -> str:
    """The most telling part of an exception chain, for error messages."""
    for cause in _causes(exc):
        if isinstance(cause, ssl.SSLCertVerificationError) and cause.verify_message:
            return str(cause.verify_message)
        if isinstance(cause, ssl.SSLError) and cause.reason:
            return str(cause.reason).replace("_", " ").lower()
    return str(exc) or type(exc).__name__


class _Failure(Exception):
    """A failed attempt, before it becomes one of ion_lan's errors."""

    def __init__(self, cause: BaseException, scheme: str, port: int, timeout: float) -> None:
        super().__init__(str(cause))
        self.cause, self.scheme, self.port, self.timeout = cause, scheme, port, timeout
        self.kind = _classify(cause)
        # Failed while connecting or during the TLS handshake, so the request never reached the device.
        self.connecting = isinstance(cause, httpx.ConnectError)
        self.earlier: Optional[_Failure] = None  # the HTTPS attempt, when plain HTTP was tried after it

    @property
    def no_tls_server(self) -> bool:
        """True when nothing on the port speaks TLS, so plain HTTP is worth a try."""
        return self.kind in ("refused", "not_tls") or (self.kind == "closed" and self.connecting)


class Transport:
    """Requests to one device, one at a time, over HTTP or HTTPS.

    With https=None the first request finds out which: HTTPS on port 443 (or
    `port`) first, then plain HTTP on port 80 (or `port`) when nothing there
    speaks TLS. A device whose certificate isn't trusted is an error, never a
    reason to fall back to plain HTTP.
    """

    def __init__(
        self,
        host: str,
        *,
        port: Optional[int] = None,
        https: Optional[bool] = None,
        passcode: Optional[str] = None,
        ca_cert: Optional[CertSource] = None,
        verify: bool = True,
        client_cert: Optional[CertSource] = None,
        client_key: Optional[CertSource] = None,
        timeout: float = DEFAULT_TIMEOUT,
        busy_retries: int = 3,
        busy_delay: float = 0.25,
        not_ready_delay: float = 0.5,
    ) -> None:
        scheme, self.host, address_port = split_address(host)
        if scheme is not None:
            if https is not None and https != (scheme == "https"):
                raise ValueError(f"{host!r} says {scheme}, but https={https!r}.")
            https = scheme == "https"
        if port is None:
            port = address_port
        elif address_port is not None and address_port != port:
            raise ValueError(f"{host!r} names port {address_port}, but port={port!r}.")
        if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536):
            raise ValueError(f"port must be a number from 1 to 65535, not {port!r}.")
        if passcode is not None and not isinstance(passcode, str):
            raise TypeError('Pass the passcode as a string, such as "01234567", so leading zeros are kept.')
        if not timeout > 0:
            raise ValueError("timeout must be a positive number of seconds.")
        self.timeout = float(timeout)
        self._https = https
        self._scheme: Optional[str] = None if https is None else ("https" if https else "http")
        self._port: Optional[int] = port if https is None or port is not None else (443 if https else 80)
        self._tls_port, self._plain_port = port or 443, port or 80
        self._ssl = tls_context(ca_cert, verify, client_cert, client_key)
        self._client_cert = client_cert is not None
        self._headers = {"User-Agent": f"ion-lan-python/{__version__}", "Accept": "application/json"}
        if passcode:
            self._headers["X-API-Key"] = passcode
        self._busy_retries, self._busy_delay = max(0, int(busy_retries)), float(busy_delay)
        self._not_ready_delay = float(not_ready_delay)  # 0.5, 1 and 2 s: a relay takes seconds to start
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock: Optional[asyncio.Lock] = None
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def scheme(self) -> Optional[str]:
        """The scheme, "https" or "http", or None until the first request finds out."""
        return self._scheme

    @property
    def port(self) -> Optional[int]:
        """The device's port, or None until the first request finds out."""
        return self._port

    @property
    def url(self) -> str:
        """The device's base URL; only its address while the scheme is unknown."""
        host = _url_host(self.host)
        if self._scheme is None or self._port is None:
            return host if self._port is None else f"{host}:{self._port}"
        return f"{self._scheme}://{host}:{self._port}"

    async def __aenter__(self) -> "Transport":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the open connection, if any. The next request opens a new one."""
        client, self._client = self._client, None
        if client is not None and self._loop is asyncio.get_running_loop():
            await client.aclose()

    def _bind(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._loop is not loop or self._lock is None:
            # Locks and connections belong to one event loop. Used from another one
            # (asyncio.run() called a second time), the transport starts afresh there.
            self._loop, self._lock, self._client = loop, asyncio.Lock(), None
        return self._lock

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                verify=self._ssl,
                timeout=self.timeout,
                limits=_LIMITS,
                trust_env=False,  # never send LAN traffic to a proxy set in the environment
                follow_redirects=False,
            )
        return self._client

    async def request(
        self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None
    ) -> Any:
        """Send one request and return the JSON value the device answered.

        Raises an IonLanError when the device can't be reached, refuses the
        request or answers with an error. A busy device, and a relay that is
        still starting, are asked again a few times, with growing pauses.
        """
        content = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        async with self._bind():
            attempt = 0
            while True:
                response = await self._send(method, path, content, timeout or self.timeout)
                try:
                    return self._parse(response, path)
                except DeviceNotReadyError:  # the relay is starting: its relay routes answer 503 for a while
                    if attempt >= self._busy_retries:
                        message = (
                            f"The relay was still starting after {attempt + 1} tries: it hasn't read its "
                            "relays since it powered up. Try again in a few seconds."
                        )
                        raise DeviceNotReadyError(message) from None
                    delay = self._not_ready_delay * 2**attempt
                except DeviceBusyError:
                    if attempt >= self._busy_retries:
                        message = f"The device was still busy after {attempt + 1} tries."
                        raise DeviceBusyError(message) from None
                    delay = self._busy_delay * 2**attempt
                await asyncio.sleep(delay)
                attempt += 1

    def _parse(self, response: httpx.Response, path: str) -> Any:
        if response.status_code == 401:
            if "X-API-Key" in self._headers:
                raise AuthenticationError("The device refused the passcode.")
            raise AuthenticationError('The device requires a passcode: pass passcode="..." (8 digits).')
        return _decode.parse_answer(response.status_code, response.content, path)

    async def _send(self, method: str, path: str, content: Optional[bytes], timeout: float) -> httpx.Response:
        for attempt in (1, 2):
            try:
                return await self._once(method, path, content, timeout)
            except _Failure as failure:
                if failure.kind == "closed" and not failure.connecting and attempt == 1:
                    continue  # the device closed a connection it had kept open: try on a new one
                if failure.kind == "refused" and self._https is None:
                    self._scheme = self._port = None  # look for HTTPS again on the next request
                raise self._error(failure) from failure.cause
        raise AssertionError("unreachable")  # pragma: no cover

    async def _once(self, method: str, path: str, content: Optional[bytes], timeout: float) -> httpx.Response:
        if self._scheme is not None and self._port is not None:
            return await self._attempt(self._scheme, self._port, method, path, content, timeout)
        earlier: Optional[_Failure] = None
        try:
            response = await self._attempt("https", self._tls_port, method, path, content, timeout)
        except _Failure as failure:
            if not failure.no_tls_server:
                raise
            earlier = failure
        else:
            self._scheme, self._port = "https", self._tls_port
            return response
        try:  # outside the except block, so this failure doesn't chain to the HTTPS one
            response = await self._attempt("http", self._plain_port, method, path, content, timeout)
        except _Failure as failure:
            failure.earlier = earlier
            raise
        self._scheme, self._port = "http", self._plain_port
        return response

    async def _attempt(
        self, scheme: str, port: int, method: str, path: str, content: Optional[bytes], timeout: float
    ) -> httpx.Response:
        headers = dict(self._headers)
        if content is not None:
            headers["Content-Type"] = "application/json"
        url = f"{scheme}://{_url_host(self.host)}:{port}{path}"
        try:
            return await self._http().request(method, url, content=content, headers=headers, timeout=timeout)
        except (httpx.HTTPError, OSError) as exc:  # httpx lets some ssl.SSLErrors (OSErrors) through
            raise _Failure(exc, scheme, port, timeout) from exc

    def _error(self, failure: _Failure) -> IonLanError:
        kind, detail, host = failure.kind, _detail(failure.cause), _url_host(self.host)
        where = f"{host}:{failure.port}"
        if kind == "untrusted":
            return TLSError(
                f"The device at {where} uses HTTPS, but its certificate isn't trusted ({detail}). Pass "
                "ca_cert= with the iON certificate authority file, or verify=False to skip the check."
            )
        if kind == "not_tls":
            return TLSError(f"The device at {where} doesn't use HTTPS. Pass https=False or leave it unset.")
        if kind == "cert_required":
            return AuthenticationError(
                f"The device at {where} requires a client certificate: pass client_cert= and client_key=."
            )
        if kind == "cert_refused":
            return AuthenticationError(f"The device at {where} refused the client certificate ({detail}).")
        if kind == "tls" and not self._client_cert and "handshake failure" in detail:
            # What a TLS 1.2 server says when it requires a client certificate and got none.
            return AuthenticationError(
                f"The device at {where} refused the TLS handshake ({detail}). It probably requires a "
                "client certificate: pass client_cert= and client_key=."
            )
        if kind == "tls":
            return TLSError(f"The HTTPS connection to {where} failed ({detail}).")
        if kind == "refused":
            earlier = failure.earlier
            if earlier is not None and earlier.kind == "refused":
                return DeviceConnectionError(
                    f"{host} refused connections on port {earlier.port} (HTTPS) and port {failure.port} "
                    "(HTTP). Check the address, and that the device is on."
                )
            return DeviceConnectionError(f"{where} refused the connection: nothing listens on that port.")
        if kind == "dns":
            return DeviceConnectionError(
                f"Can't find {self.host}: the name doesn't resolve ({detail}). Use the device's IP address; "
                ".local names don't work on every network."
            )
        if kind == "unreachable":
            return DeviceConnectionError(f"Can't reach {host} ({detail}). Is this computer on its network?")
        if kind == "connect_timeout":
            return DeviceConnectionError(f"Connecting to {where} timed out. Check the address and the power.")
        if kind == "timeout":
            return DeviceConnectionError(f"The device at {where} didn't answer within {failure.timeout:g} s.")
        if kind == "closed":
            hint = ""
            if failure.scheme == "https":  # TLS 1.3 refuses a client certificate by closing the connection
                hint = (
                    " It may have refused the client certificate."
                    if self._client_cert
                    else " If it requires a client certificate, pass client_cert= and client_key=."
                )
            message = f"The device at {where} closed the connection without answering."
            return DeviceConnectionError(message + hint)
        return DeviceConnectionError(f"The request to {where} failed: {detail}")
