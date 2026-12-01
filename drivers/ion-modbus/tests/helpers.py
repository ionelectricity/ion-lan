"""Test helpers: ion-lan's simulator in a process of its own, and the driver with a Modbus client.

The simulator is ion-lan's simulator/ion_sim.py: ION_LAN_SIMULATOR names it, else the tests look
for it in the ion-lan repository this folder sits in (drivers/ion-modbus). Tests that need it are
skipped without it.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import math
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

import pytest
from ion_lan import AsyncSmartRelay
from pymodbus.client import AsyncModbusTcpClient

from ion_modbus.config import Config, DeviceSettings, HANblueSettings, RelaySettings, ServerSettings
from ion_modbus.server import Service, relay_client

HERE = Path(__file__).resolve().parent
SIMULATOR = Path(os.environ.get("ION_LAN_SIMULATOR") or HERE.parents[2] / "simulator" / "ion_sim.py")
INTERVAL = 0.2  # seconds between readings in the tests (at least 3 and 10 in a configuration file)
GAP = 0.3  # ion-lan's pause after a mode change, 3 s on a real relay


class Simulator:
    """ion_sim.py in a process of its own, as another program would run it."""

    def __init__(self, device: str, *options: str) -> None:
        if not SIMULATOR.is_file():
            pytest.skip(f"needs ion-lan's simulator: set ION_LAN_SIMULATOR (not found at {SIMULATOR})")
        command = [sys.executable, str(SIMULATOR), device, *options]
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        assert self.process.stdout is not None
        line = self.process.stdout.readline()  # {"ready": true, "port": ...} once it listens
        if not line:
            self.process.wait(5)
            raise RuntimeError(f"the simulator didn't start: {' '.join(command)}")
        self.port: int = json.loads(line)["port"]

    def _call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data, method=method)
        with urllib.request.urlopen(request, timeout=5) as answer:
            return json.loads(answer.read())

    def send(self, method: str, path: str, body: Dict[str, Any]) -> Any:
        """A request to the device from another app, not through the driver."""
        return self._call(method, path, body)

    def control(self, actions: Dict[str, Any]) -> Any:
        """POST /__sim/control: change the simulated device."""
        return self._call("POST", "/__sim/control", actions)

    def state(self) -> Dict[str, Any]:
        """GET /__sim/state: groups, relays, modes, and the commands the device received."""
        return self._call("GET", "/__sim/state")

    def commands(self) -> List[Any]:
        return [(c["path"], c["body"]) for c in self.state()["commands"]]

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        if self.process.stdout is not None:
            self.process.stdout.close()


def relay(simulator: Simulator, unit: int = 1, **options: Any) -> RelaySettings:
    return RelaySettings(f"relay {unit}", unit, "127.0.0.1", port=simulator.port, https=False, **options)


def hanblue(simulator: Simulator, unit: int = 10) -> HANblueSettings:
    return HANblueSettings(f"hanblue {unit}", unit, "127.0.0.1", port=simulator.port)


def fast_relay_client(settings: RelaySettings) -> AsyncSmartRelay:
    """An ion-lan client that waits less than on a real relay (private settings, as ion-lan's tests set them)."""
    client = relay_client(settings)
    client._confirm_interval, client._mode_change_gap = 0.05, GAP
    client._transport._not_ready_delay = client._transport._busy_delay = 0.02
    return client


class Driver:
    """The running driver and a Modbus client connected to it."""

    def __init__(self, service: Service, client: AsyncModbusTcpClient) -> None:
        self.service, self.client = service, client

    @property
    def port(self) -> int:
        return self.service.port

    async def registers(self, unit: int, address: int, count: int = 1, holding: bool = False) -> List[int]:
        read = self.client.read_holding_registers if holding else self.client.read_input_registers
        answer = await read(address, count=count, device_id=unit)
        assert not answer.isError(), answer
        return list(answer.registers)

    async def bits(self, unit: int, address: int, count: int = 1, coils: bool = False) -> List[bool]:
        read = self.client.read_coils if coils else self.client.read_discrete_inputs
        answer = await read(address, count=count, device_id=unit)
        assert not answer.isError(), answer
        return list(answer.bits[:count])

    async def float32(self, unit: int, address: int) -> float:
        words = await self.registers(unit, address, 2)
        return float(self.client.convert_from_registers(words, self.client.DATATYPE.FLOAT32))  # type: ignore

    async def float64(self, unit: int, address: int) -> float:
        words = await self.registers(unit, address, 4)
        return float(self.client.convert_from_registers(words, self.client.DATATYPE.FLOAT64))  # type: ignore

    async def text(self, unit: int, address: int, count: int = 16) -> str:
        words = await self.registers(unit, address, count)
        return str(self.client.convert_from_registers(words, self.client.DATATYPE.STRING))

    async def write_coil(self, unit: int, address: int, value: bool) -> Optional[int]:
        """None when the write was taken, else the exception code."""
        answer = await self.client.write_coil(address, value, device_id=unit)
        return answer.exception_code if answer.isError() else None

    async def write_register(self, unit: int, address: int, value: int) -> Optional[int]:
        answer = await self.client.write_register(address, value, device_id=unit)
        return answer.exception_code if answer.isError() else None

    async def until(self, check: Callable[[], Any], timeout: float = 8.0) -> Any:
        """Wait until `check` (a function, or one that gives an awaitable) gives something true, and return it."""
        deadline = time.monotonic() + timeout
        while True:
            result = check()
            if inspect.isawaitable(result):
                result = await result
            if result:
                return result
            if time.monotonic() > deadline:
                raise AssertionError(f"still {result!r} after {timeout} s")
            await asyncio.sleep(0.05)

    async def bit(self, unit: int, address: int, coil: bool = False) -> bool:
        return (await self.bits(unit, address, coils=coil))[0]

    async def no_bit(self, unit: int, address: int) -> bool:
        return not await self.bit(unit, address)

    async def reachable(self, unit: int) -> None:
        await self.until(lambda: self.bit(unit, 0))

    async def result(self, unit: int, group: int) -> int:
        return (await self.registers(unit, 100 + 10 * (group - 1) + 4))[0]

    async def finished(self, unit: int, group: int) -> int:
        """Wait until the group's latest command has finished, and give its result."""
        return await self.until(lambda: self._finished(unit, group))

    async def _finished(self, unit: int, group: int) -> int:
        result = await self.result(unit, group)
        return 0 if result in (0, 1) else result


@contextlib.asynccontextmanager
async def serve(*devices: DeviceSettings, writes: bool = True, wait: bool = True) -> AsyncIterator[Driver]:
    """Run the driver on a free port, with readings every 0.2 s, and connect a Modbus client to it.
    With `wait`, every device is reachable first."""
    settings = ServerSettings(port=0, writes=writes, relay_interval=INTERVAL, hanblue_interval=INTERVAL)
    service = Service(Config(settings, devices), relay_client=fast_relay_client)
    await service.start()
    client = AsyncModbusTcpClient("127.0.0.1", port=service.port, timeout=3, retries=0)
    try:
        assert await client.connect()
        driver = Driver(service, client)
        if wait:
            for device in devices:
                await driver.reachable(device.unit)
        yield driver
    finally:
        client.close()
        await service.stop()


def is_nan(value: float) -> bool:
    return math.isnan(value)
