"""The command line: ``ion-modbus CONFIG``, or ``python -m ion_modbus CONFIG``.

Exit codes: 0 after a clean stop (Ctrl+C or SIGTERM), 1 when the server can't start,
2 for a configuration or arguments that can't be used.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from typing import List, Optional

from . import registers
from ._version import __version__
from .config import Config, ConfigError, RelaySettings, load
from .server import Service, StartError, check_clients

log = logging.getLogger("ion_modbus")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ion-modbus",
        description="Modbus TCP server for iON Smart Relays and HANblue meter readers on the local network.",
    )
    parser.add_argument("config", nargs="?", metavar="CONFIG", help="the configuration file: see config.example.ini")
    parser.add_argument("--check", action="store_true", help="check the configuration, say what it sets up, and exit")
    parser.add_argument("--map", action="store_true", help="print the register map, in Markdown, and exit")
    parser.add_argument(
        "--log-level", default="info", choices=["debug", "info", "warning", "error"], help="info by default"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    if args.map:
        sys.stdout.write(registers.markdown())
        return 0
    if args.config is None:
        parser.error("give the configuration file: ion-modbus CONFIG (config.example.ini shows one)")
    try:
        config = load(args.config)
        if args.check:
            check_clients(config)  # certificates and addresses, as ion-lan takes them
    except ConfigError as exc:
        print(f"ion-modbus: {exc}", file=sys.stderr)
        return 2
    if args.check:
        print(summary(config))
        return 0
    _set_up_logging(args.log_level)
    try:
        asyncio.run(_serve(config))
    except ConfigError as exc:
        print(f"ion-modbus: {exc}", file=sys.stderr)
        return 2
    except StartError as exc:
        print(f"ion-modbus: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # where signal handlers can't be set (Windows)
        pass
    return 0


def summary(config: Config) -> str:
    """What a configuration sets up, without its passcodes."""
    server = config.server
    lines = [
        f"Modbus TCP on {server.bind}:{server.port}, writes {'on' if server.writes else 'off'}; relays read every "
        f"{server.relay_interval:g} s, HANblues every {server.hanblue_interval:g} s."
    ]
    for device in sorted(config.devices, key=lambda d: d.unit):
        port = f":{device.port}" if device.port else ""
        if isinstance(device, RelaySettings):
            https = {None: "auto", True: "on", False: "off"}[device.https]
            extras = [f"https {https}"]
            extras += ["passcode set"] if device.passcode else []
            extras += ["CA certificate"] if device.ca_cert else []
            extras += ["client certificate"] if device.client_cert else []
            extras += ["certificate not checked"] if not device.verify else []
            lines.append(f"Unit {device.unit}: [{device.section}], the relay at {device.address}{port} "
                         f"({', '.join(extras)}).")
        else:
            lines.append(f"Unit {device.unit}: [{device.section}], the HANblue at {device.address}{port}.")
    return "\n".join(lines)


def _set_up_logging(level: str) -> None:
    logging.basicConfig(level=level.upper(), format="%(asctime)s %(levelname)s %(message)s")
    # pymodbus tells of every connection, and httpx of every request to a device, at info level.
    for name in ("pymodbus", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.DEBUG if level == "debug" else logging.WARNING)


async def _serve(config: Config) -> None:
    service = Service(config)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except (NotImplementedError, RuntimeError):  # not on this platform: Ctrl+C raises KeyboardInterrupt
            pass
    try:
        await service.start()
        await stop.wait()
        log.info("Stopping.")
    finally:
        await service.stop()
