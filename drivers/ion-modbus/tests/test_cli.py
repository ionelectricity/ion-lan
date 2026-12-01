"""The command line, as a user runs it: python -m ion_modbus."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from helpers import Simulator
from pymodbus.client import ModbusTcpClient
from test_config import EXAMPLE
from test_relay import free_port

from ion_modbus import registers

Simulate = Callable[..., Simulator]


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "ion_modbus", *args], capture_output=True, text=True, timeout=30)


def test_map_and_check() -> None:
    result = run("--map")
    assert result.returncode == 0 and result.stdout == registers.markdown()
    result = run("--check", str(EXAMPLE))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Modbus TCP on 127.0.0.1:5020, writes off; relays read every 3 s, HANblues every 10 s.",
        "Unit 1: [relay kitchen], the relay at 192.168.1.50 (https auto).",
        "Unit 10: [hanblue 1], the HANblue at 192.168.1.60.",
    ]


def test_bad_arguments_and_configurations(tmp_path: Path) -> None:
    assert run().returncode == 2  # no configuration file
    config = tmp_path / "ion-modbus.ini"
    config.write_text("[relay 1]\nunit = 1\naddress = 192.0.2.1\n[relay 2]\nunit = 1\naddress = 192.0.2.2\n")
    result = run(str(config))
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr == f"ion-modbus: {config}, [relay 2]: unit 1 is already the unit of [relay 1].\n"
    config.write_text("[relay 1]\nunit = 1\naddress = 192.0.2.1\npasscode = 87654321\n")
    result = run("--check", str(config))
    assert "passcode set" in result.stdout and "87654321" not in result.stdout


def test_the_server_runs_until_it_is_stopped(simulate: Simulate, tmp_path: Path) -> None:
    sim = simulate("relay")
    port = free_port()
    config = tmp_path / "ion-modbus.ini"
    config.write_text(
        f"[server]\nport = {port}\nwrites = on\n\n[relay 1]\nunit = 1\naddress = 127.0.0.1\nport = {sim.port}\n"
        "https = off\n"
    )
    server = subprocess.Popen([sys.executable, "-m", "ion_modbus", str(config)], stderr=subprocess.PIPE, text=True)
    try:
        client = ModbusTcpClient("127.0.0.1", port=port, timeout=2, retries=0)
        deadline = time.monotonic() + 15
        while not (client.connect() and _reachable(client)):  # the first reading comes at once
            assert time.monotonic() < deadline and server.poll() is None
            time.sleep(0.1)
        serial = client.read_input_registers(2, count=16, device_id=1).registers
        assert client.convert_from_registers(serial, client.DATATYPE.STRING) == "SIM00001"
        assert client.write_coil(100, True, device_id=1).exception_code == 0x04  # on its schedule
        client.close()
    finally:
        server.terminate()  # SIGTERM: a clean stop
        _, errors = server.communicate(timeout=10)
    assert server.returncode == 0, errors
    assert f"Listening for Modbus TCP on 127.0.0.1:{port}, writes on, for unit 1 (relay 127.0.0.1)." in errors
    assert "refused a write to coil 100: group 1 is in schedule, which takes no switch command" in errors
    assert errors.rstrip().endswith("Stopping.")


def _reachable(client: ModbusTcpClient) -> bool:
    answer = client.read_discrete_inputs(0, count=1, device_id=1)
    return not answer.isError() and bool(answer.bits[0])


def test_a_certificate_that_cannot_be_loaded(tmp_path: Path) -> None:
    (tmp_path / "ca.pem").write_text("not a certificate\n")
    config = tmp_path / "ion-modbus.ini"
    config.write_text(f"[server]\nport = {free_port()}\n\n[relay 1]\nunit = 1\naddress = 192.0.2.1\nca_cert = ca.pem\n")
    for result in (run("--check", str(config)), run(str(config))):  # found by --check, before the server starts
        assert result.returncode == 2 and result.stderr.startswith("ion-modbus: [relay 1]: Can't load the CA "), (
            result.stderr
        )
        assert "Traceback" not in result.stderr


def test_a_port_that_is_taken(tmp_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        config = tmp_path / "ion-modbus.ini"
        config.write_text(f"[server]\nport = {port}\n\n[hanblue 1]\nunit = 1\naddress = 192.0.2.1\n")
        result = run(str(config))
    assert result.returncode == 1
    assert f"ion-modbus: Can't listen on 127.0.0.1:{port}: another program listens on that port already" in (
        result.stderr
    )
