"""A HANblue over Modbus, against ion-lan's simulator."""

from __future__ import annotations

import dataclasses
import time
from typing import Any, Callable

import pytest
from helpers import Simulator, hanblue, is_nan, serve
from test_relay import ILLEGAL_ADDRESS, ILLEGAL_FUNCTION, free_port

pytestmark = pytest.mark.anyio
Simulate = Callable[..., Simulator]
NO_VALUE = 65535


async def test_the_meter_readings(simulate: Simulate) -> None:
    sim = simulate("hanblue")
    async with serve(hanblue(sim)) as driver:
        assert await driver.registers(10, 0, 2) == [1, 2]  # map version, device kind
        assert await driver.text(10, 2) == "sim-hanblue-0001"
        assert await driver.float32(10, 18) == 60  # it reads the meter every 60 s
        high, low = await driver.registers(10, 20, 2)
        assert time.time() - 120 < (high << 16 | low) <= time.time()
        tariff, supply, cloud = await driver.registers(10, 22, 3)
        assert tariff in (1, 2, 3) and (supply, cloud) == (1, 1)
        assert await driver.bits(10, 0, 3) == [True, True, True]  # reachable, supply on, cloud connected
        phases = [100, 110, 120]
        voltages = [await driver.float32(10, p) for p in phases]
        assert all(221 < voltage < 241 for voltage in voltages)
        powers = [await driver.float32(10, p + 4) for p in phases]
        assert all(power > 0 for power in powers)
        assert await driver.float32(10, 50) == pytest.approx(sum(powers))
        assert await driver.float32(10, 58) == pytest.approx(0.93)  # power factor
        assert await driver.float32(10, 106) == pytest.approx(0.93)  # phase 1's
        assert is_nan(await driver.float32(10, 60)) and is_nan(await driver.float32(10, 62))  # not reported
        imported = [await driver.float64(10, 200 + 10 * t) for t in range(6)]
        assert imported[3:] == [0, 0, 0] and all(value > 0 for value in imported[:3])
        assert await driver.float64(10, 64) == pytest.approx(sum(imported), abs=3)  # whole Wh, per tariff
        assert await driver.float64(10, 72) > 0  # reactive energy imported, varh
        assert await driver.registers(10, 80, 20) == [0] * 20  # nothing there
        assert (await driver.client.read_input_registers(260, count=1, device_id=10)).exception_code == ILLEGAL_ADDRESS


async def test_a_single_phase_meter(simulate: Simulate) -> None:
    sim = simulate("hanblue", "--phases", "1")
    async with serve(hanblue(sim)) as driver:
        assert 221 < await driver.float32(10, 100) < 241
        assert is_nan(await driver.float32(10, 110)) and is_nan(await driver.float32(10, 124))


async def test_values_the_meter_does_not_report(simulate: Simulate) -> None:
    sim = simulate("hanblue")
    # A meter that reports little: no clock, no supply state, no tariffs, and a counter beyond float32's
    # whole numbers (2**24), which float64 holds to the watt-hour.
    sim.control({"snapshot": {"total": {"activePower": 1500000, "cumulativeEnergyImported": 123456789000}}})
    async with serve(hanblue(sim)) as driver:
        assert await driver.float32(10, 50) == 1500
        assert await driver.float64(10, 64) == 123456789
        assert is_nan(await driver.float64(10, 68)) and is_nan(await driver.float32(10, 52))
        assert await driver.registers(10, 20, 4) == [0, 0, 0, NO_VALUE]  # no time, no tariff, no supply state
        assert await driver.bits(10, 0, 2) == [True, False]
        assert is_nan(await driver.float32(10, 100)) and is_nan(await driver.float64(10, 200))


async def test_supply_off_and_no_cloud(simulate: Simulate) -> None:
    sim = simulate("hanblue")
    async with serve(hanblue(sim)) as driver:
        sim.control({"supply_on": False, "mqtt_connected": False})
        await driver.until(lambda: driver.no_bit(10, 1))
        assert await driver.registers(10, 23, 2) == [0, 0]
        assert await driver.bits(10, 0, 3) == [True, False, False]
        assert await driver.float32(10, 50) == 0


async def test_a_hanblue_that_has_not_read_the_meter_yet(simulate: Simulate) -> None:
    sim = simulate("hanblue")
    sim.control({"snapshot": {}})
    async with serve(hanblue(sim)) as driver:
        assert await driver.bits(10, 0, 3) == [True, False, True]  # it answers, and is connected to the cloud
        assert is_nan(await driver.float32(10, 50)) and is_nan(await driver.float64(10, 64))
        assert await driver.registers(10, 22, 3) == [0, NO_VALUE, 1]


async def test_an_unreachable_hanblue(simulate: Simulate) -> None:
    sim = simulate("hanblue")
    nowhere = dataclasses.replace(hanblue(sim), port=free_port())
    async with serve(nowhere, wait=False) as driver:
        await driver.until(lambda: driver.service.units[10].failures)
        assert await driver.bits(10, 0, 3) == [False, False, False]
        assert await driver.text(10, 2) == ""
        assert await driver.registers(10, 22, 3) == [0, NO_VALUE, NO_VALUE]
        assert is_nan(await driver.float32(10, 18)) and is_nan(await driver.float32(10, 50))


@pytest.mark.parametrize("writes, code", [(True, ILLEGAL_ADDRESS), (False, ILLEGAL_FUNCTION)])
async def test_nothing_can_be_written(simulate: Simulate, writes: bool, code: int) -> None:
    sim = simulate("hanblue")
    async with serve(hanblue(sim), writes=writes) as driver:
        assert await driver.write_coil(10, 0, True) == code
        assert await driver.write_register(10, 22, 1) == code
        answers: Any = (
            await driver.client.read_coils(0, count=1, device_id=10),
            await driver.client.read_holding_registers(0, count=1, device_id=10),
        )
        assert [answer.exception_code for answer in answers] == [ILLEGAL_ADDRESS, ILLEGAL_ADDRESS]
