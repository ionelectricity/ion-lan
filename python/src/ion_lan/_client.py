"""What the device clients share: one transport, the address, closing, `async with`."""

from __future__ import annotations

from typing import Any, Tuple, TypeVar

from ._transport import Transport

_Self = TypeVar("_Self", bound="AsyncClient")

Request = Tuple[str, str, Any]  # method, path, JSON body or None


class AsyncClient:
    """Base of the asyncio device clients. Private: use AsyncSmartRelay or AsyncHANblue."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    @property
    def host(self) -> str:
        """The device's address, without scheme or port."""
        return self._transport.host

    @property
    def url(self) -> str:
        """The device's base URL. Until the first request has found out whether the
        device uses HTTPS, this is only the address."""
        return self._transport.url

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.url!r})"

    async def __aenter__(self: _Self) -> _Self:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection to the device. The next request opens a new one."""
        await self._transport.aclose()

    async def _request(self, request: Request) -> Any:
        method, path, body = request
        return await self._transport.request(method, path, body)
