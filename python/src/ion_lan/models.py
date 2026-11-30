"""What the devices report, as plain data classes.

Units are SI, with energy in watt-hours: V, A, W, VA, var, Wh, varh, Hz and
seconds. Power factor and harmonic distortion are plain ratios. Times are
timezone-aware datetimes in UTC. Channels, relay groups, phases and tariffs
are numbered from 1, as on the device.

Every class has to_dict(): its fields as JSON-ready values, with the same keys
(in snake_case) and values as the objects of the JavaScript package.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, ClassVar, Dict, NamedTuple, Optional, Tuple, TypeVar, Union

from .errors import ChannelError, GroupError

__all__ = [
    "ChannelHarmonics",
    "ChannelReading",
    "DeviceEvent",
    "DeviceEventKind",
    "EventCursor",
    "EventLog",
    "HANblueInfo",
    "MeterReading",
    "PhaseReading",
    "PowerQualityEvent",
    "PowerQualityKind",
    "RelayChange",
    "RelayChanged",
    "RelayEvent",
    "RelayHarmonics",
    "RelayInfo",
    "RelayMode",
    "RelayGroup",
    "RelayReading",
    "TariffReading",
    "isoformat",
]

_C = TypeVar("_C")


class _Enum(str, enum.Enum):
    """A str enum whose str() and format() give the value on every Python version."""

    def __str__(self) -> str:
        return str(self.value)


class RelayMode(_Enum):
    """What drives a relay group. The values are the names the relay uses.

    Modes set_mode() can choose (RelayMode.COMMANDABLE):
        SCHEDULE: the relay's schedule switches the group.
        MANUAL_OVERRIDE: switch commands (turn_on(), turn_off(), switch())
            switch the group. Choosing it also releases a locked group.
        MANAGED: the relay's demand management switches the group, within
            the limits it was given; mode_cause says why, when it acts.

    Modes the relay only reports:
        SCHEDULE_OVERRIDE: a switch command on top of the schedule, until the
            schedule's next event (only on firmware built for it).
        TIMETABLE: the measuring chip's own timetable.
        LOCAL_CONTROL: someone switched the group by hand on the panel. Locked.
        FAULT: a protection tripped (mode_cause says which). Locked.
        UNKNOWN: a mode this library doesn't know, or no channel to read.
    """

    COMMANDABLE: ClassVar[Tuple["RelayMode", ...]]

    SCHEDULE = "schedule"
    MANUAL_OVERRIDE = "manual_override"
    MANAGED = "managed"
    SCHEDULE_OVERRIDE = "schedule_override"
    LOCAL_CONTROL = "local_control"
    TIMETABLE = "timetable"
    FAULT = "fault"
    UNKNOWN = "unknown"


RelayMode.COMMANDABLE = (RelayMode.SCHEDULE, RelayMode.MANUAL_OVERRIDE, RelayMode.MANAGED)
_LOCKED = frozenset({RelayMode.FAULT, RelayMode.LOCAL_CONTROL})
_SWITCHABLE = frozenset({RelayMode.MANUAL_OVERRIDE, RelayMode.SCHEDULE_OVERRIDE})


class EventLog(_Enum):
    """The relay keeps two event logs: system events and power-quality events."""

    SYSTEM = "system"
    POWER_QUALITY = "power_quality"


class DeviceEventKind(_Enum):
    POWER_UP = "power_up"
    CLOCK_CHANGED = "clock_changed"
    CLOCK_SYNCHRONIZED = "clock_synchronized"
    OTHER = "other"


class PowerQualityKind(_Enum):
    """Voltage events, named as in IEC 61000-4-30."""

    INTERRUPTION = "interruption"
    DIP = "dip"
    SWELL = "swell"
    RAPID_VOLTAGE_CHANGE = "rapid_voltage_change"
    OTHER = "other"


def isoformat(time: datetime) -> str:
    """A time as ISO 8601 in UTC with milliseconds, as JavaScript writes it."""
    time = time.astimezone(timezone.utc)
    return time.strftime("%Y-%m-%dT%H:%M:%S.") + f"{time.microsecond // 1000:03d}Z"


def _plain(value: Any) -> Any:
    if isinstance(value, _Model):
        return value.to_dict()
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, datetime):
        return isoformat(value)
    if isinstance(value, tuple) and hasattr(value, "_asdict"):
        return {k: _plain(v) for k, v in value._asdict().items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


_OMIT_IF_NONE = {"omit_if_none": True}


class _Model:
    def to_dict(self) -> Dict[str, Any]:
        """The fields as JSON-ready values: times as ISO 8601 strings, enums as strings."""
        out: Dict[str, Any] = {}
        for f in fields(self):  # type: ignore[arg-type]
            value = getattr(self, f.name)
            if value is None and f.metadata.get("omit_if_none"):
                continue
            out[f.name] = _plain(value)
        return out


class EventCursor(NamedTuple):
    """A position in the relay's two event logs: the index of the next record
    to read from each. Save it to resume events() where you left off; to load
    it from JSON, use EventCursor(**data)."""

    system: int
    power_quality: int


@dataclass(frozen=True)
class RelayInfo(_Model):
    """What a relay says about itself.

    Attributes:
        serial_number: As printed on the device.
        firmware_version: Version of the firmware that runs the network side
            (the LAN API), or "" if the relay doesn't say.
        controller_version: Version of the measuring chip's firmware.
        interfaces: Network interfaces the firmware supports: "ethernet", "wifi".
        passcode_required: Whether requests need the device's passcode.
        clock: The device's clock when it answered, or None if it isn't set.
    """

    serial_number: str
    firmware_version: str
    controller_version: str
    interfaces: Tuple[str, ...]
    passcode_required: bool
    clock: Optional[datetime]


@dataclass(frozen=True)
class ChannelReading(_Model):
    """One channel of a relay reading.

    Attributes:
        channel: 1 to 4.
        group: The relay group the channel is in, 1 to 4.
        relay_on: Whether the channel's relay is closed (power flows).
        voltage: V RMS.
        current: A RMS.
        active_power: W, negative while the circuit exports (a solar inverter, say).
        apparent_power: VA.
        power_factor: -1 to 1, negative while exporting.
        frequency: Hz.
        energy_imported: Wh, the device's import counter.
        energy_exported: Wh, the device's export counter.
        voltage_thd: Total harmonic distortion of the voltage, as a ratio (0.03 is 3 %).
        current_thd: Total harmonic distortion of the current, as a ratio.
    """

    channel: int
    group: int
    relay_on: bool
    voltage: float
    current: float
    active_power: float
    apparent_power: float
    power_factor: float
    frequency: float
    energy_imported: float
    energy_exported: float
    voltage_thd: float
    current_thd: float


@dataclass(frozen=True)
class RelayGroup(_Model):
    """A relay group: channels whose relays switch together, with one mode.

    Each channel is in one group, and a group exists while a channel is in it.
    An installer sets the groups up; as the relay leaves the factory, each
    channel is a group of its own.

    Attributes:
        group: 1 to 4.
        channels: The channels in the group, in order.
        on: Whether the group's relays are on (closed), as the relay reports them.
        pending: The state a switch command is still moving the relays to, or
            None when no command is under way.
        mode: What drives the group (see RelayMode).
        mode_cause: Why demand management acted or a protection tripped, as the
            relay names it ("demandcontrol", "overvoltage", ...); None otherwise.
        mode_pending: The mode a mode change is still on its way to, or None.

    Properties:
        locked: The group takes no command until it is released (FAULT, LOCAL_CONTROL).
        switchable: The group takes switch commands (MANUAL_OVERRIDE, SCHEDULE_OVERRIDE).
    """

    group: int
    channels: Tuple[int, ...]
    on: bool
    pending: Optional[bool]
    mode: RelayMode
    mode_cause: Optional[str]
    mode_pending: Optional[RelayMode]

    @property
    def locked(self) -> bool:
        """True while a protection trip or a switch on the panel holds the group."""
        return self.mode in _LOCKED

    @property
    def switchable(self) -> bool:
        """True when turn_on(), turn_off() and switch() can switch the group."""
        return self.mode in _SWITCHABLE

    def to_dict(self) -> Dict[str, Any]:
        """The fields, plus `locked` and `switchable`, as JSON-ready values."""
        return dict(super().to_dict(), locked=self.locked, switchable=self.switchable)


@dataclass(frozen=True)
class RelayReading(_Model):
    """A relay's live measurements and the state of its relay groups. The device
    refreshes its measurements every 3 seconds.

    Attributes:
        time: When the device measured.
        stale: True when the measurements are more than 30 seconds old, which
            points to a fault inside the device.
        channels: The four channels, in order.
        groups: The relay groups that exist, in order.
        active_power: W, the sum over the four channels.
        energy_imported: Wh, summed the same way.
        energy_exported: Wh, summed the same way.
    """

    time: datetime
    stale: bool
    channels: Tuple[ChannelReading, ...]
    groups: Tuple[RelayGroup, ...]
    active_power: float
    energy_imported: float
    energy_exported: float

    def channel(self, number: int) -> ChannelReading:
        """The reading of channel `number` (1 to 4)."""
        return _pick(self.channels, number)

    def group(self, number: int) -> RelayGroup:
        """Relay group `number`. GroupError if the group has no channels."""
        return pick_group(self.groups, number)


@dataclass(frozen=True)
class ChannelHarmonics(_Model):
    """The spectrum of one channel's voltage and current.

    Each is 51 numbers: index 0 is the DC component and index n the nth
    harmonic, so index 1 is the fundamental. They are magnitudes on the relay's
    own scale, from 0 to 1, as the relay reports them. Divide by index 1 to
    get each harmonic as a share of the fundamental.

    Attributes:
        channel: 1 to 4.
        voltage: The voltage's spectrum.
        current: The current's spectrum.
    """

    channel: int
    voltage: Tuple[float, ...]
    current: Tuple[float, ...]


@dataclass(frozen=True)
class RelayHarmonics(_Model):
    """The harmonics of each channel, from the relay's latest spectrum.

    Attributes:
        stale: True when the relay's measurements are more than 30 seconds
            old, which points to a fault inside the device.
        channels: The four channels, in order.
    """

    stale: bool
    channels: Tuple[ChannelHarmonics, ...]

    def channel(self, number: int) -> ChannelHarmonics:
        """The harmonics of channel `number` (1 to 4)."""
        return _pick(self.channels, number)


def _pick(channels: Tuple[_C, ...], number: int) -> _C:
    count = len(channels)
    if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= count:
        raise ChannelError(f"There is no channel {number!r}: channels are numbered 1 to {count}.")
    return channels[number - 1]


def pick_group(groups: Tuple[RelayGroup, ...], number: Any) -> RelayGroup:
    """The group numbered `number`, or GroupError naming the groups that exist."""
    if isinstance(number, int) and not isinstance(number, bool):
        for group in groups:
            if group.group == number:
                return group
    existing = ", ".join(str(g.group) for g in groups) or "none"
    if isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= 4:
        message = f"Group {number} has no channels, so it doesn't exist. The relay's groups: {existing}."
        raise GroupError(message)
    message = f"There is no group {number!r}: groups are numbered 1 to 4. The relay's groups: {existing}."
    raise GroupError(message)


@dataclass(frozen=True)
class RelayChange(_Model):
    """One channel's relay switching."""

    channel: int
    on: bool


def _cursor() -> Any:
    """The cursor field events() fills in. Left out of equality and of to_dict() when unset."""
    return field(default=None, compare=False, repr=False, metadata=_OMIT_IF_NONE)


@dataclass(frozen=True)
class RelayChanged(_Model):
    """One or more relays switched, for any reason: a command, the timetable or the
    device's protection.

    Attributes:
        index: The record's number in the system event log.
        time: When the relays switched.
        before: Each channel's relay before (True is on).
        after: Each channel's relay after.
        changes: The channels that switched, with their new state.
        cursor: Where events() resumes after this event (None outside events()).
    """

    type: str = field(default="relay_changed", init=False, repr=False)
    log: EventLog = field(default=EventLog.SYSTEM, init=False)
    index: int
    time: datetime
    before: Tuple[bool, ...]
    after: Tuple[bool, ...]
    changes: Tuple[RelayChange, ...]
    cursor: Optional[EventCursor] = _cursor()


@dataclass(frozen=True)
class DeviceEvent(_Model):
    """A system event other than a relay change: power-up or clock change.

    Attributes:
        index: The record's number in the system event log.
        time: When it happened.
        kind: power_up, clock_changed, clock_synchronized or other.
        raw_type: The event type as the device names it.
        clock_before: The device clock before the event, if the device logged it.
        clock_after: The device clock after the event, if the device logged it.
        cursor: Where events() resumes after this event (None outside events()).
    """

    type: str = field(default="device_event", init=False, repr=False)
    log: EventLog = field(default=EventLog.SYSTEM, init=False)
    index: int
    time: datetime
    kind: DeviceEventKind
    raw_type: str
    clock_before: Optional[datetime]
    clock_after: Optional[datetime]
    cursor: Optional[EventCursor] = _cursor()


@dataclass(frozen=True)
class PowerQualityEvent(_Model):
    """A voltage event on one channel, from the power-quality log.

    Attributes:
        index: The record's number in the power-quality log.
        time: When the event ended and the device logged it.
        start: When it started (time minus duration).
        channel: 1 to 4.
        kind: interruption, dip, swell, rapid_voltage_change or other.
        raw_type: The event type as the device names it.
        duration: Seconds.
        voltage: V. The residual voltage of a dip or an interruption, the peak
            of a swell, the largest change of a rapid voltage change.
        steady_state_change: V, the difference between the steady voltages
            before and after the event.
        cursor: Where events() resumes after this event (None outside events()).
    """

    type: str = field(default="power_quality_event", init=False, repr=False)
    log: EventLog = field(default=EventLog.POWER_QUALITY, init=False)
    index: int
    time: datetime
    start: datetime
    channel: int
    kind: PowerQualityKind
    raw_type: str
    duration: float
    voltage: float
    steady_state_change: float
    cursor: Optional[EventCursor] = _cursor()


RelayEvent = Union[RelayChanged, DeviceEvent, PowerQualityEvent]
"""What events() yields. Tell them apart with isinstance() or their `type` field."""


@dataclass(frozen=True)
class PhaseReading(_Model):
    """One phase of a meter reading. None means the meter didn't report it.

    Attributes:
        phase: 1 to 3 (L1 to L3).
        voltage: V.
        current: A.
        active_power: W, negative while exporting.
        power_factor: 0 to 1.
    """

    phase: int
    voltage: Optional[float]
    current: Optional[float]
    active_power: Optional[float]
    power_factor: Optional[float]


@dataclass(frozen=True)
class TariffReading(_Model):
    """The energy counters of one tariff (rate), in Wh."""

    tariff: int
    energy_imported: Optional[float]
    energy_exported: Optional[float]


@dataclass(frozen=True)
class HANblueInfo(_Model):
    """What a HANblue says about itself.

    Attributes:
        device_id: The device's ID in the iON cloud (usually its MAC address).
        cloud_connected: Whether it is connected to the iON cloud right now.
        read_interval: Seconds between meter readings. The HANblue reads the
            meter this often, and sends each reading to the cloud when connected.
            None if it didn't say.
    """

    device_id: str
    cloud_connected: bool
    read_interval: Optional[float]


@dataclass(frozen=True)
class MeterReading(_Model):
    """A reading of the electricity meter the HANblue is plugged into. Each
    value is None when the meter doesn't report it.

    Attributes:
        time: The meter's clock when it was read, or None if it isn't set.
        supply_on: Whether the meter's own breaker lets power through.
        active_power: W, the whole installation; negative while exporting.
        reactive_power: var.
        apparent_power: VA.
        current: A, summed over the phases.
        power_factor: 0 to 1.
        frequency: Hz.
        neutral_current: A.
        energy_imported: Wh, the meter's import counter over all tariffs.
        energy_exported: Wh.
        reactive_energy_imported: varh.
        reactive_energy_exported: varh.
        phases: The phases the meter reports, in order.
        active_tariff: The tariff (rate) in force, numbered from 1.
        tariffs: The energy counters of each tariff the meter reports.
    """

    time: Optional[datetime]
    supply_on: Optional[bool]
    active_power: Optional[float]
    reactive_power: Optional[float]
    apparent_power: Optional[float]
    current: Optional[float]
    power_factor: Optional[float]
    frequency: Optional[float]
    neutral_current: Optional[float]
    energy_imported: Optional[float]
    energy_exported: Optional[float]
    reactive_energy_imported: Optional[float]
    reactive_energy_exported: Optional[float]
    phases: Tuple[PhaseReading, ...]
    active_tariff: Optional[int]
    tariffs: Tuple[TariffReading, ...]
