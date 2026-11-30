"""A small command line for the clients: python -m ion_lan COMMAND ADDRESS ...

    python -m ion_lan info 192.168.1.50
    python -m ion_lan read 192.168.1.50 --json
    python -m ion_lan watch 192.168.1.50 --interval 5
    python -m ion_lan mode 192.168.1.50 manual_override 2
    python -m ion_lan switch 192.168.1.50 on 2
    python -m ion_lan read 192.168.1.60 --hanblue

Exit status: 0 when it worked, 1 when the device or the library refused, 2 for wrong arguments.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from typing import Any, List, Optional, TextIO, Union

from .errors import IonLanError
from .models import MeterReading, RelayGroup, RelayMode, RelayReading
from .sync import HANblue, SmartRelay

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ion_lan", description="Read and switch iON devices on the local network."
    )
    connection = argparse.ArgumentParser(add_help=False)
    connection.add_argument("address", help="the device's IP address, optionally with :port or a scheme")
    connection.add_argument("--passcode", help="the relay's 8-digit passcode, if it requires one")
    scheme = connection.add_mutually_exclusive_group()
    scheme.add_argument("--https", dest="https", action="store_const", const=True, help="use HTTPS only")
    scheme.add_argument("--http", dest="https", action="store_const", const=False, help="use plain HTTP only")
    connection.add_argument("--ca-cert", help="the CA that signed the relay's HTTPS certificate (PEM file)")
    connection.add_argument("--client-cert", help="a client certificate, for a relay that asks for one (PEM)")
    connection.add_argument("--client-key", help="the client certificate's key, if not in the same file")
    connection.add_argument("--insecure", action="store_true", help="don't check the HTTPS certificate")
    connection.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for each answer")
    connection.add_argument("--json", action="store_true", help="print JSON, one object per line")
    reading = argparse.ArgumentParser(add_help=False)
    reading.add_argument("--hanblue", action="store_true", help="the device is a HANblue, not a relay")

    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("info", parents=[connection, reading], help="what the device says about itself")
    commands.add_parser("read", parents=[connection, reading], help="one reading")
    watch = commands.add_parser("watch", parents=[connection, reading], help="readings as they come")
    watch.add_argument("--interval", type=float, help="seconds between checks (relay: 3 or more)")
    watch.add_argument("--count", type=int, help="stop after this many readings")
    switch = commands.add_parser("switch", parents=[connection], help="switch relay groups on or off")
    switch.add_argument("state", choices=["on", "off"])
    switch.add_argument("groups", nargs="*", type=int, metavar="GROUP", help="relay groups; none for all")
    mode = commands.add_parser("mode", parents=[connection], help="give relay groups a mode")
    mode.add_argument("mode", choices=[m.value for m in RelayMode.COMMANDABLE])
    mode.add_argument("groups", nargs="*", type=int, metavar="GROUP", help="relay groups; none for all")
    return parser


def _client(args: argparse.Namespace) -> Union[SmartRelay, HANblue]:
    if getattr(args, "hanblue", False):
        return HANblue(args.address, timeout=args.timeout)
    return SmartRelay(
        args.address,
        https=args.https,
        passcode=args.passcode,
        ca_cert=args.ca_cert,
        verify=not args.insecure,
        client_cert=args.client_cert,
        client_key=args.client_key,
        timeout=args.timeout,
    )


def _group_line(group: RelayGroup) -> str:
    channels = f"channel{'s' if len(group.channels) > 1 else ''} " + ", ".join(map(str, group.channels))
    mode = group.mode.value + (f" ({group.mode_cause})" if group.mode_cause else "")
    notes = ["locked"] if group.locked else []
    if group.pending is not None:
        notes.append(f"switching {'on' if group.pending else 'off'}")
    if group.mode_pending is not None:
        notes.append(f"to {group.mode_pending.value}")
    extra = f" [{', '.join(notes)}]" if notes else ""
    return f"Group {group.group}: {channels}, {'on' if group.on else 'off'}, {mode}{extra}"


def _show_relay(reading: RelayReading, out: TextIO) -> None:
    stale = " (stale)" if reading.stale else ""
    print(f"{reading.time:%Y-%m-%d %H:%M:%S} UTC{stale}  total {reading.active_power:.0f} W", file=out)
    for group in reading.groups:
        print("  " + _group_line(group), file=out)
    for c in reading.channels:
        print(
            f"  Channel {c.channel} (group {c.group}): {'on' if c.relay_on else 'off'}, {c.voltage:.1f} V, "
            f"{c.current:.2f} A, {c.active_power:.0f} W, {c.energy_imported / 1000:.1f} kWh imported",
            file=out,
        )


def _show_meter(reading: MeterReading, out: TextIO) -> None:
    time = f"{reading.time:%Y-%m-%d %H:%M:%S} UTC" if reading.time else "no meter clock"
    power = "?" if reading.active_power is None else f"{reading.active_power:.0f}"
    energy = "?" if reading.energy_imported is None else f"{reading.energy_imported / 1000:.1f}"
    print(f"{time}  {power} W, {energy} kWh imported", file=out)
    for phase in reading.phases:
        pairs = ((phase.voltage, "V"), (phase.current, "A"))
        values = [f"{v:.1f} {unit}" for v, unit in pairs if v is not None]
        print(f"  L{phase.phase}: {', '.join(values) or 'no values'}", file=out)


def _show(result: Any, args: argparse.Namespace, out: TextIO) -> None:
    if args.json:
        print(json.dumps(result.to_dict()), file=out)
    elif isinstance(result, RelayReading):
        _show_relay(result, out)
    elif isinstance(result, MeterReading):
        _show_meter(result, out)
    else:  # info
        for key, value in result.to_dict().items():
            shown = ", ".join(value) if isinstance(value, list) else value
            print(f"{key.replace('_', ' ')}: {shown}", file=out)


def _run(args: argparse.Namespace, out: TextIO) -> None:
    with _client(args) as client:
        if args.command == "info":
            _show(client.info(), args, out)
        elif args.command == "read":
            _show(client.read(), args, out)
        elif args.command == "watch":
            stream = client.watch() if args.interval is None else client.watch(args.interval)
            for reading in itertools.islice(stream, args.count):
                _show(reading, args, out)
                out.flush()
        else:
            relay = client
            assert isinstance(relay, SmartRelay)
            if args.command == "mode":
                _show(relay.set_mode(args.mode, *args.groups), args, out)
            else:
                switch = relay.turn_on if args.state == "on" else relay.turn_off
                _show(switch(*args.groups), args, out)


def main(argv: Optional[List[str]] = None, out: Optional[TextIO] = None) -> int:
    """Run the command line; returns the exit status."""
    out = out or sys.stdout
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # --help, or wrong arguments
        return int(exc.code or 0)
    if getattr(args, "count", None) is not None and args.count < 1:
        print("--count must be 1 or more.", file=sys.stderr)
        return 2
    try:
        _run(args, out)
    except (IonLanError, ValueError) as error:  # ValueError: an interval or a group number refused
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
