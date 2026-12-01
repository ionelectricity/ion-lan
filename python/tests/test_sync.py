"""The synchronous SmartRelay and HANblue against the simulator, without asyncio in the test."""

from __future__ import annotations

import _thread
import gc
import itertools
import logging
import threading
import time
from typing import Any, Callable, Iterator, List

import pytest

from ion_lan import (
    HANblue,
    NoDataError,
    NotSupportedError,
    PowerQualityEvent,
    RelayMode,
    RelayModeError,
    SmartRelay,
)

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")

Simulate = Callable[..., Any]
TICK = 0.05  # polling interval in these tests, shortened from 3 s


def relay_for(server: Any) -> SmartRelay:
    relay = SmartRelay("127.0.0.1", port=server.port, https=False)
    twin = relay._async
    twin._min_interval, twin._confirm_interval, twin._mode_change_gap = TICK, TICK, 0.1
    return relay


def device(**options: Any) -> Any:
    return ion_sim.RelayDevice(**{"refresh": 0.1, "apply_delay": 0.1, **options})


def loop_threads() -> List[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("ion-lan ")]


def first(stream: Iterator[Any], count: int) -> List[Any]:
    items = list(itertools.islice(stream, count))
    stream.close()  # type: ignore[attr-defined]
    return items


def test_reads_and_commands(simulate: Simulate) -> None:
    with relay_for(simulate(device())) as relay:
        assert [g.group for g in relay.read_groups()] == [1, 2, 3, 4]
        assert relay.info().serial_number == "SIM00001"
        assert relay.url.startswith("http://127.0.0.1:")
        with pytest.raises(RelayModeError):
            relay.turn_on(3)
        reading = relay.set_mode(RelayMode.MANUAL_OVERRIDE, 3, 4)
        assert [g.mode for g in reading.groups[2:]] == [RelayMode.MANUAL_OVERRIDE] * 2
        assert relay.turn_on(3).channel(3).relay_on is True
        reading = relay.switch({3: False, 4: True})
        assert [c.relay_on for c in reading.channels] == [True, True, False, True]
        assert relay.turn_off(4).group(4).on is False
        with pytest.raises(NotSupportedError):
            relay.https_certificate()


def test_streams_are_plain_iterators(simulate: Simulate) -> None:
    server = simulate(device())
    with relay_for(server) as relay:
        readings = first(relay.watch(TICK), 2)
        assert len(readings) == 2 and readings[0].time < readings[1].time
        server.device.control({"pq_event": {"channel": 3, "type": "SWELL", "value": 253.0}})
        stream = relay.events((0, 0), interval=TICK)
        events = list(itertools.islice(stream, 3))  # the two power-up records, then the swell
        assert isinstance(events[2], PowerQualityEvent) and events[2].channel == 3
        stream.close()
        assert relay.read().channel(1).relay_on is True  # still usable after a stream is closed


def test_hanblue(simulate: Simulate) -> None:
    server = simulate(ion_sim.HANblueDevice(phases=1))
    with HANblue("127.0.0.1", port=server.port) as hanblue:
        assert [p.phase for p in hanblue.read().phases] == [1]
        assert hanblue.info().read_interval == 60.0
        server.device.control({"snapshot": {}})
        with pytest.raises(NoDataError):
            hanblue.read()


def test_close_stops_the_thread_and_the_client_can_restart(simulate: Simulate) -> None:
    server = simulate(device())
    relay = relay_for(server)
    before = len(loop_threads())
    relay.read()
    assert len(loop_threads()) == before + 1
    relay.close()
    assert len(loop_threads()) == before
    relay.close()  # closing twice is fine
    assert relay.read().channel(2).active_power < 0  # used again: starts a new thread
    relay.close()
    assert len(loop_threads()) == before


def test_a_dropped_client_stops_its_thread(simulate: Simulate) -> None:
    server = simulate(device())
    before = len(loop_threads())
    relay = relay_for(server)
    relay.read()
    del relay
    gc.collect()
    assert len(loop_threads()) == before


def test_close_ends_a_stream_that_another_thread_waits_on(
    simulate: Simulate, caplog: pytest.LogCaptureFixture
) -> None:
    server = simulate(device())
    relay = relay_for(server)
    outcome: List[BaseException] = []
    started = threading.Event()

    def follow() -> None:
        started.set()
        try:
            for _ in relay.events():  # no event comes, so the thread waits between polls
                pass
        except BaseException as exc:
            outcome.append(exc)

    thread = threading.Thread(target=follow)
    with caplog.at_level(logging.DEBUG, logger="asyncio"):
        thread.start()
        started.wait()
        time.sleep(0.3)  # several polls
        relay.close()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert [type(exc) for exc in outcome] == [RuntimeError]
    assert "closed" in str(outcome[0])
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []


def test_shared_by_threads(simulate: Simulate) -> None:
    server = simulate(device())
    server.device.control({"delay": 0.01})
    errors: List[BaseException] = []
    with relay_for(server) as relay:

        def work() -> None:
            try:
                for _ in range(5):
                    relay.read()
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        workers = [threading.Thread(target=work) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
    assert errors == []
    assert server.device.max_in_flight == 1  # still one request at a time


def test_bad_arguments_fail_at_once() -> None:
    with pytest.raises(ValueError):
        SmartRelay("")
    relay = SmartRelay("10.0.0.2")
    with pytest.raises(ValueError, match="at least 3 seconds"):
        relay.watch(1)
    with pytest.raises(ValueError, match="start must be an EventCursor"):
        relay.events(start=(1,))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="at least 10 seconds"):
        HANblue("10.0.0.3").watch(5)
    started = [t.name for t in loop_threads() if t.name in ("ion-lan 10.0.0.2", "ion-lan 10.0.0.3")]
    assert started == []  # refused before any thread or connection was started


def test_ctrl_c_stops_a_waiting_call(simulate: Simulate) -> None:
    server = simulate(device())
    with relay_for(server) as relay:
        relay.read()
        server.device.control({"delay": 3.0})  # the next answer takes 3 s
        timer = threading.Timer(0.3, _thread.interrupt_main)  # Ctrl+C, 0.3 s into the wait
        started = time.monotonic()
        with pytest.raises(KeyboardInterrupt):
            timer.start()
            relay.read()
        timer.join()
        assert time.monotonic() - started < 1.5
        server.device.control({"delay": 0.0})
        assert relay.read().channel(1).relay_on is True  # the client still works


def test_harmonics(simulate: Simulate) -> None:
    with relay_for(simulate(device())) as relay:
        harmonics = relay.read_harmonics()
    assert len(harmonics.channel(1).voltage) == 51 and harmonics.channel(1).voltage[1] > 0
