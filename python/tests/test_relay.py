"""AsyncSmartRelay against the simulator: readings, relay groups, modes, switching and its rules."""

from __future__ import annotations

import json
import time
import urllib.request
from typing import Any, Callable, Dict

import pytest

from ion_lan import (
    AsyncSmartRelay,
    ChannelError,
    CommandTimeoutError,
    DeviceBusyError,
    DeviceError,
    DeviceNotReadyError,
    GroupError,
    NotSupportedError,
    RelayLockedError,
    RelayMode,
    RelayModeError,
    discover,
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
    relay._transport._not_ready_delay = 0.05
    return relay


def commands(server: Any) -> list:
    return [(c["method"], c["path"], c["body"]) for c in server.device.state()["commands"]]


def send(server: Any, method: str, path: str, body: Dict[str, Any]) -> Any:
    """A request to the simulator from outside the library, as another app would send it."""
    request = urllib.request.Request(server.url + path, json.dumps(body).encode(), method=method)
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request) as answer:
        return json.loads(answer.read())


async def test_info_and_reading(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        info = await relay.info()
        versions = (info.firmware_version, info.controller_version)
        assert info.serial_number == "SIM00001" and versions == ("2.3.0", "1.4.2")
        assert info.interfaces == ("ethernet", "wifi")
        assert info.clock is not None and info.passcode_required is False
        reading = await relay.read()
        assert [c.relay_on for c in reading.channels] == [True, True, False, False]
        assert [c.group for c in reading.channels] == [1, 2, 3, 4]
        assert [(g.group, g.channels, g.on, g.mode) for g in reading.groups] == [
            (1, (1,), True, RelayMode.SCHEDULE),
            (2, (2,), True, RelayMode.SCHEDULE),
            (3, (3,), False, RelayMode.SCHEDULE),
            (4, (4,), False, RelayMode.SCHEDULE),
        ]
        assert reading.channel(2).active_power < 0  # the simulated inverter exports
        assert reading.active_power == pytest.approx(sum(c.active_power for c in reading.channels))
        assert not reading.stale
        assert await relay.read_groups() == reading.groups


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


async def test_switching_a_group_on_its_schedule_sends_nothing(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        with pytest.raises(RelayModeError) as raised:
            await relay.turn_on(3)
        assert type(raised.value) is RelayModeError and raised.value.groups == (3,)
        assert "group 3 (schedule)" in str(raised.value)
        assert "set_mode(RelayMode.MANUAL_OVERRIDE, 3)" in str(raised.value)
        assert commands(server) == []


async def test_manual_override_then_switch_with_the_pause_between(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        reading = await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 3)
        assert reading.group(3).mode is RelayMode.MANUAL_OVERRIDE and reading.group(3).switchable
        assert reading.group(4).mode is RelayMode.SCHEDULE  # untouched
        started = time.monotonic()
        reading = await relay.turn_on(3)
        assert time.monotonic() - started >= GAP * 0.9
        assert reading.channel(3).relay_on and reading.group(3).on and reading.group(3).pending is None
        assert reading.channel(4).relay_on is False  # untouched
        assert commands(server) == [
            ("PATCH", "/api/relays/modes", {"group_3": "manual_override"}),
            ("PATCH", "/api/relays", {"desired": {"group_3": True}}),
        ]
        sent = server.device.state()["commands"]
        assert sent[1]["at"] - sent[0]["at"] >= GAP * 0.9


async def test_a_group_switches_all_its_channels(simulate: Simulate) -> None:
    server = simulate(device(groups=[1, 1, 1, 2]))
    async with connect(server) as relay:
        reading = await relay.set_mode(RelayMode.MANUAL_OVERRIDE)  # every group
        assert [g.group for g in reading.groups] == [1, 2] and reading.group(1).channels == (1, 2, 3)
        reading = await relay.turn_off(1)
        assert [c.relay_on for c in reading.channels] == [False, False, False, False]
        reading = await relay.turn_on()  # every group
        assert [c.relay_on for c in reading.channels] == [True] * 4
        assert commands(server)[-1][2] == {"desired": {"group_1": True, "group_2": True}}
        with pytest.raises(GroupError, match="Group 3 has no channels"):
            await relay.turn_on(3)


async def test_mixed_switch_and_no_pause_without_a_mode_change(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode("manual_override")
        await relay.set_mode("manual_override")  # already in manual override: nothing sent
        assert len(commands(server)) == 1
        reading = await relay.switch({1: False, 3: True})
        assert [c.relay_on for c in reading.channels] == [False, True, True, False]
        assert commands(server)[1:] == [
            ("PATCH", "/api/relays", {"desired": {"group_1": False, "group_3": True}})
        ]
        started = time.monotonic()
        await relay.turn_off(3)  # long after the mode change, so the command goes out at once
        sent_at = server.device.state()["commands"][-1]["at"]  # the simulator's clock is time.monotonic()
        assert sent_at - started < GAP / 2


async def test_relay_that_does_not_switch(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)
        server.device.control({"stuck": [2]})  # the measuring chip ignores every command for group 2
        with pytest.raises(CommandTimeoutError, match="Group 2 didn't switch off within 0.5 s") as raised:
            await relay.turn_off(2, timeout=0.5)
        assert raised.value.groups == (2,)


async def test_back_to_the_schedule(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 1)
        server.device.control({"timetable": {"1": False}})  # the schedule now wants group 1 off
        assert (await relay.read()).channel(1).relay_on is True  # manual override ignores it
        reading = await relay.set_mode(RelayMode.SCHEDULE, 1)
        assert reading.group(1).mode is RelayMode.SCHEDULE
        time.sleep(0.4)
        assert (await relay.read()).group(1).on is False


async def test_demand_management_and_its_transition(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        started = time.monotonic()
        reading = await relay.set_mode(RelayMode.MANAGED, 2)  # settles once the measuring chip takes it
        assert time.monotonic() - started >= 0.15
        assert reading.group(2).mode is RelayMode.MANAGED and reading.group(2).mode_pending is None
        server.device.control({"chip_mode": {"2": "managed_demandcontrol"}})
        group = (await relay.read()).group(2)
        assert (group.mode, group.mode_cause, group.switchable) == (RelayMode.MANAGED, "demandcontrol", False)
        await relay.set_mode(RelayMode.MANAGED, 2)  # managed with a cause counts: nothing sent
        assert len(commands(server)) == 1
        with pytest.raises(RelayModeError, match=r"group 2 \(managed_demandcontrol\)"):
            await relay.turn_off(2)


async def test_a_mode_change_that_does_not_settle(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 1)
        server.device.control({"stuck": [1]})
        with pytest.raises(CommandTimeoutError, match="Group 1 didn't reach the mode managed within 0.5 s"):
            await relay.set_mode(RelayMode.MANAGED, 1, timeout=0.5)
        # Still in manual override, but on its way to managed: no switch command until it gets there.
        with pytest.raises(RelayModeError, match=r"still under way for group 1 \(to managed\)"):
            await relay.turn_on(1)
        # The relay still has the change on its way, so another mode is refused, with its reason.
        with pytest.raises(RelayModeError, match="pending transition to 'managed'") as raised:
            await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 1)
        assert type(raised.value) is RelayModeError and raised.value.groups == (1,)


async def test_a_switch_waits_for_a_command_the_other_way(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 1)  # group 1 is on
        send(server, "PATCH", "/api/relays", {"desired": {"group_1": False}})  # another app switches it off
        reading = await relay.turn_on(1)  # waits for that, then switches it on again
        assert reading.group(1).on is True
        time.sleep(0.4)
        assert (await relay.read()).group(1).on is True  # and on it stays


async def test_timeouts_are_checked_before_anything_is_sent(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        for timeout in (None, 0, -1, float("nan"), float("inf"), True, "10"):
            with pytest.raises(ValueError, match="timeout must be a positive number"):
                await relay.turn_on(1, timeout=timeout)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="timeout must be a positive number"):
                await relay.switch({1: False}, timeout=timeout)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="timeout must be a positive number"):
                await relay.set_mode(RelayMode.MANAGED, 1, timeout=timeout)  # type: ignore[arg-type]
    assert commands(server) == [] and "GET /api/relays" not in server.device.state()["requests"]


async def test_a_group_map_that_cannot_be_read_again(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        relay._transport._busy_delay = 0.01
        await relay.read_groups()  # reads the map and keeps it
        relay._group_map_max_age = 0  # every reading asks for the map again
        server.device.control({"busy": 4})  # the map's request and its three retries are refused
        assert len(await relay.read_groups()) == 4  # with the map it had
        assert server.device.state()["requests"]["GET /api/relays/groups"] == 5
    async with connect(server) as fresh:  # without a map to fall back on, the error comes through
        fresh._transport._busy_delay = 0.01
        server.device.control({"busy": 4})
        with pytest.raises(DeviceBusyError):
            await fresh.read_groups()


async def test_locked_groups_and_their_release(simulate: Simulate) -> None:
    server = simulate(device(groups=[1, 1, 2, 2]))
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE)
        server.device.control({"fault": {"2": "overvoltage"}, "local_control": {"1": True}})
        reading = await relay.read()
        assert (reading.group(2).mode, reading.group(2).mode_cause, reading.group(2).on) == (
            RelayMode.FAULT, "overvoltage", False,
        )
        assert reading.group(1).mode is RelayMode.LOCAL_CONTROL and reading.group(1).locked
        sent = len(commands(server))
        with pytest.raises(RelayLockedError, match="a protection tripped") as raised:
            await relay.turn_on(2)
        assert raised.value.groups == (2,) and "set_mode(RelayMode.MANUAL_OVERRIDE, 2)" in str(raised.value)
        with pytest.raises(RelayLockedError, match="switched by hand on the panel"):
            await relay.set_mode(RelayMode.SCHEDULE, 1)
        assert len(commands(server)) == sent  # nothing sent
        reading = await relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)  # the release
        assert reading.group(2).mode is RelayMode.MANUAL_OVERRIDE and not reading.group(2).locked
        assert reading.group(2).on is False  # released as it was
        assert (await relay.turn_on(2)).group(2).on is True
        assert commands(server)[-2][2] == {"group_2": "manual_override"}


async def test_a_schedule_override_takes_switch_commands(simulate: Simulate) -> None:
    server = simulate(device(timetable_overrides=True))
    async with connect(server) as relay:
        send(server, "PATCH", "/api/relays", {"desired": {"group_1": False}})  # from another app
        time.sleep(0.4)
        group = (await relay.read()).group(1)
        assert (group.mode, group.on, group.switchable) == (RelayMode.SCHEDULE_OVERRIDE, False, True)
        assert (await relay.turn_on(1)).group(1).on is True


async def test_groups_changed_by_an_installer(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        assert len((await relay.read()).groups) == 4
        server.device.control({"groups": [1, 1, 2, 2]})
        reading = await relay.read()  # the relay's answers name other groups, so the map is read again
        assert [(g.group, g.channels) for g in reading.groups] == [(1, (1, 2)), (2, (3, 4))]
        assert [c.group for c in reading.channels] == [1, 1, 2, 2]


async def test_a_relay_that_is_starting(simulate: Simulate) -> None:
    server = simulate(device(not_ready=0.25))
    async with connect(server) as relay:
        assert len((await relay.read()).groups) == 4  # asked again until it answers
        server.device.control({"not_ready": 30})
        with pytest.raises(DeviceNotReadyError, match="still starting"):
            await relay.read_groups()


async def test_the_old_command_routes_are_never_used(simulate: Simulate) -> None:
    server = simulate(device())
    async with connect(server) as relay:
        await relay.set_mode(RelayMode.MANUAL_OVERRIDE)
        await relay.turn_on()
        await relay.turn_off(1)
        await relay.info()
    requests = server.device.state()["requests"]
    assert not [r for r in requests if "Comand" in r or r == "POST /api/relays"]
    assert requests["PATCH /api/relays"] == 2 and requests["PATCH /api/relays/modes"] == 1


async def test_bad_arguments(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        for group in (0, 5, True, "1"):
            with pytest.raises(GroupError):
                await relay.turn_on(group)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="True or False"):
            await relay.switch({1: "on"})  # type: ignore[dict-item]
        with pytest.raises(GroupError):
            await relay.switch({})
        for mode in ("automatic", "fault", RelayMode.TIMETABLE, "unlock"):
            with pytest.raises(ValueError, match="set_mode\\(\\) takes schedule, manual_override, managed"):
                await relay.set_mode(mode, 1)


async def test_what_the_firmware_does_not_offer_yet(simulate: Simulate) -> None:
    async with connect(simulate(device())) as relay:
        calls = (
            relay.upload_https_certificate("cert", "key"),
            relay.https_certificate(),
            relay.reset_https_certificate(),
            relay.upload_mqtt_certificate("cert", "key", ca="ca"),
            discover(),
        )
        for call in calls:
            with pytest.raises(NotSupportedError, match="doesn't offer this over the local network yet"):
                await call


async def test_a_device_that_is_not_a_relay(simulate: Simulate) -> None:
    server = simulate(ion_sim.HANblueDevice())
    async with AsyncSmartRelay("127.0.0.1", port=server.port, https=False) as relay:
        with pytest.raises(DeviceError, match="redirected"):
            await relay.info()
