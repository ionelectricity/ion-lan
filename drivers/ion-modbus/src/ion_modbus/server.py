"""The Modbus TCP server: pymodbus answers the protocol, the units the values.

pymodbus 3.16 keeps its own copy of every register in its datastores (SimDevice and
the deprecated ModbusDeviceContext), filled by the application. This server has no
copy to keep in step: Datastore hands each request to the unit it is for, which
answers from the device's latest reading, or checks and queues a write.
"""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import logging
import socket
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Union

from ion_lan import AsyncHANblue, AsyncSmartRelay, IonLanError
from pymodbus.datastore import ModbusServerContext
from pymodbus.pdu.device import ModbusDeviceIdentification
from pymodbus.server import ModbusTcpServer

from . import registers as reg
from ._version import __version__
from .config import Config, ConfigError, HANblueSettings, RelaySettings
from .units import HANblueUnit, RelayUnit, Unit

log = logging.getLogger("ion_modbus")

# Function codes and the table each one reads or writes. The rest answer ILLEGAL FUNCTION.
_TABLES = {
    1: reg.COILS,
    5: reg.COILS,
    15: reg.COILS,
    2: reg.DISCRETE_INPUTS,
    4: reg.INPUT_REGISTERS,
    3: reg.HOLDING_REGISTERS,
    6: reg.HOLDING_REGISTERS,
    16: reg.HOLDING_REGISTERS,
    22: reg.HOLDING_REGISTERS,  # mask write register: a read, then a write
    23: reg.HOLDING_REGISTERS,  # read/write multiple registers: a write, then a read
}
_ECHOED = (5, 6)  # pymodbus reads the value back for the answer to a single write


class StartError(Exception):
    """The server can't start, for example because its port is taken."""


class Datastore(ModbusServerContext):
    """What pymodbus asks for values: each request goes to its unit."""

    def __init__(self, units: Mapping[int, Unit]) -> None:
        # ModbusServerContext.__init__() isn't called: it would put pymodbus's own register copy in front
        # of the units. The server keeps a context whose `old_simulator` is set as it is, and calls only
        # its async_getValues(), async_setValues() and device_ids().
        self.units = dict(units)
        self.simdevices: List[Any] = []
        self.old_simulator = True
        self._echo: Dict[Any, List[Any]] = {}

    def device_ids(self) -> List[int]:
        return list(self.units)

    async def async_getValues(  # noqa: N802 (pymodbus's name)
        self, device_id: int, func_code: int, address: int, count: int = 1
    ) -> Union[List[int], List[bool], int]:
        unit = self.units.get(device_id)
        if unit is None:
            return reg.NO_SUCH_UNIT
        table = _TABLES.get(func_code)
        if table is None:
            return reg.ILLEGAL_FUNCTION
        echoed = self._echo.pop((device_id, func_code, address), None) if func_code in _ECHOED else None
        if echoed is not None:
            return echoed  # the answer to a single write repeats what was written, as Modbus wants
        try:
            return unit.read(table, address, count)
        except Exception:  # never let a request take the server down
            log.exception("%s: answering a read of %s %d failed.", unit.name, table, address)
            return reg.REFUSED

    async def async_setValues(  # noqa: N802 (pymodbus's name)
        self, device_id: int, func_code: int, address: int, values: Sequence[Any]
    ) -> Optional[int]:
        unit = self.units.get(device_id)
        if unit is None:
            return reg.NO_SUCH_UNIT
        table = _TABLES.get(func_code)
        if table is None:
            return reg.ILLEGAL_FUNCTION
        values = list(values)
        try:
            refused = unit.write(table, address, values)
        except Exception:
            log.exception("%s: handling a write to %s %d failed.", unit.name, table, address)
            return reg.REFUSED
        if refused is None and func_code in _ECHOED:
            self._echo[(device_id, func_code, address)] = values
        return refused


def relay_client(settings: RelaySettings) -> AsyncSmartRelay:
    return AsyncSmartRelay(
        settings.address,
        port=settings.port,
        https=settings.https,
        passcode=settings.passcode,
        ca_cert=settings.ca_cert,
        verify=settings.verify,
        client_cert=settings.client_cert,
        client_key=settings.client_key,
    )


def hanblue_client(settings: HANblueSettings) -> AsyncHANblue:
    return AsyncHANblue(settings.address, port=settings.port)


def make_client(
    device: Union[RelaySettings, HANblueSettings],
    relay: Callable[[RelaySettings], AsyncSmartRelay] = relay_client,
    hanblue: Callable[[HANblueSettings], AsyncHANblue] = hanblue_client,
) -> Union[AsyncSmartRelay, AsyncHANblue]:
    """The ion-lan client of a device. It connects on its first request. ConfigError for an address, a port or
    a certificate that ion-lan refuses."""
    try:
        return relay(device) if isinstance(device, RelaySettings) else hanblue(device)
    except (IonLanError, ValueError, TypeError, OSError) as exc:  # TLSError for a certificate it can't load
        raise ConfigError(f"[{device.section}]: {exc}") from None


def check_clients(config: Config) -> None:
    """Make each device's client, as the server would, without contacting the devices: ConfigError if one can't
    be made."""
    for device in config.devices:
        make_client(device)


class Service:
    """The server and the units of a configuration.

    ::

        service = Service(config)
        await service.start()
        ...
        await service.stop()

    `relay_client` and `hanblue_client` make the ion-lan clients; tests pass their own.
    """

    def __init__(
        self,
        config: Config,
        *,
        relay_client: Callable[[RelaySettings], AsyncSmartRelay] = relay_client,
        hanblue_client: Callable[[HANblueSettings], AsyncHANblue] = hanblue_client,
    ) -> None:
        self.config = config
        self._relay_client = relay_client
        self._hanblue_client = hanblue_client
        self.units: Dict[int, Unit] = {}
        self._server: Optional[ModbusTcpServer] = None
        self._tasks: List["asyncio.Task[None]"] = []

    @property
    def port(self) -> int:
        """The port the server listens on."""
        if self._server is None or self._server.transport is None:
            raise RuntimeError("The server isn't running.")
        return int(self._server.transport.sockets[0].getsockname()[1])  # type: ignore[union-attr]

    async def start(self) -> None:
        """Make the units, listen, and start polling. StartError or ConfigError when that can't be done."""
        settings = self.config.server
        for device in self.config.devices:
            self.units[device.unit] = self._unit(device)
        _check_listen(settings.bind, settings.port)
        identity = ModbusDeviceIdentification(
            info_name={"ProductCode": "ion-modbus", "ProductName": "ion-modbus", "MajorMinorRevision": __version__}
        )
        self._server = ModbusTcpServer(Datastore(self.units), address=(settings.bind, settings.port), identity=identity)
        try:
            await self._server.serve_forever(background=True)
        except RuntimeError as exc:
            raise StartError(f"Can't listen on {_endpoint(settings.bind, settings.port)}: {exc}") from None
        for unit in self.units.values():
            self._tasks.append(asyncio.create_task(self._supervise(unit), name=f"ion-modbus unit {unit.unit}"))
        log.info(
            "Listening for Modbus TCP on %s, writes %s, for %s.",
            _endpoint(settings.bind, self.port),
            "on" if settings.writes else "off",
            ", ".join(f"unit {u.unit} ({u.title} {u.settings.address})" for u in self.units.values()),
        )
        if settings.writes and not ipaddress.ip_address(settings.bind).is_loopback:
            log.warning(
                "Writes are on and the server listens on %s. Modbus TCP has no authentication: anyone who can "
                "reach this port can switch the relays. Allow only trusted machines to reach it.",
                _endpoint(settings.bind, self.port),
            )

    def _unit(self, device: Union[RelaySettings, HANblueSettings]) -> Unit:
        settings = self.config.server
        client = make_client(device, self._relay_client, self._hanblue_client)
        if isinstance(device, RelaySettings):
            return RelayUnit(device, client, settings.relay_interval, settings.writes)  # type: ignore[arg-type]
        return HANblueUnit(device, client, settings.hanblue_interval, settings.writes)  # type: ignore[arg-type]

    async def _supervise(self, unit: Unit) -> None:
        """Run a unit's loop, and start it again should it ever stop on an error, so that the unit never
        serves a reading that is no longer being kept up to date."""
        while True:
            try:
                await unit.run()
            except Exception:
                log.exception(
                    "%s: its loop stopped. It serves no values, and starts again in %g s.", unit.name, unit.interval
                )
                unit.lost()
                await asyncio.sleep(unit.interval)

    async def stop(self) -> None:
        """Stop listening, then stop polling and close the connections to the devices. Commands still
        waiting are dropped, and logged."""
        if self._server is not None:
            await self._server.shutdown()
            self._server = None
        unfinished = {unit: unit.dropped() for unit in self.units.values()}
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for unit in self.units.values():
            if unfinished[unit]:
                log.warning(
                    "%s: stopped with these commands waiting or under way: %s.",
                    unit.name, "; ".join(str(c) for c in unfinished[unit]),
                )
            try:
                await unit.aclose()
            except Exception as exc:  # closing can't fix anything any more
                log.debug("%s: closing the connection failed: %s", unit.name, exc)


def _endpoint(bind: str, port: int) -> str:
    return f"[{bind}]:{port}" if ":" in bind else f"{bind}:{port}"


def _check_listen(bind: str, port: int) -> None:
    """Try the address and port first, for an error message that says what to change. pymodbus only
    says that it couldn't listen."""
    family = socket.AF_INET6 if ":" in bind else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as pymodbus does
        try:
            probe.bind((bind, port))
        except PermissionError:
            raise StartError(
                f"Can't listen on {_endpoint(bind, port)}: permission denied. Ports below 1024, Modbus's own 502 "
                "among them, need root or the CAP_NET_BIND_SERVICE capability; port 5020, the default, doesn't."
            ) from None
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                why = "another program listens on that port already. Stop it, or choose another port"
            elif exc.errno == errno.EADDRNOTAVAIL:
                why = f"{bind} isn't an address of this computer. Use 127.0.0.1, 0.0.0.0 or one of its addresses"
            else:
                why = exc.strerror or str(exc)
            raise StartError(f"Can't listen on {_endpoint(bind, port)}: {why}.") from None
