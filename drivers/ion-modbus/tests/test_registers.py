"""The register map: its encodings, its layouts, the values of each point, and the README's copy of it.
These tests need no simulator: the units get ion-lan's own result classes."""

from __future__ import annotations

import math
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple

import pytest
from ion_lan import (
    ChannelReading,
    HANblueInfo,
    MeterReading,
    PhaseReading,
    RelayGroup,
    RelayInfo,
    RelayMode,
    RelayReading,
    TariffReading,
)

from ion_modbus import registers as reg
from ion_modbus.config import HANblueSettings, RelaySettings
from ion_modbus.units import HANblueUnit, RelayUnit

README = Path(__file__).resolve().parents[1] / "README.md"
MEASURED = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def decode32(words: list) -> float:
    return float(struct.unpack(">f", struct.pack(">HH", *words))[0])


def decode64(words: list) -> float:
    return float(struct.unpack(">d", struct.pack(">HHHH", *words))[0])


def test_values_come_high_word_first() -> None:
    assert reg.float32(1.5) == [0x3FC0, 0x0000] and reg.float32(-2) == [0xC000, 0x0000]
    assert reg.float64(2) == [0x4000, 0, 0, 0]
    assert reg.uint32(0x12345678) == [0x1234, 0x5678]
    for missing in (None, math.nan, math.inf, -math.inf, 1e39):  # 1e39 is too large for a float32
        assert reg.float32(missing) == [0x7FC0, 0x0000]  # NaN
    assert math.isnan(decode64(reg.float64(None)))
    assert decode64(reg.float64(123456789.0)) == 123456789.0  # beyond float32's whole numbers


def test_text() -> None:
    assert reg.ascii_registers("SIM1", 3) == [0x5349, 0x4D31, 0]  # "SI", "M1", NUL padding
    assert reg.ascii_registers("ABCDEFG", 2) == [0x4142, 0x4344]  # cut to the field
    assert reg.ascii_registers("Ação", 2) == [0x413F, 0x3F6F]  # "?" for what isn't ASCII


TABLES = [(device, table) for device, layouts in reg.LAYOUTS.items() for table in layouts]


@pytest.mark.parametrize("device, table", TABLES)
def test_points_do_not_overlap(device: str, table: str) -> None:
    layout = reg.LAYOUTS[device][table]
    used = {}
    for point in layout.points:
        if point.field.registers > 1:
            assert point.address % 2 == 0, point  # values of several registers start at even addresses
        for address in range(point.address, point.address + point.field.registers):
            assert address not in used and address < layout.size, (point, used.get(address))
            used[address] = point
    for block in layout.blocks:
        if block.count > 1:  # each group, channel, phase or tariff stays within its stride
            assert max(f.offset + f.registers for f in block.fields) <= block.stride
    assert set(layout.writable) <= {point.name for point in layout.points}


def test_the_readme_has_the_map_of_the_code() -> None:
    text = README.read_text(encoding="utf-8")
    start, end = "<!-- register map: start -->", "<!-- register map: end -->"
    assert text.count(start) == text.count(end) == 1
    section = text.split(start)[1].split(end)[0]
    assert section.strip() == reg.markdown().strip(), "Paste the output of `python -m ion_modbus --map` in README.md"


def test_every_mode_of_ion_lan_has_a_code() -> None:
    assert sorted(m.name for m in RelayMode) == sorted(m.name for m in reg.Mode if m is not reg.Mode.NONE)
    assert [reg.Mode[m.name.upper()] for m in reg.WRITABLE_MODES] == [reg.Mode[m.name] for m in RelayMode.COMMANDABLE]


def channel(number: int, group: int) -> ChannelReading:
    return ChannelReading(
        channel=number, group=group, relay_on=number % 2 == 1, voltage=230.0 + number, current=float(number),
        active_power=100.0 * number, apparent_power=110.0 * number, power_factor=0.9, frequency=50.0,
        energy_imported=1000.0 * number, energy_exported=0.0, voltage_thd=0.02, current_thd=0.1,
    )


def relay_unit(groups: Tuple[RelayGroup, ...], stale: bool = False) -> RelayUnit:
    unit = RelayUnit(RelaySettings("relay 1", 1, "192.0.2.1"), None, 3.0, True)  # type: ignore[arg-type]
    unit.info = RelayInfo("SN1", "2.3.0", "1.4.2", ("ethernet",), False, None)
    in_groups = {c: g.group for g in groups for c in g.channels}
    channels = tuple(channel(n, in_groups.get(n, 0)) for n in (1, 2, 3, 4))
    unit._apply(RelayReading(MEASURED, stale, channels, groups, 1000.0, 10000.0, 0.0))
    return unit


def test_relay_values() -> None:
    unit = relay_unit((
        RelayGroup(1, (1, 2), True, None, RelayMode.SCHEDULE_OVERRIDE, None, None),
        RelayGroup(2, (3,), False, True, RelayMode.MANAGED, "demandcontrol", None),  # on its way on
        RelayGroup(3, (4,), False, None, RelayMode.FAULT, "a-new-cause", None),
    ))
    ir = unit.read(reg.INPUT_REGISTERS, 0, 320)
    assert ir[0:2] == [1, 1] and ir[2:4] == [0x534E, 0x3100]  # "SN1"
    assert ir[50:52] == reg.uint32(int(MEASURED.timestamp()))
    assert decode32(ir[52:54]) == 1000 and decode64(ir[54:58]) == 10000
    # reported mode, cause, pending mode, channels, command result
    assert ir[100:105] == [reg.Mode.SCHEDULE_OVERRIDE, 0, 0, 0b0011, reg.Result.IDLE]
    assert ir[110:115] == [reg.Mode.MANAGED, 2, 0, 0b0100, reg.Result.IDLE]
    assert ir[120:125] == [reg.Mode.FAULT, reg.CAUSE_UNKNOWN, 0, 0b1000, reg.Result.IDLE]
    assert ir[130:135] == [0, 0, 0, 0, 0]
    assert [ir[200 + 30 * n] for n in range(4)] == [1, 1, 2, 3]
    assert decode32(ir[232:234]) == 232 and decode64(ir[278:282]) == 3000  # voltage of channel 2, import of 3
    hr = unit.read(reg.HOLDING_REGISTERS, 100, 31)
    assert [hr[0], hr[10], hr[20], hr[30]] == [0, reg.Mode.MANAGED, 0, 0]  # schedule_override can't be written
    coils = unit.read(reg.COILS, 100, 32)
    assert [coils[0], coils[10], coils[20], coils[30]] == [True, True, False, False]
    assert [coils[1], coils[11], coils[21], coils[31]] == [False] * 4  # release reads 0
    di = unit.read(reg.DISCRETE_INPUTS, 0, 320)
    assert di[0:2] == [True, False]
    assert di[100:105] == [True, True, False, True, False]  # exists, on, locked, switchable, switch pending
    assert di[110:115] == [True, False, False, False, True]
    assert di[120:125] == [True, False, True, False, False]
    assert di[130:135] == [False] * 5
    assert [di[200 + 30 * n] for n in range(4)] == [True, False, True, False]


def test_a_mode_change_under_way_and_modes_this_version_does_not_know() -> None:
    unit = relay_unit((RelayGroup(1, (1, 2, 3, 4), True, None, RelayMode.SCHEDULE, None, RelayMode.MANAGED),))
    assert unit.read(reg.INPUT_REGISTERS, 100, 3) == [reg.Mode.SCHEDULE, 0, reg.Mode.MANAGED]
    assert unit.read(reg.HOLDING_REGISTERS, 100, 1) == [reg.Mode.MANAGED]  # the one on its way
    unit = relay_unit((RelayGroup(1, (1, 2, 3, 4), True, None, RelayMode.UNKNOWN, None, RelayMode.UNKNOWN),))
    assert unit.read(reg.INPUT_REGISTERS, 100, 3) == [reg.Mode.UNKNOWN, 0, reg.Mode.UNKNOWN]
    assert unit.read(reg.HOLDING_REGISTERS, 100, 1) == [0]
    assert unit.read(reg.DISCRETE_INPUTS, 103, 1) == [False]  # takes no switch command


def test_stale_and_unreachable_relays() -> None:
    unit = relay_unit((RelayGroup(1, (1, 2, 3, 4), True, None, RelayMode.SCHEDULE, None, None),), stale=True)
    ir = unit.read(reg.INPUT_REGISTERS, 0, 320)
    assert all(math.isnan(decode32(ir[a : a + 2])) for a in (52, 202, 232, 214))  # measurements
    assert math.isnan(decode64(ir[54:58])) and ir[200] == 1 and ir[100] == reg.Mode.SCHEDULE
    assert unit.read(reg.DISCRETE_INPUTS, 0, 2) == [True, True]
    unit._failed(OSError("unplugged"))
    assert unit.read(reg.DISCRETE_INPUTS, 0, 320) == [False] * 320
    ir = unit.read(reg.INPUT_REGISTERS, 0, 320)
    assert ir[0:4] == [1, 1, 0x534E, 0x3100]  # the serial number stays
    assert ir[50:52] == [0, 0] and ir[100:105] == [0] * 5 and ir[200] == 0
    assert math.isnan(decode32(ir[202:204])) and math.isnan(decode64(ir[218:222]))
    assert unit.read(reg.HOLDING_REGISTERS, 0, 140) == [0] * 140
    assert unit.read(reg.COILS, 0, 140) == [False] * 140


def test_reads_outside_the_map() -> None:
    unit = relay_unit(())
    assert unit.read(reg.INPUT_REGISTERS, 319, 2) == reg.NOT_HERE
    assert unit.read(reg.COILS, 140, 1) == reg.NOT_HERE
    assert unit.read("no such table", 0, 1) == reg.NOT_HERE


def test_hanblue_values() -> None:
    unit = HANblueUnit(HANblueSettings("hanblue 1", 10, "192.0.2.2"), None, 10.0, True)  # type: ignore[arg-type]
    unit.info = HANblueInfo("hb-1", True, 30.0)
    unit.reading = MeterReading(
        time=MEASURED, supply_on=None, active_power=-500.0, reactive_power=None, apparent_power=None, current=2.0,
        power_factor=0.5, frequency=50.0, neutral_current=None, energy_imported=2.0**40, energy_exported=1.0,
        reactive_energy_imported=None, reactive_energy_exported=None,
        phases=(PhaseReading(1, 230.0, 2.0, -500.0, 0.5),), active_tariff=2,
        tariffs=(TariffReading(1, 100.0, None), TariffReading(3, 300.0, 3.0)),
    )
    unit.reachable = True
    ir = unit.read(reg.INPUT_REGISTERS, 0, 260)
    assert ir[0:2] == [1, 2] and ir[2:4] == [0x6862, 0x2D31]  # "hb-1"
    assert decode32(ir[18:20]) == 30 and ir[20:22] == reg.uint32(int(MEASURED.timestamp()))
    assert ir[22:25] == [2, reg.NO_VALUE, 1]  # tariff 2, supply not reported, cloud connected
    assert decode32(ir[50:52]) == -500 and math.isnan(decode32(ir[52:54]))
    assert decode64(ir[64:68]) == 2.0**40
    assert decode32(ir[100:102]) == 230 and math.isnan(decode32(ir[110:112]))
    assert decode64(ir[200:204]) == 100 and math.isnan(decode64(ir[204:208])) and math.isnan(decode64(ir[210:214]))
    assert decode64(ir[224:228]) == 3
    assert unit.read(reg.DISCRETE_INPUTS, 0, 3) == [True, False, True]
    assert unit.read(reg.COILS, 0, 1) == reg.NOT_HERE
