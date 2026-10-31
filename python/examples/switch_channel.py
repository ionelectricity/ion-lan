"""Switch a channel of an iON Smart Relay on or off.

    python3 switch_channel.py 192.168.1.50 2 on
    python3 switch_channel.py 192.168.1.50 2 off --back-to-timetable

The channel is put in manual mode first, so the relay takes the command. With
--back-to-timetable it returns to its timetable afterwards, which switches it
to whatever state the timetable says.
"""

from __future__ import annotations

import argparse
from typing import List, Optional

from ion_lan import IonLanError, RelayMode, RelayVariant, SmartRelay


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the relay's IP address, optionally with :port")
    parser.add_argument(
        "channel", type=int, choices=[1, 2, 3, 4], help="the channel; on a three-phase relay, any channel"
    )
    parser.add_argument("state", choices=["on", "off"])
    parser.add_argument("--passcode", help="the relay's 8-digit passcode, if it requires one")
    parser.add_argument(
        "--back-to-timetable", action="store_true", help="return the channel to its timetable afterwards"
    )
    args = parser.parse_args(argv)

    try:
        with SmartRelay(args.address, passcode=args.passcode) as relay:
            # A three-phase relay switches all its channels together, so it takes no channel numbers.
            channels = () if relay.variant() is RelayVariant.THREE_PHASE else (args.channel,)
            relay.set_mode(RelayMode.MANUAL, *channels)
            switch = relay.turn_on if args.state == "on" else relay.turn_off
            reading = switch(*channels)
            print(f"Channel {args.channel} is {'on' if reading.channel(args.channel).relay_on else 'off'}.")
            if args.back_to_timetable:
                relay.set_mode(RelayMode.TIMETABLE, *channels)
                print(f"Channel {args.channel} follows its timetable again.")
    except IonLanError as error:
        print(f"Error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
