"""The exporter's configuration: an INI file with an [exporter] section and a section per device.

    [exporter]
    listen_address = 127.0.0.1
    port = 10064

    [relay 1]
    name = kitchen
    address = 192.168.1.50

    [hanblue 1]
    name = meter
    address = 192.168.1.60

Every error is a ConfigError whose message names the section it is about.
"""

from __future__ import annotations

import configparser
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "Config",
    "ConfigError",
    "HANblueConfig",
    "RelayConfig",
    "load_config",
    "parse_config",
]

DEFAULT_LISTEN_ADDRESS = "127.0.0.1"
# Not on the default-port page of the Prometheus wiki yet: 10063 was the last port taken there
# when this exporter was written (November 2026). See docs/NOTES.md.
DEFAULT_PORT = 10064
DEFAULT_RELAY_INTERVAL = 10.0
DEFAULT_HANBLUE_INTERVAL = 30.0
MIN_RELAY_INTERVAL = 3.0
MIN_HANBLUE_INTERVAL = 10.0
_WHY_RELAY = "the relay refreshes its measurements every 3 s"
_WHY_HANBLUE = "the HANblue reads the meter at most every 10 s"

_EXPORTER_KEYS = ("listen_address", "port", "relay_interval", "hanblue_interval")
_RELAY_KEYS = ("name", "address", "port", "https", "passcode", "ca_cert", "verify", "client_cert", "client_key")
_HANBLUE_KEYS = ("name", "address", "port")
_DEVICE_SECTION = re.compile(r"(relay|hanblue)(?:\s+(\S.*))?", re.IGNORECASE)
_BOOLEANS = {"1": True, "yes": True, "true": True, "on": True, "0": False, "no": False, "false": False, "off": False}
# configparser copies the options of its default section into every other one. No section has
# this name, so [DEFAULT] is a section like any other here, and an unknown one.
_NO_DEFAULTS = "\0"


class ConfigError(Exception):
    """The configuration can't be used. The message says why, and names the section."""


@dataclass(frozen=True)
class RelayConfig:
    """An iON Smart Relay: a [relay N] section."""

    section: str
    name: str
    address: str
    port: int | None = None
    https: bool | None = None  # None: find out (HTTPS first, then plain HTTP)
    passcode: str | None = field(default=None, repr=False)
    ca_cert: str | None = None
    verify: bool = True
    client_cert: str | None = None
    client_key: str | None = None


@dataclass(frozen=True)
class HANblueConfig:
    """A HANblue meter reader: a [hanblue N] section."""

    section: str
    name: str
    address: str
    port: int | None = None


@dataclass(frozen=True)
class Config:
    """The whole configuration. Intervals are in seconds."""

    listen_address: str = DEFAULT_LISTEN_ADDRESS
    port: int = DEFAULT_PORT
    relay_interval: float = DEFAULT_RELAY_INTERVAL
    hanblue_interval: float = DEFAULT_HANBLUE_INTERVAL
    relays: tuple[RelayConfig, ...] = ()
    hanblues: tuple[HANblueConfig, ...] = ()


def load_config(path: str | Path) -> Config:
    """Read the configuration file. Relative certificate paths are taken from the file's folder."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"There is no configuration file {path}.") from None
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Can't read the configuration file {path}: {exc}") from None
    return parse_config(text, source=str(path), folder=path.resolve().parent)


def parse_config(text: str, source: str = "the configuration", folder: Path | None = None) -> Config:
    """The configuration in `text`. `source` names it in errors; relative certificate paths are
    taken from `folder` (the current folder when None)."""
    parser = configparser.ConfigParser(interpolation=None, default_section=_NO_DEFAULTS, strict=True)
    try:
        parser.read_string(text, source=source)
    except configparser.DuplicateSectionError as exc:
        raise ConfigError(f"[{exc.section}] appears twice in {source} (line {exc.lineno}).") from None
    except configparser.DuplicateOptionError as exc:
        raise ConfigError(f"[{exc.section}]: {exc.option} is set twice (line {exc.lineno}).") from None
    except configparser.MissingSectionHeaderError as exc:
        message = f"{source}, line {exc.lineno}: settings go under a section, such as [exporter] or [relay 1]."
        raise ConfigError(message) from None
    except configparser.ParsingError as exc:
        # Without the line itself, which may hold a passcode.
        lineno = exc.errors[0][0] if exc.errors else "?"
        raise ConfigError(f"{source}, line {lineno}: can't read the line; write name = value.") from None
    except configparser.Error as exc:
        raise ConfigError(f"{source}: {exc}") from None

    exporter: dict[str, str] | None = None
    exporter_section = "exporter"
    relays: list[RelayConfig] = []
    hanblues: list[HANblueConfig] = []
    for section in parser.sections():
        values = {key: value.strip() for key, value in parser.items(section)}
        if section.strip().lower() == "exporter":
            if exporter is not None:
                raise ConfigError(f"[{section}]: there is already an [{exporter_section}] section.")
            _known_keys(section, values, _EXPORTER_KEYS, "the [exporter] section")
            exporter, exporter_section = values, section
            continue
        match = _DEVICE_SECTION.fullmatch(section.strip())
        if match is None:
            raise ConfigError(f"[{section}]: unknown section. Use [exporter], [relay N] or [hanblue N].")
        if match.group(1).lower() == "relay":
            relays.append(_relay(section, values, folder))
        else:
            hanblues.append(_hanblue(section, values))

    _unique_names("relay", relays)
    _unique_names("HANblue", hanblues)
    if not relays and not hanblues:
        raise ConfigError(f"{source} has no devices: add a [relay N] or a [hanblue N] section.")

    values = exporter or {}
    section = exporter_section
    listen_address = values.get("listen_address") or DEFAULT_LISTEN_ADDRESS
    return Config(
        listen_address=listen_address.strip("[]"),  # "[::1]" works as well as "::1"
        port=_port(section, values) or DEFAULT_PORT,
        relay_interval=_seconds(section, values, "relay_interval", DEFAULT_RELAY_INTERVAL, MIN_RELAY_INTERVAL,
                                _WHY_RELAY),
        hanblue_interval=_seconds(section, values, "hanblue_interval", DEFAULT_HANBLUE_INTERVAL,
                                  MIN_HANBLUE_INTERVAL, _WHY_HANBLUE),
        relays=tuple(relays),
        hanblues=tuple(hanblues),
    )


def _known_keys(section: str, values: dict[str, str], known: tuple[str, ...], what: str) -> None:
    for key in values:
        if key not in known:
            raise ConfigError(f"[{section}]: unknown option {key}. {what[0].upper()}{what[1:]} takes "
                              f"{', '.join(known[:-1])} and {known[-1]}.")


def _relay(section: str, values: dict[str, str], folder: Path | None) -> RelayConfig:
    _known_keys(section, values, _RELAY_KEYS, "a relay")
    ca_cert = _path(values, "ca_cert", folder)
    verify = _boolean(section, values, "verify", True)
    client_cert = _path(values, "client_cert", folder)
    client_key = _path(values, "client_key", folder)
    if ca_cert is not None and not verify:
        raise ConfigError(f"[{section}]: ca_cert checks the relay's certificate and verify = no skips the check: "
                          "give one or the other.")
    if client_key is not None and client_cert is None:
        raise ConfigError(f"[{section}]: client_key needs client_cert, the certificate it goes with.")
    return RelayConfig(
        section=section,
        name=_name(section, values),
        address=_required(section, values, "address", "the relay's IP address, such as address = 192.168.1.50"),
        port=_port(section, values),
        https=_https(section, values),
        passcode=values.get("passcode") or None,
        ca_cert=ca_cert,
        verify=verify,
        client_cert=client_cert,
        client_key=client_key,
    )


def _hanblue(section: str, values: dict[str, str]) -> HANblueConfig:
    _known_keys(section, values, _HANBLUE_KEYS, "a HANblue")
    return HANblueConfig(
        section=section,
        name=_name(section, values),
        address=_required(section, values, "address", "the HANblue's IP address, such as address = 192.168.1.60"),
        port=_port(section, values),
    )


def _required(section: str, values: dict[str, str], key: str, what: str) -> str:
    value = values.get(key)
    if not value:
        raise ConfigError(f"[{section}]: {key} is missing: give {what}.")
    return value


def _name(section: str, values: dict[str, str]) -> str:
    return _required(section, values, "name", "a name for the device's metrics, such as name = kitchen")


def _unique_names(what: str, devices: list[RelayConfig] | list[HANblueConfig]) -> None:
    seen: dict[str, str] = {}
    for device in devices:
        if device.name in seen:
            raise ConfigError(f"[{device.section}]: the name {device.name} is taken by [{seen[device.name]}]. "
                              f"Give each {what} a name of its own: it is the device label of its metrics.")
        seen[device.name] = device.section


def _port(section: str, values: dict[str, str]) -> int | None:
    text = values.get("port")
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise ConfigError(f"[{section}]: port must be a number from 1 to 65535, not {text!r}.")
    return int(text)


def _seconds(section: str, values: dict[str, str], key: str, default: float, minimum: float, why: str) -> float:
    text = values.get(key)
    if not text:
        return default
    try:
        seconds = float(text)
    except ValueError:
        raise ConfigError(f"[{section}]: {key} must be a number of seconds, not {text!r}.") from None
    if not math.isfinite(seconds) or seconds < minimum:
        raise ConfigError(f"[{section}]: {key} must be at least {minimum:g} seconds ({why}), not {text}.")
    return seconds


def _boolean(section: str, values: dict[str, str], key: str, default: bool) -> bool:
    text = values.get(key)
    if not text:
        return default
    if text.lower() not in _BOOLEANS:
        raise ConfigError(f"[{section}]: {key} must be yes or no, not {text!r}.")
    return _BOOLEANS[text.lower()]


def _https(section: str, values: dict[str, str]) -> bool | None:
    text = values.get("https")
    if not text or text.lower() == "auto":
        return None
    if text.lower() not in _BOOLEANS:
        raise ConfigError(f"[{section}]: https must be auto, on or off, not {text!r}.")
    return _BOOLEANS[text.lower()]


def _path(values: dict[str, str], key: str, folder: Path | None) -> str | None:
    text = values.get(key)
    if not text:
        return None
    path = Path(text).expanduser()
    if folder is not None and not path.is_absolute():
        path = folder / path
    return str(path)
