"""Errors raised by ion_lan. Every one is an IonLanError."""

from __future__ import annotations

from typing import Any, Iterable, Optional, Tuple


class IonLanError(Exception):
    """Base class of every error this library raises."""


class DeviceConnectionError(IonLanError):
    """The device can't be reached or the connection broke. Often temporary:
    the device is off, on another network or restarting."""


class TLSError(IonLanError):
    """The HTTPS connection could not be set up, for example because the
    device's certificate is not trusted. Retrying won't help: a setting has
    to change."""


class AuthenticationError(IonLanError):
    """The device refused the passcode or the client certificate."""


class DeviceBusyError(IonLanError):
    """The device was still busy after a few retries."""


class DeviceNotReadyError(DeviceBusyError):
    """The relay is still starting: it hasn't read its relays since it powered
    up. It was asked again a few times; try again in a few seconds."""


class NoDataError(IonLanError):
    """The device has no data for this request yet."""


class DeviceError(IonLanError):
    """The device reported an error, sent an answer this library can't read,
    or isn't the kind of device the client is for."""

    # Private: the error code and message in the device's answer, when it sent them,
    # and the answer's HTTP status.
    _reported: Tuple[Optional[str], Optional[str]] = (None, None)
    _status: Optional[int] = None


class NotSupportedError(IonLanError):
    """The relay's firmware doesn't offer this over the local network yet."""


class ChannelError(IonLanError, ValueError):
    """A channel number that doesn't exist: channels are numbered 1 to 4."""


class GroupError(IonLanError, ValueError):
    """A relay group that doesn't exist: groups are numbered 1 to 4, and a
    group exists while at least one channel is in it."""


class RelayModeError(IonLanError):
    """The groups' modes don't allow the command: a group that follows its
    schedule or demand management ignores switch commands, for example, and
    the relay refuses some mode changes. Nothing was sent, or the relay
    refused it. `groups` are the groups concerned."""

    def __init__(self, message: str, groups: Iterable[int] = ()) -> None:
        self.groups: Tuple[int, ...] = tuple(groups)
        super().__init__(message)

    def __reduce__(self) -> Any:
        return (type(self), (str(self), self.groups))


class RelayLockedError(RelayModeError):
    """A group is locked: a protection tripped (fault), or someone switched it
    by hand on the panel (local control). It takes no command until it is
    released with set_mode(RelayMode.MANUAL_OVERRIDE, group)."""


class CommandTimeoutError(IonLanError):
    """The relay accepted a command but didn't report the change in time.
    `groups` are the groups that didn't get there."""

    def __init__(self, message: str, groups: Iterable[int] = ()) -> None:
        self.groups: Tuple[int, ...] = tuple(groups)
        super().__init__(message)

    def __reduce__(self) -> Any:
        return (type(self), (str(self), self.groups))
