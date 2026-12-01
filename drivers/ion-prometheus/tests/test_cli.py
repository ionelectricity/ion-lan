"""The command line: ion-prometheus CONFIG and python -m ion_prometheus CONFIG, in processes of their own."""

from __future__ import annotations

import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from conftest import DRIVER, FROZEN, Scrape, free_port


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "ion_prometheus", *args], capture_output=True, text=True, timeout=30)


def test_check_a_configuration() -> None:
    done = run("--check", str(DRIVER / "config.example.ini"))
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout.endswith("config.example.ini: OK, 1 relay and 1 HANblue.\n")


def test_a_configuration_that_cant_be_used(tmp_path: Path) -> None:
    (tmp_path / "config.ini").write_text("[relay 1]\nname = kitchen\naddress = 192.168.1.50\nhttps = sometimes\n")
    done = run(str(tmp_path / "config.ini"))
    assert done.returncode == 2
    assert done.stderr == "ion-prometheus: [relay 1]: https must be auto, on or off, not 'sometimes'.\n"


def test_a_port_that_is_taken(tmp_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        (tmp_path / "config.ini").write_text(
            f"[exporter]\nport = {port}\n[relay 1]\nname = kitchen\naddress = 127.0.0.1\n")
        done = run(str(tmp_path / "config.ini"))
    assert done.returncode == 1
    assert done.stderr.startswith(f"ion-prometheus: can't listen on 127.0.0.1:{port}: ")


def test_serve_until_stopped(simulate, tmp_path: Path) -> None:
    relay = simulate("relay", "--refresh", FROZEN)
    port = free_port()
    (tmp_path / "config.ini").write_text(f"""
[exporter]
port = {port}
relay_interval = 3

[relay 1]
name = kitchen
address = 127.0.0.1:{relay.port}
https = off
""")
    command = shutil.which("ion-prometheus", path=str(Path(sys.executable).parent)) or "ion-prometheus"
    process = subprocess.Popen([command, str(tmp_path / "config.ini")], stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2) as answer:
                    scrape = Scrape(answer.read().decode())
                if scrape.get("ion_relay_up", device="kitchen") == 1:
                    break
            except OSError:
                pass  # not listening yet
            assert time.monotonic() < deadline, "no reading within 10 s"
            time.sleep(0.1)
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0
    assert f"serving http://127.0.0.1:{port}/metrics for 1 relay and 0 HANblues" in stderr
    assert "relay kitchen (127.0.0.1:" in stderr and "stopped" in stderr
    assert "HTTP Request" not in stderr  # httpx's line for every request stays out of the log
