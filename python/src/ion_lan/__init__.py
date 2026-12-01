"""Local-network clients for iON devices: the iON Smart Relay and the HANblue meter reader.

They read measurements and events and switch relay groups over the device's
LAN API, and return typed results in SI units. The guide is at
https://github.com/ionelectricity/ion-lan.
"""

from ._version import __version__
from .discovery import discover
from .errors import (
    AuthenticationError,
    ChannelError,
    CommandTimeoutError,
    DeviceBusyError,
    DeviceConnectionError,
    DeviceError,
    DeviceNotReadyError,
    GroupError,
    IonLanError,
    NoDataError,
    NotSupportedError,
    RelayLockedError,
    RelayModeError,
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
    RelayGroup,
    RelayHarmonics,
    RelayInfo,
    RelayMode,
    RelayReading,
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
    "DeviceNotReadyError",
    "EventCursor",
    "EventLog",
    "GroupError",
    "HANblue",
    "HANblueInfo",
    "IonLanError",
    "MeterReading",
    "NoDataError",
    "NotSupportedError",
    "PhaseReading",
    "PowerQualityEvent",
    "PowerQualityKind",
    "RelayChange",
    "RelayChanged",
    "RelayEvent",
    "RelayGroup",
    "RelayHarmonics",
    "RelayInfo",
    "RelayLockedError",
    "RelayMode",
    "RelayModeError",
    "RelayReading",
    "SmartRelay",
    "TariffReading",
    "TLSError",
    "__version__",
    "discover",
]
