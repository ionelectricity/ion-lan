"""Switch a relay group of an iON Smart Relay on or off.

    python3 switch_group.py 192.168.1.50 2 on
    python3 switch_group.py 192.168.1.50 2 off --back-to-schedule

A relay switches its channels in groups (as an installer set them up; as the
relay leaves the factory, each channel is a group of its own). The group is put
in manual override first, so the relay takes the command. With
--back-to-schedule it returns to its schedule afterwards, which switches it to
whatever state the schedule says. A locked group (a protection tripped, or it
was switched by hand on the panel) is left alone unless --release is given.
"""

from __future__ import annotations

import argparse
from typing import List, Optional

from ion_lan import IonLanError, RelayLockedError, RelayMode, SmartRelay


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the relay's IP address, optionally with :port")
    parser.add_argument("group", type=int, choices=[1, 2, 3, 4], help="the relay group")
    parser.add_argument("state", choices=["on", "off"])
    parser.add_argument("--passcode", help="the relay's 8-digit passcode, if it requires one")
    parser.add_argument("--release", action="store_true", help="release the group if it is locked")
    parser.add_argument(
        "--back-to-schedule", action="store_true", help="return the group to its schedule afterwards"
    )
    args = parser.parse_args(argv)

    try:
        with SmartRelay(args.address, passcode=args.passcode) as relay:
            group = relay.read().group(args.group)
            channels = ", ".join(map(str, group.channels))
            print(f"Group {group.group} (channels {channels}) is in {group.mode.value}.")
            if group.locked and not args.release:
                print("It is locked. Check the installation, then run again with --release.")
                return 1
            relay.set_mode(RelayMode.MANUAL_OVERRIDE, args.group)  # also releases a locked group
            switch = relay.turn_on if args.state == "on" else relay.turn_off
            reading = switch(args.group)
            print(f"Group {args.group} is {'on' if reading.group(args.group).on else 'off'}.")
            if args.back_to_schedule:
                relay.set_mode(RelayMode.SCHEDULE, args.group)
                print(f"Group {args.group} follows its schedule again.")
    except RelayLockedError as error:  # locked meanwhile
        print(f"Error: {error}")
        return 1
    except IonLanError as error:
        print(f"Error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
