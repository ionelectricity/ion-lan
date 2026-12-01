"""The iON Smart Relay: four monitored circuits whose relays switch in relay groups."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from datetime import datetime
from typing import Any, AsyncIterator, Callable, Dict, Iterable, List, Mapping, Optional, Tuple, Union

from . import _decode, _wire
from ._client import AsyncClient
from ._polling import TRANSIENT, Outage, Schedule, check_interval
from ._polling import log as _log
from ._transport import DEFAULT_TIMEOUT, CertSource, Transport
from .errors import (
    CommandTimeoutError,
    DeviceBusyError,
    DeviceError,
    GroupError,
    NoDataError,
    NotSupportedError,
    RelayLockedError,
    RelayModeError,
)
from .models import (
    EventCursor,
    RelayEvent,
    RelayGroup,
    RelayHarmonics,
    RelayInfo,
    RelayMode,
    RelayReading,
    pick_group,
)

__all__ = ["AsyncSmartRelay"]

GROUPS = (1, 2, 3, 4)
COMMAND_TIMEOUT = 10.0  # seconds a command may take; the relay itself gives up after 10 s
MODE_CHANGE_GAP = 3.0  # seconds the relay needs between a mode change and a switch command
MIN_INTERVAL = 3.0  # seconds: the relay refreshes its measurements every 3 s
GROUP_MAP_MAX_AGE = 60.0  # seconds before the group map is read again, unless the groups change
_CONFIRM_INTERVAL = 1.0  # seconds between checks while waiting for the relays or a mode
_EVENT_BATCH = 16  # records read ahead from each log
_LOGS = (_wire.SYSTEM_LOG, _wire.POWER_QUALITY_LOG)
_LOG_NAMES = {_wire.SYSTEM_LOG: "system event log", _wire.POWER_QUALITY_LOG: "power-quality log"}
_WHY_3S = "the relay refreshes its data every 3 s"
# Firmware issue #104 asks for these over the LAN (marked UNPLANNED); until the firmware
# offers them, the methods that will use them raise NotSupportedError.
NOT_SUPPORTED = "The relay's firmware doesn't offer this over the local network yet."
_RELEASE = "set_mode(RelayMode.MANUAL_OVERRIDE, {})"
_WHY_LOCKED = {
    RelayMode.FAULT: "a protection tripped",
    RelayMode.LOCAL_CONTROL: "it was switched by hand on the panel",
}


def _numbers(groups: Iterable[Any]) -> Tuple[int, ...]:
    """Group numbers as given, without repeats, or GroupError for one that can't be a group."""
    for group in groups:
        if isinstance(group, bool) or not isinstance(group, int) or group not in GROUPS:
            raise GroupError(f"There is no group {group!r}: groups are numbered 1 to 4.")
    return tuple(dict.fromkeys(groups))


def _check_timeout(timeout: Any) -> float:
    """The timeout of a command, or ValueError before anything is sent."""
    number = isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
    if not number or not 0 < timeout < float("inf"):  # also refuses NaN
        raise ValueError(f"timeout must be a positive number of seconds, not {timeout!r}.")
    return float(timeout)


def _join(items: List[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _mode_name(group: RelayGroup) -> str:
    return f"{group.mode.value}_{group.mode_cause}" if group.mode_cause else group.mode.value


def _listing(groups: Iterable[RelayGroup]) -> str:
    """ "group 2 (fault_overvoltage) and group 3 (local_control)" """
    return _join([f"group {g.group} ({_mode_name(g)})" for g in groups])


def _numbers_text(numbers: Iterable[int]) -> str:
    return ", ".join(str(n) for n in numbers)


def _names(numbers: Tuple[int, ...]) -> str:
    """ "Group 2" or "Groups 1, 3" """
    return f"Group{'s' if len(numbers) > 1 else ''} {_numbers_text(numbers)}"


def _locked_error(locked: List[RelayGroup]) -> RelayLockedError:
    numbers = tuple(g.group for g in locked)
    why = _join([f"group {g.group} is locked because {_WHY_LOCKED.get(g.mode, 'the relay holds it')} "
                 f"({_mode_name(g)})" for g in locked])
    message = (
        f"{why[0].upper()}{why[1:]}. A locked group takes no command until it is released with "
        f"{_RELEASE.format(_numbers_text(numbers))}, which puts it in manual override."
    )
    return RelayLockedError(message, numbers)


def _existing(current: Tuple[RelayGroup, ...], numbers: Tuple[int, ...]) -> Dict[int, RelayGroup]:
    """The groups asked for (all of them when none are), or GroupError for one that doesn't exist."""
    chosen = numbers or tuple(g.group for g in current)
    return {n: pick_group(current, n) for n in chosen}


class AsyncSmartRelay(AsyncClient):
    """An iON Smart Relay on the local network, for asyncio code.

    ::

        async with AsyncSmartRelay("192.168.1.50") as relay:
            reading = await relay.read()
            print(reading.channel(1).active_power, "W")

    The relay measures four channels. Their relays switch in relay groups: each
    channel is in one group, the channels of a group switch together, and each
    group has a mode (see RelayMode). Commands address groups; measurements
    come per channel.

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
        super().__init__(
            Transport(
                host, port=port, https=https, passcode=passcode, ca_cert=ca_cert, verify=verify,
                client_cert=client_cert, client_key=client_key, timeout=timeout,
            )
        )
        self._group_map: Optional[Tuple[int, ...]] = None  # the group of each channel
        self._group_map_at = 0.0  # time.monotonic() when it was read
        self._mode_changed_at: Optional[float] = None  # time.monotonic() of the last mode change
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._command_lock: Optional[asyncio.Lock] = None
        self._confirm_interval = _CONFIRM_INTERVAL
        self._mode_change_gap = MODE_CHANGE_GAP
        self._group_map_max_age = GROUP_MAP_MAX_AGE
        self._min_interval = MIN_INTERVAL
        self._record_retry_delay = 0.2  # seconds before trying an unreadable event record again

    async def info(self) -> RelayInfo:
        """The relay's serial number, firmware versions, network interfaces and clock."""
        device_info = await self._request(_wire.DEVICE_INFO)
        return _decode.relay_info(device_info, await self._request(_wire.INFO_PAGE))

    async def read(self) -> RelayReading:
        """The live measurements of the four channels, and the state and mode of each
        relay group.

        The relay refreshes its measurements every 3 seconds, so reading more
        often returns the same values.
        """
        page = await self._request(_wire.LIVE_PAGE)
        groups, relays, modes = await self._group_state()
        return _decode.relay_reading(page, groups, relays, modes)

    async def read_groups(self) -> Tuple[RelayGroup, ...]:
        """The relay groups that exist, with their state and mode, without the
        measurements: quicker than read()."""
        groups, relays, modes = await self._group_state()
        return _decode.relay_groups(groups, relays, modes)

    async def read_harmonics(self) -> RelayHarmonics:
        """The spectrum of each channel's voltage and current: the DC component
        and harmonics 1 to 50, as magnitudes on the relay's own scale (see
        ChannelHarmonics)."""
        return _decode.relay_harmonics(await self._request(_wire.HARMONICS_PAGE))

    async def _channel_groups(self, refresh: bool = False) -> Tuple[int, ...]:
        """The group of each channel. The map changes only when an installer regroups the
        channels, so it is kept, and read again every minute or when the groups change."""
        now = time.monotonic()
        cached = self._group_map
        if refresh or cached is None or now - self._group_map_at >= self._group_map_max_age:
            try:
                fresh = _decode.group_map(await self._request(_wire.GROUP_MAP))
            except (DeviceBusyError, NoDataError) as exc:
                if refresh or cached is None:
                    raise
                # The relay reads the map from its measuring chip, which can be busy: keep the one
                # it gave before, and ask again on the next reading.
                _log.debug("%s: kept the group map, which couldn't be read again: %s", self.host, exc)
                return cached
            self._group_map, self._group_map_at = fresh, now
            return fresh
        return cached

    async def _group_state(self) -> Tuple[Tuple[int, ...], Any, Any]:
        """The group map, the relays' states and the groups' modes."""
        groups = await self._channel_groups()
        relays = await self._request(_wire.RELAYS)
        modes = await self._request(_wire.MODES)
        if not _decode.answers_agree(groups, relays, modes):  # regrouped since the map was read
            groups = await self._channel_groups(refresh=True)
            relays = await self._request(_wire.RELAYS)  # read with the new map, so the three agree
            modes = await self._request(_wire.MODES)
        return groups, relays, modes

    async def turn_on(self, *groups: int, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch relay groups on, and wait until the relay reports them on.

        Args:
            groups: The groups to switch, 1 to 4; none for every group. So
                turn_on(*chosen) switches every group when `chosen` is empty:
                check a list you built before passing it.
            timeout: Seconds to wait for the relays to move.

        Returns:
            A reading taken once the relay reports the change.

        Raises:
            GroupError: A group that doesn't exist. Nothing is sent.
            RelayLockedError: A group is locked (a protection trip, or a switch
                on the panel). Nothing is sent. Release it with
                set_mode(RelayMode.MANUAL_OVERRIDE, group).
            RelayModeError: A group's mode doesn't take switch commands (its
                schedule or demand management drives it). Nothing is sent.
                Use set_mode(RelayMode.MANUAL_OVERRIDE, group) first.
            CommandTimeoutError: The relays didn't move in time. The relay keeps
                the command and may still carry it out.

        A command sent while another one is still moving a group the other way
        waits for that one to finish first, within the same timeout.
        """
        numbers, seconds = _numbers(groups), _check_timeout(timeout)
        return await self._switch(lambda current: {n: True for n in _existing(current, numbers)}, seconds)

    async def turn_off(self, *groups: int, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch relay groups off (none given: every group), and wait until the relay
        reports them off. See turn_on()."""
        numbers, seconds = _numbers(groups), _check_timeout(timeout)
        return await self._switch(lambda current: {n: False for n in _existing(current, numbers)}, seconds)

    async def switch(self, states: Mapping[int, bool], *, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch several groups at once, some on and some off: switch({1: True, 2: False}).
        Waits until the relay reports every change. See turn_on()."""
        if not isinstance(states, Mapping) or not states:
            raise GroupError("Give the groups to switch and their states, such as {1: True, 2: False}.")
        for group, on in states.items():
            if not isinstance(on, bool):
                raise TypeError(f"The state of group {group!r} must be True or False, not {on!r}.")
        numbers, seconds = _numbers(states), _check_timeout(timeout)

        def targets(current: Tuple[RelayGroup, ...]) -> Dict[int, bool]:
            _existing(current, numbers)
            return {n: states[n] for n in numbers}

        return await self._switch(targets, seconds)

    async def set_mode(
        self, mode: Union[RelayMode, str], *groups: int, timeout: float = COMMAND_TIMEOUT
    ) -> RelayReading:
        """Choose what drives relay groups: their schedule, switch commands (manual
        override) or demand management.

        A group on its schedule or under demand management ignores turn_on(),
        turn_off() and switch(), so put it in manual override first::

            await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)
            await relay.turn_on(2)

        The relay needs 3 seconds between a mode change and a switch command,
        so turn_on() waits for the rest of them. MANUAL_OVERRIDE also releases a
        locked group (a protection trip, or a switch on the panel), and is the
        only mode a locked group takes.

        Args:
            mode: RelayMode.SCHEDULE, RelayMode.MANUAL_OVERRIDE or RelayMode.MANAGED,
                or their names ("schedule", "manual_override", "managed").
            groups: 1 to 4; none for every group.
            timeout: Seconds to wait for the relay to report the new mode.

        Returns:
            A reading taken once every group has the mode (managed counts with
            any cause). When they all have it already, nothing is sent.

        Raises:
            ValueError: A mode set_mode() can't choose. GroupError: a group that
            doesn't exist. RelayLockedError: a locked group and a mode other than
            MANUAL_OVERRIDE. RelayModeError: the relay refused the change, with
            its reason (another mode change still under way, for example).
            CommandTimeoutError: a group didn't get there in time.
        """
        wanted = _commandable(mode)
        numbers, timeout = _numbers(groups), _check_timeout(timeout)
        async with self._lock():
            current = await self.read_groups()
            chosen = _existing(current, numbers)
            locked = [g for g in chosen.values() if g.locked]
            if locked and wanted is not RelayMode.MANUAL_OVERRIDE:
                raise _locked_error(locked)
            todo = tuple(n for n, g in chosen.items() if g.mode is not wanted or g.mode_pending is not None)
            if not todo:
                return await self.read()  # nothing to change, so no pause before the next switch command
            try:
                answer = await self._request(_wire.set_modes({n: wanted.value for n in todo}))
            except DeviceError as exc:
                reason = _wire.refusal(exc)
                if reason is None:
                    raise
                message = f"The relay refused the mode {wanted.value} for {_names(todo).lower()}: {reason}."
                raise RelayModeError(message, todo) from None
            self._mode_changed_at = time.monotonic()
            await self._confirm_modes(todo, wanted, answer, timeout)
            return await self.read()

    def _lock(self) -> asyncio.Lock:
        """One command at a time, so commands and their confirmations don't interleave."""
        loop = asyncio.get_running_loop()
        if self._lock_loop is not loop or self._command_lock is None:
            self._lock_loop, self._command_lock = loop, asyncio.Lock()
        return self._command_lock

    async def _switch(
        self, pick: Callable[[Tuple[RelayGroup, ...]], Dict[int, bool]], timeout: float
    ) -> RelayReading:
        async with self._lock():
            current = await self.read_groups()
            targets = pick(current)
            chosen = [pick_group(current, n) for n in targets]
            locked = [g for g in chosen if g.locked]
            if locked:
                raise _locked_error(locked)
            changing = [g for g in chosen if g.mode_pending is not None]
            if changing:
                listed = _join([f"group {g.group} (to {g.mode_pending})" for g in changing])
                raise RelayModeError(
                    f"A mode change is still under way for {listed}, so the relay can't take a switch "
                    "command for it yet. Wait for set_mode() to return, or until mode_pending is None.",
                    tuple(g.group for g in changing),
                )
            refused = [g for g in chosen if not g.switchable]
            if refused:
                numbers = _numbers_text(g.group for g in refused)
                pronoun = "them" if len(refused) > 1 else "it"
                raise RelayModeError(
                    f"The relay would ignore a switch command for {_listing(refused)}: it switches only "
                    f"groups in manual override. Put {pronoun} in manual override first: "
                    f"set_mode(RelayMode.MANUAL_OVERRIDE, {numbers}).",
                    tuple(g.group for g in refused),
                )
            deadline = time.monotonic() + timeout
            opposite = tuple(g.group for g in chosen if g.pending not in (None, targets[g.group]))
            if opposite:
                # The relay answers a command for relays already in that state with "done", and
                # leaves an earlier command for the other state in force: wait for that one first.
                await self._wait_for_pending(opposite, deadline, timeout)
            if self._mode_changed_at is not None:  # the relay's rule: a pause after a mode change
                remaining = self._mode_changed_at + self._mode_change_gap - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(remaining)
            answer = await self._request(_wire.switch(targets))
            await self._confirm_switch(targets, answer, deadline, timeout)
            return await self.read()

    async def _wait_for_pending(self, groups: Tuple[int, ...], deadline: float, timeout: float) -> None:
        """Wait until no command is pending for these groups, or CommandTimeoutError."""
        while True:
            await asyncio.sleep(self._confirm_interval)
            _reported, desired = _decode.relay_states(await self._request(_wire.RELAYS))
            busy = tuple(n for n in groups if desired.get(n) is not None)
            if not busy:
                return
            if time.monotonic() + self._confirm_interval > deadline:
                raise CommandTimeoutError(
                    f"{_names(busy)} still had another switch command under way after {timeout:g} s, so "
                    "nothing was sent. read() shows the groups' states.",
                    busy,
                )

    async def _confirm_switch(
        self, targets: Dict[int, bool], answer: Any, deadline: float, timeout: float
    ) -> None:
        """Check the relays' states until every group reports its target and no command
        is pending, or the time is up."""
        while True:
            reported, desired = _decode.relay_states(answer)
            waiting = tuple(
                n for n, on in targets.items() if reported.get(n) is not on or desired.get(n) is not None
            )
            if not waiting:
                return
            if time.monotonic() + self._confirm_interval > deadline:
                states = {targets[n] for n in waiting}
                how = f" {'on' if states.pop() else 'off'}" if len(states) == 1 else ""
                raise CommandTimeoutError(
                    f"{_names(waiting)} didn't switch{how} within {timeout:g} s. The relay keeps the command "
                    "and may still carry it out; read() shows the groups' states. A protection trip or a "
                    "switch on the panel can keep relays from switching.",
                    waiting,
                )
            await asyncio.sleep(self._confirm_interval)
            answer = await self._request(_wire.RELAYS)

    async def _confirm_modes(
        self, todo: Tuple[int, ...], wanted: RelayMode, answer: Any, timeout: float
    ) -> None:
        """Check the groups' modes until each has the mode, with no change under way."""
        deadline = time.monotonic() + timeout
        while True:
            modes = _decode.group_modes(answer)
            waiting = tuple(
                n for n in todo if n not in modes or modes[n][0] is not wanted or modes[n][2] is not None
            )
            if not waiting:
                return
            if time.monotonic() + self._confirm_interval > deadline:
                raise CommandTimeoutError(
                    f"{_names(waiting)} didn't reach the mode {wanted.value} within {timeout:g} s. "
                    "read() shows the groups' modes.",
                    waiting,
                )
            await asyncio.sleep(self._confirm_interval)
            answer = await self._request(_wire.MODES)

    # UNPLANNED: the relay's firmware doesn't offer these over the LAN yet (firmware issue #104).

    async def upload_https_certificate(
        self, cert: CertSource, key: CertSource, ca: Optional[CertSource] = None
    ) -> None:
        """Give the relay its own HTTPS certificate and key, and optionally the CA it
        should trust for client certificates. Not available yet: raises NotSupportedError."""
        raise NotSupportedError(NOT_SUPPORTED)

    async def https_certificate(self) -> Any:
        """What the relay's HTTPS certificate is (subject, issuer, validity). Not
        available yet: raises NotSupportedError."""
        raise NotSupportedError(NOT_SUPPORTED)

    async def reset_https_certificate(self) -> None:
        """Put back the relay's factory HTTPS certificate. Not available yet: raises
        NotSupportedError."""
        raise NotSupportedError(NOT_SUPPORTED)

    async def upload_mqtt_certificate(
        self, cert: CertSource, key: CertSource, ca: Optional[CertSource] = None
    ) -> None:
        """Give the relay a client certificate for an MQTT broker of your own (MQTTS).
        Not available yet: raises NotSupportedError."""
        raise NotSupportedError(NOT_SUPPORTED)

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
                counts = _wire.record_counts(await self._request(_wire.INFO_PAGE))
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
                answer = await self._request(_wire.read_record(log, index))
            except NoDataError as exc:
                problem = exc
                continue
            except DeviceError as exc:
                if _wire.record_fault(exc) is None:
                    raise  # such as a firmware without this request: waiting won't help
                problem = exc
                continue
            try:
                return _decode.relay_event(log, answer)
            except DeviceError as exc:  # the same record decodes the same way: no point reading it again
                problem = exc
                break
        if isinstance(problem, DeviceError) and _wire.record_fault(problem) == "unanswered":
            message = f"The relay couldn't read record {index} of its {name} just now."
            raise DeviceBusyError(message) from problem
        skipped = "%s: skipped record %d of the %s, which can't be read: %s"
        _log.warning(skipped, self.host, index, name, problem)
        return None


def _commandable(mode: Any) -> RelayMode:
    """The mode set_mode() was given, or ValueError when it isn't one it can choose."""
    try:
        wanted = RelayMode(mode)
    except ValueError:
        wanted = None
    if wanted not in RelayMode.COMMANDABLE:
        names = ", ".join(m.value for m in RelayMode.COMMANDABLE)
        reported_only = " (the relay only reports it)" if wanted is not None else ""
        raise ValueError(f"set_mode() takes {names}, not {mode!r}{reported_only}.")
    return wanted


def _as_cursor(start: Any) -> EventCursor:
    values = tuple(start) if isinstance(start, tuple) else ()
    whole = all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values)
    if len(values) != 2 or not whole:
        raise ValueError(f"start must be an EventCursor, such as an earlier event's cursor, not {start!r}.")
    return EventCursor(*values)


def _resume_point(host: str, log: str, position: int, count: int) -> int:
    """Where to read a log from: `position`, unless those records are gone or the log is shorter."""
    oldest = max(0, count - _wire.LOG_SIZE[log])  # the logs are circular: older records are overwritten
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
