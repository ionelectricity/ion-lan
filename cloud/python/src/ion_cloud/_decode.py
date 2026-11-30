"""API v4 items to models: pure functions without I/O.

Each function takes an item as API v4 returns it: the device's message as it
was stored, with `time` renamed `timestamp` and turned into ISO 8601 text at
every depth. They also take the device's own message (with `time` in Unix
seconds or milliseconds). The units are those of cloud/docs/device-data.md,
which cites the firmware for each; what it marks unverified stays raw.

The fixtures in cloud/fixtures pin down what each function returns; the
JavaScript package decodes the same fixtures the same way.
"""

from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .errors import ApiError
from .models import (
    ChannelMode,
    ChannelReading,
    DeviceEvent,
    DeviceEventKind,
    GroupChange,
    GroupMode,
    GroupState,
    MeterReading,
    PhaseReading,
    PowerQualityEvent,
    PowerQualityKind,
    RawEvent,
    RelayChanged,
    RelayEvent,
    RelayGroup,
    RelayGroups,
    RelayReading,
    TariffReading,
)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS_ABOVE = 20000000000  # API v4's rule: a time above this many seconds (the year 2603) is in milliseconds
_ISO = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(?:[.,](\d+))?(?:([Zz])|([+-])(\d{2}):?(\d{2}))?",
    re.ASCII,
)
_CHANNEL = re.compile(r"channel_([1-9][0-9]*)")
_GROUP = re.compile(r"group_([1-4])")

# The relay mode byte (device-data.md 2.2): bits 3 to 1 are the mode, bits 7 to 4 the cause.
_CHANNEL_MODES = {
    0: ChannelMode.MANAGED,
    2: ChannelMode.TIMETABLE,
    4: ChannelMode.EXTERNAL,
    5: ChannelMode.UNLOCK,
    6: ChannelMode.LOCAL_CONTROL,
    7: ChannelMode.FAULT,
}
_CAUSES = {
    0x10: "energycredit",
    0x20: "demandcontrol",
    0x30: "highfrequency",
    0x40: "lowfrequency",
    0x50: "highve",
    0x60: "lowve",
    0x70: "overvoltage",
    0x80: "undervoltage",
    0x90: "currentuserlimit",
    0xA0: "apparentpoweruserlimit",
    0xB0: "maxcurrent",
    0xC0: "maxapparentpower",
    0xD0: "maxtemperature",
}
_GROUP_MODES = {mode.value: mode for mode in GroupMode if mode is not GroupMode.OTHER}
_DEVICE_EVENTS = {
    "POWERUP": DeviceEventKind.POWER_UP,
    "TIMECHANGED": DeviceEventKind.CLOCK_CHANGED,
    "SYNCHRONIZED": DeviceEventKind.CLOCK_SYNCHRONIZED,
}
_PQ_EVENTS = {
    "INT": PowerQualityKind.INTERRUPTION,
    "INTERRUPT": PowerQualityKind.INTERRUPTION,
    "DIP": PowerQualityKind.DIP,
    "SWELL": PowerQualityKind.SWELL,
    "RVC": PowerQualityKind.RAPID_VOLTAGE_CHANGE,
}
_TIME_KEYS = ("timestamp", "time")


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _frozen(data: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(copy.deepcopy(dict(data)))


def parse_time(value: Any) -> Optional[datetime]:
    """A time from API v4 (ISO 8601 text) or from a device (Unix seconds, or milliseconds
    above 2e10), to the millisecond, or None when it isn't one. Digits beyond the
    millisecond are cut off, as JavaScript's Date keeps them."""
    if _is_number(value):
        try:
            # Rounded half up, as the JavaScript package does.
            ms = math.floor((value if value > _MS_ABOVE else value * 1000) + 0.5)
            return EPOCH + timedelta(milliseconds=ms)
        except (OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    match = _ISO.fullmatch(value.strip())
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
    fraction = match.group(7) or ""
    ms = int(fraction[:3].ljust(3, "0")) if fraction else 0
    offset = 0
    if match.group(9):
        offset = (int(match.group(10)) * 60 + int(match.group(11))) * (1 if match.group(9) == "+" else -1)
    try:
        moment = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
        return moment + timedelta(milliseconds=ms, minutes=-offset)
    except (ValueError, OverflowError):
        return None


def has_zone(text: str) -> bool:
    """Whether ISO 8601 text says its time zone (Z or an offset)."""
    match = _ISO.fullmatch(text.strip())
    return bool(match and (match.group(8) or match.group(9)))


def _row_time(item: Mapping[str, Any], what: str) -> datetime:
    for key in _TIME_KEYS:
        if key in item:
            time = parse_time(item[key])
            if time is not None:
                return time
    raise ApiError(f"API v4 sent {what} without a readable time.")


def _item(item: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(item, Mapping):
        raise ApiError(f"API v4 sent {what} that isn't a JSON object.")
    return item


def _device_id(item: Mapping[str, Any]) -> str:
    value = item.get("id")
    return value if isinstance(value, str) else ""


class _Reader:
    """Takes values out of a JSON object; what it doesn't take ends up in rest()."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.data = data
        self.taken: set = set()

    def number(self, key: str, scale: float = 1.0) -> Optional[float]:
        value = self.data.get(key)
        if not _is_number(value):
            return None
        self.taken.add(key)
        return value / scale if scale != 1.0 else float(value)

    def integer(self, key: str) -> Optional[int]:
        value = self.data.get(key)
        if not _is_number(value) or value != int(value):
            return None
        self.taken.add(key)
        return int(value)

    def boolean(self, key: str) -> Optional[bool]:
        value = self.data.get(key)
        if not isinstance(value, bool):
            return None
        self.taken.add(key)
        return value

    def text(self, key: str) -> Optional[str]:
        value = self.data.get(key)
        if not isinstance(value, str):
            return None
        self.taken.add(key)
        return value

    def time(self, key: str) -> Optional[datetime]:
        value = parse_time(self.data.get(key))
        if value is not None:
            self.taken.add(key)
        return value

    def skip(self, *keys: str) -> None:
        self.taken.update(keys)

    def rest(self) -> Dict[str, Any]:
        return {k: v for k, v in self.data.items() if k not in self.taken}


# ---------------------------------------------------------------------------
# Relay telemetry (device-data.md 2.1 and 2.2)
# ---------------------------------------------------------------------------


def _relay_byte(reader: _Reader) -> Tuple[Optional[bool], Optional[ChannelMode], Optional[str]]:
    value = reader.integer("relay")
    if value is None or not 0 <= value <= 255:
        if value is not None:
            reader.taken.discard("relay")
        return None, None, None
    mode = _CHANNEL_MODES.get((value >> 1) & 0x07, ChannelMode.OTHER)
    cause = _CAUSES.get(value & 0xF0) if mode in (ChannelMode.MANAGED, ChannelMode.FAULT) else None
    return bool(value & 1), mode, cause


def _relay_channel(number: int, data: Mapping[str, Any]) -> ChannelReading:
    reader = _Reader(data)
    time = reader.time("timestamp") or reader.time("time")
    relay_on, mode, cause = _relay_byte(reader)
    return ChannelReading(
        channel=number,
        time=time,
        relay_on=relay_on,
        mode=mode,
        cause=cause,
        voltage=reader.number("vrms"),
        current=reader.number("irms"),
        active_power=reader.number("pactive"),
        apparent_power=reader.number("papparent"),
        power_factor=reader.number("pfactor"),
        frequency=reader.number("freq"),
        energy_imported=reader.number("eap"),
        energy_exported=reader.number("eam"),
        voltage_thd=reader.number("vthds"),
        current_thd=reader.number("ithds"),
        raw=_frozen(reader.rest()),
    )


def relay_reading(item: Any) -> RelayReading:
    """A relay telemetry item: one message, the latest sample of each channel."""
    data = _item(item, "a relay telemetry item")
    time = _row_time(data, "a relay telemetry item")
    channels: List[ChannelReading] = []
    rest: Dict[str, Any] = {}
    for key, value in data.items():
        match = _CHANNEL.fullmatch(key)
        if match and isinstance(value, Mapping):
            channels.append(_relay_channel(int(match.group(1)), value))
        elif key not in ("id", "timestamp", "time"):
            rest[key] = value
    channels.sort(key=lambda c: c.channel)
    return RelayReading(device_id=_device_id(data), time=time, channels=tuple(channels), raw=_frozen(rest))


# ---------------------------------------------------------------------------
# HANblue Central telemetry (device-data.md 3.1): mW, mVA, mvar, mA, mV, mWh, 1/10000
# ---------------------------------------------------------------------------


def _prune(data: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in data.items() if not (isinstance(v, dict) and not v)}


def meter_reading(item: Any) -> MeterReading:
    """A HANblue Central telemetry item: one reading of the meter."""
    data = _item(item, "a HANblue telemetry item")
    time = _row_time(data, "a HANblue telemetry item")
    raw: Dict[str, Any] = {}

    dcp = _Reader(_mapping(data.get("dcp")))
    supply_on = dcp.boolean("onOff")
    total = _Reader(_mapping(data.get("total")))
    active_power = total.number("activePower", 1000)
    apparent_power = total.number("apparentPower", 1000)
    reactive_power = total.number("reactivePower", 1000)
    current = total.number("activeCurrent", 1000)
    power_factor = total.number("powerFactor", 10000)
    energy_imported = total.number("cumulativeEnergyImported", 1000)
    energy_exported = total.number("cumulativeEnergyExported", 1000)

    phases_data = _mapping(data.get("phases"))
    phases: List[PhaseReading] = []
    phases_rest: Dict[str, Any] = {}
    for key, value in phases_data.items():
        match = re.fullmatch(r"l([1-3])", key)
        if not match or not isinstance(value, Mapping):
            phases_rest[key] = value
            continue
        phase = _Reader(value)
        phases.append(
            PhaseReading(
                phase=int(match.group(1)),
                voltage=phase.number("voltage", 1000),
                current=phase.number("activeCurrent", 1000),
                active_power=phase.number("activePower", 1000),
                power_factor=phase.number("powerFactor", 10000),
            )
        )
        if phase.rest():
            phases_rest[key] = phase.rest()
    phases.sort(key=lambda p: p.phase)

    tariffs_data = _Reader(_mapping(data.get("tariffs")))
    active_tariff = tariffs_data.integer("activeTariff")
    tariffs: List[TariffReading] = []
    tariffs_rest: Dict[str, Any] = {}
    for key, value in tariffs_data.rest().items():
        match = re.fullmatch(r"t([1-9])", key)
        if not match or not isinstance(value, Mapping):
            tariffs_rest[key] = value
            continue
        tariff = _Reader(value)
        tariffs.append(
            TariffReading(
                tariff=int(match.group(1)),
                energy_imported=tariff.number("imported", 1000),
                energy_exported=tariff.number("exported", 1000),
            )
        )
        if tariff.rest():
            tariffs_rest[key] = tariff.rest()
    tariffs.sort(key=lambda t: t.tariff)

    for key, value in data.items():
        if key in ("id", "timestamp", "time"):
            continue
        if key == "dcp" and isinstance(value, Mapping):
            raw[key] = dcp.rest()
        elif key == "total" and isinstance(value, Mapping):
            raw[key] = total.rest()
        elif key == "phases" and isinstance(value, Mapping):
            raw[key] = phases_rest
        elif key == "tariffs" and isinstance(value, Mapping):
            raw[key] = tariffs_rest
        else:
            raw[key] = value
    return MeterReading(
        device_id=_device_id(data),
        time=time,
        supply_on=supply_on,
        active_power=active_power,
        apparent_power=apparent_power,
        reactive_power=reactive_power,
        current=current,
        power_factor=power_factor,
        energy_imported=energy_imported,
        energy_exported=energy_exported,
        phases=tuple(phases),
        active_tariff=active_tariff,
        tariffs=tuple(tariffs),
        raw=_frozen(_prune(raw)),
    )


# ---------------------------------------------------------------------------
# Relay events (device-data.md 2.3)
# ---------------------------------------------------------------------------


def _group_state(number: int, data: Any) -> GroupState:
    reader = _Reader(_mapping(data))
    return GroupState(group=number, on=reader.boolean("state"), mode=reader.text("mode"))


def _relay_changed(data: Mapping[str, Any], time: datetime) -> RelayChanged:
    before: List[GroupState] = []
    after: List[GroupState] = []
    rest: Dict[str, Any] = {}
    for key, value in data.items():
        match = _GROUP.fullmatch(key)
        if match and isinstance(value, Mapping):
            number = int(match.group(1))
            before.append(_group_state(number, value.get("old")))
            after.append(_group_state(number, value.get("new")))
        elif key not in ("id", "timestamp", "time", "index", "type"):
            rest[key] = value
    before.sort(key=lambda g: g.group)
    after.sort(key=lambda g: g.group)
    changes = tuple(
        GroupChange(group=new.group, on=new.on)
        for old, new in zip(before, after)
        if isinstance(new.on, bool) and isinstance(old.on, bool) and new.on != old.on
    )
    return RelayChanged(
        device_id=_device_id(data),
        index=_Reader(data).integer("index"),
        time=time,
        before=tuple(before),
        after=tuple(after),
        changes=changes,
        raw=_frozen(rest),
    )


def _power_quality(data: Mapping[str, Any], time: datetime) -> List[PowerQualityEvent]:
    events: List[PowerQualityEvent] = []
    matches = ((_CHANNEL.fullmatch(key), key) for key in data if isinstance(data[key], list))
    channels = sorted((int(match.group(1)), key) for match, key in matches if match)
    for channel, key in channels:
        for record in data[key]:
            if not isinstance(record, Mapping):
                continue
            reader = _Reader(record)
            raw_type = reader.text("type") or ""
            duration_ms = reader.number("duration")
            events.append(
                PowerQualityEvent(
                    device_id=_device_id(data),
                    index=reader.integer("index"),
                    time=time,
                    channel=channel,
                    kind=_PQ_EVENTS.get(raw_type, PowerQualityKind.OTHER),
                    raw_type=raw_type,
                    duration=None if duration_ms is None else duration_ms / 1000,
                    voltage=reader.number("value"),
                    raw=_frozen(reader.rest()),
                )
            )
    return events


def relay_events(item: Any) -> Tuple[RelayEvent, ...]:
    """The events in a relay event item. A system event message holds one event;
    a power-quality message holds every record the relay logged in that second,
    on any channel, so it gives one event for each, in the order of the message."""
    data = _item(item, "a relay event item")
    time = _row_time(data, "a relay event item")
    raw_type = data.get("type")
    if isinstance(raw_type, str) and raw_type:
        if raw_type == "RELAYCHANGED":
            return (_relay_changed(data, time),)
        reader = _Reader(data)
        reader.skip("id", "timestamp", "time", "type")
        index = reader.integer("index")
        return (
            DeviceEvent(
                device_id=_device_id(data),
                index=index,
                time=time,
                kind=_DEVICE_EVENTS.get(raw_type, DeviceEventKind.OTHER),
                raw_type=raw_type,
                raw=_frozen(reader.rest()),
            ),
        )
    events = _power_quality(data, time)
    if events:
        return tuple(events)
    return (raw_event(data),)


def raw_event(item: Any) -> RawEvent:
    """An event item as it came, without decoding (HANblue events, unknown messages)."""
    data = _item(item, "an event item")
    rest = {k: v for k, v in data.items() if k not in ("id", "timestamp", "time")}
    return RawEvent(device_id=_device_id(data), time=_row_time(data, "an event item"), raw=_frozen(rest))


# ---------------------------------------------------------------------------
# The relays shadow (device-data.md 2.4)
# ---------------------------------------------------------------------------


def group_mode(raw_mode: str) -> Tuple[GroupMode, Optional[str]]:
    """A reported relayMode: the mode, and the cause of managed_<cause> or fault_<cause>."""
    if raw_mode in _GROUP_MODES:
        return _GROUP_MODES[raw_mode], None
    for mode in (GroupMode.MANAGED, GroupMode.FAULT):
        prefix = mode.value + "_"
        if raw_mode.startswith(prefix) and len(raw_mode) > len(prefix):
            return mode, raw_mode[len(prefix) :]
    return GroupMode.OTHER, None


def relay_groups(reported: Any, device_id: str = "") -> RelayGroups:
    """The relay groups, from the relays shadow's reported state."""
    data = _item(reported, "a relays shadow")
    mapping = _mapping(data.get("groups"))
    channel_groups: List[Optional[int]] = []
    for channel in range(1, 5):
        value = mapping.get(f"channel_{channel}")
        match = _GROUP.fullmatch(value) if isinstance(value, str) else None
        channel_groups.append(int(match.group(1)) if match else None)
    groups: List[RelayGroup] = []
    rest: Dict[str, Any] = {}
    for key, value in data.items():
        match = _GROUP.fullmatch(key)
        if match and isinstance(value, Mapping):
            number = int(match.group(1))
            raw_mode = value.get("relayMode")
            raw_mode = raw_mode if isinstance(raw_mode, str) else ""
            mode, cause = group_mode(raw_mode)
            state = value.get("relayState")
            groups.append(
                RelayGroup(
                    group=number,
                    mode=mode,
                    raw_mode=raw_mode,
                    cause=cause,
                    on=state if isinstance(state, bool) else None,
                    locked=mode in (GroupMode.FAULT, GroupMode.LOCAL_CONTROL),
                    channels=tuple(c + 1 for c, g in enumerate(channel_groups) if g == number),
                    config=_frozen(_mapping(value.get("relayConfig"))),
                )
            )
        elif key != "groups":
            rest[key] = value
    groups.sort(key=lambda g: g.group)
    return RelayGroups(
        device_id=device_id, groups=tuple(groups), channel_groups=tuple(channel_groups), raw=_frozen(rest)
    )
