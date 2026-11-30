"""What API v4 returns, as plain data classes.

Units are SI, with energy in watt-hours: V, A, W, VA, var, Wh, Hz and seconds.
Power factor and harmonic distortion are plain ratios. Times are timezone-aware
datetimes in UTC, to the millisecond. Channels, relay groups, phases and
tariffs are numbered from 1, as on the devices.

A value the device didn't send, or sent in a form this library can't read, is
None. What this library doesn't decode, because its meaning or unit isn't
confirmed (cloud/docs/device-data.md marks it unverified), stays in a `raw`
mapping, exactly as API v4 sent it.

Every class has to_dict(): its fields as JSON-ready values, with the same keys
(in snake_case) and values as the objects of the JavaScript package.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Dict, Mapping, Optional, Tuple, Union

from .errors import GroupError

__all__ = [
    "ChannelMode",
    "ChannelReading",
    "DeviceEvent",
    "DeviceEventKind",
    "DeviceType",
    "GroupChange",
    "GroupMode",
    "GroupState",
    "MeterReading",
    "PhaseReading",
    "PowerQualityEvent",
    "PowerQualityKind",
    "RawEvent",
    "RelayChanged",
    "RelayEvent",
    "RelayGroup",
    "RelayGroups",
    "RelayReading",
    "TariffReading",
    "TimetableStatus",
    "TimetableUpload",
    "isoformat",
]

_EMPTY: Mapping[str, Any] = MappingProxyType({})


class _Enum(str, enum.Enum):
    """A str enum whose str() and format() give the value on every Python version."""

    def __str__(self) -> str:
        return str(self.value)


class DeviceType(_Enum):
    """The two kinds of device API v4 serves, as they appear in its URLs."""

    HANBLUE = "hanblue"  # the HANblue Central
    SMART_RELAY = "smart-relay"  # the iON Smart Relay


class GroupMode(_Enum):
    """What drives a relay group, as the relay's shadow reports it (relayMode).

    Commands can set four of them: SCHEDULE, MANUAL_OVERRIDE, MANAGED and UNLOCK.

    MANUAL_OVERRIDE: the group follows on and off commands.
    SCHEDULE: the relay switches the group from its schedule.
    SCHEDULE_OVERRIDE: a command on top of the schedule, until the schedule's next
        event (only in firmware built with timetable overrides).
    MANAGED: the relay's demand-side management drives the group (demand control,
        energy credit).
    TIMETABLE: the measuring board's own timetable drives the group; it takes no
        command from the cloud.
    LOCAL_CONTROL: switched by hand on the device; locked.
    FAULT: tripped by a protection; locked.
    UNLOCK: released after an unlock, until a mode is set.
    OTHER: a mode this version doesn't know; the group's raw_mode has its name.
    """

    MANUAL_OVERRIDE = "manual_override"
    SCHEDULE = "schedule"
    SCHEDULE_OVERRIDE = "schedule_override"
    MANAGED = "managed"
    TIMETABLE = "timetable"
    LOCAL_CONTROL = "local_control"
    FAULT = "fault"
    UNLOCK = "unlock"
    OTHER = "other"


class ChannelMode(_Enum):
    """What drives a channel's relay, from the mode byte in relay telemetry.

    MANAGED: demand-side management (the shadow reports managed).
    TIMETABLE: the measuring board's own timetable.
    EXTERNAL: the relay's main processor, which follows the cloud, the app and
        its schedule (the shadow reports schedule, schedule_override or
        manual_override).
    UNLOCK: released after an unlock.
    LOCAL_CONTROL: switched by hand on the device.
    FAULT: tripped by a protection.
    OTHER: a value with no known meaning.
    """

    MANAGED = "managed"
    TIMETABLE = "timetable"
    EXTERNAL = "external"
    UNLOCK = "unlock"
    LOCAL_CONTROL = "local_control"
    FAULT = "fault"
    OTHER = "other"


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
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _raw() -> Any:
    """A `raw` field: read-only, left out of hashing."""
    return field(default_factory=lambda: _EMPTY, hash=False)


class _Model:
    def to_dict(self) -> Dict[str, Any]:
        """The fields as JSON-ready values: times as ISO 8601 strings, enums as strings."""
        return {f.name: _plain(getattr(self, f.name)) for f in fields(self)}  # type: ignore[arg-type]


def _pick(items: Tuple[Any, ...], attribute: str, number: int, what: str) -> Any:
    for item in items:
        if getattr(item, attribute) == number:
            return item
    raise LookupError(f"There is no {what} {number!r} in this reading.")


# ---------------------------------------------------------------------------
# iON Smart Relay telemetry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChannelReading(_Model):
    """One channel of a relay telemetry message.

    Attributes:
        channel: 1 to 4.
        time: When the channel was sampled.
        relay_on: Whether the channel's relay is closed (power flows).
        mode: What drives the relay, from the relay mode byte.
        cause: Why, when mode is managed or fault: the cause's name as the relay
            spells it in its modes, such as "overvoltage" or "demandcontrol".
        voltage: V RMS.
        current: A RMS.
        active_power: W. ion-lan reads it as negative while the circuit exports;
            for the cloud data the sign convention is unverified.
        apparent_power: VA.
        power_factor: -1 to 1.
        frequency: Hz.
        energy_imported: Wh, the relay's import counter.
        energy_exported: Wh, the relay's export counter.
        voltage_thd: Total harmonic distortion of the voltage, as a ratio (0.025 is 2.5 %).
        current_thd: Total harmonic distortion of the current, as a ratio.
        raw: The channel's other keys, not decoded because their meaning or unit
            is unverified: flag, pap, pam, phase, vsgh1, vsgh2n, isgh1, isgh2n,
            vh1_real, vh1_imag, ih1_real and ih1_imag.
    """

    channel: int
    time: Optional[datetime]
    relay_on: Optional[bool]
    mode: Optional[ChannelMode]
    cause: Optional[str]
    voltage: Optional[float]
    current: Optional[float]
    active_power: Optional[float]
    apparent_power: Optional[float]
    power_factor: Optional[float]
    frequency: Optional[float]
    energy_imported: Optional[float]
    energy_exported: Optional[float]
    voltage_thd: Optional[float]
    current_thd: Optional[float]
    raw: Mapping[str, Any] = _raw()


@dataclass(frozen=True)
class RelayReading(_Model):
    """One telemetry message of an iON Smart Relay. The relay sends one a minute
    while it is connected: the latest sample of each channel, not an average.

    The cloud data doesn't say whether a relay is the four-channel or the
    three-phase variant, so there are no totals: on a three-phase relay channel
    4 measures the neutral.

    Attributes:
        device_id: The relay's thing name, such as "HB4-59D9D8".
        time: When the relay sampled channel 1, to the second.
        channels: The channels in the message, in order (the relay sends all four).
        raw: The message's other keys, not decoded.
    """

    device_id: str
    time: datetime
    channels: Tuple[ChannelReading, ...]
    raw: Mapping[str, Any] = _raw()

    def channel(self, number: int) -> ChannelReading:
        """The reading of channel `number` (1 to 4). LookupError if the message lacks it."""
        return _pick(self.channels, "channel", number, "channel")  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------
# HANblue Central telemetry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PhaseReading(_Model):
    """One phase of a meter reading.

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
    """The meter's energy counters for one tariff, in Wh. Which named rate each
    tariff number is depends on how the meter is programmed."""

    tariff: int
    energy_imported: Optional[float]
    energy_exported: Optional[float]


@dataclass(frozen=True)
class MeterReading(_Model):
    """One telemetry message of a HANblue Central: a reading of the electricity
    meter it is plugged into. The central leaves out what the meter doesn't
    report, so each value can be None.

    Attributes:
        device_id: The central's thing name (its Wi-Fi MAC address, 12 hex digits).
        time: The meter's clock. The central reads it as UTC; whether meters keep
            UTC or local time is unverified.
        supply_on: The meter's disconnect control: True when it lets power through.
        active_power: W, the whole installation; negative while exporting.
        apparent_power: VA.
        reactive_power: var (never negative: the central computes it from W and VA).
        current: A.
        power_factor: 0 to 1.
        energy_imported: Wh, the meter's import counter.
        energy_exported: Wh, the meter's export counter.
        phases: The phases the meter reports, in order.
        active_tariff: The tariff in force, numbered from 1.
        tariffs: The counters of each tariff the meter reports.
        raw: Keys not decoded, such as the reactive energy counters, whose unit
            is unverified.
    """

    device_id: str
    time: datetime
    supply_on: Optional[bool]
    active_power: Optional[float]
    apparent_power: Optional[float]
    reactive_power: Optional[float]
    current: Optional[float]
    power_factor: Optional[float]
    energy_imported: Optional[float]
    energy_exported: Optional[float]
    phases: Tuple[PhaseReading, ...]
    active_tariff: Optional[int]
    tariffs: Tuple[TariffReading, ...]
    raw: Mapping[str, Any] = _raw()

    def phase(self, number: int) -> PhaseReading:
        """The reading of phase `number` (1 to 3). LookupError if the meter didn't report it."""
        return _pick(self.phases, "phase", number, "phase")  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------
# iON Smart Relay events
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GroupState(_Model):
    """A relay group's state in a relay change.

    Attributes:
        group: 1 to 4. The message calls these groups; whether they are groups or
            channels is unverified.
        on: True when the relay was closed.
        mode: The mode as the relay logged it, such as "manual_override". Groups
            driven by the relay's main processor always read "manual_override".
    """

    group: int
    on: Optional[bool]
    mode: Optional[str]


@dataclass(frozen=True)
class GroupChange(_Model):
    """A group whose relay switched."""

    group: int
    on: bool


@dataclass(frozen=True)
class RelayChanged(_Model):
    """Relays switched, for any reason: a command, a schedule or a protection.

    Attributes:
        device_id: The relay's thing name.
        index: The record's number in the relay's system event log.
        time: When the relay logged it, to the second.
        before: Each group's state before.
        after: Each group's state after.
        changes: The groups whose relay switched, with their new state.
        raw: The message's other keys.
    """

    type: str = field(default="relay_changed", init=False, repr=False)
    device_id: str
    index: Optional[int]
    time: datetime
    before: Tuple[GroupState, ...]
    after: Tuple[GroupState, ...]
    changes: Tuple[GroupChange, ...]
    raw: Mapping[str, Any] = _raw()


@dataclass(frozen=True)
class DeviceEvent(_Model):
    """A system event other than a relay change: power-up or clock change.

    Attributes:
        device_id: The relay's thing name.
        index: The record's number in the relay's system event log.
        time: When the relay logged it, to the second.
        kind: power_up, clock_changed, clock_synchronized or other.
        raw_type: The event type as the relay names it, such as "POWERUP".
        raw: The message's other keys, such as `state`, whose meaning is unverified.
    """

    type: str = field(default="device_event", init=False, repr=False)
    device_id: str
    index: Optional[int]
    time: datetime
    kind: DeviceEventKind
    raw_type: str
    raw: Mapping[str, Any] = _raw()


@dataclass(frozen=True)
class PowerQualityEvent(_Model):
    """A voltage event on one channel, from the relay's power-quality log.

    Attributes:
        device_id: The relay's thing name.
        index: The record's number in the power-quality log.
        time: When the relay logged it, to the second. (Whether that is when the
            event ended, as on the LAN, is unverified.)
        channel: 1 to 4.
        kind: interruption, dip, swell, rapid_voltage_change or other.
        raw_type: The event type as the relay names it, such as "DIP".
        duration: Seconds.
        voltage: V. The residual voltage of a dip or an interruption, the peak of
            a swell, the largest change of a rapid voltage change.
        raw: The record's other keys, such as `dvss`, whose unit is unverified.
    """

    type: str = field(default="power_quality_event", init=False, repr=False)
    device_id: str
    index: Optional[int]
    time: datetime
    channel: int
    kind: PowerQualityKind
    raw_type: str
    duration: Optional[float]
    voltage: Optional[float]
    raw: Mapping[str, Any] = _raw()


@dataclass(frozen=True)
class RawEvent(_Model):
    """An event message this library doesn't decode, such as any HANblue event.

    Attributes:
        device_id: The device's thing name.
        time: When the device logged it.
        raw: The message's keys other than the id and the time.
    """

    type: str = field(default="raw_event", init=False, repr=False)
    device_id: str
    time: datetime
    raw: Mapping[str, Any] = _raw()


RelayEvent = Union[RelayChanged, DeviceEvent, PowerQualityEvent, RawEvent]
"""What events() yields. Tell them apart with isinstance() or their `type` field."""


# ---------------------------------------------------------------------------
# The relays shadow
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RelayGroup(_Model):
    """One relay group of an iON Smart Relay. The relay switches the channels of
    a group together.

    Attributes:
        group: 1 to 4.
        mode: What drives the group.
        raw_mode: The mode as the relay reports it, such as "fault_overvoltage".
        cause: The cause in managed_<cause> and fault_<cause> modes, such as
            "overvoltage"; otherwise None.
        on: Whether the group's relay is closed, as the relay last reported it.
        locked: True in fault and local_control modes, which take only an unlock.
        channels: The channels in the group.
        config: The group's limits (relayConfig), exactly as reported: integers
            in the units of cloud/docs/device-data.md section 2.5.
    """

    group: int
    mode: GroupMode
    raw_mode: str
    cause: Optional[str]
    on: Optional[bool]
    locked: bool
    channels: Tuple[int, ...]
    config: Mapping[str, Any] = _raw()


@dataclass(frozen=True)
class RelayGroups(_Model):
    """The relay groups of an iON Smart Relay, from its relays shadow.

    The relay reports them when it connects and after each change it makes for
    a command, so they can lag behind changes the relay makes by itself, such
    as a protection trip. Telemetry shows each relay's state every minute.

    Attributes:
        device_id: The relay's thing name.
        groups: The groups in the shadow, in order. The relay reports the groups
            that have channels.
        channel_groups: The group of each channel: channel_groups[0] is channel
            1's group, or None when the shadow doesn't say.
        raw: The shadow's other keys.
    """

    device_id: str
    groups: Tuple[RelayGroup, ...]
    channel_groups: Tuple[Optional[int], ...]
    raw: Mapping[str, Any] = _raw()

    def group(self, number: int) -> RelayGroup:
        """Group `number` (1 to 4). GroupError if the relay has no such group."""
        for group in self.groups:
            if group.group == number:
                return group
        if isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= 4:
            raise GroupError(
                f"Group {number} has no channels on relay {self.device_id}, so it takes no command."
            )
        raise GroupError(f"There is no group {number!r}: relay groups are numbered 1 to 4.")


# ---------------------------------------------------------------------------
# Timetables
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TimetableStatus(_Model):
    """Which timetable a relay runs, and how the last upload through the cloud went.

    Attributes:
        status: "ACTIVE" (the relay runs a timetable), "NO_TIMETABLE_ACTIVE" or
            "NO_DATA" (the relay has never reported).
        device_id: The relay's thing name.
        active_filename: The file the relay runs, when ACTIVE.
        download_url: A link to that file, valid for an hour, when the file came
            through the cloud; None for a file set over the LAN.
        last_upload: The relay's report on the last upload through the cloud, as
            it sent it: otaId, status ("downloading", "succeeded" or "failed") and,
            after a failure, error. None before any upload.
    """

    status: str
    device_id: str
    active_filename: Optional[str]
    download_url: Optional[str]
    last_upload: Optional[Mapping[str, Any]]


@dataclass(frozen=True)
class TimetableUpload(_Model):
    """What API v4 did with an uploaded timetable.

    Attributes:
        status: "SENT" (stored and sent to the relay) or "STORED" (only stored).
        device_id: The relay's thing name.
        file_name: The file's name.
        entries: The number of rules in the file.
        ota_id: The upload's id, which last_upload reports, when SENT.
    """

    status: str
    device_id: str
    file_name: str
    entries: int
    ota_id: Optional[str]
