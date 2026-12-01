"""AsyncSmartRelay.watch() and .events() against the simulator."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator, Callable, List

import pytest

from ion_lan import (
    AsyncSmartRelay,
    DeviceConnectionError,
    DeviceEvent,
    DeviceEventKind,
    EventCursor,
    EventLog,
    PowerQualityEvent,
    PowerQualityKind,
    RelayChange,
    RelayChanged,
    RelayMode,
    _wire,
)

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")
pytestmark = pytest.mark.anyio

Simulate = Callable[..., Any]
TICK = 0.05  # the polling interval in these tests, shortened from 3 s


def connect(server: Any) -> AsyncSmartRelay:
    relay = AsyncSmartRelay("127.0.0.1", port=server.port, https=False)
    relay._min_interval, relay._confirm_interval, relay._mode_change_gap = TICK, TICK, 0.1
    relay._record_retry_delay = 0.01
    return relay


def device(**options: Any) -> Any:
    return ion_sim.RelayDevice(**{"refresh": 0.1, "apply_delay": 0.1, **options})


async def take(stream: AsyncIterator[Any], count: int, timeout: float = 3.0) -> List[Any]:
    """The next `count` items of a stream, or fewer if `timeout` seconds pass first.
    A timeout ends the stream."""
    items: List[Any] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while len(items) < count:
        try:
            items.append(await asyncio.wait_for(stream.__anext__(), max(deadline - loop.time(), 0)))
        except asyncio.TimeoutError:
            break
    return items


async def until(condition: Callable[[], bool], timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        assert loop.time() < deadline, "timed out"
        await asyncio.sleep(0.01)


def messages(caplog: pytest.LogCaptureFixture) -> List[str]:
    return [record.getMessage() for record in caplog.records]


async def test_watch_yields_each_new_reading_once(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        stream = relay.watch(TICK)  # polls twice for every refresh of the simulated relay
        readings = await take(stream, 3)
        await stream.aclose()
    times = [r.time for r in readings]
    assert len(times) == 3 and times == sorted(set(times))


async def test_watch_repeats_stale_readings(simulate: Simulate) -> None:
    server = simulate(device())
    server.device.refresh = 1e9  # the measurements stop changing
    async with connect(server) as relay:
        assert len(await take(relay.watch(TICK), 3, timeout=0.5)) == 1
        server.device.control({"data_state": "very_old"})
        stream = relay.watch(TICK)
        stale = await take(stream, 3)
        await stream.aclose()
    assert len(stale) == 3 and all(r.stale for r in stale)


async def test_watch_rides_out_an_outage(simulate: Simulate, caplog: pytest.LogCaptureFixture) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.read()  # the group map is read once, before the outage
        server.device.control({"drop": 2})  # the next reading fails, and so does its retry
        with caplog.at_level(logging.INFO, logger="ion_lan"):
            stream = relay.watch(TICK)
            readings = await take(stream, 1)
            await stream.aclose()
    assert len(readings) == 1
    assert any("can't get readings" in m and "Trying again every 0.05 s" in m for m in messages(caplog))
    assert any("getting readings again" in m for m in messages(caplog))


async def test_streams_without_retry_raise(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.read()
        for stream in (relay.watch(TICK, retry=False), relay.events(interval=TICK, retry=False)):
            server.device.control({"drop": 2})
            with pytest.raises(DeviceConnectionError):
                await stream.__anext__()


def test_intervals_and_cursors_are_checked() -> None:
    relay = AsyncSmartRelay("10.0.0.2")
    for interval in (2.9, 0, -3, float("nan"), True, "3"):
        with pytest.raises(ValueError, match="at least 3 seconds"):
            relay.watch(interval)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="at least 3 seconds"):
            relay.events(interval=interval)  # type: ignore[arg-type]
    for start in ((1,), (1, -1), (1.0, 2), {"system": 1}, (True, 0), [1, 2]):
        with pytest.raises(ValueError, match="start must be an EventCursor"):
            relay.events(start)  # type: ignore[arg-type]
    relay.events((5, 6))  # a plain tuple works too


async def test_events_from_now_on(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        server.device.control({"pq_event": {"channel": 1, "type": "SWELL"}})  # earlier: not reported
        stream = relay.events(interval=TICK)
        first = asyncio.ensure_future(stream.__anext__())
        await until(lambda: server.device.max_in_flight > 0 and server.device.in_flight == 0)
        server.device.control({"pq_event": {"channel": 2, "type": "DIP", "duration": 80, "value": 190.5}})
        event = await asyncio.wait_for(first, 3)
        await stream.aclose()
    assert isinstance(event, PowerQualityEvent)
    assert (event.channel, event.kind) == (2, PowerQualityKind.DIP)
    assert (event.duration, event.voltage) == (0.08, 190.5)
    assert event.cursor == EventCursor(system=2, power_quality=2)


async def test_events_from_both_logs_in_order_and_resumable(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 3)
        interruption = {"channel": 1, "type": "INTERRUPT", "duration": 1500, "value": 0.0}
        server.device.control({"pq_event": interruption})
        await asyncio.sleep(0.02)
        await relay.turn_on(3)
        await asyncio.sleep(0.02)
        server.device.control({"system_event": "TIMECHANGED"})
        await asyncio.sleep(0.02)
        server.device.control({"pq_event": {"channel": 4, "type": "SWELL", "value": 255.0}})

        stream = relay.events(EventCursor(0, 0), interval=TICK)
        events = await take(stream, 6)
        await stream.aclose()
        later = relay.events(events[2].cursor, interval=TICK)  # as after a restart
        resumed = await take(later, 3)
        await later.aclose()

    assert len(events) == 6
    assert [e.time for e in events] == sorted(e.time for e in events)
    assert sorted((e.log.value, e.index) for e in events) == [
        ("power_quality", 0), ("power_quality", 1), ("system", 0), ("system", 1), ("system", 2), ("system", 3)
    ]
    change = next(e for e in events if isinstance(e, RelayChanged))
    assert change.changes == (RelayChange(channel=3, on=True),)
    assert change.before == (True, True, False, False) and change.after == (True, True, True, False)
    kinds = [e.kind for e in events if isinstance(e, DeviceEvent)]
    assert kinds == [
        DeviceEventKind.POWER_UP,
        DeviceEventKind.CLOCK_SYNCHRONIZED,
        DeviceEventKind.CLOCK_CHANGED,
    ]
    assert events[-1].cursor == EventCursor(system=4, power_quality=2)
    assert [(e.log, e.index) for e in resumed] == [(e.log, e.index) for e in events[3:]]


async def test_events_resume_after_an_outage_without_repeats(
    simulate: Simulate, caplog: pytest.LogCaptureFixture
) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        stream = relay.events(EventCursor(0, 0), interval=TICK)
        with caplog.at_level(logging.WARNING, logger="ion_lan"):
            events = await take(stream, 1)  # the next record is already read ahead
            server.device.control({"drop": 2, "system_event": "TIMECHANGED"})  # the next poll fails
            events += await take(stream, 2)
            await stream.aclose()
    assert [(e.log, e.index) for e in events] == [(EventLog.SYSTEM, i) for i in range(3)]
    assert any("can't get events" in m for m in messages(caplog))


async def test_unreadable_records_are_skipped(simulate: Simulate, caplog: pytest.LogCaptureFixture) -> None:
    server = simulate(device())
    server.device.control({"damage": [{"log": "EVENTS", "index": 1}], "system_event": "TIMECHANGED"})
    async with connect(server) as relay:
        with caplog.at_level(logging.WARNING, logger="ion_lan"):
            stream = relay.events(EventCursor(0, 0), interval=TICK)
            events = await take(stream, 2)
            await stream.aclose()
    assert [e.index for e in events] == [0, 2]
    assert events[-1].cursor == EventCursor(system=3, power_quality=0)
    assert any("skipped record 1 of the system event log" in m for m in messages(caplog))


async def test_overwritten_records_are_reported(
    simulate: Simulate, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_wire.LOG_SIZE, _wire.POWER_QUALITY_LOG, 4)  # a small log, so it wraps around
    server = simulate(device())
    server.device.control({"log_sizes": {"EVEPQI": 4}, "pq_burst": 10})
    async with connect(server) as relay:
        with caplog.at_level(logging.WARNING, logger="ion_lan"):
            stream = relay.events(EventCursor(system=2, power_quality=3), interval=TICK)
            events = await take(stream, 4)
            await stream.aclose()
    assert [e.index for e in events] == [6, 7, 8, 9]
    assert any("3 records of the power-quality log were overwritten" in m for m in messages(caplog))


async def test_a_cursor_from_another_relay_starts_over(
    simulate: Simulate, caplog: pytest.LogCaptureFixture
) -> None:
    async with connect(simulate(device())) as relay:
        with caplog.at_level(logging.WARNING, logger="ion_lan"):
            stream = relay.events(EventCursor(system=500, power_quality=0), interval=TICK)
            events = await take(stream, 2)
            await stream.aclose()
    assert [(e.log, e.index) for e in events] == [(EventLog.SYSTEM, 0), (EventLog.SYSTEM, 1)]
    assert any("fewer than the cursor expects (500)" in m for m in messages(caplog))


async def test_a_log_that_does_not_answer_is_tried_again_not_skipped(
    simulate: Simulate, caplog: pytest.LogCaptureFixture
) -> None:
    server = simulate(device())
    server.device.control({"unanswered": 4})  # more failures than one poll's three tries
    async with connect(server) as relay:
        with caplog.at_level(logging.WARNING, logger="ion_lan"):
            stream = relay.events(EventCursor(0, 0), interval=TICK)
            events = await take(stream, 2)
            await stream.aclose()
    assert [e.index for e in events] == [0, 1]  # nothing lost
    assert any("can't get events" in m and "couldn't read record 0" in m for m in messages(caplog))
    assert not any("skipped" in m for m in messages(caplog))
