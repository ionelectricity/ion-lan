"""The HANblue meter reader: the readings of the electricity meter it's plugged into."""

from __future__ import annotations

from datetime import datetime
from typing import AsyncIterator, Optional

from . import _decode, _hanblue_v1
from ._client import AsyncClient
from ._polling import TRANSIENT, Outage, Schedule, check_interval
from ._transport import DEFAULT_TIMEOUT, Transport
from .models import HANblueInfo, MeterReading

__all__ = ["AsyncHANblue"]

MIN_INTERVAL = _hanblue_v1.MIN_READ_INTERVAL
DEFAULT_INTERVAL = _hanblue_v1.DEFAULT_READ_INTERVAL
_WHY = "the HANblue reads the meter at most every 10 s"


class AsyncHANblue(AsyncClient):
    """A HANblue meter reader on the local network, for asyncio code.

    ::

        async with AsyncHANblue("192.168.1.60") as hanblue:
            reading = await hanblue.read()
            print(reading.active_power, "W")

    The HANblue reads the meter every 60 seconds unless set otherwise
    (info().read_interval says), and read() returns the latest reading.

    Args:
        host: The HANblue's IP address, such as "192.168.1.60", optionally with
            a port. Its mDNS name works too, but mDNS isn't reliable on every
            network.
        port: The port, when it isn't 80.
        timeout: Seconds to wait for each answer.

    The HANblue serves plain HTTP on the local network and asks for no passcode.
    """

    def __init__(self, host: str, *, port: Optional[int] = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        super().__init__(Transport(host, port=port, https=False, timeout=timeout))
        self._min_interval = MIN_INTERVAL

    async def read(self) -> MeterReading:
        """The meter's latest reading.

        Raises:
            NoDataError: The HANblue hasn't read the meter yet, for example
                just after starting.
        """
        return _decode.meter_reading(await self._request(_hanblue_v1.METER_READING))

    async def info(self) -> HANblueInfo:
        """The HANblue's cloud ID, its cloud link and how often it reads the meter."""
        return _decode.hanblue_info(await self._request(_hanblue_v1.CLOUD_STATUS))

    def watch(self, interval: float = DEFAULT_INTERVAL, *, retry: bool = True) -> AsyncIterator[MeterReading]:
        """Yield each new meter reading, checking every `interval` seconds::

            async for reading in hanblue.watch():
                print(reading.time, reading.active_power)

        A reading is yielded once, when it's new. When the HANblue can't be
        reached or has no reading yet, watch() logs a warning and tries again
        every `interval` seconds. Errors that waiting won't fix are raised.

        Args:
            interval: Seconds between checks, at least 10. For every reading,
                match the HANblue's own read interval (info().read_interval).
            retry: False raises connection errors instead of trying again.
        """
        return self._watch(check_interval(interval, self._min_interval, _WHY), retry)

    async def _watch(self, interval: float, retry: bool) -> AsyncIterator[MeterReading]:
        outage, schedule = Outage(self.host, "meter readings"), Schedule(interval)
        last: Optional[MeterReading] = None
        while True:
            try:
                reading = await self.read()
            except TRANSIENT as exc:
                if not retry:
                    raise
                outage.failed(exc, interval)
            else:
                outage.recovered()
                if _is_new(reading, last):
                    last = reading
                    yield reading
            await schedule.wait()


def _is_new(reading: MeterReading, last: Optional[MeterReading]) -> bool:
    """A reading with another meter time is new (earlier too: the meter's clock may have
    been set back). Without a meter clock, a reading is new when any value differs."""
    if last is None:
        return True
    time: Optional[datetime] = reading.time
    if time is not None and last.time is not None:
        return time != last.time
    return reading != last
