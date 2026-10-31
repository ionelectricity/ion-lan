"""The relay's current LAN API (version 1): request paths and bodies.

Private: none of this is part of ion_lan's interface. When the firmware offers
the next API version, a sibling module will speak it and the clients will use
whichever the relay supports. Code that uses the clients won't change.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

CHANNELS = 4
_KEEP = 255  # "leave this channel's mode as it is"

Request = Tuple[str, str, Any]  # method, path, JSON body or None

DEVICE_INFO: Request = ("GET", "/api/deviceInfo", None)
INFO_PAGE: Request = ("POST", "/api/readInfo", {"page": "pageInfo"})
LIVE_PAGE: Request = ("POST", "/api/readInfo", {"page": "pageMData"})
HARMONICS_PAGE: Request = ("POST", "/api/readInfo", {"page": "pageFFTData"})

SYSTEM_LOG, POWER_QUALITY_LOG = "EVENTS", "EVEPQI"
# Where the info page counts the records written to each log since the relay was made.
_RECORD_COUNT_INDEX = {SYSTEM_LOG: 7, POWER_QUALITY_LOG: 6}
# How many records each log keeps before the oldest is overwritten.
LOG_SIZE = {SYSTEM_LOG: 4096, POWER_QUALITY_LOG: 1024}


def set_modes(manual: Mapping[int, bool]) -> Request:
    """Put channels in manual mode (True) or back on their timetable (False)."""
    values = [_KEEP] * CHANNELS
    for channel, on_manual in manual.items():
        values[channel - 1] = 1 if on_manual else 0
    return ("POST", "/api/enableRelayComand", {"relayMode": values})


def switch(channels: Iterable[int], on: bool) -> Request:
    """Switch the relays of these channels on or off."""
    mask = [0] * CHANNELS
    for channel in channels:
        mask[channel - 1] = 1
    return ("POST", "/api/relayComand", {"setRelay" if on else "resetRelay": mask})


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


def manual_modes(answer: Any) -> List[Optional[bool]]:
    """The modes in the answer to set_modes(): True for manual, False for timetable, None if unclear."""
    values = answer.get("relayMode") if isinstance(answer, Mapping) else None
    if not isinstance(values, list) or len(values) < CHANNELS:
        return [None] * CHANNELS
    return [{0: False, 1: True}.get(v) if isinstance(v, int) else None for v in values[:CHANNELS]]


def record_counts(page_info: Any) -> Dict[str, int]:
    """Records written to each event log so far, from the info page."""
    counts = page_info.get("index") if isinstance(page_info, Mapping) else None
    found: Dict[str, int] = {}
    for log, position in _RECORD_COUNT_INDEX.items():
        value = counts[position] if isinstance(counts, list) and len(counts) > position else None
        found[log] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
    return found
