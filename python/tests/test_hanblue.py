"""AsyncHANblue against the simulator: readings, info and watch()."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator, Callable, List

import pytest

from ion_lan import AsyncHANblue, AsyncSmartRelay, DeviceError, NoDataError

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")
pytestmark = pytest.mark.anyio

Simulate = Callable[..., Any]
TICK = 0.05  # the polling interval in these tests, shortened from 10 s or more


def connect(server: Any) -> AsyncHANblue:
    hanblue = AsyncHANblue("127.0.0.1", port=server.port)
    hanblue._min_interval = TICK
    return hanblue


async def take(stream: AsyncIterator[Any], count: int, timeout: float = 3.0) -> List[Any]:
    """The next `count` items of a stream, or fewer if `timeout` seconds pass first."""
    items: List[Any] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while len(items) < count:
        try:
            items.append(await asyncio.wait_for(stream.__anext__(), max(deadline - loop.time(), 0)))
        except asyncio.TimeoutError:
            break
    return items


async def test_reading_and_info(simulate: Simulate) -> None:
    async with connect(simulate(ion_sim.HANblueDevice(phases=3))) as hanblue:
        reading = await hanblue.read()
        assert [p.phase for p in reading.phases] == [1, 2, 3]
        assert [p.power_factor for p in reading.phases] == [0.93, 0.93, 0.93]
        assert reading.supply_on is True and reading.time is not None
        assert reading.active_power is not None and reading.active_power > 0
        assert reading.energy_imported is not None and reading.energy_imported > 4_000_000  # Wh
        assert [t.tariff for t in reading.tariffs] == [1, 2, 3, 4, 5, 6]
        info = await hanblue.info()
        assert (info.device_id, info.cloud_connected, info.read_interval) == ("sim-hanblue-0001", True, 60.0)


async def test_single_phase_meter(simulate: Simulate) -> None:
    async with connect(simulate(ion_sim.HANblueDevice(phases=1))) as hanblue:
        reading = await hanblue.read()
    assert [p.phase for p in reading.phases] == [1]
    assert reading.phases[0].voltage is not None and 225 < reading.phases[0].voltage < 240


async def test_no_reading_yet(simulate: Simulate) -> None:
    server = simulate(ion_sim.HANblueDevice())
    server.device.control({"snapshot": {}})  # what the HANblue sends before its first meter read
    async with connect(server) as hanblue:
        with pytest.raises(NoDataError):
            await hanblue.read()


async def test_watch_yields_each_meter_reading_once(simulate: Simulate) -> None:
    server = simulate(ion_sim.HANblueDevice(refresh=1))  # the simulated meter's time moves in whole seconds
    async with connect(server) as hanblue:
        stream = hanblue.watch(TICK)
        readings = await take(stream, 2, timeout=3.5)
        await stream.aclose()
    times = [r.time for r in readings]
    assert len(times) == 2 and times[0] < times[1]


async def test_watch_waits_for_the_first_reading(
    simulate: Simulate, caplog: pytest.LogCaptureFixture
) -> None:
    server = simulate(ion_sim.HANblueDevice())
    server.device.control({"snapshot": {}})
    async with connect(server) as hanblue:
        stream = hanblue.watch(TICK)
        with caplog.at_level(logging.INFO, logger="ion_lan"):
            pending = asyncio.ensure_future(stream.__anext__())
            await asyncio.sleep(0.2)
            assert not pending.done()
            server.device.control({"snapshot": None})  # the HANblue reads the meter
            reading = await asyncio.wait_for(pending, 3)
        await stream.aclose()
    assert reading.active_power is not None
    logged = [r.getMessage() for r in caplog.records]
    assert any("can't get meter readings" in m and "no meter reading yet" in m for m in logged)
    assert any("getting meter readings again" in m for m in logged)


async def test_watch_without_a_meter_clock_compares_values(simulate: Simulate) -> None:
    server = simulate(ion_sim.HANblueDevice())
    server.device.control({"snapshot": {"total": {"activePower": 1000000}}})  # a meter without a clock
    async with connect(server) as hanblue:
        stream = hanblue.watch(TICK)
        first = await stream.__anext__()
        second = asyncio.ensure_future(stream.__anext__())
        await asyncio.sleep(0.3)  # several polls of the same values
        assert not second.done()  # the same values again are not a new reading
        server.device.control({"snapshot": {"total": {"activePower": 2000000}}})
        changed = await asyncio.wait_for(second, 3)
        await stream.aclose()
    assert first.time is None
    assert (first.active_power, changed.active_power) == (1000.0, 2000.0)


def test_watch_interval_and_settings() -> None:
    hanblue = AsyncHANblue("10.0.0.2")
    for interval in (9.9, 0, float("nan"), True):
        with pytest.raises(ValueError, match="at least 10 seconds"):
            hanblue.watch(interval)  # type: ignore[arg-type]
    hanblue.watch(10)
    assert hanblue.url == "http://10.0.0.2:80"
    assert AsyncHANblue("10.0.0.2:8081").url == "http://10.0.0.2:8081"
    with pytest.raises(ValueError):
        AsyncHANblue("https://10.0.0.2")  # the HANblue serves plain HTTP only


async def test_wrong_kind_of_device(simulate: Simulate) -> None:
    relay = simulate()
    async with AsyncHANblue("127.0.0.1", port=relay.port) as hanblue:
        with pytest.raises(DeviceError, match="doesn't support"):
            await hanblue.read()
    meter = simulate(ion_sim.HANblueDevice())
    async with AsyncSmartRelay("127.0.0.1", port=meter.port, https=False) as relay_client:
        with pytest.raises(DeviceError, match="redirected"):
            await relay_client.read()
