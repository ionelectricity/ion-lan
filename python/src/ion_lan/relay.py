"""The iON Smart Relay: four monitored circuits, each with a relay."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from datetime import datetime
from typing import Any, AsyncIterator, Dict, List, Mapping, Optional, Tuple, Union

from . import _decode, _v1
from ._polling import TRANSIENT, Outage, Schedule, check_interval
from ._polling import log as _log
from ._transport import DEFAULT_TIMEOUT, CertSource, Transport
from .errors import (
    ChannelError,
    CommandTimeoutError,
    DeviceBusyError,
    DeviceError,
    NoDataError,
    TimetableModeError,
)
from .models import EventCursor, RelayEvent, RelayInfo, RelayMode, RelayReading, RelayVariant

__all__ = ["AsyncSmartRelay"]

CHANNELS = (1, 2, 3, 4)
COMMAND_TIMEOUT = 10.0  # seconds a switch command may take before CommandTimeoutError
MODE_CHANGE_GAP = 3.0  # seconds the relay needs between a mode change and a switch command
MIN_INTERVAL = 3.0  # seconds: the relay refreshes its measurements every 3 s
_CONFIRM_INTERVAL = 1.0  # seconds between readings while waiting for relays to move
_EVENT_BATCH = 16  # records read ahead from each log
_LOGS = (_v1.SYSTEM_LOG, _v1.POWER_QUALITY_LOG)
_LOG_NAMES = {_v1.SYSTEM_LOG: "system event log", _v1.POWER_QUALITY_LOG: "power-quality log"}
_WHY_3S = "the relay refreshes its data every 3 s"


def _channels(channels: Tuple[Any, ...], variant: RelayVariant) -> Tuple[int, ...]:
    """The channels a command applies to: all four when none are given."""
    for channel in channels:
        if isinstance(channel, bool) or not isinstance(channel, int) or channel not in CHANNELS:
            raise ChannelError(f"There is no channel {channel!r}: channels are numbered 1 to 4.")
    chosen = tuple(dict.fromkeys(channels))  # without repeats, in order
    if not chosen or set(chosen) == set(CHANNELS):
        return CHANNELS
    if variant is RelayVariant.THREE_PHASE:
        raise ChannelError("A three-phase relay switches all its channels together: give no channels.")
    return chosen


def _names(channels: Tuple[int, ...]) -> str:
    plural = "s" if len(channels) > 1 else ""
    return f"Channel{plural} " + ", ".join(str(c) for c in channels)


class AsyncSmartRelay:
    """An iON Smart Relay on the local network, for asyncio code.

    ::

        async with AsyncSmartRelay("192.168.1.50") as relay:
            reading = await relay.read()
            print(reading.channel(1).active_power, "W")

    Args:
        host: The relay's IP address, such as "192.168.1.50", optionally with a
            port or a scheme ("https://192.168.1.50:8443"). Its mDNS name works
            too, but mDNS isn't reliable on every network.
        port: The port, when it isn't the default (443 for HTTPS, 80 for HTTP).
        https: True for HTTPS, False for plain HTTP, None (the default) to find
            out on the first request. True never falls back to plain HTTP.
        passcode: The relay's 8-digit passcode, if it requires one, as a string.
        ca_cert: The certificate authority that signed the relay's HTTPS
            certificate, as a file path or as PEM text.
        verify: False accepts any HTTPS certificate. For a test bench only.
        client_cert: A client certificate, for a relay that requires one (mTLS):
            a file path or PEM text.
        client_key: The client certificate's private key, unless it is in the
            same file as the certificate.
        timeout: Seconds to wait for each answer.

    One relay object sends one request at a time. Use it from one event loop
    at a time; it reconnects when used from a new one.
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
    ) -> None:
        self._transport = Transport(
            host, port=port, https=https, passcode=passcode, ca_cert=ca_cert, verify=verify,
            client_cert=client_cert, client_key=client_key, timeout=timeout,
        )
        self._variant: Optional[RelayVariant] = None
        self._mode_changed_at: Optional[float] = None  # time.monotonic() of the last mode change
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._command_lock: Optional[asyncio.Lock] = None
        self._confirm_interval = _CONFIRM_INTERVAL
        self._mode_change_gap = MODE_CHANGE_GAP
        self._min_interval = MIN_INTERVAL
        self._record_retry_delay = 0.2  # seconds before trying an unreadable event record again

    @property
    def host(self) -> str:
        """The relay's address, as given."""
        return self._transport.host

    @property
    def url(self) -> str:
        """The relay's base URL, once the first request has found out the scheme."""
        return self._transport.url

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.url!r})"

    async def __aenter__(self) -> "AsyncSmartRelay":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection to the relay. The next request opens a new one."""
        await self._transport.aclose()

    async def _request(self, request: _v1.Request) -> Any:
        method, path, body = request
        return await self._transport.request(method, path, body)

    async def variant(self) -> RelayVariant:
        """Four single-phase channels or three-phase. Asked once, then remembered."""
        if self._variant is None:
            self._variant = _decode.relay_variant(await self._request(_v1.DEVICE_INFO))
        return self._variant

    async def info(self) -> RelayInfo:
        """The relay's serial number, variant, firmware version and clock."""
        device_info = await self._request(_v1.DEVICE_INFO)
        info = _decode.relay_info(device_info, await self._request(_v1.INFO_PAGE))
        self._variant = info.variant
        return info

    async def read(self) -> RelayReading:
        """The live measurements of all four channels and the state of each relay.

        The relay refreshes them every 3 seconds, so reading more often returns
        the same values.
        """
        variant = await self.variant()
        return _decode.relay_reading(await self._request(_v1.LIVE_PAGE), variant)

    async def turn_on(self, *channels: int, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch relays on, and wait until the relay reports them on.

        Args:
            channels: The channels to switch, 1 to 4; none for all four. A
                three-phase relay switches all its channels together, so give it none.
            timeout: Seconds to wait for the relays to move.

        Returns:
            The first reading that shows the change.

        Raises:
            TimetableModeError: A channel follows its timetable, so the relay
                would ignore the command. Nothing is sent. Use set_mode() first.
            CommandTimeoutError: The relays didn't move in time. The relay keeps
                trying; a protection trip can also keep a relay from switching.
        """
        variant = await self.variant()
        return await self._switch({c: True for c in _channels(channels, variant)}, timeout)

    async def turn_off(self, *channels: int, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch relays off, and wait until the relay reports them off. See turn_on()."""
        variant = await self.variant()
        return await self._switch({c: False for c in _channels(channels, variant)}, timeout)

    async def switch(self, states: Mapping[int, bool], *, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch several relays at once, some on and some off: switch({1: True, 4: False}).

        For four-channel relays; a three-phase relay takes turn_on() and turn_off().
        Waits until the relay reports every change. See turn_on().
        """
        if not isinstance(states, Mapping) or not states:
            raise ChannelError("Give the channels to switch and their states, such as {1: True, 4: False}.")
        for channel, on in states.items():
            if not isinstance(on, bool):
                raise TypeError(f"The state of channel {channel!r} must be True or False, not {on!r}.")
        if await self.variant() is RelayVariant.THREE_PHASE:
            message = "A three-phase relay switches all its channels at once: use turn_on() or turn_off()."
            raise ChannelError(message)
        chosen = _channels(tuple(states), RelayVariant.FOUR_SINGLE_PHASE)
        return await self._switch({c: states[c] for c in chosen}, timeout)

    async def set_mode(self, mode: Union[RelayMode, str], *channels: int) -> None:
        """Choose what controls the relays: their timetable, or switch commands (manual).

        A channel that follows its timetable ignores turn_on(), turn_off() and
        switch(), so put it in manual mode first::

            await relay.set_mode(RelayMode.MANUAL, 2)
            await relay.turn_on(2)

        The relay needs 3 seconds between a mode change and a switch command,
        so turn_on() waits for the rest of them. Back on its timetable, a
        channel returns to the timetable's state.

        Args:
            mode: RelayMode.MANUAL or RelayMode.TIMETABLE, or "manual" or "timetable".
            channels: 1 to 4; none for all four. Give a three-phase relay none.
        """
        manual = RelayMode(mode) is RelayMode.MANUAL
        chosen = _channels(channels, await self.variant())
        async with self._lock():
            current = await self.read()
            wanted = RelayMode.MANUAL if manual else RelayMode.TIMETABLE
            if all(current.channel(c).mode is wanted for c in chosen):
                return  # nothing to change, so no pause before the next switch command
            answer = await self._request(_v1.set_modes({c: manual for c in chosen}))
            self._mode_changed_at = time.monotonic()
            reported = _v1.manual_modes(answer)
            refused = tuple(c for c in chosen if reported[c - 1] is not None and reported[c - 1] != manual)
            if refused:
                raise DeviceError(f"{_names(refused)}: the relay didn't take the mode {wanted.value}.")

    def _lock(self) -> asyncio.Lock:
        """One command at a time, so commands and their confirmations don't interleave."""
        loop = asyncio.get_running_loop()
        if self._lock_loop is not loop or self._command_lock is None:
            self._lock_loop, self._command_lock = loop, asyncio.Lock()
        return self._command_lock

    async def _switch(self, targets: Dict[int, bool], timeout: float) -> RelayReading:
        async with self._lock():
            reading = await self.read()
            following = tuple(c for c in targets if reading.channel(c).mode is RelayMode.TIMETABLE)
            if following:
                raise TimetableModeError(following)
            if self._mode_changed_at is not None:  # the relay's rule: a pause after a mode change
                remaining = self._mode_changed_at + self._mode_change_gap - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(remaining)
            for on in (True, False):  # the relay takes one command for "on" and another for "off"
                channels = [c for c, wanted in targets.items() if wanted is on]
                if channels:
                    await self._request(_v1.switch(channels, on))
            return await self._confirm(targets, timeout)

    async def _confirm(self, targets: Dict[int, bool], timeout: float) -> RelayReading:
        """Read until every targeted relay is in its new state, or the time is up."""
        deadline = time.monotonic() + timeout
        while True:
            reading = await self.read()
            pending = tuple(c for c, on in targets.items() if reading.channel(c).relay_on is not on)
            if not pending:
                return reading
            if time.monotonic() + self._confirm_interval > deadline:
                states = {targets[c] for c in pending}
                how = f" {'on' if states.pop() else 'off'}" if len(states) == 1 else ""
                raise CommandTimeoutError(
                    f"{_names(pending)} didn't switch{how} within {timeout:g} s. The relay keeps "
                    "trying, and read() shows when it succeeds. A protection trip can also keep a relay "
                    "from switching.",
                    pending,
                )
            await asyncio.sleep(self._confirm_interval)

    def watch(self, interval: float = MIN_INTERVAL, *, retry: bool = True) -> AsyncIterator[RelayReading]:
        """Yield a reading every `interval` seconds, for as long as the loop runs::

            async for reading in relay.watch(interval=5):
                print(reading.time, reading.active_power)

        A reading the relay hasn't refreshed yet isn't yielded twice, unless it
        is stale: then it comes every time, so a stuck measurement shows. When
        the relay can't be reached or is busy, watch() logs a warning and tries
        again every `interval` seconds. Errors that waiting won't fix, such as
        a wrong passcode, are raised.

        Args:
            interval: Seconds between readings, at least 3: the relay refreshes
                its measurements every 3 seconds.
            retry: False raises connection and busy errors instead of trying again.
        """
        return self._watch(check_interval(interval, self._min_interval, _WHY_3S), retry)

    async def _watch(self, interval: float, retry: bool) -> AsyncIterator[RelayReading]:
        outage, schedule = Outage(self.host, "readings"), Schedule(interval)
        last: Optional[datetime] = None
        while True:
            try:
                reading = await self.read()
            except TRANSIENT as exc:
                if not retry:
                    raise
                outage.failed(exc, interval)
            else:
                outage.recovered()
                if reading.time != last or reading.stale:
                    last = reading.time
                    yield reading
            await schedule.wait()

    def events(
        self, start: Optional[EventCursor] = None, interval: float = MIN_INTERVAL, *, retry: bool = True
    ) -> AsyncIterator[RelayEvent]:
        """Yield the relay's events as they happen: relays switching (RelayChanged),
        voltage events (PowerQualityEvent), and power-ups and clock changes (DeviceEvent)::

            async for event in relay.events():
                if isinstance(event, RelayChanged):
                    for change in event.changes:
                        print(event.time, "channel", change.channel, "on" if change.on else "off")

        The relay logs every event, so none is lost between polls, and they come
        in the order the relay logged them. Each event carries a cursor. Save the
        last one and pass it back as `start` after a restart to carry on where
        you stopped. A record the relay can't read (overwritten before it was
        read, or damaged) is skipped with a logged warning.

        Args:
            start: Where to begin. None (the default): with the events that
                happen from now on. An event's cursor: right after that event.
                EventCursor(0, 0): with the oldest events the relay still keeps
                (up to 4096 system events and 1024 power-quality events).
            interval: Seconds between checks for new events, at least 3.
            retry: False raises connection and busy errors instead of trying again.
        """
        cursor = None if start is None else _as_cursor(start)
        return self._events(cursor, check_interval(interval, self._min_interval, _WHY_3S), retry)

    async def _events(
        self, start: Optional[EventCursor], interval: float, retry: bool
    ) -> AsyncIterator[RelayEvent]:
        outage, schedule = Outage(self.host, "events"), Schedule(interval)
        position: Optional[Dict[str, int]] = None if start is None else dict(zip(_LOGS, start))
        while True:
            try:
                counts = _v1.record_counts(await self._request(_v1.INFO_PAGE))
                if position is None:
                    position = dict(counts)  # begin at the end of each log: events from now on
                for log in _LOGS:
                    position[log] = _resume_point(self.host, log, position[log], counts[log])
                ahead = dict(position)  # the next record to read from each log
                queued: Dict[str, List[Tuple[int, RelayEvent]]] = {log: [] for log in _LOGS}
                while True:
                    for log in _LOGS:  # keep the next record of every log at hand, to merge them by time
                        while not queued[log] and ahead[log] < counts[log]:  # past unreadable records
                            ahead[log], queued[log] = await self._read_batch(log, ahead[log], counts[log])
                    ready = [log for log in _LOGS if queued[log]]
                    if not ready:
                        break
                    _, _, log = min((queued[name][0][1].time, i, name) for i, name in enumerate(ready))
                    _, event = queued[log].pop(0)
                    for name in _LOGS:  # the next record not yet yielded, in each log
                        position[name] = queued[name][0][0] if queued[name] else ahead[name]
                    yield dataclasses.replace(event, cursor=EventCursor(*(position[name] for name in _LOGS)))
                position.update(ahead)  # past any records that were skipped at the end
            except TRANSIENT as exc:
                if not retry:
                    raise
                outage.failed(exc, interval)
            else:
                outage.recovered()
            await schedule.wait()

    async def _read_batch(self, log: str, first: int, end: int) -> Tuple[int, List[Tuple[int, RelayEvent]]]:
        """Up to _EVENT_BATCH records of a log from index `first`: the next index, and the events read."""
        index, found = first, []
        while index < end and index < first + _EVENT_BATCH:
            event = await self._read_record(log, index)
            if event is not None:
                found.append((index, event))
            index += 1
        return index, found

    async def _read_record(self, log: str, index: int) -> Optional[RelayEvent]:
        """One record, tried three times. None when the record itself can't be read
        (overwritten meanwhile, or damaged), so the stream skips it instead of stopping
        there for good. A relay that can't read its logs at all just now raises
        DeviceBusyError, so the stream tries again later from the same record."""
        name = _LOG_NAMES[log]
        problem: Optional[Exception] = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(self._record_retry_delay * attempt)
            try:
                answer = await self._request(_v1.read_record(log, index))
            except NoDataError as exc:
                problem = exc
                continue
            except DeviceError as exc:
                if _v1.record_fault(exc) is None:
                    raise  # such as a firmware without this request: waiting won't help
                problem = exc
                continue
            try:
                return _decode.relay_event(log, answer)
            except DeviceError as exc:  # the same record decodes the same way: no point reading it again
                problem = exc
                break
        if isinstance(problem, DeviceError) and _v1.record_fault(problem) == "unanswered":
            message = f"The relay couldn't read record {index} of its {name} just now."
            raise DeviceBusyError(message) from problem
        skipped = "%s: skipped record %d of the %s, which can't be read: %s"
        _log.warning(skipped, self.host, index, name, problem)
        return None


def _as_cursor(start: Any) -> EventCursor:
    values = tuple(start) if isinstance(start, tuple) else ()
    whole = all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values)
    if len(values) != 2 or not whole:
        raise ValueError(f"start must be an EventCursor, such as an earlier event's cursor, not {start!r}.")
    return EventCursor(*values)


def _resume_point(host: str, log: str, position: int, count: int) -> int:
    """Where to read a log from: `position`, unless those records are gone or the log is shorter."""
    oldest = max(0, count - _v1.LOG_SIZE[log])  # the logs are circular: older records are overwritten
    name = _LOG_NAMES[log]
    if position > count:
        _log.warning(
            "%s: the %s has %d records, fewer than the cursor expects (%d): the relay may have been "
            "reset or replaced. Reading it from its oldest record.", host, name, count, position,
        )
        return oldest
    if position < oldest:
        if position > 0:  # 0 asks for everything the relay keeps, so nothing is lost
            lost = oldest - position
            _log.warning("%s: %d records of the %s were overwritten before they were read.", host, lost, name)
        return oldest
    return position
