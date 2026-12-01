"""The asyncio client of API v4: AsyncIonCloud."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Optional, Tuple, Union

import httpx

from . import _api, _decode
from ._api import COMMAND_TIMEOUT, DEFAULT_BASE_URL, DEFAULT_LIMIT, DEFAULT_TIMEOUT, Telemetry, TimeArg
from .errors import ApiError, CloudConnectionError, CommandTimeoutError
from .models import DeviceType, GroupMode, RelayEvent, RelayGroups, TimetableStatus, TimetableUpload

__all__ = ["AsyncIonCloud"]

AsyncTokenProvider = Callable[[], Union[str, Awaitable[str]]]


class AsyncIonCloud:
    """API v4 of the iON cloud, for asyncio code::

        async with AsyncIonCloud(session) as cloud:
            async for reading in cloud.telemetry("smart-relay", "HB4-59D9D8", start, end):
                print(reading.time, reading.channel(1).active_power, "W")

    Args:
        token_provider: Gives the access token for each request: an
            AsyncOAuthSession, StaticToken("...") or any function, plain or async,
            that returns the token. If it has an invalidate(token) method, a
            request the API refuses with 401 calls it, asks for a token again and
            is sent once more with the new one.
        base_url: API v4's address.
        timeout: Seconds to wait for each answer.
        http_client: An httpx.AsyncClient to send the requests with, such as one
            with a proxy. The client doesn't close a client it was given.

    Use one AsyncIonCloud from one event loop at a time; used from a new loop,
    it opens new connections there.
    """

    def __init__(
        self,
        token_provider: AsyncTokenProvider,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        if not callable(token_provider):
            raise TypeError(
                'Pass a token provider: an AsyncOAuthSession, StaticToken("...") or a function that '
                "returns the access token."
            )
        self._provider = token_provider
        self.base_url = _api.base_url(base_url)
        self.timeout = _api.timeout_seconds(timeout)
        self._http = http_client
        self._own_http = http_client is None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._poll_interval = (
            _api.POLL_INTERVAL
        )  # seconds between shadow reads while waiting; tests shorten it

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.base_url!r})"

    async def __aenter__(self) -> "AsyncIonCloud":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connections. The next request opens new ones."""
        client, loop = self._http, self._loop
        if self._own_http and client is not None:
            self._http = None
            if loop is None or loop is asyncio.get_running_loop():
                await client.aclose()

    # -- requests ------------------------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        if not self._own_http:
            assert self._http is not None
            return self._http
        loop = asyncio.get_running_loop()
        if self._http is None or self._loop is not loop:  # connections belong to one event loop
            self._http = httpx.AsyncClient(timeout=self.timeout, follow_redirects=False)
            self._loop = loop
        return self._http

    async def _token(self) -> str:
        token = self._provider()
        if inspect.isawaitable(token):
            token = await token
        return _api.check_token(token)

    async def _renewed(self, refused: str) -> Optional[str]:
        """A new token after a 401, or None when the provider has no other."""
        invalidate = getattr(self._provider, "invalidate", None)
        if callable(invalidate):
            result = invalidate(refused)
            if inspect.isawaitable(result):
                await result
        token = await self._token()
        return token if token != refused else None

    async def _send(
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
            return await self._client().request(
                method,
                self.base_url + path,
                params=params,
                content=content,
                files=files,
                headers=headers,
                timeout=self.timeout,
            )
        except (httpx.HTTPError, OSError) as exc:
            message = _api.transport_message(exc, method, self.base_url, self.timeout)
            raise CloudConnectionError(message) from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        files: Any = None,
    ) -> Any:
        content = None if json_body is None else json.dumps(json_body, separators=(",", ":")).encode()
        token = await self._token()
        response = await self._send(method, path, token, params, content, files)
        if response.status_code == 401:
            fresh = await self._renewed(token)
            if fresh is not None:
                response = await self._send(method, path, fresh, params, content, files)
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
    ) -> AsyncIterator[Telemetry]:
        """Yield the device's telemetry from `start` to `end`, both included, page after page.

        A relay gives RelayReading, a HANblue Central MeterReading: one for each
        message the device sent (a relay sends one a minute while connected).
        The cloud keeps about 30 days at full rate and, past that, about one
        message an hour.

        Args:
            type: "smart-relay" or "hanblue" (DeviceType).
            device_id: The device's thing name, such as "HB4-59D9D8".
            start: A timezone-aware datetime, or ISO 8601 text with a time zone.
                API v4 compares whole seconds.
            end: The same.
            order: "asc" (oldest first) or "desc" (newest first).
            limit: Rows in each request to API v4, 1 to 5000. API v4 allows 100
                requests a minute, so large pages go further.
        """
        kind, device = _api.device_type(type), _api.device_id(device_id)
        params = _api.rows_params(start, end, order, limit)
        decode = _api.telemetry_decoder(kind)
        return self._rows(kind, device, "telemetry", params, lambda item: (decode(item),))

    async def latest_telemetry(self, type: Union[DeviceType, str], device_id: str) -> Optional[Telemetry]:
        """The device's newest telemetry message, or None when the cloud has none.
        It looks up to a day past now, because a device's clock can run ahead."""
        kind, device = _api.device_type(type), _api.device_id(device_id)
        path = f"{_api.device_path(kind, device)}/telemetry/"
        page = _api.page(
            await self._request("GET", path, params=_api.latest_params(time.time())), "telemetry"
        )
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
    ) -> AsyncIterator[RelayEvent]:
        """Yield the device's events from `start` to `end`, page after page.

        A relay gives RelayChanged, DeviceEvent and PowerQualityEvent. One
        power-quality message holds every record of one second, so it gives
        several events. A message this library can't decode, and any HANblue
        event, comes as a RawEvent. The arguments are those of telemetry();
        `limit` counts messages.
        """
        kind, device = _api.device_type(type), _api.device_id(device_id)
        params = _api.rows_params(start, end, order, limit)
        return self._rows(kind, device, "events", params, _api.event_decoder(kind))

    async def _rows(
        self,
        kind: DeviceType,
        device: str,
        route: str,
        params: Dict[str, Any],
        decode: Callable[[Any], Tuple[Any, ...]],
    ) -> AsyncIterator[Any]:
        path = f"{_api.device_path(kind, device)}/{route}/"
        token: Optional[str] = None
        while True:
            query = dict(params) if token is None else {**params, "next_token": token}
            page = _api.page(await self._request("GET", path, params=query), f"the {route} of {device}")
            for item in page.items:
                for decoded in decode(item):
                    yield decoded
            if page.next_token is None:
                return
            if page.next_token == token:
                raise ApiError(f"API v4 sent the same next_token twice for the {route} of {device}.")
            token = page.next_token

    # -- shadows -----------------------------------------------------------------------

    async def state(self, type: Union[DeviceType, str], device_id: str, name: str) -> Dict[str, Any]:
        """A shadow's reported state, as the device last reported it.

        Args:
            type: "smart-relay" or "hanblue".
            device_id: The device's thing name.
            name: "main" (the relay's firmware versions and timetable name, or the
                HANblue Central's settings) or "relays" (the relay's groups).

        The main shadow can hold the device's PIN and Wi-Fi name: never show those.
        """
        kind, device = _api.device_type(type), _api.device_id(device_id)
        shadow = _api.shadow_name(name)
        answer = await self._request("GET", f"{_api.device_path(kind, device)}/state/{shadow}")
        if not isinstance(answer, dict):
            raise ApiError(f"API v4's answer for the {shadow} shadow of {device} isn't a JSON object.")
        return answer

    async def update_state(
        self, type: Union[DeviceType, str], device_id: str, name: str, desired: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Write `desired` into a shadow's desired state, as it is, and return the
        desired state API v4 confirms. The device applies it when it can; its
        reported state shows what it did.

        For the relays shadow, prefer set_group() and set_group_mode(). This
        refuses what the relay never applies: top-level channel_N keys, and a
        groups change in the same update as group_N commands.
        """
        kind, device = _api.device_type(type), _api.device_id(device_id)
        shadow = _api.shadow_name(name)
        body = _api.check_desired(kind, shadow, desired)
        answer = await self._request(
            "PATCH", f"{_api.device_path(kind, device)}/state/{shadow}", json_body=body
        )
        state = answer.get("state") if isinstance(answer, dict) else None
        confirmed = state.get("desired") if isinstance(state, dict) else None
        if not isinstance(confirmed, dict):
            raise ApiError(f"API v4's answer to the {shadow} shadow update of {device} has no desired state.")
        return confirmed

    # -- relay groups --------------------------------------------------------------------

    async def relay_groups(self, relay_id: str) -> RelayGroups:
        """The relay's groups: each one's mode, relay state, channels and limits."""
        relay = _api.device_id(relay_id, "relay_id")
        return _decode.relay_groups(await self.state(DeviceType.SMART_RELAY, relay, "relays"), relay)

    async def set_group(
        self, relay_id: str, group: int, on: bool, *, wait: bool = False, timeout: float = COMMAND_TIMEOUT
    ) -> Optional[RelayGroups]:
        """Switch a relay group on or off.

        Sends {"group_N": {"relayMode": "manual_override", "relayState": on}}: the
        group leaves its schedule or demand-side management and follows commands
        until another mode is set.

        Args:
            relay_id: The relay's thing name.
            group: 1 to 4.
            on: True to close the relay (power flows), False to open it.
            wait: Wait until the relay reports the group in manual_override and in
                the new state, and return its groups. The relay answers within
                about 10 seconds.
            timeout: Seconds to wait.

        Raises:
            GroupModeError: The group is locked (fault, local_control) or follows
                the relay's own timetable, so the relay would refuse. Nothing is sent.
            GroupError: The relay has no such group.
            CommandTimeoutError: With wait, the relay didn't report the change in time.
        """
        relay, number = _api.device_id(relay_id, "relay_id"), _api.group_number(group)
        if not isinstance(on, bool):
            raise TypeError(f"on must be True or False, not {on!r}: the relay ignores anything else.")
        seconds = _api.timeout_seconds(timeout)
        body = _api.switch_body(await self.relay_groups(relay), number, on)
        await self._request(
            "PATCH", f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/state/relays", json_body=body
        )
        if not wait:
            return None
        what = f"switch {'on' if on else 'off'} in manual_override"
        return await self._wait(
            relay, number, seconds, lambda groups: _api.switched(groups, number, on), what
        )

    async def set_group_mode(
        self,
        relay_id: str,
        group: int,
        mode: Union[GroupMode, str],
        *,
        wait: bool = False,
        timeout: float = COMMAND_TIMEOUT,
    ) -> Optional[RelayGroups]:
        """Set what drives a relay group: "schedule", "manual_override", "managed" or
        "unlock". Sends {"group_N": {"relayMode": mode}}.

        manual_override keeps the relay as it is until set_group() switches it.
        unlock releases a locked group (fault, local_control); then set a mode.

        Args:
            relay_id: The relay's thing name.
            group: 1 to 4.
            mode: One of the four modes above (GroupMode).
            wait: Wait until the relay reports the mode, and return its groups.
            timeout: Seconds to wait.

        Raises:
            ValueError: Another mode: the relay refuses all others.
            GroupModeError: The relay would refuse the change in the group's
                current mode. Nothing is sent.
            GroupError: The relay has no such group.
            CommandTimeoutError: With wait, the relay didn't report the mode in time.
        """
        relay, number = _api.device_id(relay_id, "relay_id"), _api.group_number(group)
        wanted = _api.command_mode(mode)
        seconds = _api.timeout_seconds(timeout)
        body = _api.mode_body(await self.relay_groups(relay), number, wanted)
        await self._request(
            "PATCH", f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/state/relays", json_body=body
        )
        if not wait:
            return None
        return await self._wait(
            relay,
            number,
            seconds,
            lambda groups: _api.mode_set(groups, number, wanted),
            f"report {wanted.value}",
        )

    async def _wait(
        self, relay: str, number: int, timeout: float, done: Callable[[RelayGroups], bool], what: str
    ) -> RelayGroups:
        deadline = time.monotonic() + timeout
        last: Optional[RelayGroups] = None
        failure: Optional[Exception] = None
        while True:
            await asyncio.sleep(max(0.0, min(self._poll_interval, deadline - time.monotonic())))
            try:
                last, failure = await self.relay_groups(relay), None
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

    async def timetable(self, relay_id: str) -> TimetableStatus:
        """Which timetable the relay runs, a link to download it when it came
        through the cloud, and how the last upload went."""
        relay = _api.device_id(relay_id, "relay_id")
        answer = await self._request("GET", f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/timetable/")
        return _api.timetable_status(answer)

    async def upload_timetable(
        self, relay_id: str, filename: str, content: Union[str, bytes], *, deliver: bool = True
    ) -> TimetableUpload:
        """Upload a timetable file (.ndjson) and, with deliver, send it to the relay.

        API v4 checks the file as the relay would and refuses a bad one with
        InvalidRequestError, saying which line is wrong. The relay downloads a
        delivered file and replaces its schedule; timetable() shows how it went.
        deliver=False only keeps a copy in the cloud, for a timetable already set
        over the LAN.
        """
        relay = _api.device_id(relay_id, "relay_id")
        name, data = _api.timetable_file(filename, content)
        if not isinstance(deliver, bool):
            raise TypeError(f"deliver must be True or False, not {deliver!r}.")
        answer = await self._request(
            "POST",
            f"{_api.device_path(DeviceType.SMART_RELAY, relay)}/timetable/",
            params={"deliver": "true" if deliver else "false"},
            files={"file": (name, data, "application/x-ndjson")},
        )
        return _api.timetable_upload(answer)
