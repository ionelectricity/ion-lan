"""The HANblue's current LAN API: request paths.

Private: none of this is part of ion_lan's interface. When the firmware changes
its API, this module changes and code that uses AsyncHANblue doesn't.
"""

from __future__ import annotations

from ._client import Request

METER_READING: Request = ("GET", "/api/meter/snapshot", None)
CLOUD_STATUS: Request = ("GET", "/api/cloud/status", None)

MIN_READ_INTERVAL = 10.0  # seconds: the HANblue reads the meter at most this often
DEFAULT_READ_INTERVAL = 60.0  # seconds, unless it was set to something else
