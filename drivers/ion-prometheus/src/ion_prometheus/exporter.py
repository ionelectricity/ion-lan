"""The exporter: a poller per device, the collector, the HTTP server, and the command line.

    ion-prometheus CONFIG [--check] [--log-level LEVEL]

The pollers run on an asyncio event loop. The HTTP server (prometheus_client's) answers
scrapes from threads of its own, with what the pollers last got.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import threading
from collections.abc import Sequence

import ion_lan
from prometheus_client import CollectorRegistry, GCCollector, PlatformCollector, ProcessCollector, start_http_server

from ._version import __version__
from .collector import IonCollector
from .config import Config, ConfigError, load_config
from .pollers import HANbluePoller, Poller, RelayPoller

__all__ = ["Exporter", "main"]

log = logging.getLogger("ion_prometheus")


class Exporter:
    """The pollers of the configuration's devices, their collector and the HTTP server.

    ::

        exporter = Exporter(config)   # ConfigError for a device whose client can't be made
        exporter.listen()             # OSError when the port can't be had
        asyncio.run(exporter.run())   # until exporter.stop(), from any thread
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.relays = [RelayPoller(relay, config.relay_interval) for relay in config.relays]
        self.hanblues = [HANbluePoller(hanblue, config.hanblue_interval) for hanblue in config.hanblues]
        self.registry = CollectorRegistry()
        self.registry.register(IonCollector(self.relays, self.hanblues))
        ProcessCollector(registry=self.registry)  # process_*: the exporter's own CPU, memory and files
        PlatformCollector(registry=self.registry)  # python_info
        GCCollector(registry=self.registry)  # python_gc_*
        self.started = threading.Event()  # set once run() polls
        self._server = None
        self._server_thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopping: asyncio.Event | None = None
        self._stop_requested = threading.Event()  # for a stop() that comes before run() is ready for it

    @property
    def pollers(self) -> Sequence[Poller]:
        return [*self.relays, *self.hanblues]

    @property
    def port(self) -> int | None:
        """The port the HTTP server listens on, once listen() has started it."""
        return None if self._server is None else int(self._server.server_port)

    def listen(self) -> None:
        """Start serving the metrics, from a thread of the HTTP server's own."""
        if self._server is None:
            self._server, self._server_thread = start_http_server(
                self.config.port, addr=self.config.listen_address, registry=self.registry
            )

    async def run(self) -> None:
        """Poll every device until stop() is called, serving the metrics meanwhile."""
        self._stopping = stopping = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        if self._stop_requested.is_set():
            stopping.set()
        self.listen()
        tasks = [asyncio.create_task(poller.run(), name=poller.label) for poller in self.pollers]
        self.started.set()
        try:
            await stopping.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for poller in self.pollers:
                try:
                    await poller.close()
                except Exception as exc:  # a connection that broke while closing: nothing left to do
                    log.debug("%s: closing the connection failed: %s", poller.label, exc)
            self._close_server()

    def stop(self) -> None:
        """Make run() return. Safe to call from any thread, and more than once."""
        self._stop_requested.set()
        loop, stopping = self._loop, self._stopping
        if loop is not None and stopping is not None:
            try:
                loop.call_soon_threadsafe(stopping.set)
            except RuntimeError:  # the loop is closed: run() has returned already
                pass

    def _close_server(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if self._server_thread is not None:
            self._server_thread.join(timeout=5)
            self._server_thread = None


async def _serve(exporter: Exporter) -> None:
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, exporter.stop)
        except (NotImplementedError, RuntimeError):  # Windows: Ctrl+C raises KeyboardInterrupt instead
            pass
    await exporter.run()


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def main(argv: Sequence[str] | None = None) -> int:
    """The command line. Exit codes: 0 when stopped by a signal (or --check passed), 1 when the
    port can't be had, 2 for a configuration that can't be used or wrong arguments."""
    parser = argparse.ArgumentParser(
        prog="ion-prometheus",
        description="Prometheus exporter for iON Smart Relays and HANblue meter readers on the local network.",
    )
    parser.add_argument("config", help="the configuration file (see config.example.ini)")
    parser.add_argument("--check", action="store_true", help="check the configuration file, then exit")
    parser.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"],
                        help="what to log (default: info)")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__} (ion-lan {ion_lan.__version__})")
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    # httpx logs every request at info level, and httpcore every step of it at debug level: too much
    # for a service that polls every few seconds. --log-level debug shows the requests.
    logging.getLogger("httpx").setLevel(logging.DEBUG if args.log_level == "debug" else logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    try:
        config = load_config(args.config)
        exporter = Exporter(config)  # makes the devices' clients, which load their certificate files
    except ConfigError as exc:
        print(f"ion-prometheus: {exc}", file=sys.stderr)
        return 2
    devices = (f"{_plural(len(config.relays), 'relay', 'relays')} and "
               f"{_plural(len(config.hanblues), 'HANblue', 'HANblues')}")
    if args.check:
        print(f"{args.config}: OK, {devices}.")
        return 0

    try:
        exporter.listen()
    except OSError as exc:
        where = f"{config.listen_address}:{config.port}"
        print(f"ion-prometheus: can't listen on {where}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    host = f"[{config.listen_address}]" if ":" in config.listen_address else config.listen_address
    log.info("ion-prometheus %s (ion-lan %s): serving http://%s:%d/metrics for %s; polling relays every %g s "
             "and HANblues every %g s", __version__, ion_lan.__version__, host, exporter.port, devices,
             config.relay_interval, config.hanblue_interval)
    try:
        asyncio.run(_serve(exporter))
    except KeyboardInterrupt:
        pass
    log.info("stopped")
    return 0
