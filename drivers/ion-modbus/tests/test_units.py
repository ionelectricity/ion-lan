"""A relay unit with a stand-in for ion-lan's client, for what the simulator can't time: a reading that comes
back after a command's, errors nobody foresaw, a loop that stops, and stopping with commands waiting."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, List, Optional

import pytest
from ion_lan import ChannelReading, RelayGroup, RelayInfo, RelayMode, RelayReading

from ion_modbus import registers as reg
from ion_modbus.config import Config, RelaySettings, ServerSettings
from ion_modbus.server import Service
from ion_modbus.units import RelayUnit

pytestmark = pytest.mark.anyio
SETTINGS = RelaySettings("relay 1", 1, "192.0.2.1")


class FakeRelay:
    """Answers like AsyncSmartRelay, from a state the test sets. `hold` makes read() wait, with the state it
    found when it was called; `fail` makes the next switch raise it."""

    def __init__(self) -> None:
        self.on = True
        self.mode = RelayMode.MANUAL_OVERRIDE
        self.hold: Optional[asyncio.Event] = None
        self.fail: Optional[BaseException] = None
        self.sent: List[Any] = []

    def _reading(self) -> RelayReading:
        group = RelayGroup(1, (1, 2, 3, 4), self.on, None, self.mode, None, None)
        channels = tuple(
            ChannelReading(n, 1, self.on, 230.0, 1.0, 230.0, 230.0, 1.0, 50.0, 0.0, 0.0, 0.0, 0.0) for n in (1, 2, 3, 4)
        )
        return RelayReading(datetime.now(timezone.utc), False, channels, (group,), 920.0, 0.0, 0.0)

    async def info(self) -> RelayInfo:
        return RelayInfo("SN1", "2.3.0", "1.4.2", ("ethernet",), False, None)

    async def read(self) -> RelayReading:
        reading = self._reading()
        if self.hold is not None:
            await self.hold.wait()
        return reading

    async def read_groups(self) -> Any:
        return self._reading().groups

    async def turn_off(self, *groups: int, timeout: float = 10) -> RelayReading:
        return await self._switch(False, groups)

    async def turn_on(self, *groups: int, timeout: float = 10) -> RelayReading:
        return await self._switch(True, groups)

    async def _switch(self, on: bool, groups: Any) -> RelayReading:
        if self.fail is not None:
            error, self.fail = self.fail, None
            raise error
        self.sent.append((on, groups))
        self.on = on
        return self._reading()

    async def set_mode(self, mode: RelayMode, *groups: int, timeout: float = 10) -> RelayReading:
        self.mode = mode
        return self._reading()

    async def aclose(self) -> None:
        pass


async def until(check: Any, timeout: float = 5.0) -> None:
    for _ in range(int(timeout / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never")


async def test_a_reading_older_than_a_command_s_is_dropped() -> None:
    relay = FakeRelay()
    unit = RelayUnit(SETTINGS, relay, 3.0, True)  # type: ignore[arg-type]
    await unit.poll()
    assert unit.read(reg.DISCRETE_INPUTS, 101, 1) == [True]
    relay.hold = asyncio.Event()
    poll = asyncio.create_task(unit.poll())  # reads "on", and waits
    await asyncio.sleep(0.01)
    worker = asyncio.create_task(unit._work())
    try:
        assert unit.write(reg.COILS, 100, [False]) is None
        await until(lambda: unit.results.get(1) == reg.Result.DONE)
        assert unit.read(reg.DISCRETE_INPUTS, 101, 1) == [False]
        relay.hold.set()
        await poll  # its reading, older than the command's, is dropped
        assert unit.read(reg.DISCRETE_INPUTS, 101, 1) == [False]
        relay.hold = None
        await unit.poll()  # a newer one is kept
        assert unit.read(reg.DISCRETE_INPUTS, 101, 1) == [False] and unit.reachable
    finally:
        worker.cancel()


async def test_an_error_nobody_foresaw_fails_one_command_only(caplog: pytest.LogCaptureFixture) -> None:
    relay = FakeRelay()
    unit = RelayUnit(SETTINGS, relay, 3.0, True)  # type: ignore[arg-type]
    await unit.poll()
    worker = asyncio.create_task(unit._work())
    try:
        relay.fail = RuntimeError("an answer nobody foresaw")
        assert unit.write(reg.COILS, 100, [False]) is None
        await until(lambda: not unit.pending)
        assert unit.read(reg.INPUT_REGISTERS, 104, 1) == [reg.Result.FAILED]
        assert "couldn't switch group 1 off" in caplog.text and "an answer nobody foresaw" in caplog.text
        assert unit.write(reg.COILS, 100, [False]) is None  # the next one goes through
        await until(lambda: not unit.pending)
        assert unit.read(reg.INPUT_REGISTERS, 104, 1) == [reg.Result.DONE] and relay.sent == [(False, (1,))]
    finally:
        worker.cancel()


async def test_unexpected_poll_errors_are_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    relay = FakeRelay()
    unit = RelayUnit(SETTINGS, relay, 3.0, True)  # type: ignore[arg-type]

    async def broken() -> None:
        raise KeyError("a field nobody foresaw")

    relay.read = broken  # type: ignore[method-assign]
    for _ in range(3):
        await unit.poll()
    assert caplog.text.count("Traceback") == 1 and unit.failures == 3 and not unit.reachable


async def test_a_unit_whose_loop_stops_starts_again(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    relay = FakeRelay()
    service = Service(
        Config(ServerSettings(port=0, writes=True, relay_interval=0.05), (SETTINGS,)), relay_client=lambda _: relay
    )
    await service.start()
    try:
        unit = service.units[1]
        await until(lambda: unit.reachable)
        original, runs = unit.run, []

        async def run() -> None:
            runs.append(1)
            if len(runs) == 1:
                raise RuntimeError("a bug")
            await original()

        unit.run = run  # type: ignore[method-assign]
        service._tasks[0].cancel()  # start the supervised loop again, with the broken run()
        service._tasks[0] = asyncio.create_task(service._supervise(unit))
        await until(lambda: len(runs) == 2)
        assert "its loop stopped. It serves no values, and starts again in 0.05 s" in caplog.text
        await until(lambda: unit.reachable)
    finally:
        await service.stop()


async def test_stopping_with_commands_waiting(caplog: pytest.LogCaptureFixture) -> None:
    relay = FakeRelay()
    relay.mode = RelayMode.SCHEDULE
    service = Service(
        Config(ServerSettings(port=0, writes=True, relay_interval=0.05), (SETTINGS,)), relay_client=lambda _: relay
    )
    await service.start()
    unit = service.units[1]
    await until(lambda: unit.reachable)
    block = asyncio.Event()

    async def slow(mode: RelayMode, *groups: int, timeout: float = 10) -> Any:
        await block.wait()

    relay.set_mode = slow  # type: ignore[method-assign]
    assert unit.write(reg.HOLDING_REGISTERS, 100, [reg.Mode.MANUAL_OVERRIDE]) is None
    assert unit.write(reg.COILS, 100, [False]) is None
    await asyncio.sleep(0.05)
    await service.stop()
    expected = "stopped with these commands waiting or under way: give group 1 the mode manual_override; switch"
    assert expected in caplog.text
    assert relay.sent == []
