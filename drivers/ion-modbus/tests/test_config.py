"""The configuration file: what it sets, and errors that name the section and what to change."""

from __future__ import annotations

from pathlib import Path

import pytest

from ion_modbus.config import ConfigError, HANblueSettings, RelaySettings, ServerSettings, load, parse

EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.ini"


def test_the_example() -> None:
    config = load(EXAMPLE)
    assert config.server == ServerSettings("127.0.0.1", 5020, False, 3.0, 10.0)
    assert config.devices == (
        RelaySettings("relay kitchen", 1, "192.168.1.50"),
        HANblueSettings("hanblue 1", 10, "192.168.1.60"),
    )


def test_defaults_and_every_option(tmp_path: Path) -> None:
    (tmp_path / "ca.pem").write_text("not read here")
    (tmp_path / "client.pem").write_text("")
    config = parse(
        """
        [relay 1]
        unit = 1
        address = 192.168.1.50
        """.replace("        ", "")
    )
    assert config.server == ServerSettings()
    assert config.server.writes is False and config.server.bind == "127.0.0.1" and config.server.port == 5020
    text = """
    [server]
    bind = 0.0.0.0
    port = 1502
    writes = on
    relay_interval = 5   # inline comments are fine
    hanblue_interval = 60

    [Relay garage]
    unit = 7
    address = 192.168.1.51:8443
    https = on
    passcode = 01234567
    ca_cert = ca.pem
    client_cert = client.pem

    [hanblue meter]
    unit = 247
    address = meter.local
    port = 8080
    """.replace("    ", "")
    config = parse(text, base=tmp_path)
    assert config.server == ServerSettings("0.0.0.0", 1502, True, 5.0, 60.0)
    garage, meter = config.devices
    assert garage == RelaySettings(
        "Relay garage", 7, "192.168.1.51:8443", None, True, "01234567", str(tmp_path / "ca.pem"), True,
        str(tmp_path / "client.pem"), None,
    )
    assert "01234567" not in repr(garage)  # passcodes stay out of logs
    assert meter == HANblueSettings("hanblue meter", 247, "meter.local", 8080)


def error(text: str, **options: object) -> str:
    with pytest.raises(ConfigError) as raised:
        parse(text.replace("        ", ""), source="test.ini", **options)  # type: ignore[arg-type]
    return str(raised.value)


RELAY = "[relay 1]\nunit = 1\naddress = 192.0.2.1\n"


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "test.ini: there is no device"),
        ("[server]\nport = 5020\n", "there is no device"),
        ("[relay 1]\naddress = 192.0.2.1\n", "test.ini, [relay 1]: unit is missing"),
        ("[relay 1]\nunit = 0\naddress = x\n", "[relay 1]: unit must be a whole number from 1 to 247, not '0'"),
        ("[relay 1]\nunit = 248\naddress = x\n", "from 1 to 247, not '248'"),
        ("[relay 1]\nunit = one\naddress = x\n", "not 'one'"),
        ("[relay 1]\nunit = 1\n", "[relay 1]: address is missing, such as address = 192.168.1.50"),
        (RELAY + "passcod = 1\n", "[relay 1]: 'passcod' isn't an option for a relay. The options: unit, address"),
        (RELAY + "https = maybe\n", "[relay 1]: https must be auto, on or off, not 'maybe'"),
        (RELAY + "verify = perhaps\n", "[relay 1]: verify must be on or off, not 'perhaps'"),
        (RELAY + "port = 70000\n", "[relay 1]: port must be a whole number from 1 to 65535"),
        (RELAY + "ca_cert = nowhere.pem\n", "[relay 1]: ca_cert: there is no file at"),
        (RELAY + "[relay 2]\nunit = 1\naddress = x\n", "[relay 2]: unit 1 is already the unit of [relay 1]"),
        (RELAY + "[relay 2]\nunit = 2\naddress = 192.0.2.1\n", "[relay 2]: [relay 1] is the device at this address"),
        (RELAY + "[relay 2]\nunit = 2\naddress = HTTP://192.0.2.1/\n", "[relay 1] is the device at this address"),
        ("[relay 1]\nunit = 1\naddress = 192.0.2.1:8080\n[hanblue 2]\nunit = 2\naddress = 192.0.2.1\nport = 8080\n",
         "[hanblue 2]: [relay 1] is the device at this address"),
        (RELAY + "[hanblue 1]\nunit = 2\naddress = x\npasscode = 1\n", "asks for no passcode or certificate"),
        (RELAY + "[meter 1]\nunit = 2\n", "test.ini, [meter 1]: unknown section"),
        (RELAY + "[relay]\nunit = 2\n", "[relay]: unknown section"),
        (RELAY + "[DEFAULT]\nunit = 2\n", "[DEFAULT]: unknown section"),
        (RELAY + "[server]\nwrites = yes please\n", "[server]: writes must be on or off"),
        (RELAY + "[server]\nrelay_interval = 1\n", "[server]: relay_interval must be at least 3 seconds, not '1'"),
        (RELAY + "[server]\nrelay_interval = nan\n", "relay_interval must be at least 3 seconds"),
        (RELAY + "[server]\nhanblue_interval = 5\n", "hanblue_interval must be at least 10 seconds"),
        (RELAY + "[server]\nbind = localhost\n", "[server]: bind must be an IP address"),
        (RELAY + "[server]\nport = 0\n", "[server]: port must be a whole number from 1 to 65535"),
        (RELAY + "[server]\nmodbus = on\n", "'modbus' isn't an option for the server"),
        (RELAY + RELAY, "test.ini: While reading from 'test.ini' [line 4]: section 'relay 1' already exists"),
        ("unit = 1\n", "test.ini: File contains no section headers"),
    ],
)
def test_errors(text: str, message: str) -> None:
    assert message in error(text)


def test_a_client_key_needs_its_certificate(tmp_path: Path) -> None:
    (tmp_path / "client.key").write_text("")
    assert "client_key needs client_cert" in error(RELAY + "client_key = client.key\n", base=tmp_path)


def test_a_ca_certificate_and_no_check(tmp_path: Path) -> None:
    (tmp_path / "ca.pem").write_text("")
    message = error(RELAY + "ca_cert = ca.pem\nverify = off\n", base=tmp_path)
    assert "[relay 1]: ca_cert checks the relay's certificate and verify = off skips the check" in message


def test_one_host_with_several_ports() -> None:
    text = RELAY + "[relay 2]\nunit = 2\naddress = 192.0.2.1\nport = 8080\n"
    text += "[relay 3]\nunit = 3\naddress = 192.0.2.1:8081\n"
    assert [d.unit for d in parse(text).devices] == [1, 2, 3]  # different ports: different devices


def test_files_that_cannot_be_read(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="there is no such file"):
        load(tmp_path / "missing.ini")
    (tmp_path / "binary.ini").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ConfigError, match="can't read it"):
        load(tmp_path / "binary.ini")
