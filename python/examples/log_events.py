"""Print an iON Smart Relay's events as they happen, and carry on where it stopped after a restart.

    python3 log_events.py 192.168.1.50
    python3 log_events.py 192.168.1.50 --from-oldest --count 20

The position after the last event printed is saved in a small JSON file
(--cursor, events-cursor.json by default). The next run starts there, so no
event is missed or printed twice, even if the program was stopped for a while.
Stop it with Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import List, Optional

from ion_lan import (
    DeviceEvent,
    EventCursor,
    IonLanError,
    PowerQualityEvent,
    RelayChanged,
    RelayEvent,
    SmartRelay,
)


def describe(event: RelayEvent) -> str:
    when = f"{event.time:%Y-%m-%d %H:%M:%S}"
    if isinstance(event, RelayChanged):
        changes = ", ".join(f"channel {c.channel} {'on' if c.on else 'off'}" for c in event.changes)
        return f"{when}  relays switched: {changes or 'no change'}"
    if isinstance(event, PowerQualityEvent):
        what = f"{event.kind.value} on channel {event.channel}"
        return f"{when}  {what}: {event.voltage:.1f} V for {event.duration:g} s"
    if isinstance(event, DeviceEvent):
        return f"{when}  {event.kind.value.replace('_', ' ')}"
    return f"{when}  {event}"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the relay's IP address, optionally with :port")
    parser.add_argument("--passcode", help="the relay's 8-digit passcode, if it requires one")
    parser.add_argument(
        "--cursor", type=Path, default=Path("events-cursor.json"), help="where to save the position"
    )
    parser.add_argument(
        "--from-oldest", action="store_true", help="start with the oldest events the relay keeps"
    )
    parser.add_argument("--count", type=int, help="stop after this many events")
    args = parser.parse_args(argv)

    start: Optional[EventCursor] = None
    if args.from_oldest:
        start = EventCursor(0, 0)
    elif args.cursor.exists():
        start = EventCursor(**json.loads(args.cursor.read_text()))

    printed = 0
    try:
        with SmartRelay(args.address, passcode=args.passcode) as relay:
            for event in relay.events(start):
                print(describe(event), flush=True)
                args.cursor.write_text(json.dumps(event.cursor._asdict()))
                printed += 1
                if args.count is not None and printed >= args.count:
                    break
    except IonLanError as error:
        print(f"Error: {error}")
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
