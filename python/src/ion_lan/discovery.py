"""Finding iON devices on the local network."""

from __future__ import annotations

from typing import TYPE_CHECKING, List, Union

from .errors import NotSupportedError

if TYPE_CHECKING:  # pragma: no cover
    from .hanblue import AsyncHANblue
    from .relay import AsyncSmartRelay

__all__ = ["discover"]

# UNPLANNED: the devices don't announce themselves over mDNS under a service type this
# library can look for yet (firmware issue #104 asks for one, with TXT records).
NOT_SUPPORTED = "The relay's firmware doesn't offer this over the local network yet."


async def discover(timeout: float = 5.0) -> List[Union["AsyncSmartRelay", "AsyncHANblue"]]:
    """Find the iON Smart Relays and HANblues on the local network by mDNS, and
    return a client for each. Not available yet: the devices don't announce
    themselves in a way this library can look for, so it raises
    NotSupportedError. Until then, give each device's IP address.

    Args:
        timeout: Seconds to listen for answers.
    """
    raise NotSupportedError(NOT_SUPPORTED)
