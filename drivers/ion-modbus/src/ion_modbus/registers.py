"""The register map: every Modbus address the server answers, for each kind of device.

Each device kind has four tables, as Modbus has: coils, discrete inputs, input
registers and holding registers. A table is a Layout of Blocks: the device's own
block, and blocks repeated for each relay group, channel, phase or tariff at a
fixed stride. The units fill the values in (units.py); markdown() writes the
README's tables from the same definitions, so the two can't drift apart.

Addresses are the protocol's, counted from 0. Registers are 16 bits; values that
take several registers come high word first (big-endian word order, "ABCD").
"""

from __future__ import annotations

import enum
import math
import struct
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from pymodbus.constants import ExcCodes

MAP_VERSION = 1  # goes up when an address changes meaning; new addresses don't change it

COILS = "coils"
DISCRETE_INPUTS = "discrete_inputs"
INPUT_REGISTERS = "input_registers"
HOLDING_REGISTERS = "holding_registers"
BIT_TABLES = (COILS, DISCRETE_INPUTS)
TABLES = (DISCRETE_INPUTS, COILS, INPUT_REGISTERS, HOLDING_REGISTERS)
TABLE_TITLES = {
    COILS: "Coils (function codes 1, 5 and 15)",
    DISCRETE_INPUTS: "Discrete inputs (function code 2)",
    INPUT_REGISTERS: "Input registers (function code 4)",
    HOLDING_REGISTERS: "Holding registers (function codes 3, 6 and 16)",
}

# Registers each type takes. ASCII fields give their size.
SIZES = {"bit": 1, "uint16": 1, "uint32": 2, "float32": 2, "float64": 4}
NO_VALUE = 0xFFFF  # a uint16 flag whose value is missing


class DeviceKind(enum.IntEnum):
    """Input register 1 of every unit."""

    RELAY = 1
    HANBLUE = 2


DEVICE_KINDS = {DeviceKind.RELAY: "iON Smart Relay", DeviceKind.HANBLUE: "HANblue"}


class Mode(enum.IntEnum):
    """Mode codes: the reported_mode, pending_mode and mode registers of a relay group.
    The names are ion-lan's RelayMode values."""

    NONE = 0
    SCHEDULE = 1
    MANUAL_OVERRIDE = 2
    MANAGED = 3
    SCHEDULE_OVERRIDE = 4
    LOCAL_CONTROL = 5
    TIMETABLE = 6
    FAULT = 7
    UNKNOWN = 255


MODE_TEXTS = {
    Mode.NONE: "No mode: the group doesn't exist or the driver has no reading of the relay. In `pending_mode`: no "
    "change under way. In the holding register `mode`: the group's mode is none of the three you can write.",
    Mode.SCHEDULE: "The relay's schedule drives the group.",
    Mode.MANUAL_OVERRIDE: "Switch commands drive the group (coil `on`). Writing it to a locked group is refused: "
    "only coil `release` releases a lock.",
    Mode.MANAGED: "The relay's demand management drives the group, within the limits it was given. `mode_cause` "
    "says why it acted.",
    Mode.SCHEDULE_OVERRIDE: "A switch command on top of the schedule, until the schedule's next event (firmware "
    "built for it). Takes switch commands. Reported only.",
    Mode.LOCAL_CONTROL: "Someone switched the group by hand on the panel. Locked. Reported only.",
    Mode.TIMETABLE: "The measuring chip's own timetable. Reported only.",
    Mode.FAULT: "A protection tripped; `mode_cause` says which. Locked. Reported only.",
    Mode.UNKNOWN: "A mode this version of the driver doesn't know. Takes no switch command.",
}
WRITABLE_MODES = (Mode.SCHEDULE, Mode.MANUAL_OVERRIDE, Mode.MANAGED)  # ion-lan's RelayMode.COMMANDABLE

# Cause codes: the relay's names for what made demand management act or a protection trip, in the
# order the firmware numbers them, from 1. 0 is no cause; 255 a cause this version doesn't know.
CAUSES = (
    "energycredit",
    "demandcontrol",
    "highfrequency",
    "lowfrequency",
    "highve",
    "lowve",
    "overvoltage",
    "undervoltage",
    "currentuserlimit",
    "apparentpoweruserlimit",
    "maxcurrent",
    "maxapparentpower",
    "maxtemperature",
)
CAUSE_NONE, CAUSE_UNKNOWN = 0, 255


def cause_code(cause: Optional[str]) -> int:
    """The code of a cause as the relay names it ("overvoltage"), 0 for None, 255 for one this version doesn't know."""
    if cause is None:
        return CAUSE_NONE
    return CAUSES.index(cause) + 1 if cause in CAUSES else CAUSE_UNKNOWN


class Result(enum.IntEnum):
    """Command results: the command_result register of a relay group."""

    IDLE = 0
    RUNNING = 1
    DONE = 2
    REFUSED = 3
    TIMEOUT = 4
    FAILED = 5


RESULT_TEXTS = {
    Result.IDLE: "No command for the group since the driver started.",
    Result.RUNNING: "A command written for the group is waiting or under way.",
    Result.DONE: "The relay carried out the latest command, or the latest write found what it asked for in effect "
    "already.",
    Result.REFUSED: "The relay or the iON rules refused the latest command when its turn came: the group's mode, "
    "a lock, a mode change under way or a group that no longer exists.",
    Result.TIMEOUT: "The relay didn't report the change within 10 s. It may still carry the command out; or another "
    "command for the group was still under way, and this one wasn't sent.",
    Result.FAILED: "The latest command couldn't be carried out: the relay couldn't be reached or answered with an "
    "error.",
}

# The exceptions the server answers with, and when. Writes are checked at once, against the latest
# reading and the commands still waiting, and nothing is sent to the device when one is refused.
ILLEGAL_FUNCTION = ExcCodes.ILLEGAL_FUNCTION  # a function code the server doesn't answer
WRITES_OFF = ExcCodes.ILLEGAL_FUNCTION
NOT_HERE = ExcCodes.ILLEGAL_ADDRESS
BAD_VALUE = ExcCodes.ILLEGAL_VALUE
REFUSED = ExcCodes.DEVICE_FAILURE
BUSY = ExcCodes.DEVICE_BUSY
NO_SUCH_UNIT = ExcCodes.GATEWAY_PATH_UNAVIABLE  # sic: pymodbus's spelling
NO_READING = ExcCodes.GATEWAY_NO_RESPONSE
EXCEPTIONS: Tuple[Tuple[int, str, str], ...] = (
    (WRITES_OFF, "ILLEGAL FUNCTION", "Any write while `writes = off`, the default."),
    (
        NOT_HERE,
        "ILLEGAL DATA ADDRESS",
        "An address outside the unit's map, a write to an address that can't be written (every address of a "
        "HANblue), or a command for a relay group that doesn't exist.",
    ),
    (BAD_VALUE, "ILLEGAL DATA VALUE", "A mode other than 1, 2 or 3 written to `mode`, or a malformed request."),
    (
        REFUSED,
        "SERVER DEVICE FAILURE (SLAVE DEVICE FAILURE in older documents)",
        "The iON rules refuse the command in the group's present state: a switch for a group whose mode isn't "
        "manual_override or schedule_override, or a switch or a mode for a locked group, manual_override included.",
    ),
    (
        BUSY,
        "SERVER DEVICE BUSY",
        "Try again shortly: the relay has a mode change under way for the group that no command waiting in the "
        "driver will finish (another app started it, or an earlier command timed out), or 16 commands are already "
        "waiting for the device.",
    ),
    (NO_SUCH_UNIT, "GATEWAY PATH UNAVAILABLE", "A unit id that no device in the configuration has."),
    (
        NO_READING,
        "GATEWAY TARGET DEVICE FAILED TO RESPOND",
        "A write for a device the driver has no current reading of: it can't be reached, or the driver has just "
        "started. Reads still answer, with `reachable` 0.",
    ),
)


@dataclass(frozen=True)
class Field:
    """A value at an offset in its block."""

    offset: int
    name: str
    type: str  # "bit", "uint16", "uint32", "float32", "float64" or "ascii"
    text: str
    unit: str = ""
    size: int = 0  # registers, for "ascii"

    @property
    def registers(self) -> int:
        return self.size or SIZES[self.type]


@dataclass(frozen=True)
class Block:
    """Fields that belong together: the device's, or those of each group, channel, phase or tariff."""

    name: str  # "device", "group", "channel", "phase", "tariff"
    base: int
    fields: Tuple[Field, ...]
    count: int = 1
    stride: int = 0

    def address(self, number: int, field: Field) -> int:
        return self.base + self.stride * (number - 1) + field.offset

    @property
    def end(self) -> int:
        """The first address after the block's last instance."""
        if self.count > 1:
            return self.base + self.stride * self.count
        return self.base + max(f.offset + f.registers for f in self.fields)


@dataclass(frozen=True)
class Point:
    """A field of one instance of a block, at its address."""

    address: int
    block: Block
    number: int  # the group, channel, phase or tariff, from 1; 1 for the device block
    field: Field

    @property
    def name(self) -> str:
        return self.field.name


@dataclass(frozen=True)
class Layout:
    """One table of one kind of device."""

    device: str  # "relay" or "hanblue"
    table: str
    blocks: Tuple[Block, ...]
    writable: Tuple[str, ...] = ()  # names of fields that can be written

    @property
    def bits(self) -> bool:
        return self.table in BIT_TABLES

    @property
    def size(self) -> int:
        """Addresses from 0 to size - 1 can be read. Those that hold nothing read 0."""
        return max((b.end for b in self.blocks), default=0)

    @cached_property
    def points(self) -> Tuple[Point, ...]:
        found = []
        for block in self.blocks:
            for number in range(1, block.count + 1):
                for field in block.fields:
                    found.append(Point(block.address(number, field), block, number, field))
        found.sort(key=lambda p: p.address)
        return tuple(found)

    @cached_property
    def _by_address(self) -> Dict[int, Point]:
        return {p.address: p for p in self.points}

    def point_at(self, address: int) -> Optional[Point]:
        """The point whose first address this is, if any."""
        return self._by_address.get(address)


def _layouts(device: str, tables: Dict[str, Tuple[Tuple[Block, ...], Tuple[str, ...]]]) -> Dict[str, Layout]:
    return {table: Layout(device, table, blocks, writable) for table, (blocks, writable) in tables.items()}


_GROUPS = {"base": 100, "count": 4, "stride": 10}
_CHANNELS = {"base": 200, "count": 4, "stride": 30}

RELAY: Dict[str, Layout] = _layouts(
    "relay",
    {
        DISCRETE_INPUTS: (
            (
                Block("device", 0, (
                    Field(0, "reachable", "bit", "1 while the driver gets readings from the relay. While it is 0, "
                          "the other bits read 0 and the measurements NaN."),
                    Field(1, "stale", "bit", "1 when the relay says its measurements are more than 30 s old, which "
                          "points to a fault inside it. The measurements then read NaN."),
                )),
                Block("group", fields=(
                    Field(0, "exists", "bit", "1 while at least one channel is in the group. Only then does the "
                          "group exist and take commands."),
                    Field(1, "on", "bit", "The group's relays are on (closed), as the relay reports them."),
                    Field(2, "locked", "bit", "A protection tripped (`fault`) or someone switched the group by "
                          "hand on the panel (`local_control`). It takes no command until it is released."),
                    Field(3, "switchable", "bit", "The group takes switch commands: its mode is manual_override "
                          "or schedule_override."),
                    Field(4, "switch_pending", "bit", "A switch command is still moving the group's relays."),
                ), **_GROUPS),
                Block("channel", fields=(
                    Field(0, "relay_on", "bit", "The channel's relay is on (closed)."),
                ), **_CHANNELS),
            ),
            (),
        ),
        COILS: (
            (
                Block("group", fields=(
                    Field(0, "on", "bit", "Write 1 to switch the group on, 0 to switch it off. Reads the state "
                          "the group is switched to: that of the latest command while one is waiting or under way, "
                          "else the one the relay reports."),
                    Field(1, "release", "bit", "Write 1 to release a locked group: it goes to manual_override with "
                          "its relays as they are. 1 does nothing for a group that isn't locked, and 0 nothing at "
                          "all. Reads 0."),
                ), **_GROUPS),
            ),
            ("on", "release"),
        ),
        INPUT_REGISTERS: (
            (
                Block("device", 0, (
                    Field(0, "map_version", "uint16", f"{MAP_VERSION}: the version of this register map."),
                    Field(1, "device_kind", "uint16", "1: an iON Smart Relay."),
                    Field(2, "serial_number", "ascii", "As printed on the relay. Empty until the driver has read "
                          "it; kept while the relay can't be reached.", size=16),
                    Field(18, "firmware_version", "ascii", "The firmware that runs the relay's LAN API.", size=16),
                    Field(34, "controller_version", "ascii", "The firmware of the relay's measuring chip.", size=16),
                    Field(50, "reading_time", "uint32", "When the relay measured, as Unix time (seconds since "
                          "1970-01-01 UTC); 0 without a reading.", "s"),
                    Field(52, "active_power", "float32", "Sum over the four channels; negative while exporting.",
                          "W"),
                    Field(54, "energy_imported", "float64", "Sum of the channels' import counters.", "Wh"),
                    Field(58, "energy_exported", "float64", "Sum of the channels' export counters.", "Wh"),
                )),
                Block("group", fields=(
                    Field(0, "reported_mode", "uint16", "What drives the group, as the relay reports it: a mode "
                          "code."),
                    Field(1, "mode_cause", "uint16", "Why demand management acted or which protection tripped: a "
                          "cause code, 0 for none."),
                    Field(2, "pending_mode", "uint16", "The mode a mode change is on its way to: a mode code, 0 "
                          "when none is under way."),
                    Field(3, "channels", "uint16", "The group's channels, as bits: bit 0 is channel 1, bit 3 "
                          "channel 4. 0 when the group doesn't exist."),
                    Field(4, "command_result", "uint16", "The outcome of the latest command written for the group: "
                          "a command result."),
                ), **_GROUPS),
                Block("channel", fields=(
                    Field(0, "group", "uint16", "The relay group the channel is in, 1 to 4; 0 without a reading."),
                    Field(2, "voltage", "float32", "RMS.", "V"),
                    Field(4, "current", "float32", "RMS.", "A"),
                    Field(6, "active_power", "float32", "Negative while the circuit exports, behind a solar "
                          "inverter for example.", "W"),
                    Field(8, "apparent_power", "float32", "", "VA"),
                    Field(10, "power_factor", "float32", "-1 to 1, negative while exporting."),
                    Field(12, "frequency", "float32", "", "Hz"),
                    Field(14, "voltage_thd", "float32", "Total harmonic distortion of the voltage, as a ratio: 0.03 "
                          "is 3 %."),
                    Field(16, "current_thd", "float32", "Total harmonic distortion of the current, as a ratio."),
                    Field(18, "energy_imported", "float64", "The channel's import counter.", "Wh"),
                    Field(22, "energy_exported", "float64", "The channel's export counter.", "Wh"),
                ), **_CHANNELS),
            ),
            (),
        ),
        HOLDING_REGISTERS: (
            (
                Block("group", fields=(
                    Field(0, "mode", "uint16", "Write 1 (schedule), 2 (manual_override) or 3 (managed) to give the "
                          "group that mode. Reads the mode it is set to, 1, 2 or 3 (the one on its way while a "
                          "change is waiting or under way), or 0 when its mode is none of them."),
                ), **_GROUPS),
            ),
            ("mode",),
        ),
    },
)

HANBLUE: Dict[str, Layout] = _layouts(
    "hanblue",
    {
        DISCRETE_INPUTS: (
            (
                Block("device", 0, (
                    Field(0, "reachable", "bit", "1 while the driver gets answers from the HANblue. While it is 0, "
                          "the other bits read 0 and the values NaN."),
                    Field(1, "supply_on", "bit", "The meter's own breaker lets power through. 0 when it doesn't, "
                          "or when the meter doesn't say: input register `supply_on` tells them apart."),
                    Field(2, "cloud_connected", "bit", "The HANblue is connected to the iON cloud."),
                )),
            ),
            (),
        ),
        INPUT_REGISTERS: (
            (
                Block("device", 0, (
                    Field(0, "map_version", "uint16", f"{MAP_VERSION}: the version of this register map."),
                    Field(1, "device_kind", "uint16", "2: a HANblue."),
                    Field(2, "device_id", "ascii", "The HANblue's ID in the iON cloud, usually its MAC address. "
                          "Empty until the driver has read it; kept while the HANblue can't be reached.", size=16),
                    Field(18, "read_interval", "float32", "How often the HANblue reads the meter.", "s"),
                    Field(20, "reading_time", "uint32", "The meter's clock when the HANblue read it, as Unix time; "
                          "0 when there's no reading or the meter's clock isn't set.", "s"),
                    Field(22, "active_tariff", "uint16", "The tariff (rate) in force, numbered from 1; 0 when the "
                          "meter doesn't say."),
                    Field(23, "supply_on", "uint16", "1 when the meter's own breaker lets power through, 0 when it "
                          "doesn't, 65535 when the meter doesn't say."),
                    Field(24, "cloud_connected", "uint16", "1 while the HANblue is connected to the iON cloud, 0 "
                          "when it isn't, 65535 while it can't be reached."),
                    Field(50, "active_power", "float32", "The whole installation; negative while exporting.", "W"),
                    Field(52, "reactive_power", "float32", "", "var"),
                    Field(54, "apparent_power", "float32", "", "VA"),
                    Field(56, "current", "float32", "Summed over the phases.", "A"),
                    Field(58, "power_factor", "float32", "0 to 1."),
                    Field(60, "frequency", "float32", "", "Hz"),
                    Field(62, "neutral_current", "float32", "", "A"),
                    Field(64, "energy_imported", "float64", "The meter's import counter, over all tariffs.", "Wh"),
                    Field(68, "energy_exported", "float64", "The meter's export counter, over all tariffs.", "Wh"),
                    Field(72, "reactive_energy_imported", "float64", "", "varh"),
                    Field(76, "reactive_energy_exported", "float64", "", "varh"),
                )),
                Block("phase", 100, (
                    Field(0, "voltage", "float32", "", "V"),
                    Field(2, "current", "float32", "", "A"),
                    Field(4, "active_power", "float32", "Negative while exporting.", "W"),
                    Field(6, "power_factor", "float32", "0 to 1."),
                ), count=3, stride=10),
                Block("tariff", 200, (
                    Field(0, "energy_imported", "float64", "", "Wh"),
                    Field(4, "energy_exported", "float64", "", "Wh"),
                ), count=6, stride=10),
            ),
            (),
        ),
    },
)

LAYOUTS = {"relay": RELAY, "hanblue": HANBLUE}


# Encoding


def float32(value: Optional[float]) -> List[int]:
    """Two registers, high word first. None, NaN, infinities and values too large read NaN."""
    return _float(value, ">f", ">HH")


def float64(value: Optional[float]) -> List[int]:
    """Four registers, high word first, NaN as float32()."""
    return _float(value, ">d", ">HHHH")


def _float(value: Optional[float], number: str, words: str) -> List[int]:
    if value is None or not math.isfinite(value):
        value = math.nan
    try:
        raw = struct.pack(number, value)
    except OverflowError:
        raw = struct.pack(number, math.nan)
    return list(struct.unpack(words, raw))


def uint32(value: int) -> List[int]:
    return list(struct.unpack(">HH", struct.pack(">I", min(max(int(value), 0), 0xFFFFFFFF))))


def ascii_registers(text: str, size: int) -> List[int]:
    """Text as ASCII, two characters per register, the first in the high byte, padded with NUL bytes.
    Other characters become "?"; text longer than the field is cut."""
    raw = text.encode("ascii", errors="replace")[: size * 2].ljust(size * 2, b"\0")
    return list(struct.unpack(f">{size}H", raw))


def encode(field: Field, value: Any) -> Union[List[int], List[bool]]:
    if field.type == "bit":
        return [bool(value)]
    if field.type == "uint16":
        return [min(max(int(value), 0), 0xFFFF)]
    if field.type == "uint32":
        return uint32(value)
    if field.type == "float32":
        return float32(value)
    if field.type == "float64":
        return float64(value)
    if field.type == "ascii":
        return ascii_registers(value or "", field.registers)
    raise ValueError(f"unknown type {field.type!r}")


def build(layout: Layout, value: Callable[[Point], Any]) -> list:
    """The table's values, address by address: bools for coils and discrete inputs, registers for the others."""
    image: list = [False] * layout.size if layout.bits else [0] * layout.size
    for point in layout.points:
        image[point.address : point.address + point.field.registers] = encode(point.field, value(point))
    return image


# The README's register map


_INSTANCE = {"group": "Group", "channel": "Channel", "phase": "Phase", "tariff": "Tariff"}
_TYPES = {
    "uint16": "uint16",
    "uint32": "uint32 (2 registers)",
    "float32": "float32 (2 registers)",
    "float64": "float64 (4 registers)",
}


def _addresses(block: Block, field: Field) -> str:
    return ", ".join(str(block.address(n, field)) for n in range(1, block.count + 1))


def _type(field: Field) -> str:
    if field.type == "ascii":
        return f"ASCII, {field.registers * 2} characters ({field.registers} registers)"
    return _TYPES[field.type]


def _block_table(layout: Layout, block: Block) -> List[str]:
    lines = []
    if block.count > 1:
        numbers = ", ".join(str(n) for n in range(1, block.count + 1))
        lines += [
            f"{_INSTANCE[block.name]} *n* (1 to {block.count}) starts at {block.base} + {block.stride} × (*n* − 1); "
            f"the addresses are those of {block.name}s {numbers}.",
            "",
        ]
    if layout.bits:
        lines += ["| Address | Name | Description |", "|---|---|---|"]
        lines += [f"| {_addresses(block, f)} | `{f.name}` | {f.text} |" for f in block.fields]
    else:
        lines += ["| Address | Name | Type | Unit | Description |", "|---|---|---|---|---|"]
        lines += [
            f"| {_addresses(block, f)} | `{f.name}` | {_type(f)} | {f.unit} | {f.text or '—'} |" for f in block.fields
        ]
    return lines


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return lines + ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows] + [""]


def _codes(title: str, head: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    return [f"#### {title}", ""] + _table(head, rows)


def markdown() -> str:
    """The register map and its code tables, in Markdown, as the README has them."""
    lines: List[str] = []
    for device, title in (("relay", "iON Smart Relay"), ("hanblue", "HANblue")):
        layouts = LAYOUTS[device]
        lines += [f"### {title}", ""]
        for table in TABLES:
            layout = layouts.get(table)
            if layout is None:
                continue
            lines += [f"#### {TABLE_TITLES[table]}", ""]
            for block in layout.blocks:
                lines += _block_table(layout, block) + [""]
        missing = [TABLE_TITLES[t].split(" (")[0].lower() for t in TABLES if t not in layouts]
        if missing:
            lines += [f"A {title} has no {' and no '.join(missing)}: reading them answers ILLEGAL DATA ADDRESS.", ""]
    lines += ["### Codes", ""]
    modes = [(int(m), f"`{m.name.lower()}`", MODE_TEXTS[m]) for m in Mode]
    lines += _codes("Mode codes", ("Code", "Mode", "Meaning"), modes)
    causes = [(CAUSE_NONE, "none: no cause, or a mode without one")]
    causes += [(n, f"`{name}`") for n, name in enumerate(CAUSES, start=1)]
    causes += [(CAUSE_UNKNOWN, "unknown: a cause this version of the driver doesn't know")]
    lines += _codes("Cause codes, with the relay's names for the causes", ("Code", "Cause"), causes)
    results = [(int(r), f"`{r.name.lower()}`", RESULT_TEXTS[r]) for r in Result]
    lines += _codes("Command results", ("Code", "Result", "Meaning"), results)
    lines += _codes("Device kinds", ("Code", "Device"), [(int(k), DEVICE_KINDS[k]) for k in DeviceKind])
    lines += ["### Exception codes", ""]
    lines += _table(("Code", "Exception", "When"), [(f"{c:02X} hex", name, text) for c, name, text in EXCEPTIONS])
    return "\n".join(lines).rstrip() + "\n"
