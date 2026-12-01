"""The metrics: a Prometheus collector that turns each poller's latest state into samples.

The collector reads only what the pollers keep, so a scrape never waits for a device.
A series of a relay group that no longer exists, or of a device whose latest poll
failed, is simply left out of the next scrape.

Units follow Prometheus' conventions: base units (V, A, W, VA, var, Hz, s, and joules
for energy instead of the devices' watt-hours), `_total` for counters and `_ratio` for
power factor and harmonic distortion.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import ion_lan
from ion_lan import HANblueInfo, MeterReading, RelayInfo, RelayMode, RelayReading
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, InfoMetricFamily, Metric

from ._version import __version__
from .pollers import ERRORS, DeviceState, HANbluePoller, RelayPoller

__all__ = ["METRICS", "IonCollector", "MetricSpec"]

JOULES_PER_WH = 3600.0  # also var-seconds per varh
_DEVICE = ("device",)
_CHANNEL = ("device", "channel", "group")
_GROUP = ("device", "group", "channels")
_PHASE = ("device", "phase")
_TARIFF = ("device", "tariff")
_RELAY_STATUSES = ", ".join(RelayPoller.statuses)
_HANBLUE_STATUSES = ", ".join(HANbluePoller.statuses)
_MODES = ", ".join(mode.value for mode in RelayMode)


@dataclass(frozen=True)
class MetricSpec:
    """A metric family: its name as it appears in the samples, its type, help and labels.

    An info metric (type "info", value always 1) carries its values in the labels `info`,
    after its other labels."""

    name: str
    type: str  # "gauge", "counter" or "info"
    help: str
    labels: tuple[str, ...] = _DEVICE
    unit: str = ""
    info: tuple[str, ...] = ()

    def family(self) -> Metric:
        if self.type == "counter":
            return CounterMetricFamily(self.name, self.help, labels=self.labels, unit=self.unit)
        if self.type == "info":  # named without "_info": InfoMetricFamily adds it to the sample
            return InfoMetricFamily(self.name.removesuffix("_info"), self.help, labels=self.labels)
        return GaugeMetricFamily(self.name, self.help, labels=self.labels, unit=self.unit)


def _gauge(name: str, help: str, labels: tuple[str, ...] = _DEVICE, unit: str = "") -> MetricSpec:
    return MetricSpec(name, "gauge", help, labels, unit)


def _counter(name: str, help: str, labels: tuple[str, ...] = _DEVICE, unit: str = "") -> MetricSpec:
    return MetricSpec(name, "counter", help, labels, unit)


METRICS: tuple[MetricSpec, ...] = (
    MetricSpec("ion_exporter_build_info", "info", "The exporter's version and that of the ion-lan package it uses. "
               "Always 1.", (), info=("version", "ion_lan_version")),
    # iON Smart Relay: the device and its polls
    _gauge("ion_relay_up", "1 while the latest poll of the relay got a fresh reading, 0 otherwise: ion_relay_status "
           "says why."),
    _gauge("ion_relay_status", f"The relay's status, 1 for the current one: {_RELAY_STATUSES}. Every other status "
           "says why the latest poll failed.", ("device", "status")),
    _counter("ion_relay_poll_errors_total", "Polls of the relay that failed since the exporter started, by the "
             "error's kind (the statuses of ion_relay_status).", ("device", "error")),
    _gauge("ion_relay_last_reading_timestamp_seconds", "When the exporter last got a fresh reading of the relay, "
           "as a Unix time.", unit="seconds"),
    MetricSpec("ion_relay_info", "info", "The relay's serial number and the versions of its firmware: "
               "firmware_version runs the LAN API, controller_version the measuring chip. Always 1; kept while the "
               "relay doesn't answer.", info=("serial_number", "firmware_version", "controller_version")),
    _gauge("ion_relay_stale", "1 when the relay's measurements are more than 30 s old, which points to a fault "
           "inside it: its measurements, groups and totals are then left out. 0 while they are fresh."),
    # Relay totals
    _gauge("ion_relay_active_power_watts", "Active power summed over the four channels, in W; negative while "
           "exporting.", unit="watts"),
    _counter("ion_relay_energy_imported_joules_total", "Energy imported, summed over the four channels' counters, "
             "in J (3.6e6 J is 1 kWh).", unit="joules"),
    _counter("ion_relay_energy_exported_joules_total", "Energy exported, summed over the four channels' counters, "
             "in J (3.6e6 J is 1 kWh).", unit="joules"),
    # Relay channels
    _gauge("ion_relay_channel_voltage_volts", "The channel's RMS voltage, in V.", _CHANNEL, "volts"),
    _gauge("ion_relay_channel_current_amperes", "The channel's RMS current, in A.", _CHANNEL, "amperes"),
    _gauge("ion_relay_channel_active_power_watts", "The channel's active power, in W; negative while the circuit "
           "exports, for example behind a solar inverter.", _CHANNEL, "watts"),
    _gauge("ion_relay_channel_apparent_power_voltamperes", "The channel's apparent power, in VA.", _CHANNEL,
           "voltamperes"),
    _gauge("ion_relay_channel_power_factor_ratio", "The channel's power factor, from -1 to 1; negative while "
           "exporting.", _CHANNEL, "ratio"),
    _gauge("ion_relay_channel_frequency_hertz", "The channel's frequency, in Hz.", _CHANNEL, "hertz"),
    _counter("ion_relay_channel_energy_imported_joules_total", "The channel's energy import counter, in J (3.6e6 J "
             "is 1 kWh).", _CHANNEL, "joules"),
    _counter("ion_relay_channel_energy_exported_joules_total", "The channel's energy export counter, in J (3.6e6 J "
             "is 1 kWh).", _CHANNEL, "joules"),
    _gauge("ion_relay_channel_voltage_thd_ratio", "Total harmonic distortion of the channel's voltage, as a ratio: "
           "0.03 is 3 %.", _CHANNEL, "ratio"),
    _gauge("ion_relay_channel_current_thd_ratio", "Total harmonic distortion of the channel's current, as a ratio: "
           "0.03 is 3 %.", _CHANNEL, "ratio"),
    _gauge("ion_relay_channel_relay_closed", "1 while the channel's relay is closed, so power flows; 0 while it is "
           "open.", _CHANNEL),
    # Relay groups
    _gauge("ion_relay_group_on", "1 while the relay group's relays are on (closed), 0 while they are off.", _GROUP),
    _gauge("ion_relay_group_locked", "1 while the relay group is locked: a protection tripped (mode fault), or "
           "someone switched it by hand on the panel (mode local_control).", _GROUP),
    _gauge("ion_relay_group_switchable", "1 while the relay group takes switch commands (modes manual_override "
           "and schedule_override).", _GROUP),
    _gauge("ion_relay_group_mode", f"What drives the relay group, 1 for its mode: {_MODES}.",
           ("device", "group", "channels", "mode")),
    _gauge("ion_relay_group_mode_cause", "Why demand management acted or which protection tripped, as the relay "
           "names it (demandcontrol, overvoltage, ...). 1, and only there while the relay names a cause.",
           ("device", "group", "channels", "cause")),
    # HANblue: the device and its polls
    _gauge("ion_hanblue_up", "1 while the latest poll of the HANblue got a reading, 0 otherwise: ion_hanblue_status "
           "says why."),
    _gauge("ion_hanblue_status", f"The HANblue's status, 1 for the current one: {_HANBLUE_STATUSES}. Every other "
           "status says why the latest poll failed.", ("device", "status")),
    _counter("ion_hanblue_poll_errors_total", "Polls of the HANblue that failed since the exporter started, by the "
             "error's kind (the statuses of ion_hanblue_status).", ("device", "error")),
    _gauge("ion_hanblue_last_reading_timestamp_seconds", "When the exporter last got a reading of the HANblue, as "
           "a Unix time.", unit="seconds"),
    MetricSpec("ion_hanblue_info", "info", "The HANblue's ID in the iON cloud, usually its MAC address. Always 1; "
               "kept while the HANblue doesn't answer.", info=("device_id",)),
    _gauge("ion_hanblue_cloud_connected", "1 while the HANblue is connected to the iON cloud, 0 otherwise."),
    _gauge("ion_hanblue_meter_read_interval_seconds", "How often the HANblue reads the meter, in seconds.",
           unit="seconds"),
    _gauge("ion_hanblue_meter_time_seconds", "The meter's clock when the HANblue last read it, as a Unix time. It "
           "stops moving while the HANblue doesn't get readings from the meter.", unit="seconds"),
    _gauge("ion_hanblue_supply_on", "1 while the meter's own breaker lets power through, 0 while it is open."),
    # HANblue totals: the whole installation
    _gauge("ion_hanblue_active_power_watts", "Active power of the whole installation, in W; negative while "
           "exporting.", unit="watts"),
    _gauge("ion_hanblue_reactive_power_vars", "Reactive power, in var.", unit="vars"),
    _gauge("ion_hanblue_apparent_power_voltamperes", "Apparent power, in VA.", unit="voltamperes"),
    _gauge("ion_hanblue_current_amperes", "Current summed over the phases, in A.", unit="amperes"),
    _gauge("ion_hanblue_neutral_current_amperes", "Neutral current, in A.", unit="amperes"),
    _gauge("ion_hanblue_power_factor_ratio", "Power factor, from 0 to 1.", unit="ratio"),
    _gauge("ion_hanblue_frequency_hertz", "Frequency, in Hz.", unit="hertz"),
    _counter("ion_hanblue_energy_imported_joules_total", "The meter's import counter over all tariffs, in J (3.6e6 J "
             "is 1 kWh).", unit="joules"),
    _counter("ion_hanblue_energy_exported_joules_total", "The meter's export counter over all tariffs, in J (3.6e6 J "
             "is 1 kWh).", unit="joules"),
    _counter("ion_hanblue_reactive_energy_imported_var_seconds_total", "The meter's reactive energy import counter, "
             "in var·s (3.6e6 var·s is 1 kvarh).", unit="var_seconds"),
    _counter("ion_hanblue_reactive_energy_exported_var_seconds_total", "The meter's reactive energy export counter, "
             "in var·s (3.6e6 var·s is 1 kvarh).", unit="var_seconds"),
    # HANblue phases and tariffs
    _gauge("ion_hanblue_phase_voltage_volts", "The phase's voltage, in V.", _PHASE, "volts"),
    _gauge("ion_hanblue_phase_current_amperes", "The phase's current, in A.", _PHASE, "amperes"),
    _gauge("ion_hanblue_phase_active_power_watts", "The phase's active power, in W; negative while exporting.",
           _PHASE, "watts"),
    _gauge("ion_hanblue_phase_power_factor_ratio", "The phase's power factor, from 0 to 1.", _PHASE, "ratio"),
    _counter("ion_hanblue_tariff_energy_imported_joules_total", "The meter's import counter of the tariff (rate), "
             "in J (3.6e6 J is 1 kWh).", _TARIFF, "joules"),
    _counter("ion_hanblue_tariff_energy_exported_joules_total", "The meter's export counter of the tariff (rate), "
             "in J (3.6e6 J is 1 kWh).", _TARIFF, "joules"),
    _gauge("ion_hanblue_tariff_active", "1 for the tariff (rate) in force, 0 for the others.", _TARIFF),
)

# MeterReading fields with a series of their own, and the factor from ion-lan's unit.
_METER_TOTALS = (
    ("ion_hanblue_active_power_watts", "active_power", 1.0),
    ("ion_hanblue_reactive_power_vars", "reactive_power", 1.0),
    ("ion_hanblue_apparent_power_voltamperes", "apparent_power", 1.0),
    ("ion_hanblue_current_amperes", "current", 1.0),
    ("ion_hanblue_neutral_current_amperes", "neutral_current", 1.0),
    ("ion_hanblue_power_factor_ratio", "power_factor", 1.0),
    ("ion_hanblue_frequency_hertz", "frequency", 1.0),
    ("ion_hanblue_energy_imported_joules_total", "energy_imported", JOULES_PER_WH),
    ("ion_hanblue_energy_exported_joules_total", "energy_exported", JOULES_PER_WH),
    ("ion_hanblue_reactive_energy_imported_var_seconds_total", "reactive_energy_imported", JOULES_PER_WH),
    ("ion_hanblue_reactive_energy_exported_var_seconds_total", "reactive_energy_exported", JOULES_PER_WH),
)
_PHASE_VALUES = (
    ("ion_hanblue_phase_voltage_volts", "voltage"),
    ("ion_hanblue_phase_current_amperes", "current"),
    ("ion_hanblue_phase_active_power_watts", "active_power"),
    ("ion_hanblue_phase_power_factor_ratio", "power_factor"),
)


class _Scrape:
    """The families of one scrape, filled device by device."""

    def __init__(self) -> None:
        self._families = {spec.name: spec.family() for spec in METRICS}

    def add(self, name: str, labels: Sequence[str], value: float) -> None:
        self._families[name].add_metric(labels, float(value))

    def info(self, name: str, labels: Sequence[str], values: dict[str, str]) -> None:
        family = self._families[name]
        assert isinstance(family, InfoMetricFamily)
        family.add_metric(labels, values)

    def families(self) -> list[Metric]:
        return [family for family in self._families.values() if family.samples]


class IonCollector:
    """A Prometheus collector for the exporter's devices. Register it with a CollectorRegistry."""

    def __init__(self, relays: Sequence[RelayPoller], hanblues: Sequence[HANbluePoller]) -> None:
        self.relays = tuple(relays)
        self.hanblues = tuple(hanblues)

    def describe(self) -> Iterable[Metric]:
        """The families, without samples: what CollectorRegistry.register() checks."""
        return [spec.family() for spec in METRICS]

    def collect(self) -> Iterable[Metric]:
        scrape = _Scrape()
        scrape.info("ion_exporter_build_info", (), {"version": __version__, "ion_lan_version": ion_lan.__version__})
        for relay in self.relays:
            _relay(scrape, relay.state())
        for hanblue in self.hanblues:
            _hanblue(scrape, hanblue.state())
        return scrape.families()


def _device(scrape: _Scrape, prefix: str, statuses: Sequence[str], state: DeviceState) -> None:
    """What every device has: up, its status, the error counters and the time of its latest reading."""
    device = (state.name,)
    scrape.add(f"{prefix}_up", device, state.up)
    for status in statuses:
        scrape.add(f"{prefix}_status", (state.name, status), state.status == status)
    for error in ERRORS:
        scrape.add(f"{prefix}_poll_errors_total", (state.name, error), state.errors[error])
    if state.last_reading is not None:
        scrape.add(f"{prefix}_last_reading_timestamp_seconds", device, state.last_reading)


def _relay(scrape: _Scrape, state: DeviceState) -> None:
    _device(scrape, "ion_relay", RelayPoller.statuses, state)
    device = (state.name,)
    info: RelayInfo | None = state.info
    if info is not None:
        scrape.info("ion_relay_info", device, {
            "serial_number": info.serial_number,
            "firmware_version": info.firmware_version,
            "controller_version": info.controller_version,
        })
    reading: RelayReading | None = state.reading
    if reading is None:  # the latest poll failed
        return
    scrape.add("ion_relay_stale", device, reading.stale)
    if reading.stale:  # the measurements, and so the groups' states, may be long out of date
        return
    scrape.add("ion_relay_active_power_watts", device, reading.active_power)
    scrape.add("ion_relay_energy_imported_joules_total", device, reading.energy_imported * JOULES_PER_WH)
    scrape.add("ion_relay_energy_exported_joules_total", device, reading.energy_exported * JOULES_PER_WH)
    for channel in reading.channels:
        labels = (state.name, str(channel.channel), str(channel.group))
        scrape.add("ion_relay_channel_voltage_volts", labels, channel.voltage)
        scrape.add("ion_relay_channel_current_amperes", labels, channel.current)
        scrape.add("ion_relay_channel_active_power_watts", labels, channel.active_power)
        scrape.add("ion_relay_channel_apparent_power_voltamperes", labels, channel.apparent_power)
        scrape.add("ion_relay_channel_power_factor_ratio", labels, channel.power_factor)
        scrape.add("ion_relay_channel_frequency_hertz", labels, channel.frequency)
        scrape.add("ion_relay_channel_energy_imported_joules_total", labels, channel.energy_imported * JOULES_PER_WH)
        scrape.add("ion_relay_channel_energy_exported_joules_total", labels, channel.energy_exported * JOULES_PER_WH)
        scrape.add("ion_relay_channel_voltage_thd_ratio", labels, channel.voltage_thd)
        scrape.add("ion_relay_channel_current_thd_ratio", labels, channel.current_thd)
        scrape.add("ion_relay_channel_relay_closed", labels, channel.relay_on)
    for group in reading.groups:
        labels = (state.name, str(group.group), ",".join(str(n) for n in group.channels))
        scrape.add("ion_relay_group_on", labels, group.on)
        scrape.add("ion_relay_group_locked", labels, group.locked)
        scrape.add("ion_relay_group_switchable", labels, group.switchable)
        for mode in RelayMode:
            scrape.add("ion_relay_group_mode", (*labels, mode.value), group.mode is mode)
        if group.mode_cause:
            scrape.add("ion_relay_group_mode_cause", (*labels, group.mode_cause), 1)


def _hanblue(scrape: _Scrape, state: DeviceState) -> None:
    _device(scrape, "ion_hanblue", HANbluePoller.statuses, state)
    device = (state.name,)
    info: HANblueInfo | None = state.info
    if info is not None:
        scrape.info("ion_hanblue_info", device, {"device_id": info.device_id})
    reading: MeterReading | None = state.reading
    if reading is None or info is None:  # the latest poll failed
        return
    scrape.add("ion_hanblue_cloud_connected", device, info.cloud_connected)  # from the same poll as the reading
    if info.read_interval is not None:
        scrape.add("ion_hanblue_meter_read_interval_seconds", device, info.read_interval)
    if reading.time is not None:
        scrape.add("ion_hanblue_meter_time_seconds", device, reading.time.timestamp())
    if reading.supply_on is not None:
        scrape.add("ion_hanblue_supply_on", device, reading.supply_on)
    for name, field, factor in _METER_TOTALS:
        value = getattr(reading, field)
        if value is not None:  # the meter doesn't report every value
            scrape.add(name, device, value * factor)
    for phase in reading.phases:
        labels = (state.name, str(phase.phase))
        for name, field in _PHASE_VALUES:
            value = getattr(phase, field)
            if value is not None:
                scrape.add(name, labels, value)
    for tariff in reading.tariffs:
        labels = (state.name, str(tariff.tariff))
        if tariff.energy_imported is not None:
            joules = tariff.energy_imported * JOULES_PER_WH
            scrape.add("ion_hanblue_tariff_energy_imported_joules_total", labels, joules)
        if tariff.energy_exported is not None:
            joules = tariff.energy_exported * JOULES_PER_WH
            scrape.add("ion_hanblue_tariff_energy_exported_joules_total", labels, joules)
    active = reading.active_tariff
    if active is not None:
        numbers = [tariff.tariff for tariff in reading.tariffs]
        if active not in numbers:  # a tariff without counters of its own
            numbers.append(active)
        for number in numbers:
            scrape.add("ion_hanblue_tariff_active", (state.name, str(number)), number == active)
