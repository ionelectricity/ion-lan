"""What the clients' polling loops share: a steady schedule, outage logging, interval checks."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .errors import DeviceBusyError, DeviceConnectionError, NoDataError

log = logging.getLogger("ion_lan")

TRANSIENT = (DeviceConnectionError, DeviceBusyError, NoDataError)
"""Errors a polling loop waits out: the next poll may well succeed."""


class Schedule:
    """Ticks every `interval` seconds from when it was made. A tick missed while the
    caller was busy is skipped, so slow answers don't make the polls drift or bunch up."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._next = time.monotonic() + interval

    async def wait(self) -> None:
        now = time.monotonic()
        if self._next <= now:
            self._next += ((now - self._next) // self.interval + 1) * self.interval
        await asyncio.sleep(self._next - now)
        self._next += self.interval


class Outage:
    """Logs a polling loop's first failure as a warning, and its recovery once."""

    def __init__(self, host: str, what: str) -> None:
        self.host, self.what, self.down = host, what, False

    def failed(self, error: Exception, interval: float) -> None:
        if self.down:
            log.debug("%s: still can't get %s: %s", self.host, self.what, error)
            return
        self.down = True
        log.warning("%s: can't get %s (%s). Trying again every %g s.", self.host, self.what, error, interval)

    def recovered(self) -> None:
        if self.down:
            self.down = False
            log.info("%s: getting %s again.", self.host, self.what)


def check_interval(interval: Any, minimum: float, why: str) -> float:
    """The interval as a float, or ValueError when it's not a number of at least `minimum` seconds."""
    number = isinstance(interval, (int, float)) and not isinstance(interval, bool)
    if not number or not interval >= minimum:  # the second test also refuses NaN
        raise ValueError(f"interval must be at least {minimum:g} seconds, not {interval!r}: {why}.")
    return float(interval)
