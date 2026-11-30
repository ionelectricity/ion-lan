"""The synchronous client of API v4, for code that doesn't use asyncio: IonCloud.

It has the methods of AsyncIonCloud, which documents them, without `await`;
telemetry() and events() return plain iterators.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Dict, Iterator, Optional, Tuple, Union

import httpx

from . import _api, _decode
from ._api import COMMAND_TIMEOUT, DEFAULT_BASE_URL, DEFAULT_LIMIT, DEFAULT_TIMEOUT, Telemetry, TimeArg
from .errors import ApiError, CloudConnectionError, CommandTimeoutError
from .models import DeviceType, GroupMode, RelayEvent, RelayGroups, TimetableStatus, TimetableUpload

__all__ = ["IonCloud"]

TokenProvider = Callable[[], str]


class IonCloud:
    """API v4 of the iON cloud, for code without asyncio::

        with IonCloud(session) as cloud:
            for reading in cloud.telemetry("smart-relay", "HB4-59D9D8", start, end):
                print(reading.time, reading.channel(1).active_power, "W")
            cloud.set_group("HB4-59D9D8", 2, True, wait=True)

    Args:
        token_provider: Gives the access token for each request: an OAuthSession,
            StaticToken("...") or any function that returns the token. If it has
            an invalidate(token) method, a request the API refuses with 401 calls
            it, asks for a token again and is sent once more with the new one.
        base_url: API v4's address.
        timeout: Seconds to wait for each answer.
        http_client: An httpx.Client to send the requests with. The client doesn't
            close a client it was given.

    One IonCloud can be shared by threads. close() it, or use `with`, when done.
    """

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        if not callable(token_provider):
            raise TypeError(
                'Pass a token provider: an OAuthSession, StaticToken("...") or a function that '
                "returns the access token."
            )
        self._provider = token_provider
        self.base_url = _api.base_url(base_url)
        self.timeout = _api.timeout_seconds(timeout)
        self._own_http = http_client is None
        self._http = (
            http_client
            if http_client is not None
            else httpx.Client(timeout=self.timeout, follow_redirects=False)
        )
        self._poll_interval = (
            _api.POLL_INTERVAL
        )  # seconds between shadow reads while waiting; tests shorten it

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.base_url!r})"

    def __enter__(self) -> "IonCloud":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the connections."""
        if self._own_http:
            self._http.close()

    # -- requests ------------------------------------------------------------------

    def _token(self) -> str:
        return _api.check_token(self._provider())

    def _renewed(self, refused: str) -> Optional[str]:
        invalidate = getattr(self._provider, "invalidate", None)
        if callable(invalidate):
            invalidate(refused)
        token = self._token()
        return token if token != refused else None

    def _send(
        self,
        method: str,
        path: str,
        token: str,
        params: Optional[Dict[str, Any]],
        content: Optional[bytes],
        files: Any,
    ) -> httpx.Response:
        headers = _api.headers(token)
        if content is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self._http.request(
                method,
                self.base_url + path,
                params=params,
                content=content,
                files=files,
                headers=headers,
                timeout=self.timeout,
            )
        except (httpx.HTTPError, OSError) as exc:
            raise CloudConnectionError(
                _api.transport_message(exc, method, self.base_url, self.timeout)
            ) from exc

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        files: Any = None,
    ) -> Any:
        content = None if json_body is None else json.dumps(json_body, separators=(",", ":")).encode()
        token = self._token()
        response = self._send(method, path, token, params, content, files)
        if response.status_code == 401:
            fresh = self._renewed(token)
            if fresh is not None:
                response = self._send(method, path, fresh, params, content, files)
        return _api.answer(response.status_code, response.content, response.headers.get, method, path)

    # -- telemetry and events --------------------------------------------------------

    def telemetry(
        self,
        type: Union[DeviceType, str],
        device_id: str,
        start: TimeArg,
        end: TimeArg,
        *,
        order: str = "asc",
        limit: int = DEFAULT_LIMIT,
    ) -> Iterator[Telemetry]:
        """Yield the device's telemetry from `start` to `end`, page after page:
        RelayReading or MeterReading. See AsyncIonCloud.telemetry()."""
        kind, device = _api.device_type(type), _api.device_id(device_id)
        params = _api.rows_params(start, end, order, limit)
        decode = _api.telemetry_decoder(kind)
        return self._rows(kind, device, "telemetry", params, lambda item: (decode(item),))

    def latest_telemetry(self, type: Union[DeviceType, str], device_id: str) -> Optional[Telemetry]:
        """The device's newest telemetry message, or None when the cloud has none."""
        kind, device = _api.device_type(type), _api.device_id(device_id)
        path = f"{_api.device_path(kind, device)}/telemetry/"
        page = _api.page(self._request("GET", path, params=_api.latest_params(time.time())), "telemetry")
        return _api.telemetry_decoder(kind)(page.items[0]) if page.items else None

    def events(
        self,
        type: Union[DeviceType, str],
        device_id: str,
        start: TimeArg,
        end: TimeArg,
        *,
        order: str = "asc",
        limit: int = DEFAULT_LIMIT,
    ) -> Iterator[RelayEvent]:
        """Yield the device's events from `start` to `end`, page after page. See AsyncIonCloud.events()."""
        kind, device = _api.device_type(type), _api.device_id(device_id)
        params = _api.rows_params(start, end, order, limit)
        return self._rows(kind, device, "events", params, _api.event_decoder(kind))

    def _rows(
        self,
        kind: DeviceType,
        device: str,
        route: str,
        params: Dict[str, Any],
        decode: Callable[[Any], Tuple[Any, ...]],
    ) -> Iterator[Any]:
        path = f"{_api.device_path(kind, device)}/{route}/"
        token: Optional[str] = None
        while True:
            query = dict(params) if token is None else {**params, "next_token": token}
            page = _api.page(self._request("GET", path, params=query), f"the {route} of {device}")
            for item in page.items:
                yield from decode(item)
            if page.next_token is None:
                return
            if page.next_token == token:
                raise ApiError(f"API v4 sent the same next_token twice for the {route} of {device}.")
            token = page.next_token

    # -- shadows -----------------------------------------------------------------------

    def state(self, type: Union[DeviceType, str], device_id: str, name: str) -> Dict[str, Any]:
        """A shadow's reported state: name is "main" or "relays". See AsyncIonCloud.state()."""
        kind, device = _api.device_type(type), _api.device_id(device_id)
        shadow = _api.shadow_name(name)
        answer = self._request("GET", f"{_api.device_path(kind, device)}/state/{shadow}")
        if not isinstance(answer, dict):
            raise ApiError(f"API v4's answer for the {shadow} shadow of {device} isn't a JSON object.")
        return answer

    def update_state(
        self, type: Union[DeviceType, str], device_id: str, name: str, desired: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Write `desired` into a shadow's desired state, as it is. See AsyncIonCloud.update_state()."""
        kind, device = _api.device_type(type), _api.device_id(device_id)
        shadow = _api.shadow_name(name)
        body = _api.check_desired(kind, shadow, desired)
        answer = self._request("PATCH", f"{_api.device_path(kind, device)}/state/{shadow}", json_body=body)
        state = answer.get("state") if isinstance(answer, dict) else None
        confirmed = state.get("desired") if isinstance(state, dict) else None
        if not isinstance(confirmed, dict):
            raise ApiError(f"API v4's answer to the {shadow} shadow update of {device} has no desired state.")
        return confirmed

    # -- relay groups --------------------------------------------------------------------

    def relay_groups(self, relay_id: str) -> RelayGroups:
        """The relay's groups: each one's mode, relay state, channels and limits."""
        relay = _api.device_id(relay_id, "relay_id")
        return _decode.relay_groups(self.state(DeviceType.SMART_RELAY, relay, "relays"), relay)

    def set_group(
        self, relay_id: str, group: int, on: bool, *, wait: bool = False, timeout: float = COMMAND_TIMEOUT
    ) -> Optional[RelayGroups]:
        """Switch a relay group on or off. See AsyncIonCloud.set_group()."""
        relay, number = _api.device_id(relay_id, "relay_id"), _api.group_number(group)
        if not isinstance(on, bool):
            raise TypeError(f"on must be True or False, not {on!r}: the relay ignores anything else.")
        seconds = _api.timeout_seconds(timeout)
        body = _api.switch_body(self.relay_groups(relay), number, on)
        self._request(
            "PATCH", f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/state/relays", json_body=body
        )
        if not wait:
            return None
        what = f"switch {'on' if on else 'off'} in manual_override"
        return self._wait(relay, number, seconds, lambda groups: _api.switched(groups, number, on), what)

    def set_group_mode(
        self,
        relay_id: str,
        group: int,
        mode: Union[GroupMode, str],
        *,
        wait: bool = False,
        timeout: float = COMMAND_TIMEOUT,
    ) -> Optional[RelayGroups]:
        """Set what drives a relay group: schedule, manual_override, managed or unlock.
        See AsyncIonCloud.set_group_mode()."""
        relay, number = _api.device_id(relay_id, "relay_id"), _api.group_number(group)
        wanted = _api.command_mode(mode)
        seconds = _api.timeout_seconds(timeout)
        body = _api.mode_body(self.relay_groups(relay), number, wanted)
        self._request(
            "PATCH", f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/state/relays", json_body=body
        )
        if not wait:
            return None
        return self._wait(
            relay,
            number,
            seconds,
            lambda groups: _api.mode_set(groups, number, wanted),
            f"report {wanted.value}",
        )

    def _wait(
        self, relay: str, number: int, timeout: float, done: Callable[[RelayGroups], bool], what: str
    ) -> RelayGroups:
        deadline = time.monotonic() + timeout
        last: Optional[RelayGroups] = None
        failure: Optional[Exception] = None
        while True:
            time.sleep(max(0.0, min(self._poll_interval, deadline - time.monotonic())))
            try:
                last, failure = self.relay_groups(relay), None
            except _api.TRANSIENT as exc:  # the command is out: keep reading until the time is up
                failure = exc
            else:
                if done(last):
                    return last
            if time.monotonic() >= deadline:
                raise CommandTimeoutError(
                    f"Group {number} of {relay} didn't {what} within {timeout:g} s; it reports "
                    f"{_api.describe(last, number, failure)}. The relay may be offline, or it refused the "
                    "command.",
                    relay_id=relay,
                    group=number,
                )

    # -- timetables ------------------------------------------------------------------------

    def timetable(self, relay_id: str) -> TimetableStatus:
        """Which timetable the relay runs and how the last upload went. See AsyncIonCloud.timetable()."""
        relay = _api.device_id(relay_id, "relay_id")
        return _api.timetable_status(
            self._request("GET", f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/timetable/")
        )

    def upload_timetable(
        self, relay_id: str, filename: str, content: Union[str, bytes], *, deliver: bool = True
    ) -> TimetableUpload:
        """Upload a timetable file (.ndjson) and, with deliver, send it to the relay.
        See AsyncIonCloud.upload_timetable()."""
        relay = _api.device_id(relay_id, "relay_id")
        name, data = _api.timetable_file(filename, content)
        if not isinstance(deliver, bool):
            raise TypeError(f"deliver must be True or False, not {deliver!r}.")
        answer = self._request(
            "POST",
            f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/timetable/",
            params={"deliver": "true" if deliver else "false"},
            files={"file": (name, data, "application/x-ndjson")},
        )
        return _api.timetable_upload(answer)
