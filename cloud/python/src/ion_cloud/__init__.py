"""A client for the iON cloud API (API v4): telemetry, events and relay control of
iON devices (the iON Smart Relay and the HANblue Central) through the user's
iON account, with OAuth 2.1 sign-in.

Results are typed and in SI units. The guide is at
https://github.com/ion-intelligent-electricity/ion-lan/tree/main/cloud.
"""

from typing import Any, Optional, Tuple

from . import _decode
from ._version import __version__
from .auth import (
    DEFAULT_REDIRECT_PORT,
    DEFAULT_SCOPES,
    ISSUER,
    REDIRECT_PATH,
    RESOURCE_SERVER,
    SCOPE_CONFIGURE,
    SCOPE_CONTROL,
    SCOPE_EMAIL,
    SCOPE_OPENID,
    SCOPE_READ,
    AsyncOAuthSession,
    AsyncTokenProvider,
    Endpoints,
    FileTokenStore,
    MemoryTokenStore,
    OAuthSession,
    StaticToken,
    TokenProvider,
    Tokens,
    TokenStore,
)
from .client import AsyncIonCloud
from .errors import (
    ApiError,
    AuthenticationError,
    CloudConnectionError,
    CommandTimeoutError,
    ConflictError,
    GroupError,
    GroupModeError,
    InvalidRequestError,
    IonCloudError,
    NotFoundError,
    OAuthError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    SignInRequiredError,
)
from .models import (
    ChannelMode,
    ChannelReading,
    DeviceEvent,
    DeviceEventKind,
    DeviceType,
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
    TimetableStatus,
    TimetableUpload,
)
from .sync import IonCloud

DEFAULT_BASE_URL = "https://api.ionelectricity.com/v4"


def decode_relay_reading(item: Any) -> RelayReading:
    """A relay telemetry item, as API v4 returns it (or as the relay sent it), as a RelayReading."""
    return _decode.relay_reading(item)


def decode_meter_reading(item: Any) -> MeterReading:
    """A HANblue Central telemetry item, as API v4 returns it (or as the central sent it),
    as a MeterReading."""
    return _decode.meter_reading(item)


def decode_relay_events(item: Any) -> Tuple[RelayEvent, ...]:
    """The events of a relay event item: one, or one per record of a power-quality message."""
    return _decode.relay_events(item)


def decode_relay_groups(reported: Any, device_id: Optional[str] = None) -> RelayGroups:
    """The relays shadow's reported state, as returned by state("smart-relay", id, "relays")."""
    return _decode.relay_groups(reported, device_id or "")


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_REDIRECT_PORT",
    "DEFAULT_SCOPES",
    "ISSUER",
    "REDIRECT_PATH",
    "RESOURCE_SERVER",
    "SCOPE_CONFIGURE",
    "SCOPE_CONTROL",
    "SCOPE_EMAIL",
    "SCOPE_OPENID",
    "SCOPE_READ",
    "ApiError",
    "AsyncIonCloud",
    "AsyncOAuthSession",
    "AsyncTokenProvider",
    "AuthenticationError",
    "ChannelMode",
    "ChannelReading",
    "CloudConnectionError",
    "CommandTimeoutError",
    "ConflictError",
    "DeviceEvent",
    "DeviceEventKind",
    "DeviceType",
    "Endpoints",
    "FileTokenStore",
    "GroupChange",
    "GroupError",
    "GroupMode",
    "GroupModeError",
    "GroupState",
    "InvalidRequestError",
    "IonCloud",
    "IonCloudError",
    "MemoryTokenStore",
    "MeterReading",
    "NotFoundError",
    "OAuthError",
    "OAuthSession",
    "PermissionDeniedError",
    "PhaseReading",
    "PowerQualityEvent",
    "PowerQualityKind",
    "RateLimitError",
    "RawEvent",
    "RelayChanged",
    "RelayEvent",
    "RelayGroup",
    "RelayGroups",
    "RelayReading",
    "ServerError",
    "SignInRequiredError",
    "StaticToken",
    "TariffReading",
    "TimetableStatus",
    "TimetableUpload",
    "TokenProvider",
    "TokenStore",
    "Tokens",
    "__version__",
    "decode_meter_reading",
    "decode_relay_events",
    "decode_relay_groups",
    "decode_relay_reading",
]
