"""The configuration file: INI, with a [server] section and one section per device.

::

    [server]
    bind = 127.0.0.1
    port = 5020
    writes = off

    [relay kitchen]
    unit = 1
    address = 192.168.1.50

    [hanblue 1]
    unit = 10
    address = 192.168.1.60

load() reads a file and parse() a text. Both raise ConfigError, whose message
names the file, the section and what to change. config.example.ini lists every
option.
"""

from __future__ import annotations

import configparser
import ipaddress
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple, Union

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 5020  # 502 is Modbus's own port, but ports below 1024 need root
MIN_RELAY_INTERVAL = 3.0  # seconds: the relay refreshes its measurements every 3 s
MIN_HANBLUE_INTERVAL = 10.0  # seconds: the HANblue reads the meter at most every 10 s
DEFAULT_RELAY_INTERVAL = 3.0
DEFAULT_HANBLUE_INTERVAL = 10.0
FIRST_UNIT, LAST_UNIT = 1, 247  # unit 0 is the broadcast address; 248 to 255 are reserved

SERVER_KEYS = ("bind", "port", "writes", "relay_interval", "hanblue_interval")
RELAY_KEYS = ("unit", "address", "port", "https", "passcode", "ca_cert", "verify", "client_cert", "client_key")
HANBLUE_KEYS = ("unit", "address", "port")
_BOOLEANS = {"on": True, "yes": True, "true": True, "1": True, "off": False, "no": False, "false": False, "0": False}
_KINDS = {"relay": "relay", "hanblue": "HANblue"}


class ConfigError(Exception):
    """The configuration can't be used. The message names the file, the section and what to change."""


@dataclass(frozen=True)
class ServerSettings:
    """The [server] section."""

    bind: str = DEFAULT_BIND
    port: int = DEFAULT_PORT
    writes: bool = False
    relay_interval: float = DEFAULT_RELAY_INTERVAL
    hanblue_interval: float = DEFAULT_HANBLUE_INTERVAL


@dataclass(frozen=True)
class RelaySettings:
    """A [relay <name>] section: an iON Smart Relay and its Modbus unit."""

    section: str
    unit: int
    address: str
    port: Optional[int] = None
    https: Optional[bool] = None  # None: find out, as ion-lan does
    passcode: Optional[str] = field(default=None, repr=False)  # never in logs
    ca_cert: Optional[str] = None
    verify: bool = True
    client_cert: Optional[str] = None
    client_key: Optional[str] = None


@dataclass(frozen=True)
class HANblueSettings:
    """A [hanblue <name>] section: a HANblue and its Modbus unit."""

    section: str
    unit: int
    address: str
    port: Optional[int] = None


DeviceSettings = Union[RelaySettings, HANblueSettings]


@dataclass(frozen=True)
class Config:
    server: ServerSettings
    devices: Tuple[DeviceSettings, ...]


def load(path: Union[str, Path]) -> Config:
    """Read and check a configuration file. Relative certificate paths are relative to its folder."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{path}: there is no such file. config.example.ini shows what goes in it.") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: can't read it ({exc}).") from None
    return parse(text, source=str(path), base=path.parent)


def parse(text: str, *, source: str = "the configuration", base: Optional[Path] = None) -> Config:
    """Check a configuration given as INI text. `source` names it in error messages."""
    # No interpolation, so a % in a value is just a %. A [DEFAULT] section would leak its values into
    # every section, so it is made an ordinary one, which then counts as an unknown section.
    parser = configparser.ConfigParser(
        interpolation=None, default_section="\x00 none", inline_comment_prefixes=("#", ";"), strict=True
    )
    try:
        parser.read_string(text, source=source)
    except configparser.Error as exc:
        message = " ".join(str(exc).split())  # configparser's messages span lines
        raise ConfigError(f"{source}: {message}") from None
    server = ServerSettings()
    devices = []
    used: Dict[int, str] = {}
    places: Dict[Tuple[str, Optional[int]], str] = {}
    for name in parser.sections():
        values = dict(parser.items(name))
        where = _Where(source, name)
        if name.strip().lower() == "server":
            server = _server(values, where)
            continue
        kind, _, label = name.strip().partition(" ")
        if kind.lower() not in _KINDS or not label.strip():
            raise ConfigError(
                f"{where}: unknown section. The sections are [server], [relay <name>] and [hanblue <name>], "
                "such as [relay 1] or [hanblue kitchen]."
            )
        device = _relay(values, where, base) if kind.lower() == "relay" else _hanblue(values, where)
        if device.unit in used:
            raise ConfigError(f"{where}: unit {device.unit} is already the unit of [{used[device.unit]}].")
        place = _place(device.address, device.port)
        if place in places:
            # Two clients for one device would each send commands in their own order, and wouldn't keep the
            # pause the relay needs between a mode change and a switch.
            raise ConfigError(
                f"{where}: [{places[place]}] is the device at this address already. Give each device one section."
            )
        used[device.unit], places[place] = name, name
        devices.append(device)
    if not devices:
        raise ConfigError(
            f"{source}: there is no device. Add a [relay <name>] or [hanblue <name>] section for each one."
        )
    return Config(server, tuple(devices))


def _place(address: str, port: Optional[int]) -> Tuple[str, Optional[int]]:
    """Where a device is, to find two sections for one device: the host, without a scheme, and the port, if
    one is given. A section without a port and one with a port could still be one device; that isn't caught."""
    host = address.strip().lower()
    for scheme in ("https://", "http://"):
        if host.startswith(scheme):
            host = host[len(scheme):]
    host = host.rstrip("/")
    if host.startswith("[") and "]:" in host:  # [IPv6]:port
        host, _, number = host[1:].partition("]:")
    elif host.count(":") == 1:
        host, _, number = host.partition(":")
    else:
        number = ""
    if port is None and number.isdigit():
        port = int(number)
    return host.strip("[]"), port


class _Where:
    """ "file.ini, [relay 1]" in error messages."""

    def __init__(self, source: str, section: str) -> None:
        self.source, self.section = source, section

    def __str__(self) -> str:
        return f"{self.source}, [{self.section}]"


def _check_keys(values: Dict[str, str], allowed: Tuple[str, ...], where: _Where, what: str) -> None:
    for key in values:
        if key not in allowed:
            hint = ""
            if what == "a HANblue" and key in RELAY_KEYS:
                hint = " The HANblue serves plain HTTP and asks for no passcode or certificate."
            raise ConfigError(f"{where}: {key!r} isn't an option for {what}. The options: {', '.join(allowed)}.{hint}")


def _text(values: Dict[str, str], key: str) -> Optional[str]:
    """A value, or None when it is missing or empty."""
    value = values.get(key, "").strip()
    return value or None


def _required(values: Dict[str, str], key: str, where: _Where, example: str) -> str:
    value = _text(values, key)
    if value is None:
        raise ConfigError(f"{where}: {key} is missing, such as {key} = {example}.")
    return value


def _integer(values: Dict[str, str], key: str, where: _Where, low: int, high: int) -> Optional[int]:
    value = _text(values, key)
    if value is None:
        return None
    try:
        number = int(value)
    except ValueError:
        number = None
    if number is None or not low <= number <= high:
        raise ConfigError(f"{where}: {key} must be a whole number from {low} to {high}, not {value!r}.")
    return number


def _boolean(values: Dict[str, str], key: str, where: _Where, default: bool) -> bool:
    value = _text(values, key)
    if value is None:
        return default
    if value.lower() not in _BOOLEANS:
        raise ConfigError(f"{where}: {key} must be on or off, not {value!r}.")
    return _BOOLEANS[value.lower()]


def _interval(values: Dict[str, str], key: str, where: _Where, default: float, minimum: float, why: str) -> float:
    value = _text(values, key)
    if value is None:
        return default
    try:
        seconds = float(value)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds >= minimum):  # also refuses NaN
        raise ConfigError(f"{where}: {key} must be at least {minimum:g} seconds, not {value!r}: {why}.")
    return seconds


def _server(values: Dict[str, str], where: _Where) -> ServerSettings:
    _check_keys(values, SERVER_KEYS, where, "the server")
    bind = _text(values, "bind") or DEFAULT_BIND
    try:
        ipaddress.ip_address(bind)
    except ValueError:
        raise ConfigError(
            f"{where}: bind must be an IP address of this computer: 127.0.0.1 (the default) for this computer "
            f"only, the address of one network interface, or 0.0.0.0 for all of them; not {bind!r}."
        ) from None
    port = _integer(values, "port", where, 1, 65535)
    return ServerSettings(
        bind=bind,
        port=DEFAULT_PORT if port is None else port,
        writes=_boolean(values, "writes", where, False),
        relay_interval=_interval(
            values, "relay_interval", where, DEFAULT_RELAY_INTERVAL, MIN_RELAY_INTERVAL,
            "the relay refreshes its measurements every 3 s",
        ),
        hanblue_interval=_interval(
            values, "hanblue_interval", where, DEFAULT_HANBLUE_INTERVAL, MIN_HANBLUE_INTERVAL,
            "the HANblue reads the meter at most every 10 s",
        ),
    )


def _unit(values: Dict[str, str], where: _Where) -> int:
    unit = _integer(values, "unit", where, FIRST_UNIT, LAST_UNIT)
    if unit is None:
        raise ConfigError(
            f"{where}: unit is missing: give the Modbus unit id (slave id) that Modbus clients use for this "
            f"device, a whole number from {FIRST_UNIT} to {LAST_UNIT}, such as unit = 1."
        )
    return unit


def _file(values: Dict[str, str], key: str, where: _Where, base: Optional[Path]) -> Optional[str]:
    value = _text(values, key)
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute() and base is not None:
        path = base / path
    if not path.is_file():
        raise ConfigError(f"{where}: {key}: there is no file at {path}.")
    return str(path)


def _relay(values: Dict[str, str], where: _Where, base: Optional[Path]) -> RelaySettings:
    _check_keys(values, RELAY_KEYS, where, "a relay")
    https_text = (_text(values, "https") or "auto").lower()
    if https_text != "auto" and https_text not in _BOOLEANS:
        raise ConfigError(f"{where}: https must be auto, on or off, not {values['https'].strip()!r}.")
    client_cert = _file(values, "client_cert", where, base)
    client_key = _file(values, "client_key", where, base)
    if client_key is not None and client_cert is None:
        raise ConfigError(f"{where}: client_key needs client_cert, the certificate it belongs to.")
    ca_cert = _file(values, "ca_cert", where, base)
    verify = _boolean(values, "verify", where, True)
    if ca_cert is not None and not verify:
        raise ConfigError(
            f"{where}: ca_cert checks the relay's certificate and verify = off skips the check: keep one of them."
        )
    return RelaySettings(
        section=where.section,
        unit=_unit(values, where),
        address=_required(values, "address", where, "192.168.1.50"),
        port=_integer(values, "port", where, 1, 65535),
        https=None if https_text == "auto" else _BOOLEANS[https_text],
        passcode=_text(values, "passcode"),
        ca_cert=ca_cert,
        verify=verify,
        client_cert=client_cert,
        client_key=client_key,
    )


def _hanblue(values: Dict[str, str], where: _Where) -> HANblueSettings:
    _check_keys(values, HANBLUE_KEYS, where, "a HANblue")
    return HANblueSettings(
        section=where.section,
        unit=_unit(values, where),
        address=_required(values, "address", where, "192.168.1.60"),
        port=_integer(values, "port", where, 1, 65535),
    )
