"""Print each new reading of the meter a HANblue is plugged into.

    python3 watch_hanblue.py 192.168.1.60
    python3 watch_hanblue.py 192.168.1.60 --count 1

Stop it with Ctrl+C.
"""

from __future__ import annotations

import argparse
from typing import List, Optional

from ion_lan import HANblue, IonLanError, MeterReading


def kwh(wh: Optional[float]) -> str:
    return "?" if wh is None else f"{wh / 1000:.3f} kWh"


def describe(reading: MeterReading) -> str:
    when = "?" if reading.time is None else f"{reading.time:%Y-%m-%d %H:%M:%S}"
    power = "?" if reading.active_power is None else f"{reading.active_power:.0f} W"
    phases = "  ".join(
        f"L{p.phase} {p.voltage:.1f} V" for p in reading.phases if p.voltage is not None
    )
    energy = f"imported {kwh(reading.energy_imported)}  exported {kwh(reading.energy_exported)}"
    return f"{when}  {power}  {energy}  {phases}"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the HANblue's IP address, optionally with :port")
    parser.add_argument("--count", type=int, help="stop after this many readings")
    args = parser.parse_args(argv)

    shown = 0
    try:
        with HANblue(args.address) as hanblue:
            interval = hanblue.info().read_interval or 60.0
            print(f"The HANblue reads the meter every {interval:g} s.", flush=True)
            for reading in hanblue.watch(max(interval, 10.0)):
                print(describe(reading), flush=True)
                shown += 1
                if args.count is not None and shown >= args.count:
                    break
    except IonLanError as error:
        print(f"Error: {error}")
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
