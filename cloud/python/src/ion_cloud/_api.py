"""What the synchronous and the asyncio client share: checking arguments, building
requests, reading answers and turning error answers into exceptions. No I/O."""

from __future__ import annotations

import email.utils
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union
from urllib.parse import quote, urlsplit

from . import _decode
from ._version import __version__
from .errors import (
    ApiError,
    AuthenticationError,
    CloudConnectionError,
    ConflictError,
    GroupError,
    GroupModeError,
    InvalidRequestError,
    IonCloudError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
)
from .models import (
    DeviceType,
    GroupMode,
    MeterReading,
    RelayEvent,
    RelayGroup,
    RelayGroups,
    RelayReading,
    TimetableStatus,
    TimetableUpload,
    isoformat,
)

DEFAULT_BASE_URL = "https://api.ionelectricity.com/v4"
DEFAULT_TIMEOUT = 30.0  # seconds for each request
DEFAULT_LIMIT = 1000  # rows per request: API v4 takes 1 to 5000, and allows 100 requests a minute
MAX_LIMIT = 5000
COMMAND_TIMEOUT = 15.0  # seconds to wait for the relay to report a command; it answers within about 10
POLL_INTERVAL = 1.0  # seconds between shadow reads while waiting
SHADOWS = ("main", "relays")
ORDERS = ("asc", "desc")
COMMAND_MODES = (GroupMode.SCHEDULE, GroupMode.MANUAL_OVERRIDE, GroupMode.MANAGED, GroupMode.UNLOCK)
LATEST_WINDOW_AHEAD = 86400.0  # seconds past now that latest_telemetry() looks: device clocks can run ahead
USER_AGENT = f"ion-cloud-python/{__version__}"

TRANSIENT = (RateLimitError, ServerError, CloudConnectionError)
"""Errors a wait for the relay rides out: the next read may well succeed."""

TimeArg = Union[datetime, str]
Telemetry = Union[RelayReading, MeterReading]


def _loopback(host: Optional[str]) -> bool:
    return bool(host) and (
        host in ("localhost", "::1") or host.startswith("127.") or host.endswith(".localhost")
    )


def secure_url(url: Any, what: str) -> str:
    """An https URL, or an http one for this computer only: tokens never go out unencrypted."""
    parts = urlsplit(url) if isinstance(url, str) else None
    if (
        parts is None
        or not parts.hostname
        or not (parts.scheme == "https" or (parts.scheme == "http" and _loopback(parts.hostname)))
    ):
        raise ValueError(f"{what} must be an https URL (http only for localhost), not {url!r}.")
    return url.rstrip("/")


def base_url(url: str) -> str:
    return secure_url(url, "base_url")


def timeout_seconds(value: Any, name: str = "timeout") -> float:
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not number or not value > 0 or value != value:
        raise ValueError(f"{name} must be a positive number of seconds, not {value!r}.")
    return float(value)


def device_type(value: Any) -> DeviceType:
    try:
        return DeviceType(value)
    except ValueError:
        raise ValueError(f'type must be "hanblue" or "smart-relay" (DeviceType), not {value!r}.') from None


def device_id(value: Any, what: str = "device_id") -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f'{what} must be the device\'s thing name, such as "HB4-59D9D8", not {value!r}.')
    return value


def device_path(kind: DeviceType, device: str) -> str:
    return f"/{kind.value}/{quote(device, safe='')}"


def shadow_name(value: Any) -> str:
    if value not in SHADOWS:
        raise ValueError(f'name must be "main" or "relays", not {value!r}.')
    return str(value)


def order(value: Any) -> str:
    if value not in ORDERS:
        raise ValueError(f'order must be "asc" (oldest first) or "desc" (newest first), not {value!r}.')
    return str(value)


def limit(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT:
        raise ValueError(
            f"limit must be a whole number of rows per request from 1 to {MAX_LIMIT}, not {value!r}."
        )
    return value


def time_param(value: Any, name: str) -> str:
    """A start or end time as API v4 takes it: ISO 8601 in UTC."""
    if isinstance(value, str):
        parsed = _decode.parse_time(value)
        if parsed is None or not _decode.has_zone(value):
            raise ValueError(
                f"{name} must be ISO 8601 text with a time zone, such as "
                f'"2026-11-30T08:00:00Z", not {value!r}.'
            )
        return isoformat(parsed)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                f"{name} has no time zone: pass an aware datetime, such as datetime.now(timezone.utc)."
            )
        return isoformat(value)
    raise TypeError(f"{name} must be a datetime or ISO 8601 text, not {type(value).__name__}.")


def rows_params(start: Any, end: Any, sort: Any, rows: Any) -> Dict[str, Any]:
    params = {
        "start_time": time_param(start, "start"),
        "end_time": time_param(end, "end"),
        "order": order(sort),
        "limit": limit(rows),
    }
    if params["start_time"] > params["end_time"]:
        raise ValueError(f"start ({params['start_time']}) is after end ({params['end_time']}).")
    return params


def latest_params(now: float) -> Dict[str, Any]:
    end = datetime.fromtimestamp(now + LATEST_WINDOW_AHEAD, tz=timezone.utc)
    return {
        "start_time": isoformat(datetime(1970, 1, 1, tzinfo=timezone.utc)),
        "end_time": isoformat(end),
        "order": "desc",
        "limit": 1,
    }


@dataclass(frozen=True)
class Page:
    items: List[Any]
    next_token: Optional[str]


def page(answer: Any, what: str) -> Page:
    """A page of rows: {"items": [...], "next_token"?: "..."}."""
    items = answer.get("items") if isinstance(answer, Mapping) else None
    token = answer.get("next_token") if isinstance(answer, Mapping) else None
    if not isinstance(items, list) or (token is not None and not isinstance(token, str)):
        raise ApiError(f"API v4's answer for {what} isn't a page of rows.")
    return Page(items, token or None)


def telemetry_decoder(kind: DeviceType) -> Callable[[Any], Telemetry]:
    return _decode.relay_reading if kind is DeviceType.SMART_RELAY else _decode.meter_reading


def event_decoder(kind: DeviceType) -> Callable[[Any], Tuple[RelayEvent, ...]]:
    if kind is DeviceType.SMART_RELAY:
        return _decode.relay_events
    return lambda item: (_decode.raw_event(item),)  # HANblue events: no verified format


def headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": USER_AGENT}


def check_token(token: Any) -> str:
    if not isinstance(token, str) or not token:
        raise TypeError("The token provider must return the access token as a non-empty string.")
    return token


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------


def retry_after(value: Optional[str], now: Optional[float] = None) -> Optional[float]:
    """Seconds from a Retry-After header: a number of seconds or an HTTP date."""
    if not value:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        seconds = moment.timestamp() - (time.time() if now is None else now)
    return max(0.0, seconds) if seconds == seconds else None


def detail_text(detail: Any) -> str:
    """API v4's detail in one line: its text, or FastAPI's list of validation problems."""
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        parts = []
        for problem in detail:
            if isinstance(problem, Mapping):
                where = ".".join(str(p) for p in problem.get("loc") or [])
                message = str(problem.get("msg") or "invalid")
                parts.append(f"{where}: {message}" if where else message)
            else:
                parts.append(str(problem))
        return "; ".join(parts)
    return json.dumps(detail)


def error(
    status: int, body: bytes, header: Callable[[str], Optional[str]], method: str, path: str
) -> IonCloudError:
    """The exception for an error answer."""
    try:
        data = json.loads(body) if body.strip() else None
    except ValueError:
        data = None
    detail = data.get("detail") if isinstance(data, Mapping) else None
    if detail is None and body.strip() and data is None:
        detail = body.decode("utf-8", "replace").strip()[:200] or None
    said = f": {detail_text(detail)}" if detail is not None else ""
    where = f"{method} {path}"
    if status == 401:
        return AuthenticationError(
            f"API v4 refused the access token for {where} (401{said}). Sign in again or pass a fresh token.",
            status=status,
            detail=detail,
        )
    if status == 403:
        return PermissionDeniedError(
            f"{where}: the device isn't in a site of this user (403{said}).", status=status, detail=detail
        )
    if status == 404:
        return NotFoundError(f"{where}: not found (404{said}).", status=status, detail=detail)
    if status == 409:
        return ConflictError(f"{where}: conflict (409{said}).", status=status, detail=detail)
    if status == 429:
        wait = retry_after(header("Retry-After"))
        hint = f" Try again in {wait:g} s." if wait is not None else " API v4 allows 100 requests a minute."
        return RateLimitError(
            f"{where}: too many requests (429{said}).{hint}", status=status, detail=detail, retry_after=wait
        )
    if status in (400, 422):
        return InvalidRequestError(f"API v4 refused {where} ({status}{said}).", status=status, detail=detail)
    if status >= 500:
        return ServerError(f"API v4 failed on {where} ({status}{said}).", status=status, detail=detail)
    return ApiError(f"API v4 answered {where} with HTTP {status}{said}.", status=status, detail=detail)


def answer(status: int, body: bytes, header: Callable[[str], Optional[str]], method: str, path: str) -> Any:
    """The JSON value of a successful answer, or the error the answer means."""
    if status != 200:
        raise error(status, body, header, method, path)
    try:
        return json.loads(body) if body.strip() else None
    except ValueError:
        raise ApiError(f"API v4's answer to {method} {path} is not valid JSON.", status=status) from None


def transport_message(exc: BaseException, method: str, url: str, timeout: float) -> str:
    name = type(exc).__name__
    if "Timeout" in name:
        return f"{url} didn't answer {method} within {timeout:g} s."
    return f"Can't reach {url} ({exc or name})."


# ---------------------------------------------------------------------------
# Relay commands (device-data.md 2.4)
# ---------------------------------------------------------------------------


def group_number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 4:
        raise GroupError(f"There is no group {value!r}: relay groups are numbered 1 to 4.")
    return value


def command_mode(value: Any) -> GroupMode:
    try:
        mode = GroupMode(value)
    except ValueError:
        mode = None
    if mode not in COMMAND_MODES:
        names = ", ".join(m.value for m in COMMAND_MODES)
        raise ValueError(
            f"A relay group can be set to {names}, not {value!r}: the relay refuses any other mode."
        )
    return mode  # type: ignore[return-value]


def _commandable(group: RelayGroup, relay: str) -> None:
    if group.mode is GroupMode.TIMETABLE:
        raise GroupModeError(
            f"Group {group.group} of {relay} follows the relay's own timetable, which takes no command "
            "from the cloud.",
            group=group.group,
            mode=group.raw_mode,
        )


def switch_body(groups: RelayGroups, number: int, on: Any) -> Dict[str, Any]:
    """The command that switches a group on or off, after the checks the relay would make."""
    if not isinstance(on, bool):
        raise TypeError(f"on must be True or False, not {on!r}: the relay ignores anything else.")
    group = groups.group(number)
    _commandable(group, groups.device_id)
    if group.locked:
        raise GroupModeError(
            f"Group {number} of {groups.device_id} is locked ({group.raw_mode}): it takes only an unlock. "
            'Unlock it with set_group_mode(..., "unlock"), then switch it.',
            group=number,
            mode=group.raw_mode,
        )
    return {f"group_{number}": {"relayMode": GroupMode.MANUAL_OVERRIDE.value, "relayState": on}}


def mode_body(groups: RelayGroups, number: int, mode: GroupMode) -> Dict[str, Any]:
    """The command that sets a group's mode, after the checks the relay would make."""
    group = groups.group(number)
    _commandable(group, groups.device_id)
    if group.locked and mode is not GroupMode.UNLOCK:
        raise GroupModeError(
            f"Group {number} of {groups.device_id} is locked ({group.raw_mode}): it takes only an unlock, "
            f"not {mode.value}.",
            group=number,
            mode=group.raw_mode,
        )
    if mode is GroupMode.UNLOCK and not group.locked:
        raise GroupModeError(
            f"Group {number} of {groups.device_id} isn't locked ({group.raw_mode or 'no mode'}): the relay "
            "takes an unlock only in fault or local_control mode.",
            group=number,
            mode=group.raw_mode,
        )
    return {f"group_{number}": {"relayMode": mode.value}}


def switched(groups: RelayGroups, number: int, on: bool) -> bool:
    group = next((g for g in groups.groups if g.group == number), None)
    return group is not None and group.mode is GroupMode.MANUAL_OVERRIDE and group.on is on


def mode_set(groups: RelayGroups, number: int, mode: GroupMode) -> bool:
    group = next((g for g in groups.groups if g.group == number), None)
    return group is not None and group.mode is mode


def describe(groups: Optional[RelayGroups], number: int, failure: Optional[BaseException] = None) -> str:
    """What the relay last reported about a group, for CommandTimeoutError."""
    said = "" if failure is None else f" (the last read failed: {failure})"
    if groups is None:
        return f"nothing readable{said}"
    return _describe(groups, number) + said


def _describe(groups: RelayGroups, number: int) -> str:
    group = next((g for g in groups.groups if g.group == number), None)
    if group is None:
        return "no such group"
    state = "on" if group.on else "off" if group.on is False else "state unknown"
    return f"{group.raw_mode or 'no mode'}, {state}"


def check_desired(kind: DeviceType, name: str, desired: Any) -> Dict[str, Any]:
    """A desired document for update_state(). For the relays shadow, what the relay
    never applies is refused: top-level channel_N keys, and groups mixed with group_N."""
    if not isinstance(desired, Mapping):
        raise TypeError(f"desired must be a JSON object (a dict), not {type(desired).__name__}.")
    body = dict(desired)
    if kind is DeviceType.SMART_RELAY and name == "relays":
        old = sorted(k for k in body if k.startswith("channel_"))
        if old:
            raise ValueError(
                f"The relay never applies top-level {', '.join(old)}: command groups (group_N), and "
                'move channels with {"groups": {"channel_N": "group_M"}}.'
            )
        if "groups" in body and any(k.startswith("group_") for k in body):
            raise ValueError(
                "Send groups changes and group_N commands in separate updates: the relay can "
                "misread an update that has both."
            )
    return body


def timetable_status(answer: Any) -> TimetableStatus:
    if not isinstance(answer, Mapping) or not isinstance(answer.get("status"), str):
        raise ApiError("API v4's timetable answer has no status.")

    def text(key: str) -> Optional[str]:
        value = answer.get(key)
        return value if isinstance(value, str) else None

    last = answer.get("last_upload")
    return TimetableStatus(
        status=answer["status"],
        device_id=text("device_id") or "",
        active_filename=text("active_filename"),
        download_url=text("download_url"),
        last_upload=_decode._frozen(last) if isinstance(last, Mapping) else None,
    )


def timetable_upload(answer: Any) -> TimetableUpload:
    if not isinstance(answer, Mapping) or not isinstance(answer.get("status"), str):
        raise ApiError("API v4's answer to the timetable upload has no status.")
    entries = answer.get("entries")
    ota_id = answer.get("ota_id")
    return TimetableUpload(
        status=answer["status"],
        device_id=str(answer.get("device_id") or ""),
        file_name=str(answer.get("file_name") or ""),
        entries=int(entries) if isinstance(entries, int) and not isinstance(entries, bool) else 0,
        ota_id=ota_id if isinstance(ota_id, str) else None,
    )


def timetable_file(filename: Any, content: Any) -> Tuple[str, bytes]:
    if not isinstance(filename, str) or not filename:
        raise ValueError('filename must be the timetable\'s file name, such as "week.ndjson".')
    if isinstance(content, str):
        content = content.encode("utf-8")
    if not isinstance(content, (bytes, bytearray)):
        raise TypeError("content must be the file's text (str) or bytes.")
    return filename, bytes(content)
