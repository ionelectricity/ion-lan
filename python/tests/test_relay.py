"""AsyncSmartRelay against the simulator: readings, modes, switching and its rules."""

from __future__ import annotations

import time
from typing import Any, Callable

import pytest

from ion_lan import (
    AsyncSmartRelay,
    ChannelError,
    CommandTimeoutError,
    DeviceError,
    RelayMode,
    RelayVariant,
    TimetableModeError,
)

ion_sim = pytest.importorskip("ion_sim", reason="needs the repository's simulator/ folder")
pytestmark = pytest.mark.anyio

Simulate = Callable[..., Any]
GAP = 0.3  # the pause after a mode change, shortened from 3 s for the tests


def device(**options: Any) -> Any:
    """A simulated relay that refreshes its readings every 0.1 s and moves 0.2 s after a command."""
    return ion_sim.RelayDevice(**{"refresh": 0.1, "apply_delay": 0.2, **options})


def connect(server: Any) -> AsyncSmartRelay:
    relay = AsyncSmartRelay("127.0.0.1", port=server.port, https=False)
    relay._confirm_interval, relay._mode_change_gap = 0.05, GAP
    return relay


def commands(server: Any) -> list:
    return [c["body"] for c in server.device.state()["commands"]]


async def test_info_and_reading(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        info = await relay.info()
        assert (info.serial_number, info.variant, info.firmware_version) == (
            "SIM00001",
            RelayVariant.FOUR_SINGLE_PHASE,
            "1.4.2",
        )
        assert info.clock is not None and info.passcode_required is False
        reading = await relay.read()
        assert [c.relay_on for c in reading.channels] == [True, True, False, False]
        assert {c.mode for c in reading.channels} == {RelayMode.TIMETABLE}
        assert reading.channel(2).active_power < 0  # the simulated inverter exports
        assert reading.neutral_current is None and not reading.stale


async def test_harmonics(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        harmonics = await relay.read_harmonics()
        reading = await relay.read()
    assert not harmonics.stale
    assert [c.channel for c in harmonics.channels] == [1, 2, 3, 4]
    for channel in harmonics.channels:
        assert len(channel.voltage) == len(channel.current) == 51
        assert channel.voltage[0] == 0 and 0.3 < channel.voltage[1] < 0.4  # DC, then the fundamental
        assert 0 < channel.voltage[3] < channel.voltage[1]
        assert all(0 <= value < 1 for value in channel.voltage + channel.current)
    # Channels 3 and 4 carry no current, so their current spectrum is empty.
    assert [any(c.current) for c in harmonics.channels] == [True, True, False, False]
    # The simulated spectrum carries the live page's total harmonic distortion.
    first = harmonics.channel(1).voltage
    thd = sum(value * value for value in first[2:]) ** 0.5 / first[1]
    assert thd == pytest.approx(reading.channel(1).voltage_thd, abs=0.002)
    with pytest.raises(ChannelError):
        harmonics.channel(5)
    assert harmonics.to_dict()["channels"][0]["voltage"] == list(first)


async def test_switching_a_channel_on_its_timetable_sends_nothing(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        with pytest.raises(TimetableModeError) as raised:
            await relay.turn_on(3)
        assert raised.value.channels == (3,)
        assert commands(server) == []


async def test_manual_mode_then_switch_with_the_pause_between(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL, 3)
        started = time.monotonic()
        reading = await relay.turn_on(3)
        assert time.monotonic() - started >= GAP * 0.9
        assert reading.channel(3).relay_on and reading.channel(3).mode is RelayMode.MANUAL
        assert reading.channel(4).relay_on is False  # untouched
        sent = server.device.state()["commands"]
        assert [c["body"] for c in sent] == [{"relayMode": [255, 255, 1, 255]}, {"setRelay": [0, 0, 1, 0]}]
        assert sent[1]["at"] - sent[0]["at"] >= GAP * 0.9


async def test_mixed_switch_and_no_pause_without_a_mode_change(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode("manual")
        await relay.set_mode("manual")  # already manual: nothing sent
        reading = await relay.switch({1: False, 3: True})
        assert [c.relay_on for c in reading.channels] == [False, True, True, False]
        assert commands(server)[1:] == [{"setRelay": [0, 0, 1, 0]}, {"resetRelay": [1, 0, 0, 0]}]
        started = time.monotonic()
        await relay.turn_off(3)  # long after the mode change, so the command goes out at once
        sent_at = server.device.state()["commands"][-1]["at"]  # the simulator's clock is time.monotonic()
        assert sent_at - started < GAP / 2


async def test_relay_that_does_not_switch(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL, 2)
        server.device.control({"lock": [2]})  # like a channel held off by its protection
        with pytest.raises(CommandTimeoutError, match="Channel 2 didn't switch off within 0.5 s") as raised:
            await relay.turn_off(2, timeout=0.5)
        assert raised.value.channels == (2,)


async def test_back_to_the_timetable(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL, 1)
        server.device.control({"timetable": {"1": False}})  # the timetable now wants channel 1 off
        assert (await relay.read()).channel(1).relay_on is True  # manual mode ignores it
        await relay.set_mode(RelayMode.TIMETABLE, 1)
        time.sleep(0.4)
        reading = await relay.read()
        assert reading.channel(1).relay_on is False and reading.channel(1).mode is RelayMode.TIMETABLE


async def test_three_phase_switches_all_channels_together(simulate: Simulate) -> None:
    server = simulate(device(variant="three_phase"))
    async with connect(server) as relay:
        assert await relay.variant() is RelayVariant.THREE_PHASE
        for call in (relay.turn_on(1), relay.set_mode(RelayMode.MANUAL, 2), relay.switch({1: True})):
            with pytest.raises(ChannelError, match="three-phase"):
                await call
        await relay.set_mode(RelayMode.MANUAL)
        reading = await relay.turn_off()
        assert [c.relay_on for c in reading.channels] == [False] * 4
        assert reading.neutral_current is not None
        assert commands(server) == [{"relayMode": [1, 1, 1, 1]}, {"resetRelay": [1, 1, 1, 1]}]
        await relay.turn_on(1, 2, 3, 4)  # all four, said out loud, is fine too


async def test_bad_arguments(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        for channel in (0, 5, True, "1"):
            with pytest.raises(ChannelError):
                await relay.turn_on(channel)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="True or False"):
            await relay.switch({1: "on"})  # type: ignore[dict-item]
        with pytest.raises(ChannelError):
            await relay.switch({})
        with pytest.raises(ValueError):
            await relay.set_mode("automatic", 1)


async def test_a_device_that_is_not_a_relay(simulate: Simulate) -> None:
    server = simulate(ion_sim.HANblueDevice())
    async with AsyncSmartRelay("127.0.0.1", port=server.port, https=False) as relay:
        with pytest.raises(DeviceError, match="redirected"):
            await relay.info()
