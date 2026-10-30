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


class NoDataError(IonLanError):
    """The device has no data for this request yet."""


class DeviceError(IonLanError):
    """The device reported an error, sent an answer this library can't read,
    or isn't the kind of device the client is for."""

    # Private: the error code and message in the device's answer, when it sent them.
    _reported: Tuple[Optional[str], Optional[str]] = (None, None)


class ChannelError(IonLanError, ValueError):
    """A channel number that doesn't exist, or that the relay's variant
    doesn't allow."""


class TimetableModeError(IonLanError):
    """The relay would ignore a switch command because the channels follow
    their timetable. Put them in manual mode first with set_mode()."""

    def __init__(self, channels: Iterable[int]) -> None:
        self.channels: Tuple[int, ...] = tuple(channels)
        names = ", ".join(str(c) for c in self.channels)
        plural = "s" if len(self.channels) > 1 else ""
        super().__init__(
            f"Channel{plural} {names} follow{'' if plural else 's'} the timetable, so the relay would "
            "ignore this command. Switch to manual mode first: set_mode(RelayMode.MANUAL, ...)."
        )

    def __reduce__(self) -> Any:
        return (type(self), (self.channels,))


class CommandTimeoutError(IonLanError):
    """The relay accepted a command but didn't report the change in time.
    A channel tripped by its protection, for example, stays off."""

    def __init__(self, message: str, channels: Iterable[int] = ()) -> None:
        self.channels: Tuple[int, ...] = tuple(channels)
        super().__init__(message)

    def __reduce__(self) -> Any:
        return (type(self), (str(self), self.channels))
