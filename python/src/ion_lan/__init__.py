"""Local-network clients for iON devices: the iON Smart Relay and the HANblue meter reader.

They read measurements and events and switch relays over the device's LAN API,
and return typed results in SI units. The guide is at
https://github.com/ionelectricity/ion-lan.
"""

from ._version import __version__
from .errors import (
    AuthenticationError,
    ChannelError,
    CommandTimeoutError,
    DeviceBusyError,
    DeviceConnectionError,
    DeviceError,
    IonLanError,
    NoDataError,
    TimetableModeError,
    TLSError,
)
from .hanblue import AsyncHANblue
from .models import (
    ChannelHarmonics,
    ChannelReading,
    DeviceEvent,
    DeviceEventKind,
    EventCursor,
    EventLog,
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
from .relay import AsyncSmartRelay
from .sync import HANblue, SmartRelay

__all__ = [
    "AsyncHANblue",
    "AsyncSmartRelay",
    "AuthenticationError",
    "ChannelError",
    "ChannelHarmonics",
    "ChannelReading",
    "CommandTimeoutError",
    "DeviceBusyError",
    "DeviceConnectionError",
    "DeviceError",
    "DeviceEvent",
    "DeviceEventKind",
    "EventCursor",
    "EventLog",
    "HANblue",
    "HANblueInfo",
    "IonLanError",
    "MeterReading",
    "NoDataError",
    "PhaseReading",
    "PowerQualityEvent",
    "PowerQualityKind",
    "RelayChange",
    "RelayChanged",
    "RelayEvent",
    "RelayHarmonics",
    "RelayInfo",
    "RelayMode",
    "RelayReading",
    "RelayVariant",
    "SmartRelay",
    "TariffReading",
    "TimetableModeError",
    "TLSError",
    "__version__",
]
