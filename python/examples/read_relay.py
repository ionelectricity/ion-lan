"""Print an iON Smart Relay's details, its relay groups and a table of its four channels.

    python3 read_relay.py 192.168.1.50
    python3 read_relay.py 192.168.1.50 --passcode 01234567
"""

from __future__ import annotations

import argparse
from typing import List, Optional

from ion_lan import IonLanError, SmartRelay


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the relay's IP address, optionally with :port")
    parser.add_argument("--passcode", help="the relay's 8-digit passcode, if it requires one")
    args = parser.parse_args(argv)

    try:
        with SmartRelay(args.address, passcode=args.passcode) as relay:
            info = relay.info()
            reading = relay.read()
    except IonLanError as error:
        print(f"Error: {error}")
        return 1

    details = f"firmware {info.firmware_version or '?'}, measuring chip {info.controller_version or '?'}"
    print(f"Relay {info.serial_number} ({details}) at {relay.url}")
    print(f"Measured at {reading.time:%Y-%m-%d %H:%M:%S} UTC{' (stale)' if reading.stale else ''}\n")
    for g in reading.groups:
        mode = g.mode.value + (f" ({g.mode_cause})" if g.mode_cause else "")
        notes = ["locked"] if g.locked else []
        if g.mode_pending:
            notes.append(f"to {g.mode_pending.value}")
        extra = f" [{', '.join(notes)}]" if notes else ""
        channels = f"channel{'s' if len(g.channels) > 1 else ''} " + ", ".join(str(c) for c in g.channels)
        print(f"Group {g.group}: {channels}, {'on' if g.on else 'off'}, {mode}{extra}")
    print("\nChannel  Group  Relay  Voltage   Current     Power    Imported")
    for c in reading.channels:
        state = "on" if c.relay_on else "off"
        print(
            f"{c.channel:>7}  {c.group:>5}  {state:<5} {c.voltage:7.1f} V {c.current:7.2f} A "
            f"{c.active_power:7.0f} W {c.energy_imported / 1000:8.1f} kWh"
        )
    print(f"\nTotal: {reading.active_power:.0f} W")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
