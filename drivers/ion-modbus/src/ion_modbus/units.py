"""Units: one per device. Each keeps the device's latest state, answers Modbus reads from it and
checks Modbus writes against it.

A unit polls its device in a loop of its own (run()), so a read never waits for the network: it
gets the latest reading, or NaN and reachable 0. A write is checked at once, against the latest
reading and the commands still waiting, and answered with a Modbus exception when it can't be
carried out; otherwise it is answered at once too, and a relay unit carries the command out in
the background, one command after the other, with ion-lan. The group's command_result register
shows how it went.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from ion_lan import (
    AsyncHANblue,
    AsyncSmartRelay,
    CommandTimeoutError,
    GroupError,
    HANblueInfo,
    IonLanError,
    MeterReading,
    NoDataError,
    RelayGroup,
    RelayInfo,
    RelayMode,
    RelayModeError,
    RelayReading,
)

from . import registers as reg
from .config import HANblueSettings, RelaySettings

log = logging.getLogger("ion_modbus")

QUEUE_LIMIT = 16  # commands waiting for one device; more answer SERVER DEVICE BUSY
COMMAND_TIMEOUT = 10.0  # seconds a command may take, ion-lan's default: the relay gives up after 10 s
_SWITCHABLE = (RelayMode.MANUAL_OVERRIDE, RelayMode.SCHEDULE_OVERRIDE)
_BY_CODE = {reg.Mode.SCHEDULE: RelayMode.SCHEDULE, reg.Mode.MANUAL_OVERRIDE: RelayMode.MANUAL_OVERRIDE,
            reg.Mode.MANAGED: RelayMode.MANAGED}
_COMMANDABLE = tuple(_BY_CODE.values())

Values = Union[List[int], List[bool]]


def mode_code(mode: Optional[RelayMode]) -> int:
    """The code of an ion-lan RelayMode: 0 for None, 255 for one this version doesn't know."""
    if mode is None:
        return reg.Mode.NONE
    return reg.Mode.__members__.get(mode.name, reg.Mode.UNKNOWN)


def _unix(moment: Optional[datetime]) -> int:
    return 0 if moment is None else max(int(moment.timestamp()), 0)


def _flag(value: Optional[bool]) -> int:
    """A boolean as a uint16 register: 1, 0, or 65535 when it's missing."""
    return reg.NO_VALUE if value is None else int(value)


@dataclass(frozen=True)
class Refusal:
    """Why a write can't be carried out: the Modbus exception and the message logged."""

    code: int
    message: str


@dataclass(frozen=True)
class Nothing:
    """A write that is taken but needs no command: what it reads is in effect already. For a relay
    group's point, the group's command_result then says done; `message` is logged once."""

    group: Optional[int] = None
    message: Optional[str] = None


class Schedule:
    """Ticks every `interval` seconds from when it was made; ticks missed while the caller was busy are skipped."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._next = time.monotonic() + interval

    async def wait(self) -> None:
        now = time.monotonic()
        if self._next <= now:
            self._next += ((now - self._next) // self.interval + 1) * self.interval
        await asyncio.sleep(self._next - now)
        self._next += self.interval


class Unit:
    """A device behind a Modbus unit id."""

    kind = ""  # "relay" or "hanblue"
    title = ""  # "relay" or "HANblue", in messages
    layouts: Dict[str, reg.Layout] = {}

    def __init__(self, settings: Union[RelaySettings, HANblueSettings], interval: float, writes: bool) -> None:
        self.settings = settings
        self.unit = settings.unit
        self.interval = interval
        self.writes = writes
        self.reachable = False
        self.failures = 0  # polls that failed, since the start
        self._down = False  # in an outage that was logged
        self._images: Dict[str, list] = {}
        self._logged: Dict[Tuple[str, int], str] = {}  # the refusal last logged for each written address

    @property
    def name(self) -> str:
        return f"[{self.settings.section}] (unit {self.unit}, {self.settings.address})"

    def changed(self) -> None:
        """Something the registers show changed: build them again on the next read."""
        self._images.clear()

    # Modbus

    def read(self, table: str, address: int, count: int) -> Union[Values, int]:
        """`count` values from `address`, or the Modbus exception code."""
        layout = self.layouts.get(table)
        if layout is None or address < 0 or count < 1 or address + count > layout.size:
            return reg.NOT_HERE
        image = self._images.get(table)
        if image is None:
            image = self._images[table] = reg.build(layout, lambda point: self.value(table, point))
        return image[address : address + count]

    def write(self, table: str, address: int, values: Sequence[Any]) -> Optional[int]:
        """Check a write and queue its commands. None when it's taken, else the Modbus exception code.
        Nothing is queued unless every value of the write is taken."""
        if not self.writes:
            return self._refuse(table, address, reg.WRITES_OFF, "writes are off (writes = off in [server])")
        layout = self.layouts.get(table)
        points = [layout.point_at(address + i) if layout else None for i in range(len(values))]
        if not values or any(p is None or p.name not in layout.writable for p in points):  # type: ignore[union-attr]
            return self._refuse(table, address, reg.NOT_HERE, f"nothing can be written at {_where(table, address)}")
        commands, nothing = [], []
        for point, value in zip(points, values, strict=True):
            outcome = self.check(point, value)  # type: ignore[arg-type]
            if isinstance(outcome, Refusal):
                return self._refuse(table, address, outcome.code, outcome.message)
            if isinstance(outcome, Nothing):
                nothing.append(outcome)
            elif outcome is not None:
                commands.append(outcome)
        if commands and not self.room_for(len(commands)):
            return self._refuse(
                table, address, reg.BUSY, f"{QUEUE_LIMIT} commands are already waiting for the {self.title}"
            )
        self._logged.pop((table, address), None)  # taken: the next refusal here is logged again
        for outcome in nothing:
            if outcome.message:
                self._once(table, address, logging.INFO, f"a write to {_where(table, address)} does nothing: "
                           f"{outcome.message}")
            self.nothing_to_do(outcome)
        for command in commands:
            self.queue(command)
        return None

    def _refuse(self, table: str, address: int, code: int, message: str) -> int:
        """Log a refusal, once while it stays the same for this address, and give its exception code."""
        self._once(table, address, logging.WARNING, f"refused a write to {_where(table, address)}: {message}")
        return code

    def _once(self, table: str, address: int, level: int, message: str) -> None:
        """Log a message about writes to an address, unless it is the one logged last for that address."""
        if self._logged.get((table, address)) != message:
            self._logged[(table, address)] = message
            log.log(level, "%s: %s.", self.name, message)

    # What each kind of device fills in

    def value(self, table: str, point: reg.Point) -> Any:
        raise NotImplementedError

    def check(self, point: reg.Point, value: Any) -> Union[Refusal, Nothing, "Command", None]:
        """A writable point's write: a Refusal, a command to queue, Nothing when what it reads is in effect
        already, or None when the write isn't a command at all (0 to coil release)."""
        raise NotImplementedError

    def nothing_to_do(self, outcome: Nothing) -> None:
        """A taken write needed no command."""

    def room_for(self, count: int) -> bool:
        return False

    def queue(self, command: "Command") -> None:
        raise NotImplementedError

    async def poll(self) -> None:
        """Read the device once, and keep what it said."""
        raise NotImplementedError

    async def run(self) -> None:
        """Poll the device every `interval` seconds, until cancelled."""
        schedule = Schedule(self.interval)
        while True:
            await self.poll()
            await schedule.wait()

    async def aclose(self) -> None:
        """Close the connection to the device."""

    def lost(self) -> None:
        """The unit's loop stopped unexpectedly: it serves no values until it reads the device again."""
        self.reachable = False
        self.changed()

    def dropped(self) -> List["Command"]:
        """The commands still waiting, which a stop drops without sending."""
        return []

    # Reachability

    def _failed(self, error: BaseException) -> None:
        """A poll failed: the unit serves no values until one succeeds."""
        self.failures += 1
        if not self._down:
            self._down = True
            log.warning(
                "%s: can't read the %s (%s). Its values read NaN and reachable 0 until it answers; trying again "
                "every %g s.", self.name, self.title, str(error).rstrip(".") or type(error).__name__, self.interval,
            )
        else:
            log.debug("%s: still can't read the %s: %s", self.name, self.title, error)
        self.reachable = False
        self.changed()

    def _recovered(self) -> None:
        if self._down:
            self._down = False
            log.info("%s: reading the %s again.", self.name, self.title)


def _where(table: str, address: int) -> str:
    """ "coil 110", "holding register 100" """
    return f"{reg.TABLE_TITLES[table].split(' (')[0].lower().rstrip('s')} {address}"


# The iON Smart Relay


@dataclass(eq=False)
class Command:
    """A command written over Modbus, for one relay group."""

    kind: str  # "switch", "mode" or "release"
    group: int
    value: Any = None  # True or False to switch; the RelayMode to set; the (mode, cause) of the lock to release

    @property
    def mode(self) -> Optional[RelayMode]:
        """The mode the command gives the group: a release gives manual_override."""
        if self.kind == "mode":
            return self.value
        return RelayMode.MANUAL_OVERRIDE if self.kind == "release" else None

    def __str__(self) -> str:
        if self.kind == "switch":
            return f"switch group {self.group} {'on' if self.value else 'off'}"
        if self.kind == "mode":
            return f"give group {self.group} the mode {self.value.value}"
        return f"release group {self.group}"


class _Refused(Exception):
    """The driver's own check refused a command when its turn came."""


class RelayUnit(Unit):
    """An iON Smart Relay: measurements per channel, and relay groups with their modes and commands."""

    kind, title = "relay", "relay"
    layouts = reg.RELAY

    def __init__(self, settings: RelaySettings, client: AsyncSmartRelay, interval: float, writes: bool) -> None:
        super().__init__(settings, interval, writes)
        self.client = client
        self.info: Optional[RelayInfo] = None
        self.reading: Optional[RelayReading] = None
        self.groups: Dict[int, RelayGroup] = {}
        self.results: Dict[int, reg.Result] = {}
        self.pending: List[Command] = []  # taken and not finished yet, in order; the first may be running
        self._commands: "asyncio.Queue[Command]" = asyncio.Queue()
        self.command_timeout = COMMAND_TIMEOUT
        self._need_info = True
        self._command_read_at = 0.0  # time.monotonic() when a command last gave a reading

    # State

    def _apply(self, reading: RelayReading) -> None:
        self.reading = reading
        self.groups = {g.group: g for g in reading.groups}
        self.reachable = True
        self.changed()

    async def poll(self) -> None:
        started = time.monotonic()
        try:
            if self._need_info:
                self.info = await self.client.info()
                self._need_info = False
                self.changed()
            reading = await self.client.read()
        except Exception as exc:  # IonLanError, or an answer nothing foresaw: keep serving, try again
            if not isinstance(exc, IonLanError) and not self._down:
                log.exception("%s: reading the relay failed unexpectedly.", self.name)
            self._need_info = True  # after an outage, it may be another relay or have new firmware
            self.reading, self.groups = None, {}
            self._failed(exc)
            return
        if self._command_read_at > started:
            return  # a command finished meanwhile, with a newer reading
        self._apply(reading)
        self._recovered()

    # Values

    def value(self, table: str, point: reg.Point) -> Any:
        name, number = point.name, point.number
        reading = self.reading if self.reachable else None
        measured = reading if reading is not None and not reading.stale else None
        if point.block.name == "device":
            if name == "reachable":
                return self.reachable
            if name == "stale":
                return reading is not None and reading.stale
            if name == "map_version":
                return reg.MAP_VERSION
            if name == "device_kind":
                return reg.DeviceKind.RELAY
            if name in ("serial_number", "firmware_version", "controller_version"):
                return getattr(self.info, name, "") or ""
            if name == "reading_time":
                return _unix(reading.time) if reading is not None else 0
            return getattr(measured, name) if measured is not None else None  # the totals
        if point.block.name == "channel":
            if reading is None:
                return 0 if name == "group" else (False if name == "relay_on" else None)
            channel = reading.channels[number - 1]
            if name in ("group", "relay_on"):
                return getattr(channel, name)
            return getattr(channel, name) if measured is not None else None
        group = self.groups.get(number) if self.reachable else None  # a group's points
        if table == reg.COILS:
            return self._on_target(number, group) if name == "on" else False
        if table == reg.HOLDING_REGISTERS:
            return mode_code(self._mode_target(number, group))
        if name == "command_result":
            return self._result(number)
        if group is None:
            return 0
        if name == "exists":
            return True
        if name == "on":
            return group.on
        if name in ("locked", "switchable"):
            return getattr(group, name)
        if name == "switch_pending":
            return group.pending is not None
        if name == "reported_mode":
            return mode_code(group.mode)
        if name == "mode_cause":
            return reg.cause_code(group.mode_cause)
        if name == "pending_mode":
            return mode_code(group.mode_pending)
        if name == "channels":
            return sum(1 << (c - 1) for c in group.channels)
        raise KeyError(name)

    def _last(self, number: int, kinds: Tuple[str, ...]) -> Optional[Command]:
        """The latest command of these kinds still waiting or running for a group."""
        for command in reversed(self.pending):
            if command.group == number and command.kind in kinds:
                return command
        return None

    def _on_target(self, number: int, group: Optional[RelayGroup]) -> bool:
        """What coil `on` reads: the latest switch command's state, else the state the relay moves the group to."""
        if group is None:
            return False
        command = self._last(number, ("switch",))
        if command is not None:
            return bool(command.value)
        return group.on if group.pending is None else group.pending

    def _mode_target(self, number: int, group: Optional[RelayGroup]) -> Optional[RelayMode]:
        """What holding register `mode` reads: the mode of the latest mode command or release, else the mode
        the group is on its way to or has, when it's one that can be written; else None."""
        if group is None:
            return None
        command = self._last(number, ("mode", "release"))
        if command is not None:
            return command.mode
        mode = group.mode if group.mode_pending is None else group.mode_pending
        return mode if mode in _COMMANDABLE else None

    def _result(self, number: int) -> reg.Result:
        if any(c.group == number for c in self.pending):
            return reg.Result.RUNNING
        return self.results.get(number, reg.Result.IDLE)

    # Writes

    def check(self, point: reg.Point, value: Any) -> Union[Refusal, Nothing, Command, None]:
        if point.name == "mode":
            return self._check_mode(point.number, value)
        if point.name == "on":
            return self._check_switch(point.number, bool(value))
        return self._check_release(point.number, bool(value))

    def _group(self, number: int) -> Union[RelayGroup, Refusal]:
        if not self.reachable or self.reading is None:
            return Refusal(reg.NO_READING, "the driver has no current reading of the relay: it can't be reached, "
                           "or the driver has just started")
        group = self.groups.get(number)
        if group is None:
            existing = ", ".join(str(g) for g in sorted(self.groups)) or "none"
            return Refusal(reg.NOT_HERE, f"group {number} doesn't exist: no channel is in it (the groups: {existing})")
        return group

    def _locked(self, group: RelayGroup) -> bool:
        """Locked, and no release waiting for it."""
        return group.locked and self._last(group.group, ("release",)) is None

    def _check_switch(self, number: int, on: bool) -> Union[Refusal, Nothing, Command]:
        group = self._group(number)
        if isinstance(group, Refusal):
            return group
        if self._locked(group):
            return Refusal(reg.REFUSED, f"group {number} is locked ({_mode_name(group)}): it takes no switch command "
                           f"until it is released with coil {_release_coil(number)}")
        command = self._last(number, ("mode", "release"))
        if command is not None:
            mode: Optional[RelayMode] = command.mode
        elif group.mode_pending is not None:
            return Refusal(reg.BUSY, f"group {number} has a mode change under way (to {group.mode_pending.value}), "
                           "so it takes no switch command yet; try again in a moment")
        else:
            mode = group.mode
        if mode not in _SWITCHABLE:
            return Refusal(reg.REFUSED, f"group {number} is in {_mode_text(mode, group)}, which takes no switch "
                           f"command: write 2 (manual_override) to holding register {_mode_register(number)} first")
        if on == self._on_target(number, group):
            return Nothing(number)
        return Command("switch", number, on)

    def _check_mode(self, number: int, code: int) -> Union[Refusal, Nothing, Command]:
        mode = _BY_CODE.get(code)  # type: ignore[call-overload]
        if mode is None:
            return Refusal(reg.BAD_VALUE, f"{code} isn't a mode that can be written: write 1 (schedule), "
                           "2 (manual_override) or 3 (managed)")
        group = self._group(number)
        if isinstance(group, Refusal):
            return group
        if self._locked(group):
            return Refusal(reg.REFUSED, f"group {number} is locked ({_mode_name(group)}): it takes no mode, not even "
                           f"manual_override, until it is released with coil {_release_coil(number)}")
        under_way = group.mode_pending
        if self._last(number, ("mode", "release")) is None and under_way not in (None, mode):
            return Refusal(reg.BUSY, f"group {number} has a mode change under way (to {under_way.value}); try "
                           "again in a moment")
        if mode is self._mode_target(number, group):
            return Nothing(number)
        return Command("mode", number, mode)

    def _check_release(self, number: int, release: bool) -> Union[Refusal, Nothing, Command, None]:
        if not release:
            return None  # writing 0 does nothing, whatever the group's state: a PLC may reset its output
        group = self._group(number)
        if isinstance(group, Refusal):
            return group
        if self._last(number, ("release",)) is not None:
            return Nothing(number)  # on its way
        if not group.locked:
            return Nothing(number, f"group {number} isn't locked, so there is nothing to release")
        return Command("release", number, (group.mode, group.mode_cause))  # the lock it releases

    def nothing_to_do(self, outcome: Nothing) -> None:
        number = outcome.group
        if number is not None and not any(c.group == number for c in self.pending):
            self.results[number] = reg.Result.DONE
            self.changed()

    def room_for(self, count: int) -> bool:
        return len(self.pending) + count <= QUEUE_LIMIT

    def queue(self, command: Command) -> None:
        log.info("%s: %s (written over Modbus).", self.name, command)
        self.pending.append(command)
        self._commands.put_nowait(command)
        self.changed()

    # Commands

    async def run(self) -> None:
        worker = asyncio.create_task(self._work(), name=f"ion-modbus commands, unit {self.unit}")
        try:
            await super().run()
        finally:
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass

    async def _work(self) -> None:
        """Carry the commands out, one after the other, in the order they were written."""
        while True:
            command = await self._commands.get()
            try:
                self.results[command.group] = await self._carry_out(command)
            except Exception:  # _carry_out() catches what the command raises; this is a last guard
                log.exception("%s: couldn't %s.", self.name, command)
                self.results[command.group] = reg.Result.FAILED
            finally:
                if command in self.pending:
                    self.pending.remove(command)
                self.changed()

    def lost(self) -> None:
        self.reading, self.groups, self._need_info = None, {}, True
        super().lost()

    def dropped(self) -> List[Command]:
        return list(self.pending)

    async def _carry_out(self, command: Command) -> reg.Result:
        try:
            reading = await self._send(command)
        except (RelayModeError, GroupError, _Refused) as exc:  # RelayLockedError is a RelayModeError
            log.warning("%s: couldn't %s: %s", self.name, command, exc)
            return reg.Result.REFUSED
        except CommandTimeoutError as exc:
            log.warning("%s: %s: %s", self.name, command, exc)
            return reg.Result.TIMEOUT
        except IonLanError as exc:
            log.warning("%s: couldn't %s: %s", self.name, command, exc)
            return reg.Result.FAILED
        except Exception:  # never stop the commands
            log.exception("%s: couldn't %s.", self.name, command)
            return reg.Result.FAILED
        if reading is not None:
            self._command_read_at = time.monotonic()
            self._apply(reading)
        log.info("%s: %s: done.", self.name, command)
        return reg.Result.DONE

    async def _send(self, command: Command) -> Optional[RelayReading]:
        number = command.group
        if command.kind == "switch":
            # ion-lan reads the groups first and refuses a group that is locked or in the wrong mode.
            switch = self.client.turn_on if command.value else self.client.turn_off
            return await switch(number, timeout=self.command_timeout)
        # ion-lan takes manual_override for a locked group as its release, so the groups are read again
        # now, not taken from the last poll: only coil `release` may release a lock.
        groups = {g.group: g for g in await self.client.read_groups()}
        group = groups.get(number)
        if group is None:
            raise GroupError(f"Group {number} has no channels any more, so it doesn't exist.")
        if command.kind == "release":
            if not group.locked:
                log.info("%s: group %d isn't locked any more: nothing to release.", self.name, number)
                return None
            if (group.mode, group.mode_cause) != command.value:  # a lock the writer didn't see
                raise _Refused(f"group {number} locked again ({_mode_name(group)}) since the release was written; "
                               "write the release again to release this lock")
            return await self.client.set_mode(RelayMode.MANUAL_OVERRIDE, number, timeout=self.command_timeout)
        if group.locked:
            raise _Refused(f"group {number} is locked ({_mode_name(group)}); only its release coil releases it")
        return await self.client.set_mode(command.value, number, timeout=self.command_timeout)

    async def aclose(self) -> None:
        await self.client.aclose()


def _mode_name(group: RelayGroup) -> str:
    """ "fault_overvoltage", as the relay names the mode """
    return f"{group.mode.value}_{group.mode_cause}" if group.mode_cause else group.mode.value


def _mode_text(mode: Optional[RelayMode], group: RelayGroup) -> str:
    if mode is None:
        return "an unknown mode"
    return _mode_name(group) if mode is group.mode else mode.value


def _release_coil(number: int) -> int:
    return reg.RELAY[reg.COILS].blocks[0].base + 10 * (number - 1) + 1


def _mode_register(number: int) -> int:
    return reg.RELAY[reg.HOLDING_REGISTERS].blocks[0].base + 10 * (number - 1)


# The HANblue


class HANblueUnit(Unit):
    """A HANblue: the readings of the electricity meter it is plugged into. Nothing can be written."""

    kind, title = "hanblue", "HANblue"
    layouts = reg.HANBLUE

    def __init__(self, settings: HANblueSettings, client: AsyncHANblue, interval: float, writes: bool) -> None:
        super().__init__(settings, interval, writes)
        self.client = client
        self.info: Optional[HANblueInfo] = None
        self.reading: Optional[MeterReading] = None

    async def poll(self) -> None:
        try:
            info = await self.client.info()
            try:
                reading: Optional[MeterReading] = await self.client.read()
            except NoDataError:  # it answers, but hasn't read the meter yet
                reading = None
        except Exception as exc:
            if not isinstance(exc, IonLanError) and not self._down:
                log.exception("%s: reading the HANblue failed unexpectedly.", self.name)
            self.reading = None
            self._failed(exc)
            return
        self.info, self.reading, self.reachable = info, reading, True
        self.changed()
        self._recovered()

    def value(self, table: str, point: reg.Point) -> Any:
        name, number = point.name, point.number
        info = self.info if self.reachable else None
        reading = self.reading if self.reachable else None
        if point.block.name == "phase":
            phases = {p.phase: p for p in reading.phases} if reading is not None else {}
            return getattr(phases.get(number), name, None)
        if point.block.name == "tariff":
            tariffs = {t.tariff: t for t in reading.tariffs} if reading is not None else {}
            return getattr(tariffs.get(number), name, None)
        if name == "reachable":
            return self.reachable
        if name == "map_version":
            return reg.MAP_VERSION
        if name == "device_kind":
            return reg.DeviceKind.HANBLUE
        if name == "device_id":
            return self.info.device_id if self.info is not None else ""
        if name == "read_interval":
            return info.read_interval if info is not None else None
        if name == "cloud_connected":
            connected = info.cloud_connected if info is not None else None
            return bool(connected) if table == reg.DISCRETE_INPUTS else _flag(connected)
        if name == "supply_on":
            supply = reading.supply_on if reading is not None else None
            return supply is True if table == reg.DISCRETE_INPUTS else _flag(supply)
        if name == "reading_time":
            return _unix(reading.time) if reading is not None else 0
        if name == "active_tariff":
            return (reading.active_tariff or 0) if reading is not None else 0
        return getattr(reading, name) if reading is not None else None  # the totals

    def check(self, point: reg.Point, value: Any) -> Union[Refusal, Nothing, Command, None]:
        raise AssertionError("a HANblue has nothing to write")  # pragma: no cover: no layout lists a writable point

    async def aclose(self) -> None:
        await self.client.aclose()
