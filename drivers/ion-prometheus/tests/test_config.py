"""The configuration file: defaults, every option, and an error naming the section for each mistake."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import DRIVER

from ion_prometheus.config import ConfigError, HANblueConfig, RelayConfig, load_config, parse_config
from ion_prometheus.exporter import Exporter


def test_the_example_configuration() -> None:
    config = load_config(DRIVER / "config.example.ini")
    assert (config.listen_address, config.port) == ("127.0.0.1", 10064)
    assert (config.relay_interval, config.hanblue_interval) == (10.0, 30.0)
    assert config.relays == (RelayConfig(section="relay 1", name="kitchen", address="192.168.1.50"),)
    assert config.hanblues == (HANblueConfig(section="hanblue 1", name="meter", address="192.168.1.60"),)


def test_defaults() -> None:
    config = parse_config("[relay]\nname = kitchen\naddress = 192.168.1.50\n")
    assert (config.listen_address, config.port, config.relay_interval, config.hanblue_interval) == (
        "127.0.0.1", 10064, 10.0, 30.0)
    relay = config.relays[0]
    assert (relay.section, relay.port, relay.https, relay.passcode, relay.ca_cert, relay.verify) == (
        "relay", None, None, None, None, True)


def test_every_option(tmp_path: Path) -> None:
    (tmp_path / "config.ini").write_text("""
[exporter]
listen_address = [::1]
port = 9999
relay_interval = 3
hanblue_interval = 10.5

[relay kitchen]
name = kitchen
address = 192.168.1.50
port = 8443
https = on
passcode = 01234567
ca_cert = certs/ion-ca.pem
client_cert = /etc/ion/client.pem
client_key = client.key

[Relay 2]
name = garage
address = 192.168.1.51
https = off
verify = no

[hanblue 1]
name = meter
address = 192.168.1.60
port = 8080
""")
    config = load_config(tmp_path / "config.ini")
    assert (config.listen_address, config.port, config.relay_interval, config.hanblue_interval) == (
        "::1", 9999, 3.0, 10.5)
    kitchen, garage = config.relays
    assert kitchen == RelayConfig(
        section="relay kitchen", name="kitchen", address="192.168.1.50", port=8443, https=True,
        passcode="01234567", ca_cert=str(tmp_path / "certs" / "ion-ca.pem"), verify=True,
        client_cert="/etc/ion/client.pem", client_key=str(tmp_path / "client.key"),
    )
    assert (garage.https, garage.verify) == (False, False)
    assert config.hanblues == (HANblueConfig(section="hanblue 1", name="meter", address="192.168.1.60", port=8080),)


def test_the_passcode_stays_out_of_reprs() -> None:
    config = parse_config("[relay 1]\nname = kitchen\naddress = 192.168.1.50\npasscode = 01234567\n")
    assert "01234567" not in repr(config)


def test_a_relay_and_a_hanblue_may_share_a_name() -> None:
    config = parse_config("[relay 1]\nname = home\naddress = 192.168.1.50\n"
                          "[hanblue 1]\nname = home\naddress = 192.168.1.60\n")
    assert (config.relays[0].name, config.hanblues[0].name) == ("home", "home")


RELAY = "[relay 1]\nname = kitchen\naddress = 192.168.1.50\n"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[relay 1]\naddress = 192.168.1.50\n", "[relay 1]: name is missing"),
        ("[relay 1]\nname = kitchen\n", "[relay 1]: address is missing"),
        ("[hanblue 1]\nname = meter\naddress =\n", "[hanblue 1]: address is missing"),
        (RELAY + "passcod = 12345678\n", "[relay 1]: unknown option passcod. A relay takes name, address, port"),
        ("[hanblue 1]\nname = meter\naddress = 192.168.1.60\npasscode = 1\n",
         "[hanblue 1]: unknown option passcode. A HANblue takes name, address and port."),
        (RELAY + "[meter]\naddress = 192.168.1.60\n", "[meter]: unknown section. Use [exporter], [relay N] or"),
        (RELAY + "[DEFAULT]\nport = 80\n", "[DEFAULT]: unknown section"),
        (RELAY + "https = maybe\n", "[relay 1]: https must be auto, on or off, not 'maybe'."),
        (RELAY + "verify = sometimes\n", "[relay 1]: verify must be yes or no"),
        (RELAY + "port = 70000\n", "[relay 1]: port must be a number from 1 to 65535, not '70000'."),
        ("[exporter]\nport = http\n" + RELAY, "[exporter]: port must be a number"),
        ("[exporter]\nrelay_interval = 1\n" + RELAY,
         "[exporter]: relay_interval must be at least 3 seconds (the relay refreshes its measurements every 3 s)"),
        ("[exporter]\nhanblue_interval = 5\n" + RELAY,
         "[exporter]: hanblue_interval must be at least 10 seconds (the HANblue reads the meter at most every 10 s)"),
        ("[exporter]\nrelay_interval = soon\n" + RELAY, "[exporter]: relay_interval must be a number of seconds"),
        ("[exporter]\nrelay_interval = nan\n" + RELAY, "[exporter]: relay_interval must be at least 3 seconds"),
        ("[exporter]\nlisten = 0.0.0.0\n" + RELAY, "[exporter]: unknown option listen."),
        ("[exporter]\n[Exporter]\n" + RELAY, "[Exporter]: there is already an [exporter] section."),
        (RELAY + "ca_cert = ca.pem\nverify = no\n", "[relay 1]: ca_cert checks the relay's certificate and verify"),
        (RELAY + "client_key = client.key\n", "[relay 1]: client_key needs client_cert"),
        (RELAY + "[relay 2]\nname = kitchen\naddress = 192.168.1.51\n",
         "[relay 2]: the name kitchen is taken by [relay 1]. Give each relay a name of its own"),
        (RELAY + RELAY, "[relay 1] appears twice"),
        (RELAY + "address = 192.168.1.51\n", "[relay 1]: address is set twice"),
        ("[exporter]\nport = 9999\n", "has no devices: add a [relay N] or a [hanblue N] section."),
        ("name = kitchen\n" + RELAY, "line 1: settings go under a section"),
        (RELAY + "passcode 12345678\n", "line 4: can't read the line; write name = value."),
    ],
)
def test_mistakes(text: str, message: str) -> None:
    with pytest.raises(ConfigError) as caught:
        parse_config(text)
    assert message in str(caught.value)
    assert "12345678" not in str(caught.value)


def test_a_missing_file() -> None:
    with pytest.raises(ConfigError, match="There is no configuration file /nowhere/config.ini."):
        load_config("/nowhere/config.ini")


def test_a_certificate_file_that_cant_be_loaded(tmp_path: Path) -> None:
    config = parse_config(RELAY + "ca_cert = missing.pem\n", folder=tmp_path)
    with pytest.raises(ConfigError, match=r"^\[relay 1\]: Can't load the CA certificate"):
        Exporter(config)


def test_an_address_that_isnt_one() -> None:
    config = parse_config("[hanblue 1]\nname = meter\naddress = 192.168.1.60/api\n")
    with pytest.raises(ConfigError, match=r"^\[hanblue 1\]: '192.168.1.60/api': give only the device's address"):
        Exporter(config)
