"""Device answers to models: pure functions without I/O.

The fixtures in the repository's fixtures/ folder pin down what each function
returns; the JavaScript package decodes the same fixtures the same way.
"""

from __future__ import annotations

import json
import struct
from datetime import datetime, timedelta, timezone
from typing import Any, List, Mapping, Optional, Tuple

from .errors import AuthenticationError, DeviceBusyError, DeviceError, NoDataError
from .models import (
    ChannelHarmonics,
    ChannelReading,
    DeviceEvent,
    DeviceEventKind,
    HANblueInfo,
    MeterReading,
    PhaseReading,
    PowerQualityEvent,
    PowerQualityKind,
    RelayChange,
    RelayChanged,
    RelayEvent,
    RelayHarmonics,
    RelayInfo,
    RelayMode,
    RelayReading,
    RelayVariant,
    TariffReading,
)

CHANNELS = 4
SPECTRUM = 51  # the DC component, then harmonics 1 to 50
SYSTEM_LOG = "EVENTS"
POWER_QUALITY_LOG = "EVEPQI"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_LATEST_MS = 32503680000000  # 3000-01-01: later values are not clock readings

_VARIANTS = {"4F": RelayVariant.FOUR_SINGLE_PHASE, "3F+N": RelayVariant.THREE_PHASE}
_MODES = {0: RelayMode.TIMETABLE, 1: RelayMode.MANUAL}
_INTERFACES = {"eth": "ethernet", "wifi": "wifi"}
_STALE = frozenset({"old", "very_old"})
_DEVICE_EVENTS = {
    "POWERUP": DeviceEventKind.POWER_UP,
    "TIMECHANGED": DeviceEventKind.CLOCK_CHANGED,
    "SYNCHRONIZED": DeviceEventKind.CLOCK_SYNCHRONIZED,
}
_PQ_EVENTS = {
    "INTERRUPT": PowerQualityKind.INTERRUPTION,
    "DIP": PowerQualityKind.DIP,
    "SWELL": PowerQualityKind.SWELL,
    "RVC": PowerQualityKind.RAPID_VOLTAGE_CHANGE,
}


def from_ms(ms: int) -> datetime:
    """A time from milliseconds since 1970, without float rounding."""
    if not -_LATEST_MS < ms < _LATEST_MS:
        raise DeviceError(f"The device sent a time out of range: {ms} ms.")
    return EPOCH + timedelta(milliseconds=ms)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(data: Mapping[str, Any], key: str, where: str) -> float:
    value = data.get(key)
    if not _is_number(value):
        raise DeviceError(f"The device's {where} has no number for {key!r}.")
    return float(value)


def _integer(data: Mapping[str, Any], key: str, where: str) -> int:
    value = _number(data, key, where)
    if value != int(value):
        raise DeviceError(f"The device's {where} has {value!r} for {key!r}, not a whole number.")
    return int(value)


def _scaled(data: Mapping[str, Any], key: str, divisor: float) -> Optional[float]:
    value = data.get(key)
    return value / divisor if _is_number(value) else None


def _hex(value: Any) -> bytes:
    try:
        return bytes.fromhex(value) if isinstance(value, str) else b""
    except ValueError:
        return b""


def _iso(value: Any) -> Optional[datetime]:
    """A time the device wrote as ISO 8601, or None if it isn't a real time."""
    if not isinstance(value, str):
        return None
    try:
        time = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return time if time.tzinfo else time.replace(tzinfo=timezone.utc)


def parse_answer(status: int, body: bytes, path: str = "the request") -> Any:
    """The JSON value a device answered, or the error its answer means."""
    try:
        data: Any = json.loads(body) if body.strip() else None
        valid = True
    except ValueError:
        data, valid = None, False
    if status == 200:
        if not valid or data is None:
            raise DeviceError(f"The device's answer to {path} is not valid JSON.")
        return data
    if status == 401:
        raise AuthenticationError("The device refused the request: wrong or missing passcode.")
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if code == "BUSY":
        raise DeviceBusyError("The device is busy with another request.")
    if code == "NO_DATA":
        raise NoDataError("The device has no data for this request.")
    if 300 <= status < 400:
        raise DeviceError(
            f"The device redirected {path}: it doesn't seem to be the kind of device this client is for."
        )
    if status in (404, 405):
        raise DeviceError(f"The device doesn't support {path}. Its firmware may not match this library.")
    message = error.get("message") if isinstance(error, dict) else None
    message = message if isinstance(message, str) and message else None
    detail = f": {message}" if message else f" (HTTP status {status})"
    failure = DeviceError(f"The device answered {path} with an error{detail}.")
    failure._reported = (code if isinstance(code, str) else None, message)
    raise failure


def _text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    return value.strip() if isinstance(value, str) else ""


def relay_variant(device_info: Any) -> RelayVariant:
    """The relay's variant, from its device-info answer."""
    if not isinstance(device_info, Mapping):
        raise DeviceError("The device's info doesn't look like an iON Smart Relay's.")
    mode = device_info.get("deviceMode")
    variant = _VARIANTS.get(mode) if isinstance(mode, str) else None
    if variant is None:
        raise DeviceError(f"The device reports a variant this library doesn't know: {mode!r}.")
    return variant


def relay_info(device_info: Any, page_info: Any) -> RelayInfo:
    """The relay's identity, from its device-info answer and its info page."""
    variant = relay_variant(device_info)
    if not isinstance(page_info, Mapping):
        raise DeviceError("The device's info page doesn't look like an iON Smart Relay's.")
    interfaces = device_info.get("interfaces")
    if not isinstance(interfaces, list):
        interfaces = []
    return RelayInfo(
        serial_number=_text(page_info, "serial_number"),
        variant=variant,
        firmware_version=_text(page_info, "versao") or _text(_mapping(page_info.get("_meta")), "fwVersion"),
        interfaces=tuple(_INTERFACES.get(i, i) for i in interfaces if isinstance(i, str)),
        passcode_required=device_info.get("authEnabled") is True,
        clock=_iso(page_info.get("clock")),
    )


def _modes(meta: Mapping[str, Any]) -> List[Optional[RelayMode]]:
    values = meta.get("relayManualState")
    if not isinstance(values, list) or len(values) < CHANNELS:
        return [None] * CHANNELS
    return [_MODES.get(v) if _is_number(v) else None for v in values[:CHANNELS]]


def _channel(number: int, data: Any, mode: Optional[RelayMode]) -> ChannelReading:
    if not isinstance(data, Mapping):
        raise DeviceError(f"The device's reading of channel {number} is not an object.")
    where = f"reading of channel {number}"
    return ChannelReading(
        channel=number,
        relay_on=bool(_integer(data, "relay", where) & 1),  # 8 and 0 are off, 9 and 1 are on
        mode=mode,
        voltage=_number(data, "vrms", where),
        current=_number(data, "irms", where),
        active_power=_number(data, "pactive", where),
        apparent_power=_number(data, "papparent", where),
        power_factor=_number(data, "pfactor", where),
        frequency=_number(data, "freq", where),
        energy_imported=_number(data, "eap", where),
        energy_exported=_number(data, "eam", where),
        voltage_thd=_number(data, "vthds", where),
        current_thd=_number(data, "ithds", where),
    )


def relay_reading(page: Any, variant: RelayVariant) -> RelayReading:
    """A relay reading, from the live-data page."""
    rows = page.get("m_data") if isinstance(page, Mapping) else None
    if not isinstance(rows, list) or len(rows) < CHANNELS:
        raise DeviceError("The device's live data doesn't have four channels.")
    meta = _mapping(page.get("_meta"))
    modes = _modes(meta)
    channels = tuple(_channel(n + 1, rows[n], modes[n]) for n in range(CHANNELS))
    three_phase = variant is RelayVariant.THREE_PHASE
    measured = channels[:3] if three_phase else channels  # a three-phase relay's channel 4 is the neutral
    return RelayReading(
        time=from_ms(_integer(rows[0], "time", "reading of channel 1")),
        variant=variant,
        stale=meta.get("dataState") in _STALE,
        channels=channels,
        active_power=sum(c.active_power for c in measured),
        energy_imported=sum(c.energy_imported for c in measured),
        energy_exported=sum(c.energy_exported for c in measured),
        neutral_current=channels[3].current if three_phase else None,
    )


def _spectrum(page: Mapping[str, Any], key: str, where: str) -> Tuple[float, ...]:
    values = page.get(key)
    if not isinstance(values, list) or len(values) != SPECTRUM or not all(_is_number(v) for v in values):
        raise DeviceError(f"The device's {where} isn't a list of {SPECTRUM} numbers.")
    # The relay keeps each value as an unsigned 16-bit number but prints it as a signed one,
    # so a value of 1 or more arrives 2 too low, as a negative number.
    return tuple(float(v) + 2 if v < 0 else float(v) for v in values)


def relay_harmonics(page: Any) -> RelayHarmonics:
    """The harmonics of each channel, from the spectrum page."""
    if not isinstance(page, Mapping):
        raise DeviceError("The device's harmonics are not an object.")
    channels = tuple(
        ChannelHarmonics(
            channel=n + 1,
            voltage=_spectrum(page, f"fft_v{n}", f"voltage spectrum of channel {n + 1}"),
            current=_spectrum(page, f"fft_i{n}", f"current spectrum of channel {n + 1}"),
        )
        for n in range(CHANNELS)
    )
    state = _mapping(page.get("_meta")).get("dataState")
    return RelayHarmonics(stale=isinstance(state, str) and state in _STALE, channels=channels)


def _clock_bytes(raw: bytes) -> Optional[datetime]:
    """A clock as the system log stores it, in UTC: year (2 bytes), month, day,
    weekday, hour, minute, second."""
    if len(raw) < 8:
        return None
    year, month, day, _weekday, hour, minute, second = struct.unpack(">HBBBBBB", raw[:8])
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    except ValueError:
        return None


def _ms_bytes(raw: bytes) -> Optional[datetime]:
    """A time as the system log stores it: milliseconds since 1970, little-endian."""
    if len(raw) < 8:
        return None
    ms = struct.unpack("<Q", raw[:8])[0]
    return from_ms(ms) if 0 < ms < _LATEST_MS else None


def _relays(raw: bytes) -> Optional[Tuple[bool, ...]]:
    """The four relay codes of a relay change: bit 0 set means on."""
    return tuple(bool(b & 1) for b in raw[:CHANNELS]) if len(raw) >= CHANNELS else None


def _record(answer: Any, key: str) -> Mapping[str, Any]:
    record = answer.get(key) if isinstance(answer, Mapping) else None
    if not isinstance(record, Mapping):
        raise DeviceError(f"The device's event record has no {key!r}.")
    return record


def system_event(answer: Any) -> RelayEvent:
    """An event from the system log: a relay change, a power-up or a clock change."""
    data = _record(answer, "logevents")
    index = _integer(data, "index", "event record")
    time = from_ms(_integer(data, "utc", "event record"))
    raw_type = _text(data, "type")
    old, new = _hex(data.get("oldvalue")), _hex(data.get("newvalue"))
    if raw_type == "RELAYCHANGED":
        before, after = _relays(old), _relays(new)
        if before is not None and after is not None:
            changes = tuple(RelayChange(n + 1, on) for n, on in enumerate(after) if on != before[n])
            return RelayChanged(index=index, time=time, before=before, after=after, changes=changes)
    kind = _DEVICE_EVENTS.get(raw_type, DeviceEventKind.OTHER)
    known = kind is not DeviceEventKind.OTHER  # the values of other events have no known layout
    return DeviceEvent(
        index=index,
        time=time,
        kind=kind,
        raw_type=raw_type,
        clock_before=_clock_bytes(old) if known else None,
        clock_after=_ms_bytes(new) if known else None,
    )


def power_quality_event(answer: Any) -> PowerQualityEvent:
    """An event from the power-quality log."""
    data = _record(answer, "logevepqi")
    where = "power-quality record"
    time = from_ms(_integer(data, "utc", where))
    duration_ms = _integer(data, "duration", where)
    raw_type = _text(data, "type")
    return PowerQualityEvent(
        index=_integer(data, "index", where),
        time=time,
        start=time - timedelta(milliseconds=duration_ms),
        channel=_integer(data, "channel", where) + 1,  # the log counts channels from 0
        kind=_PQ_EVENTS.get(raw_type, PowerQualityKind.OTHER),
        raw_type=raw_type,
        duration=duration_ms / 1000,
        voltage=_number(data, "value", where),
        steady_state_change=_number(data, "dvss", where),
    )


def relay_event(log: str, answer: Any) -> RelayEvent:
    """An event record from either log: `log` is "EVENTS" or "EVEPQI"."""
    if log == SYSTEM_LOG:
        return system_event(answer)
    if log == POWER_QUALITY_LOG:
        return power_quality_event(answer)
    raise ValueError(f"unknown event log {log!r}")


def hanblue_info(cloud_status: Any) -> HANblueInfo:
    """The HANblue's identity and cloud link, from its cloud-status answer."""
    if not isinstance(cloud_status, Mapping):
        raise DeviceError("The device's cloud status is not an object.")
    interval = cloud_status.get("publish_frequency")  # seconds between meter reads, at least 10
    return HANblueInfo(
        device_id=_text(cloud_status, "thing_name"),
        cloud_connected=cloud_status.get("mqtt_connected") is True,
        read_interval=float(interval) if _is_number(interval) and interval > 0 else None,
    )


def _phase(number: int, data: Mapping[str, Any]) -> PhaseReading:
    return PhaseReading(
        phase=number,
        voltage=_scaled(data, "voltage", 1000),  # mV
        current=_scaled(data, "activeCurrent", 1000),  # mA
        active_power=_scaled(data, "activePower", 1000),  # mW
    )


def _tariff(number: int, data: Mapping[str, Any]) -> TariffReading:
    return TariffReading(number, _scaled(data, "imported", 1000), _scaled(data, "exported", 1000))  # mWh


def meter_reading(snapshot: Any) -> MeterReading:
    """A meter reading, from the HANblue's snapshot. The snapshot uses Matter's
    units: mV, mA, mW, mVA, mvar, mWh, mvarh, mHz, and power factor in 1/10000."""
    if not isinstance(snapshot, Mapping):
        raise DeviceError("The device's meter reading is not an object.")
    total = _mapping(snapshot.get("total"))
    phases = _mapping(snapshot.get("phases"))
    tariffs = _mapping(snapshot.get("tariffs"))
    phase_list = tuple(_phase(n, _mapping(phases[f"l{n}"])) for n in (1, 2, 3) if f"l{n}" in phases)
    tariff_list = tuple(
        _tariff(n, tariffs[f"t{n}"]) for n in range(1, 7) if isinstance(tariffs.get(f"t{n}"), Mapping)
    )
    if not total and not phase_list and not tariff_list:
        raise NoDataError("The HANblue has no meter reading yet.")
    seconds = snapshot.get("time")
    supply = _mapping(snapshot.get("dcp")).get("onOff")
    tariff = tariffs.get("activeTariff")
    return MeterReading(
        time=from_ms(round(seconds * 1000)) if _is_number(seconds) and seconds > 0 else None,
        supply_on=supply if isinstance(supply, bool) else None,
        active_power=_scaled(total, "activePower", 1000),
        reactive_power=_scaled(total, "reactivePower", 1000),
        apparent_power=_scaled(total, "apparentPower", 1000),
        current=_scaled(total, "activeCurrent", 1000),
        power_factor=_scaled(total, "powerFactor", 10000),
        frequency=_scaled(total, "frequency", 1000),
        neutral_current=_scaled(total, "neutralCurrent", 1000),
        energy_imported=_scaled(total, "cumulativeEnergyImported", 1000),
        energy_exported=_scaled(total, "cumulativeEnergyExported", 1000),
        reactive_energy_imported=_scaled(total, "reactiveEnergyImported", 1000),
        reactive_energy_exported=_scaled(total, "reactiveEnergyExported", 1000),
        phases=phase_list,
        active_tariff=int(tariff) if _is_number(tariff) else None,
        tariffs=tariff_list,
    )
