"""A relay over Modbus, against ion-lan's simulator: the values at the documented addresses, the writes,
and the writes that are refused before anything is sent."""

from __future__ import annotations

import dataclasses
import socket
import time
from typing import Any, Callable

import pytest
from helpers import Simulator, hanblue, is_nan, relay, serve

from ion_modbus import units

pytestmark = pytest.mark.anyio
Simulate = Callable[..., Simulator]

# Exception codes (README: Exception codes)
ILLEGAL_FUNCTION, ILLEGAL_ADDRESS, ILLEGAL_VALUE, REFUSED, BUSY = 0x01, 0x02, 0x03, 0x04, 0x06
NO_SUCH_UNIT, NO_READING = 0x0A, 0x0B
# Codes (README: Codes)
NONE, SCHEDULE, MANUAL_OVERRIDE, MANAGED, LOCAL_CONTROL, FAULT = 0, 1, 2, 3, 5, 7
IDLE, RUNNING, DONE, REFUSED_RESULT, TIMEOUT = 0, 1, 2, 3, 4


def group_base(group: int) -> int:
    return 100 + 10 * (group - 1)


def channel_base(channel: int) -> int:
    return 200 + 30 * (channel - 1)


async def test_identity_measurements_and_groups(simulate: Simulate) -> None:
    sim = simulate("relay", "--groups", "1,1,2,2")
    async with serve(relay(sim)) as driver:
        assert await driver.registers(1, 0, 2) == [1, 1]  # map version, device kind
        assert await driver.text(1, 2) == "SIM00001"
        assert await driver.text(1, 18) == "2.3.0" and await driver.text(1, 34) == "1.4.2"
        assert await driver.bits(1, 0, 2) == [True, False]  # reachable, not stale
        high, low = await driver.registers(1, 50, 2)
        assert abs((high << 16 | low) - time.time()) < 60
        # Channels, at 200, 230, 260 and 290.
        assert [(await driver.registers(1, channel_base(c)))[0] for c in (1, 2, 3, 4)] == [1, 1, 2, 2]
        assert 225 < await driver.float32(1, 202) < 235  # channel 1's voltage
        assert await driver.float32(1, 204) > 4  # its current
        assert await driver.float32(1, 236) < 0  # channel 2 exports (a simulated inverter)
        assert await driver.float32(1, 264) == 0  # channel 3 is off
        assert 49.9 < await driver.float32(1, 212) < 50.1
        assert 0 < await driver.float32(1, 214) < 0.1  # voltage THD, a ratio
        assert await driver.float64(1, 218) >= 125000  # channel 1's import counter, in Wh
        assert await driver.float64(1, 252) >= 64000  # channel 2's export counter
        assert [await driver.bits(1, channel_base(c)) for c in (1, 2, 3, 4)] == [[True], [True], [False], [False]]
        # The totals add the channels up.
        powers = [await driver.float32(1, channel_base(c) + 6) for c in (1, 2, 3, 4)]
        assert await driver.float32(1, 52) == pytest.approx(sum(powers), abs=0.5)
        # Groups, at 100, 110, 120 and 130: exists, on, locked, switchable, switch pending.
        assert await driver.bits(1, 100, 5) == [True, True, False, False, False]
        assert await driver.bits(1, 110, 5) == [True, False, False, False, False]
        assert await driver.bits(1, 120, 5) == await driver.bits(1, 130, 5) == [False] * 5
        # reported mode, cause, pending mode, channels, command result
        assert await driver.registers(1, 100, 5) == [SCHEDULE, 0, NONE, 0b0011, IDLE]
        assert await driver.registers(1, 110, 5) == [SCHEDULE, 0, NONE, 0b1100, IDLE]
        assert await driver.registers(1, 120, 5) == [NONE, 0, NONE, 0, IDLE]
        assert await driver.registers(1, 100, 31, holding=True) == [SCHEDULE] + [0] * 9 + [SCHEDULE] + [0] * 20
        assert await driver.bits(1, 100, 12, coils=True) == [True] + [False] * 11  # group 1 on, group 2 off
        # Addresses inside the map that hold nothing read 0; outside it, ILLEGAL DATA ADDRESS.
        assert await driver.registers(1, 62, 38) == [0] * 38
        for read, address in (
            (driver.client.read_input_registers, 319),
            (driver.client.read_holding_registers, 139),
            (driver.client.read_coils, 139),
            (driver.client.read_discrete_inputs, 319),
        ):
            assert not (await read(address, count=1, device_id=1)).isError()
            assert (await read(address + 1, count=1, device_id=1)).exception_code == ILLEGAL_ADDRESS
        assert (await driver.client.read_input_registers(0, count=1, device_id=2)).exception_code == NO_SUCH_UNIT
    assert sim.commands() == []


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def test_a_relay_that_cannot_be_reached(simulate: Simulate) -> None:
    sim = simulate("relay")
    nowhere = dataclasses.replace(relay(sim, unit=2), port=free_port())
    async with serve(relay(sim), nowhere, wait=False) as driver:
        await driver.reachable(1)
        await driver.until(lambda: driver.service.units[2].failures)
        assert await driver.bits(2, 0, 2) == [False, False]
        assert await driver.registers(2, 0, 2) == [1, 1]  # still a relay, with this map
        assert await driver.text(2, 2) == ""  # never read
        assert await driver.registers(2, 50, 2) == [0, 0]
        assert is_nan(await driver.float32(2, 52)) and is_nan(await driver.float64(2, 54))
        assert is_nan(await driver.float32(2, 202)) and is_nan(await driver.float64(2, 218))
        assert (await driver.registers(2, 200))[0] == 0  # no group known
        assert await driver.bits(2, 100, 5) == [False] * 5
        assert await driver.registers(2, 100, 4) == [NONE, 0, NONE, 0]
        assert await driver.registers(2, 100, holding=True) == [NONE]
        # Writes can't be checked without a reading.
        assert await driver.write_register(2, 100, MANUAL_OVERRIDE) == NO_READING
        assert await driver.write_coil(2, 100, True) == NO_READING
        assert await driver.write_coil(2, 101, True) == NO_READING
        # A relay that goes away: NaN and reachable 0 again, but its serial number stays.
        sim.stop()
        await driver.until(lambda: driver.no_bit(1, 0))
        assert is_nan(await driver.float32(1, 202)) and is_nan(await driver.float32(1, 52))
        assert await driver.text(1, 2) == "SIM00001"
        assert await driver.bits(1, 100, 5) == [False] * 5 and await driver.registers(1, 103) == [0]


async def test_mode_then_switch(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        group = group_base(3)  # channel 3, off, on its schedule
        assert await driver.write_register(1, group, MANUAL_OVERRIDE) is None
        assert await driver.write_coil(1, group, True) is None  # taken: it comes after the mode change
        assert await driver.registers(1, group, holding=True) == [MANUAL_OVERRIDE]  # what was written, at once
        assert await driver.bits(1, group, coils=True) == [True]
        assert await driver.result(1, 3) == RUNNING
        assert await driver.finished(1, 3) == DONE
        state = sim.state()
        assert state["on"] == [True, True, True, False] and state["modes"]["group_3"] == "manual_override"
        assert sim.commands() == [
            ("/api/relays/modes", {"group_3": "manual_override"}),
            ("/api/relays", {"desired": {"group_3": True}}),
        ]
        sent = state["commands"]
        assert sent[1]["at"] - sent[0]["at"] >= 0.9 * 0.3  # ion-lan's pause after a mode change
        await driver.until(lambda: driver.bit(1, group + 1))  # discrete input `on`
        assert await driver.bits(1, group, 5) == [True, True, False, True, False]
        assert await driver.registers(1, group, 5) == [MANUAL_OVERRIDE, 0, NONE, 0b0100, DONE]
        # Off again, and back to the schedule, which wants it off too.
        assert await driver.write_coil(1, group, False) is None
        assert await driver.finished(1, 3) == DONE
        assert await driver.write_register(1, group, SCHEDULE) is None
        assert await driver.finished(1, 3) == DONE
        assert sim.state()["modes"]["group_3"] == "schedule" and sim.state()["on"][2] is False


async def test_writes_that_change_nothing_send_nothing(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        assert await driver.write_register(1, 100, SCHEDULE) is None  # it has that mode already
        assert await driver.write_register(1, 100, MANUAL_OVERRIDE) is None
        for _ in range(5):  # a PLC that writes its outputs on every cycle
            assert await driver.write_register(1, 100, MANUAL_OVERRIDE) is None
            assert await driver.write_coil(1, 100, False) is None
        assert await driver.finished(1, 1) == DONE
        assert await driver.write_coil(1, 100, False) is None  # off already
        assert sim.commands() == [
            ("/api/relays/modes", {"group_1": "manual_override"}),
            ("/api/relays", {"desired": {"group_1": False}}),
        ]


async def test_switching_needs_manual_override(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        assert await driver.write_coil(1, 100, False) == REFUSED  # on its schedule
        sim.control({"chip_mode": {"2": "managed_demandcontrol"}})  # demand management took group 2 over
        await driver.until(lambda: _equal(driver.registers(1, 110, 2), [MANAGED, 2]))  # managed, demandcontrol
        assert await driver.registers(1, 110, holding=True) == [MANAGED]
        assert await driver.write_coil(1, 110, True) == REFUSED
        assert await driver.write_register(1, 110, MANAGED) is None  # managed already: nothing to do
        assert await driver.result(1, 1) == IDLE  # refused writes leave it alone
        assert await driver.result(1, 2) == DONE  # what was written is in effect
    assert sim.commands() == []


async def _equal(read: Any, expected: Any) -> bool:
    return await read == expected


async def test_locked_groups_take_no_command_but_their_release(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        sim.control({"fault": {"2": "overvoltage"}, "local_control": {"1": True}})
        await driver.until(lambda: driver.bit(1, 112))  # group 2 locked
        assert await driver.registers(1, 110, 3) == [FAULT, 7, NONE]  # fault, overvoltage
        assert await driver.registers(1, 100, 3) == [LOCAL_CONTROL, 0, NONE]
        assert await driver.bits(1, 100, 4) == [True, True, True, False]  # exists, on (by hand), locked
        assert await driver.registers(1, 100, 11, holding=True) == [NONE] * 11
        for group in (1, 2):
            base = group_base(group)
            assert await driver.write_coil(1, base, True) == REFUSED
            assert await driver.write_register(1, base, SCHEDULE) == REFUSED
            assert await driver.write_register(1, base, MANUAL_OVERRIDE) == REFUSED  # not even manual override
        assert sim.commands() == []
        # The release: group 2 goes to manual override, with its relays as they are (off, after the trip).
        assert await driver.write_coil(1, 111, True) is None
        assert await driver.bits(1, 111, coils=True) == [False]  # the release coil reads 0
        assert await driver.registers(1, 110, holding=True) == [MANUAL_OVERRIDE]
        assert await driver.finished(1, 2) == DONE
        assert sim.commands() == [("/api/relays/modes", {"group_2": "manual_override"})]
        assert sim.state()["modes"]["group_2"] == "manual_override" and sim.state()["on"][1] is False
        assert await driver.bits(1, 110, 4) == [True, False, False, True]
        # Release and switch at once: the switch is taken, and comes after the release.
        assert await driver.write_coil(1, 101, True) is None
        assert await driver.write_coil(1, 100, False) is None
        assert await driver.finished(1, 1) == DONE
        assert sim.commands()[1:] == [
            ("/api/relays/modes", {"group_1": "manual_override"}),
            ("/api/relays", {"desired": {"group_1": False}}),
        ]
        assert sim.state()["on"] == [False, False, False, False]


async def test_the_release_of_a_group_that_is_not_locked_does_nothing(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        assert await driver.write_coil(1, 111, False) is None  # 0 does nothing at all
        assert await driver.result(1, 2) == IDLE
        assert await driver.write_coil(1, 101, True) is None
        assert await driver.result(1, 1) == DONE and await driver.registers(1, 100, holding=True) == [SCHEDULE]
    assert sim.commands() == []


async def test_groups_that_do_not_exist(simulate: Simulate) -> None:
    sim = simulate("relay", "--groups", "1,1,2,2")
    async with serve(relay(sim)) as driver:
        assert await driver.write_register(1, 120, MANUAL_OVERRIDE) == ILLEGAL_ADDRESS
        assert await driver.write_coil(1, 130, True) == ILLEGAL_ADDRESS
        assert await driver.write_coil(1, 121, True) == ILLEGAL_ADDRESS  # its release
    assert sim.commands() == []


async def test_writes_off(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim), writes=False) as driver:
        assert await driver.write_register(1, 100, MANUAL_OVERRIDE) == ILLEGAL_FUNCTION
        assert await driver.write_coil(1, 100, True) == ILLEGAL_FUNCTION
        assert await driver.write_coil(1, 101, True) == ILLEGAL_FUNCTION
        answer = await driver.client.write_registers(100, [MANUAL_OVERRIDE], device_id=1)
        assert answer.exception_code == ILLEGAL_FUNCTION
    assert sim.commands() == []


async def test_bad_values_and_addresses(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        for mode in (0, 4, 5, 6, 7, 255, 65535):  # only schedule, manual_override and managed can be written
            assert await driver.write_register(1, 100, mode) == ILLEGAL_VALUE
        assert await driver.write_register(1, 101, 1) == ILLEGAL_ADDRESS  # nothing to write there
        assert await driver.write_register(1, 140, 1) == ILLEGAL_ADDRESS
        assert await driver.write_coil(1, 102, True) == ILLEGAL_ADDRESS
        answer = await driver.client.write_coils(100, [True] * 3, device_id=1)  # 102 can't be written
        assert answer.exception_code == ILLEGAL_ADDRESS
        assert (await driver.client.write_coil(0, True, device_id=9)).exception_code == NO_SUCH_UNIT
    assert sim.commands() == []


async def test_several_coils_in_one_write(simulate: Simulate) -> None:
    sim = simulate("relay", "--groups", "1,1,2,2")
    async with serve(relay(sim)) as driver:
        assert await driver.write_register(1, 100, MANUAL_OVERRIDE) is None
        answer = await driver.client.write_coils(100, [False, False], device_id=1)  # group 1: off, no release
        assert not answer.isError()
        assert await driver.finished(1, 1) == DONE
        assert sim.state()["on"] == [False, False, False, False]


async def test_a_mode_change_that_another_app_started(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        assert await driver.write_register(1, 100, MANUAL_OVERRIDE) is None
        assert await driver.finished(1, 1) == DONE
        sim.control({"stuck": [1]})  # the measuring chip ignores every command for group 1 ...
        sim.send("PATCH", "/api/relays/modes", {"group_1": "managed"})  # ... so this change stays under way
        await driver.until(lambda: _equal(driver.registers(1, 102), [MANAGED]))  # pending mode
        assert await driver.registers(1, 100, holding=True) == [MANAGED]  # on its way
        assert await driver.write_coil(1, 100, False) == BUSY
        assert await driver.write_register(1, 100, SCHEDULE) == BUSY
        assert await driver.write_register(1, 100, MANAGED) is None  # on its way already
        assert len(sim.commands()) == 2


async def test_a_command_that_times_out(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        driver.service.units[1].command_timeout = 0.6  # type: ignore[attr-defined]
        assert await driver.write_register(1, 100, MANUAL_OVERRIDE) is None
        assert await driver.finished(1, 1) == DONE
        sim.control({"stuck": [1]})
        assert await driver.write_coil(1, 100, False) is None
        assert await driver.finished(1, 1) == TIMEOUT
        assert sim.state()["on"][0] is True
        # The relay carries the command out after all; writing what the group now reads says done.
        sim.control({"stuck": []})
        await driver.until(lambda: driver.no_bit(1, 101))
        assert await driver.result(1, 1) == TIMEOUT
        assert await driver.write_coil(1, 100, False) is None
        assert await driver.result(1, 1) == DONE and len(sim.commands()) == 2


async def test_a_lock_the_driver_has_not_seen_yet(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        assert await driver.write_register(1, 100, MANUAL_OVERRIDE) is None
        assert await driver.finished(1, 1) == DONE
        unit = driver.service.units[1]
        # Protections trip between two readings. Writes made then are checked against the last reading, so
        # they are taken (unit.write() is called without letting a reading in), and refused when their turn
        # comes: ion-lan checks the groups before a switch, and the driver before a mode, because ion-lan
        # would take manual_override for a locked group as its release.
        sim.control({"fault": {"1": "maxcurrent", "2": "overvoltage"}})
        assert unit.write("coils", 100, [False]) is None
        assert unit.write("holding_registers", 110, [MANUAL_OVERRIDE]) is None
        assert await driver.finished(1, 1) == REFUSED_RESULT
        assert await driver.finished(1, 2) == REFUSED_RESULT
        assert sim.state()["modes"] == {
            "group_1": "fault_maxcurrent", "group_2": "fault_overvoltage", "group_3": "schedule", "group_4": "schedule"
        }
        assert sim.commands() == [("/api/relays/modes", {"group_1": "manual_override"})]  # nothing since
        await driver.until(lambda: _equal(driver.registers(1, 100, 2), [FAULT, 11]))  # the next reading
        assert await driver.registers(1, 110, 2) == [FAULT, 7]


async def test_a_release_is_for_the_lock_it_was_written_for(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        unit = driver.service.units[1]
        sim.control({"fault": {"1": "overvoltage", "2": "undervoltage"}})
        await driver.until(lambda: driver.bit(1, 112))
        # Group 1 is switched by hand on the panel, and another app releases group 2, after the driver's last
        # reading and before the releases written then (unit.write(), without letting a reading in) get their turn.
        sim.control({"local_control": {"1": False}})
        sim.send("PATCH", "/api/relays/modes", {"group_2": "manual_override"})
        assert unit.write("coils", 101, [True]) is None and unit.write("coils", 111, [True]) is None
        assert await driver.finished(1, 1) == REFUSED_RESULT  # a lock the writer didn't see
        assert await driver.finished(1, 2) == DONE  # nothing left to release
        assert sim.commands() == [("/api/relays/modes", {"group_2": "manual_override"})]  # the other app's
        assert sim.state()["modes"]["group_1"] == "local_control"


async def test_a_command_for_a_group_that_is_regrouped_away(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        unit = driver.service.units[1]
        assert unit.write("holding_registers", 130, [MANUAL_OVERRIDE]) is None
        sim.control({"groups": [1, 2, 3, 3]})  # before the command's turn: group 4 is gone
        assert await driver.finished(1, 4) == REFUSED_RESULT
        await driver.until(lambda: driver.no_bit(1, 130))
        assert sim.commands() == [] and await driver.bits(1, 0) == [True]


async def test_commands_wait_in_a_queue_of_limited_length(simulate: Simulate, monkeypatch: Any) -> None:
    sim = simulate("relay")
    monkeypatch.setattr(units, "QUEUE_LIMIT", 2)
    async with serve(relay(sim)) as driver:
        unit = driver.service.units[1]  # written to directly, so that no command finishes in between
        assert unit.write("holding_registers", 100, [MANUAL_OVERRIDE]) is None
        assert unit.write("coils", 100, [False]) is None
        assert unit.write("holding_registers", 110, [MANUAL_OVERRIDE]) == BUSY  # two commands wait already
        assert await driver.finished(1, 1) == DONE
        assert await driver.result(1, 2) == IDLE
        assert await driver.write_register(1, 110, MANUAL_OVERRIDE) is None  # room again
        assert await driver.finished(1, 2) == DONE


async def test_regrouping(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        assert [(await driver.bits(1, group_base(g)))[0] for g in (1, 2, 3, 4)] == [True] * 4
        sim.control({"groups": [1, 2, 2, 3]})  # an installer regroups the channels
        await driver.until(lambda: driver.no_bit(1, 130))  # group 4 is gone
        assert [(await driver.registers(1, group_base(g) + 3))[0] for g in (1, 2, 3, 4)] == [0b0001, 0b0110, 0b1000, 0]
        assert [(await driver.registers(1, channel_base(c)))[0] for c in (1, 2, 3, 4)] == [1, 2, 2, 3]
        assert await driver.write_register(1, 130, MANUAL_OVERRIDE) == ILLEGAL_ADDRESS
        assert await driver.registers(1, 130, 4) == [NONE, 0, NONE, 0]
        sim.control({"groups": [1, 2, 3, 4]})
        await driver.until(lambda: driver.bit(1, 130))
        assert (await driver.registers(1, 133))[0] == 0b1000
        assert await driver.write_register(1, 130, MANUAL_OVERRIDE) is None
        assert await driver.finished(1, 4) == DONE


async def test_stale_measurements_read_nan(simulate: Simulate) -> None:
    sim = simulate("relay")
    async with serve(relay(sim)) as driver:
        sim.control({"data_state": "old"})
        await driver.until(lambda: driver.bit(1, 1))
        assert is_nan(await driver.float32(1, 202)) and is_nan(await driver.float64(1, 218))
        assert is_nan(await driver.float32(1, 52))
        assert await driver.bits(1, 0) == [True]  # it answers
        assert await driver.registers(1, 100, 4) == [SCHEDULE, 0, NONE, 0b0001]  # the groups are current
        assert (await driver.registers(1, 200))[0] == 1


async def test_a_relay_with_a_passcode(simulate: Simulate) -> None:
    sim = simulate("relay", "--passcode", "01234567")
    async with serve(relay(sim, passcode="01234567"), relay(sim, unit=2, passcode="76543210"), wait=False) as driver:
        await driver.reachable(1)
        assert await driver.text(1, 2) == "SIM00001"
        await driver.until(lambda: driver.service.units[2].failures)
        assert await driver.bits(2, 0) == [False]


async def test_two_devices_one_server(simulate: Simulate) -> None:
    relay_sim, hanblue_sim = simulate("relay"), simulate("hanblue")
    async with serve(relay(relay_sim, unit=3), hanblue(hanblue_sim, unit=4)) as driver:
        assert await driver.registers(3, 1) == [1] and await driver.registers(4, 1) == [2]
