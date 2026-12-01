"""The relay's LAN API: request paths and bodies.

Private: none of this is part of ion_lan's interface. When the firmware's API
changes, this module changes and code that uses the clients doesn't.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

Request = Tuple[str, str, Any]  # method, path, JSON body or None

DEVICE_INFO: Request = ("GET", "/api/deviceInfo", None)
INFO_PAGE: Request = ("POST", "/api/readInfo", {"page": "pageInfo"})
LIVE_PAGE: Request = ("POST", "/api/readInfo", {"page": "pageMData"})
HARMONICS_PAGE: Request = ("POST", "/api/readInfo", {"page": "pageFFTData"})
# Which group each channel is in. Read only: grouping the channels is the installer's job.
GROUP_MAP: Request = ("GET", "/api/relays/groups", None)
RELAYS: Request = ("GET", "/api/relays", None)
MODES: Request = ("GET", "/api/relays/modes", None)

SYSTEM_LOG, POWER_QUALITY_LOG = "EVENTS", "EVEPQI"
# Where the info page counts the records written to each log since the relay was made.
_RECORD_COUNT_INDEX = {SYSTEM_LOG: 7, POWER_QUALITY_LOG: 6}
# How many records each log keeps before the oldest is overwritten.
LOG_SIZE = {SYSTEM_LOG: 4096, POWER_QUALITY_LOG: 1024}


def switch(states: Mapping[int, bool]) -> Request:
    """Switch groups on (True) or off (False). The relay answers 202 and carries it out."""
    desired = {f"group_{group}": bool(on) for group, on in sorted(states.items())}
    return ("PATCH", "/api/relays", {"desired": desired})


def set_modes(modes: Mapping[int, str]) -> Request:
    """Give groups a mode: "schedule", "manual_override" or "managed". The relay answers 202."""
    return ("PATCH", "/api/relays/modes", {f"group_{group}": mode for group, mode in sorted(modes.items())})


def read_record(log: str, index: int) -> Request:
    """One record of an event log."""
    return ("POST", "/api/readFile", {"fn": log, "index": index, "addr": 1})


def record_fault(error: Any) -> Optional[str]:
    """What a device error on read_record() means: "damaged" when the record failed its
    checksum (reading it again won't help), "unanswered" when the relay's measuring chip,
    which keeps the logs, didn't answer (try again later), None for anything else."""
    code, message = getattr(error, "_reported", (None, None))
    if code != "ERROR":
        return None
    return "damaged" if message == "DATA ERROR" else "unanswered"


def refusal(error: Any) -> Optional[str]:
    """The relay's reason when it refused a command in the group's present state (409), else None."""
    if getattr(error, "_status", None) != 409:
        return None
    _code, message = getattr(error, "_reported", (None, None))
    return message or "the relay refused the change"


def record_counts(page_info: Any) -> Dict[str, int]:
    """Records written to each event log so far, from the info page."""
    counts = page_info.get("index") if isinstance(page_info, Mapping) else None
    found: Dict[str, int] = {}
    for log, position in _RECORD_COUNT_INDEX.items():
        value = counts[position] if isinstance(counts, list) and len(counts) > position else None
        found[log] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
    return found
