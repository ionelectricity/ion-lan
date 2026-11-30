"""One polling loop per device, and the latest state each leaves for the collector.

A poller asks its device for a reading every `interval` seconds, through the ion-lan
package, and keeps the result. The collector copies that state at each scrape, so a
scrape never waits for a device. The loop runs on the exporter's asyncio event loop;
scrapes come from the HTTP server's threads, so the state is guarded by a lock.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from ion_lan import (
    AsyncHANblue,
    AsyncSmartRelay,
    AuthenticationError,
    DeviceBusyError,
    DeviceConnectionError,
    DeviceNotReadyError,
    HANblueInfo,
    IonLanError,
    MeterReading,
    NoDataError,
    RelayInfo,
    RelayReading,
    TLSError,
)

from .config import ConfigError, HANblueConfig, RelayConfig

__all__ = [
    "ERRORS",
    "DeviceState",
    "HANbluePoller",
    "Poller",
    "RelayPoller",
    "error_kind",
    "hanblue_client",
    "relay_client",
]

log = logging.getLogger("ion_prometheus")

ERRORS = ("connection", "tls", "authentication", "not_ready", "busy", "no_data", "device_error", "other")
"""Why a poll failed: the `error` label of the error counters, and a status of the device."""

INFO_MAX_AGE = 600.0  # seconds before a relay's serial number and firmware versions are read again


def error_kind(error: BaseException) -> str:
    """The kind of a failed poll, one of ERRORS."""
    if isinstance(error, DeviceConnectionError):
        return "connection"  # can't be reached, didn't answer in time, or closed the connection
    if isinstance(error, TLSError):
        return "tls"
    if isinstance(error, AuthenticationError):
        return "authentication"  # the passcode or the client certificate
    if isinstance(error, DeviceNotReadyError):  # before DeviceBusyError: it is one
        return "not_ready"  # the relay is still starting
    if isinstance(error, DeviceBusyError):
        return "busy"
    if isinstance(error, NoDataError):
        return "no_data"  # the HANblue hasn't read the meter yet
    if isinstance(error, IonLanError):
        return "device_error"  # an error answer, or one ion-lan can't read: firmware it doesn't speak
    return "other"


def relay_client(config: RelayConfig) -> AsyncSmartRelay:
    """The ion-lan client of a relay, or ConfigError naming the section (a certificate file that
    can't be loaded, an address that isn't one)."""
    try:
        return AsyncSmartRelay(
            config.address, port=config.port, https=config.https, passcode=config.passcode,
            ca_cert=config.ca_cert, verify=config.verify, client_cert=config.client_cert,
            client_key=config.client_key,
        )
    except (IonLanError, ValueError, TypeError) as exc:
        raise ConfigError(f"[{config.section}]: {exc}") from None


def hanblue_client(config: HANblueConfig) -> AsyncHANblue:
    """The ion-lan client of a HANblue, or ConfigError naming the section."""
    try:
        return AsyncHANblue(config.address, port=config.port)
    except (IonLanError, ValueError, TypeError) as exc:
        raise ConfigError(f"[{config.section}]: {exc}") from None


@dataclass(frozen=True)
class DeviceState:
    """A copy of a poller's state, for one scrape.

    Attributes:
        name: The device's name, its `device` label.
        status: "ok" (a fresh reading), "stale" (a relay whose measurements are more than
            30 s old), "waiting" (no poll has finished yet), or the error kind of the latest
            poll (see ERRORS).
        errors: How many polls failed, by error kind, since the exporter started.
        last_reading: When the latest fresh reading came, as a Unix time; None before the first.
        info: The latest RelayInfo or HANblueInfo; kept while the device doesn't answer.
        reading: The latest poll's RelayReading or MeterReading; None when that poll failed.
    """

    name: str
    status: str
    errors: dict[str, int]
    last_reading: float | None
    info: Any
    reading: Any

    @property
    def up(self) -> bool:
        return self.status == "ok"


class Poller:
    """A device's polling loop. Subclasses read the device in _read()."""

    kind = "device"
    statuses: tuple[str, ...] = ("ok", "waiting", *ERRORS)

    def __init__(self, name: str, address: str, client: Any, interval: float) -> None:
        self.name = name
        self.address = address
        self.client = client
        self.interval = interval
        self.polls = 0  # polls finished, for tests
        self._lock = threading.Lock()
        self._status = "waiting"
        self._errors = dict.fromkeys(ERRORS, 0)
        self._last_reading: float | None = None
        self._info: Any = None
        self._reading: Any = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r}, {self.address!r})"

    @property
    def label(self) -> str:
        """How log messages name the device: "relay kitchen (192.168.1.50)"."""
        return f"{self.kind} {self.name} ({self.address})"

    def state(self) -> DeviceState:
        with self._lock:
            return DeviceState(self.name, self._status, dict(self._errors), self._last_reading, self._info,
                               self._reading)

    async def run(self) -> None:
        """Poll now, then every `interval` seconds, until cancelled. A poll that takes longer
        than the interval skips the ticks it missed, so slow answers don't bunch polls up."""
        next_poll = time.monotonic()
        while True:
            await self.poll()
            next_poll += self.interval
            now = time.monotonic()
            if next_poll <= now:
                next_poll += ((now - next_poll) // self.interval + 1) * self.interval
            await asyncio.sleep(next_poll - now)

    async def poll(self) -> None:
        """Read the device once, and keep what came, or why nothing did."""
        try:
            info, reading = await self._read()
        except Exception as exc:  # every failure counts; cancellation (not an Exception) stops the loop
            self._failed(exc)
        else:
            self._succeeded(info, reading)
        self.polls += 1

    async def close(self) -> None:
        await self.client.aclose()

    async def _read(self) -> tuple[Any, Any]:
        raise NotImplementedError

    def _fresh(self, reading: Any) -> bool:
        return True

    def _failed(self, error: Exception) -> None:
        kind = error_kind(error)
        if kind == "other":
            log.error("%s: unexpected error while reading it", self.label, exc_info=error)
        elif kind != self._status:
            log.warning("%s: can't read it (%s): %s", self.label, kind, error)
        else:
            log.debug("%s: still can't read it (%s): %s", self.label, kind, error)
        with self._lock:
            self._status = kind
            self._errors[kind] += 1
            self._reading = None

    def _succeeded(self, info: Any, reading: Any) -> None:
        status = "ok" if self._fresh(reading) else "stale"
        if status == "stale" and self._status != "stale":
            log.warning("%s: its measurements are more than 30 s old, which points to a fault inside it. Its "
                        "measurements, groups and totals are left out until they are fresh again.", self.label)
        elif status == "ok" and self._status != "ok":
            log.info("%s: reading it", self.label)
        with self._lock:
            self._status = status
            self._info = info
            self._reading = reading
            if status == "ok":
                self._last_reading = time.time()


class RelayPoller(Poller):
    """An iON Smart Relay: its info (now and then) and a reading at every poll."""

    kind = "relay"
    statuses = ("ok", "stale", "waiting", *ERRORS)

    def __init__(self, config: RelayConfig, interval: float, client: AsyncSmartRelay | None = None) -> None:
        super().__init__(config.name, config.address, client or relay_client(config), interval)
        self._info_read_at = 0.0

    async def _read(self) -> tuple[RelayInfo, RelayReading]:
        info: RelayInfo | None = self._info
        # Again after a failed poll, too: the relay may have restarted with new firmware.
        if info is None or self._status not in ("ok", "stale") or time.monotonic() - self._info_read_at >= INFO_MAX_AGE:
            info = await self.client.info()
            self._info_read_at = time.monotonic()
        return info, await self.client.read()

    def _fresh(self, reading: RelayReading) -> bool:
        return not reading.stale


class HANbluePoller(Poller):
    """A HANblue: its info (with its cloud link, which changes) and the meter's latest reading."""

    kind = "HANblue"

    def __init__(self, config: HANblueConfig, interval: float, client: AsyncHANblue | None = None) -> None:
        super().__init__(config.name, config.address, client or hanblue_client(config), interval)

    async def _read(self) -> tuple[HANblueInfo, MeterReading]:
        info = await self.client.info()
        return info, await self.client.read()
