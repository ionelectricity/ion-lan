"""Errors raised by ion_cloud. Every one is an IonCloudError.

Every error has `status`, the HTTP status of the answer that caused it (None
when there was no answer), and `detail`, the API's or the sign-in service's
own explanation (None when it gave none). API v4 explains errors in FastAPI's
form, {"detail": ...}: usually a string, and for invalid parameters (422) a
list of problems.
"""

from __future__ import annotations

from typing import Any, Optional


class IonCloudError(Exception):
    """Base class of every error this library raises."""

    def __init__(self, message: str, *, status: Optional[int] = None, detail: Any = None) -> None:
        super().__init__(message)
        self.status: Optional[int] = status
        self.detail: Any = detail


class CloudConnectionError(IonCloudError):
    """API v4 or the sign-in service can't be reached, or the connection broke or
    timed out. Often temporary."""


class ApiError(IonCloudError):
    """API v4 answered with an error this library has no class for, or with
    something it can't read. The subclasses are the errors it can explain."""


class AuthenticationError(ApiError):
    """401: API v4 refused the access token (missing, expired, revoked or not
    from the iON user pool). A token provider that can renew its token gets one
    chance to do so before this is raised."""


class PermissionDeniedError(ApiError):
    """403: the device is not in a site of the signed-in user."""


class NotFoundError(ApiError):
    """404: the device is unknown or in no site, the device has no such shadow,
    or there is no such route."""


class ConflictError(ApiError):
    """409: the relay is still downloading a timetable sent earlier."""


class RateLimitError(ApiError):
    """429: too many requests. API v4 allows a user 100 requests a minute.

    Attributes:
        retry_after: Seconds to wait before trying again, when the answer said
            (a Retry-After header); otherwise None.
    """

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = 429,
        detail: Any = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message, status=status, detail=detail)
        self.retry_after: Optional[float] = retry_after


class InvalidRequestError(ApiError):
    """400 or 422: API v4 refused the request, such as a timetable file it can't
    accept or a parameter out of range. `detail` says why."""


class ServerError(ApiError):
    """5xx: API v4 failed. 502 means AWS IoT failed (a shadow or a timetable
    stream); 500 is any other fault. Often temporary."""


class OAuthError(IonCloudError):
    """Signing in, renewing the access token or revoking failed.

    Attributes:
        error: The OAuth error code, such as "invalid_grant" or
            "access_denied", or None when the failure had none.
    """

    def __init__(
        self, message: str, *, error: Optional[str] = None, status: Optional[int] = None, detail: Any = None
    ) -> None:
        super().__init__(message, status=status, detail=detail)
        self.error: Optional[str] = error


class SignInRequiredError(OAuthError):
    """There is no usable sign-in: nobody has signed in yet, or the refresh token
    was refused, expired or revoked. Call sign_in()."""


class CommandTimeoutError(IonCloudError):
    """The relay didn't report the commanded state in time. It may be offline, or
    it refused the command: a group that a protection tripped, for example, stays
    locked.

    Attributes:
        relay_id: The relay's id.
        group: The relay group commanded.
    """

    def __init__(self, message: str, *, relay_id: str = "", group: int = 0) -> None:
        super().__init__(message)
        self.relay_id = relay_id
        self.group = group


class GroupError(IonCloudError, ValueError):
    """A relay group number outside 1 to 4, or a group the relay doesn't have
    because no channel is in it."""


class GroupModeError(IonCloudError):
    """The relay would refuse or ignore this command because of the group's mode.
    Nothing was sent.

    A locked group (fault or local_control) takes only an unlock; unlock is only
    for a locked group; a group on the relay's own timetable takes no command.

    Attributes:
        group: The relay group.
        mode: The group's mode as the relay reports it, such as "fault_overvoltage".
    """

    def __init__(self, message: str, *, group: int = 0, mode: str = "") -> None:
        super().__init__(message)
        self.group = group
        self.mode = mode
