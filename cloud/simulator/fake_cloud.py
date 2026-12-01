#!/usr/bin/env python3
"""A fake of the iON cloud, for the ion-cloud test suites: API v4 and the Cognito OAuth endpoints.

Standard library only (Python 3.9 or newer). One HTTP server on a local port serves:

- API v4 under /v4: telemetry and events with pagination (next_token), the main
  and relays shadows, and the relay timetable, from in-memory devices. It answers
  as API v4 does (sampaio96/han_blue amplify/lambdas/api_v4: main.py, auth.py,
  mapper.py, timetable_get.py, timetable_post.py): the same routes, the same
  {"detail": ...} errors (400, 401, 403, 404, 409, 422, 429, 502) and the same
  rewriting of the stored rows.
- The OAuth endpoints of the Cognito user pool: discovery under /<pool id>,
  /oauth2/authorize (signs a configured user in at once and redirects with a
  code), /oauth2/token (authorization code with PKCE S256, refresh) and
  /oauth2/revoke.
- Test controls under /__fake: POST /__fake/control changes the data and the
  settings, GET /__fake/state reads them back, GET /__fake/requests lists the
  API requests received, POST /__fake/map rewrites a stored row as API v4 would.

A simulated relay applies relay shadow commands after a short delay, with the
firmware's rules from cloud/docs/device-data.md section 2.4, and a simulated
relay takes a timetable sent through the cloud.

Run it alone with ``python3 fake_cloud.py --port 8000``. It prints one JSON line
with its URLs, then serves until stopped. It is a test tool, not a description
of the iON cloud.
"""

from __future__ import annotations

import argparse
import base64
import copy
import email.parser
import email.policy
import hashlib
import json
import re
import secrets
import signal
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlsplit

POOL_ID = "eu-central-1_Fzbfyp34o"
SCOPE_PREFIX = "https://api.ionelectricity.com/v4/"
ALL_SCOPES = ["openid", "email", "phone", "profile", SCOPE_PREFIX + "read", SCOPE_PREFIX + "control",
              SCOPE_PREFIX + "configure"]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

DEVICE_TYPES = {"hanblue": "hanblue", "smart-relay": "hanbreaker"}  # URL type -> the backend's name
MAIN_SHADOW = {"hanblue": "hanblue", "smart-relay": "hanbreaker"}
COMMAND_MODES = ("schedule", "manual_override", "managed", "unlock")
GROUP_KEY = re.compile(r"group_([1-4])")
CHANNEL_KEY = re.compile(r"channel_([1-4])")

# API v4's schema.json: what its mapper drops, converts and renames, per device and route.
SCHEMA: Dict[str, Dict[str, Dict[str, Any]]] = {
    "hanbreaker": {
        "telemetry": {
            "exclude": ["_version", "ttl", "isInitializing"],
            "conversions": {"time": "unix_to_iso"},
            "rename": {"time": "timestamp", "v1": "voltage_1", "p1": "power_1", "ch1": "channel_1",
                       "ea1": "energy_active_1", "er1": "energy_reactive_1"},
        },
        "events": {"exclude": ["_version", "ttl"], "conversions": {"time": "unix_to_iso"},
                   "rename": {"time": "timestamp"}},
    },
    "hanblue": {
        "telemetry": {"exclude": ["_version", "ttl", "isInitializing"], "conversions": {"time": "unix_to_iso"},
                      "rename": {"time": "timestamp"}},
        "events": {"exclude": ["_version", "ttl"], "conversions": {"time": "unix_to_iso"},
                   "rename": {"time": "timestamp"}},
    },
}

# Timetable limits of the device, as API v4's timetable_post.py checks them.
MAX_FILE_BYTES = 128 * 1024
MAX_ENTRIES = 1024
MAX_LINE_BYTES = 511
MAX_FILE_NAME_CHARS = 63


class HttpError(Exception):
    """An answer other than 200: a status, a JSON body (or text) and headers."""

    def __init__(self, status: int, body: Any, headers: Optional[Dict[str, str]] = None) -> None:
        super().__init__(status)
        self.status, self.body, self.headers = status, body, headers or {}


def detail(status: int, text: Any, headers: Optional[Dict[str, str]] = None) -> HttpError:
    return HttpError(status, {"detail": text}, headers)


def invalid(kind: str, loc: List[Any], msg: str, given: Any = None, **ctx: Any) -> HttpError:
    """A FastAPI request validation error (422)."""
    item: Dict[str, Any] = {"type": kind, "loc": loc, "msg": msg, "input": given}
    if ctx:
        item["ctx"] = ctx
    return HttpError(422, {"detail": [item]})


# ---------------------------------------------------------------------------
# API v4's mapper (mapper.py), applied to stored rows
# ---------------------------------------------------------------------------


def unix_to_iso(value: Any) -> str:
    val = float(value)
    if val > 20000000000:  # milliseconds
        val = val / 1000.0
    return datetime.fromtimestamp(val, tz=timezone.utc).isoformat()


def _normalise(value: Any) -> Any:
    """DynamoDB keeps numbers as Decimal, and the mapper turns whole ones into int: 230.00 reads 230."""
    if isinstance(value, float) and not isinstance(value, bool) and value == int(value):
        return int(value)
    return value


def _crawl(obj: Any, exclude: set, conversions: Dict[str, str], rename: Dict[str, str]) -> Any:
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for key, value in obj.items():
            if key in exclude:
                continue
            if conversions.get(key) == "unix_to_iso":
                value = unix_to_iso(value)
            out[rename.get(key, key)] = _crawl(value, exclude, conversions, rename)
        return out
    if isinstance(obj, list):
        return [_crawl(item, exclude, conversions, rename) for item in obj]
    return _normalise(obj)


def api_item(row: Dict[str, Any], device: str, kind: str) -> Dict[str, Any]:
    """A stored row as API v4 returns it. `device` is "hanbreaker" or "hanblue", `kind` a route kind."""
    block = SCHEMA.get(device, {}).get(kind, {})
    return _crawl(row, set(block.get("exclude", [])), block.get("conversions", {}), block.get("rename", {}))


# ---------------------------------------------------------------------------
# Default data
# ---------------------------------------------------------------------------

RELAY = "HB4-59D9D8"  # user-1's relay
OTHER_RELAY = "HB4-000002"  # user-2's relay: 403 for user-1
UNASSIGNED_RELAY = "HB4-000003"  # in no site: 404
CENTRAL = "A0B1C2D3E4F5"  # user-1's HANblue Central
FIRST_TIME = 1793491200  # 2026-11-01T00:00:00Z
ROWS = 30  # telemetry rows per device, one a minute


def relay_config() -> Dict[str, int]:
    return {"ieffMax": 4000, "pappMax": 10000, "vMax": 25300, "vMin": 0, "vpeMax": 65535, "vpeMin": 0,
            "fmax": 65535, "fmin": 0, "avgPowerMax": 0, "avgTimeWindow": 15, "eCredit": 0, "eCreditEnable": 0,
            "dsm_tsmax": 0, "dsm_tdmin": 0, "dsm_lockout_n": 0, "dsm_lockout_time": 0}


def relays_reported() -> Dict[str, Any]:
    """From the factory every channel is in manual_override and ON (device-data.md 2.4)."""
    reported: Dict[str, Any] = {"groups": {f"channel_{n}": f"group_{n}" for n in range(1, 5)}}
    for n in range(1, 5):
        reported[f"group_{n}"] = {"relayMode": "manual_override", "relayState": True, "relayConfig": relay_config()}
    return reported


def relay_channel(n: int, t: int, i: int) -> Dict[str, Any]:
    """One channel of a relay telemetry message, with HB's 24 keys in HB's order (device-data.md 2.1)."""
    return {
        "time": t * 1000 + 37 * n, "eap": 152000 + 11 * i + n, "eam": 40 * n, "freq": 50.012,
        "vrms": round(230.12 + n / 100, 2), "irms": 1.25 * n, "pactive": 270 * n if n != 4 else -480,
        "papparent": 290 * n if n != 4 else 940, "pfactor": 0.931 if n != 4 else -0.512, "pap": 270 * n if n != 4 else 0, "pam": 480 if n == 4 else 0,
        "phase": 0.002136, "vsgh1": 229.9, "vsgh2n": 2.13, "vthds": 0.025, "isgh1": 1.2 * n,
        "isgh2n": 0.12, "ithds": 0.104, "flag": 0, "relay": 9 if n != 3 else 8, "vh1_real": 229.88,
        "vh1_imag": -1.23, "ih1_real": 1.201, "ih1_imag": -0.215,
    }


def relay_row(t: int, i: int) -> Dict[str, Any]:
    channels = {f"channel_{n}": relay_channel(n, t, i) for n in range(1, 5)}
    return {"time": channels["channel_1"]["time"] // 1000, **channels}


def central_row(t: int, i: int) -> Dict[str, Any]:
    return {
        "time": t,
        "dcp": {"onOff": True},
        "total": {"activePower": 1234000 + 1000 * i, "apparentPower": 1500000, "reactivePower": 852000,
                  "activeCurrent": 6500, "powerFactor": 8230, "cumulativeEnergyImported": 123456000 + 21000 * i,
                  "cumulativeEnergyExported": 1000, "reactiveEnergyImported": 5000, "reactiveEnergyExported": 0},
        "phases": {"l1": {"voltage": 231200, "activeCurrent": 2100, "activePower": 410000, "powerFactor": 8100},
                   "l2": {"voltage": 230400, "activeCurrent": 2200, "activePower": 420000, "powerFactor": 8200},
                   "l3": {"voltage": 229800, "activeCurrent": 2200, "activePower": 404000 + 1000 * i,
                          "powerFactor": 8300}},
        "tariffs": {"activeTariff": 2, "t1": {"imported": 100000000, "exported": 0},
                    "t2": {"imported": 23456000 + 21000 * i, "exported": 1000}},
    }


def fixture_events() -> List[Dict[str, Any]]:
    """The event fixtures in cloud/fixtures, a second apart: rows with the same time overwrite each other."""
    rows = []
    names = ["cloud-hanbreaker-event-relaychanged.json", "cloud-hanbreaker-event-powerup.json",
             "cloud-hanbreaker-event-pqi.json"]
    for offset, name in enumerate(names):
        path = FIXTURES / name
        if path.is_file():
            row = json.loads(path.read_text(encoding="utf-8"))
            row["time"] = row["time"] + offset
            rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


class Device:
    def __init__(self, kind: str, device_id: str, owners: List[str]) -> None:
        self.kind, self.id, self.owners = kind, device_id, list(owners)
        self.tables: Dict[str, Dict[int, Dict[str, Any]]] = {"telemetry": {}, "events": {}}
        self.shadows: Dict[str, Dict[str, Any]] = {}  # shadow name -> {"reported": {...}, "desired": {...}}
        self.files: Dict[str, bytes] = {}  # S3 objects of uploaded timetables, by file name

    def add_rows(self, kind: str, rows: List[Dict[str, Any]]) -> None:
        for row in rows:
            if not isinstance(row, dict) or "time" not in row:
                continue  # the IoT rule stores only messages with a top-level time
            stored = copy.deepcopy(row)
            stored["id"] = self.id
            self.tables[kind][int(row["time"])] = stored  # key: id and time, so a second write replaces


class FakeState:
    """Everything the fake knows. Every method runs under the lock."""

    def __init__(self, apply_delay: float = 0.2) -> None:
        self.lock = threading.RLock()
        self.default_apply_delay = apply_delay
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.settings: Dict[str, Any] = {
                "apply_delay": self.default_apply_delay,  # seconds before the simulated relay acts on a command
                "relay_online": True,  # False: the relay never acts on commands or timetables
                "access_token_lifetime": 3600,  # expires_in of new access tokens, seconds
                "rotate_refresh_tokens": False,  # True: a refresh returns a new refresh token
                "rate_limit": 100,  # requests per user per window
                "rate_window": 60,
                "retry_after": None,  # a Retry-After header on 429 answers, when set (API v4 sends none)
                "page_cap": None,  # at most this many rows a page, like DynamoDB's 1 MB cap
                "iot_error": False,  # True: shadow calls answer 502
                "login_user": "user-1",  # who signs in at /oauth2/authorize
                "deny_authorize": False,  # True: /oauth2/authorize redirects with error=access_denied
                # Answers given, in order, to the next API requests: {"status", "body", "headers"},
                # or {"pass": true} to answer one normally.
                "fail_next": [],
                "slow": 0,  # seconds the API waits before answering
            }
            self.static_tokens: Dict[str, str] = {"token-user-1": "user-1", "token-user-2": "user-2"}
            self.access_tokens: Dict[str, Dict[str, Any]] = {}
            self.refresh_tokens: Dict[str, Dict[str, Any]] = {}
            self.codes: Dict[str, Dict[str, Any]] = {}
            self.clients: Dict[str, Dict[str, Any]] = {
                "test-client": {"secret": None, "redirect_uris": ["http://localhost:*/callback"],
                                "scopes": list(ALL_SCOPES)},
                "secret-client": {"secret": "test-secret", "redirect_uris": ["http://localhost:*/callback"],
                                  "scopes": list(ALL_SCOPES)},
            }
            self.usage: Dict[str, List[float]] = {}
            self.requests: List[Dict[str, Any]] = []
            self.oauth_requests: List[Dict[str, Any]] = []
            self.devices: Dict[Tuple[str, str], Device] = {}
            relay = self.add_device("smart-relay", RELAY, ["user-1"])
            relay.add_rows("telemetry", [relay_row(FIRST_TIME + 60 * i, i) for i in range(ROWS)])
            relay.add_rows("events", fixture_events())
            relay.shadows["relays"] = {"reported": relays_reported(), "desired": {}}
            relay.shadows["hanbreaker"] = {"reported": {
                "firmwareVersion": "1.4.2", "timetableFileName": "unknown", "mspFirmwareFileName": "unknown",
                "mspFirmwareVersion": "unknown"}, "desired": {}}
            other = self.add_device("smart-relay", OTHER_RELAY, ["user-2"])
            other.shadows["relays"] = {"reported": relays_reported(), "desired": {}}
            self.add_device("smart-relay", UNASSIGNED_RELAY, [])
            central = self.add_device("hanblue", CENTRAL, ["user-1"])
            central.add_rows("telemetry", [central_row(FIRST_TIME + 60 * i, i) for i in range(ROWS)])
            central.shadows["hanblue"] = {"reported": {
                "device_config": {"publication_frequency_sec": 60},
                "network_config": {"pin": "555555", "ssid": "home", "ipv4": "192.168.1.60", "rssi": -61},
                "matter_metadata": {"meterType": 0, "pointOfDelivery": None, "meterSerialNumber": "0123456789",
                                    "protocolVersion": None,
                                    "powerThreshold": {"apparentPowerThreshold": 6900000, "powerThresholdSource": 0}},
            }, "desired": {}}

    def add_device(self, kind: str, device_id: str, owners: List[str]) -> Device:
        device = Device(kind, device_id, owners)
        self.devices[(kind, device_id)] = device
        return device

    # -- tokens ------------------------------------------------------------

    def user_of(self, token: str) -> Optional[str]:
        if token in self.static_tokens:
            return self.static_tokens[token]
        entry = self.access_tokens.get(token)
        if entry is None or entry["revoked"] or entry["expires_at"] <= time.time():
            return None
        return entry["user"]

    def issue(self, user: str, client_id: str, scope: str, refresh: Optional[str]) -> Dict[str, Any]:
        lifetime = int(self.settings["access_token_lifetime"])
        access = "fake-at-" + secrets.token_hex(16)
        answer: Dict[str, Any] = {"access_token": access, "id_token": "fake-id-" + secrets.token_hex(16),
                                  "token_type": "Bearer", "expires_in": lifetime}
        if refresh is None or self.settings["rotate_refresh_tokens"]:
            if refresh is not None:
                self.refresh_tokens[refresh]["revoked"] = True
            refresh = "fake-rt-" + secrets.token_hex(16)
            self.refresh_tokens[refresh] = {"user": user, "client_id": client_id, "scope": scope, "revoked": False}
            answer["refresh_token"] = refresh
        self.access_tokens[access] = {"user": user, "client_id": client_id, "expires_at": time.time() + lifetime,
                                      "refresh": refresh, "revoked": False, "scope": scope}
        return answer

    # -- rate limit, like auth.py's check_rate_limit -----------------------------

    def count_request(self, user: str) -> None:
        now = time.time()
        window = float(self.settings["rate_window"])
        recent = [t for t in self.usage.get(user, []) if now - t < window]
        recent.append(now)
        self.usage[user] = recent
        if len(recent) > int(self.settings["rate_limit"]):
            headers = {}
            if self.settings["retry_after"] is not None:
                headers["Retry-After"] = str(self.settings["retry_after"])
            raise detail(429, "Too Many Requests. Please try again later.", headers)


# ---------------------------------------------------------------------------
# The simulated relay: what HB c3af8d8 does with a relays shadow delta (device-data.md 2.4)
# ---------------------------------------------------------------------------


def _locked(mode: Any) -> bool:
    return isinstance(mode, str) and (mode == "local_control" or mode == "fault" or mode.startswith("fault_"))


def apply_relay_command(reported: Dict[str, Any], desired: Dict[str, Any]) -> List[str]:
    """Apply a desired document to the relays shadow's reported state. Returns what was refused."""
    refused: List[str] = []
    groups = desired.get("groups")
    if isinstance(groups, dict):
        current = dict(reported.get("groups") or {})
        if all(CHANNEL_KEY.fullmatch(str(k)) and isinstance(v, str) and GROUP_KEY.fullmatch(v)
               for k, v in groups.items()):
            current.update(groups)
            reported["groups"] = current
            used = set(current.values())
            for n in range(1, 5):
                key = f"group_{n}"
                if key in used and key not in reported:
                    reported[key] = {"relayMode": "manual_override", "relayState": True, "relayConfig": relay_config()}
                elif key not in used:
                    reported.pop(key, None)
        else:
            refused.append("groups")
    for key, value in desired.items():
        if not GROUP_KEY.fullmatch(key) or not isinstance(value, dict):
            if key != "groups":
                refused.append(key)  # channel_N and other keys are not applied (rule 7)
            continue
        group = reported.get(key)
        if not isinstance(group, dict):
            refused.append(key)  # a group without channels (rule 8)
            continue
        mode = value.get("relayMode")
        current = group.get("relayMode")
        if mode is not None:
            if (mode not in COMMAND_MODES or current == "timetable" or (_locked(current) and mode != "unlock")
                    or (mode == "unlock" and not _locked(current))):
                refused.append(f"{key}.relayMode")  # rules 2 and 3
            else:
                group["relayMode"] = mode
        state = value.get("relayState")
        if isinstance(state, bool):  # rule 1: numbers are ignored
            if group.get("relayMode") == "manual_override":
                group["relayState"] = state
            else:
                refused.append(f"{key}.relayState")  # rule 5
        config = value.get("relayConfig")
        if isinstance(config, dict):
            merged = dict(group.get("relayConfig") or {})
            merged.update({k: int(v) % 65536 for k, v in config.items() if isinstance(v, (int, float))
                           and not isinstance(v, bool) and v >= 0})
            group["relayConfig"] = merged
    return refused


# ---------------------------------------------------------------------------
# Timetable checks (timetable_post.py)
# ---------------------------------------------------------------------------


def validate_file_name(name: str) -> None:
    if not name.endswith(".ndjson"):
        raise detail(400, "File must be .ndjson")
    if len(name) > MAX_FILE_NAME_CHARS:
        raise detail(400, f"File name longer than {MAX_FILE_NAME_CHARS} characters")
    if any(c in name for c in '/\\"') or not name.isprintable():
        raise detail(400, "Invalid characters in file name")


def _is_int_list(value: Any, length: int) -> bool:
    return isinstance(value, list) and len(value) == length and all(
        isinstance(v, int) and not isinstance(v, bool) for v in value)


def validate_timetable(data: bytes) -> int:
    if len(data) > MAX_FILE_BYTES:
        raise detail(400, f"Timetable must be at most {MAX_FILE_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise detail(400, "Timetable is not UTF-8 text") from None
    if text.lstrip(" \t\r\n")[:1] not in ("", "{"):
        raise detail(400, "Timetable must start with '{'")
    entries = 0
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.strip()
        if not line:
            continue
        if len(raw.encode("utf-8")) > MAX_LINE_BYTES:
            raise detail(400, f"Line {number}: longer than {MAX_LINE_BYTES} bytes")
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise detail(400, f"Line {number}: invalid JSON ({exc.msg})") from None
        if not isinstance(entry, dict):
            raise detail(400, f"Line {number}: must be a JSON object")
        times = [k for k in ("time", "UTC") if k in entry]
        if len(times) != 1:
            raise detail(400, f"Line {number}: needs exactly one of 'time' or 'UTC'")
        if not _is_int_list(entry[times[0]], 7):
            raise detail(400, f"Line {number}: '{times[0]}' must be 7 integers")
        commands = [k for k in ("groupOn", "groupOff", "groupAuto") if k in entry]
        if len(commands) != 1:
            raise detail(400, f"Line {number}: needs exactly one of 'groupOn', 'groupOff' or 'groupAuto'")
        if not _is_int_list(entry[commands[0]], 4):
            raise detail(400, f"Line {number}: '{commands[0]}' must be 4 integers, one per relay group")
        entries += 1
        if entries > MAX_ENTRIES:
            raise detail(400, f"More than {MAX_ENTRIES} entries")
    return entries


def multipart_file(content_type: str, body: bytes) -> Optional[Tuple[str, bytes]]:
    """The file name and bytes of the form field `file`, or None when there is none."""
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    if not message.is_multipart():
        return None
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") == "file":
            return part.get_filename() or "", part.get_payload(decode=True) or b""
    return None


# ---------------------------------------------------------------------------
# Parsing request parameters as FastAPI does
# ---------------------------------------------------------------------------


def parse_time(query: Dict[str, str], name: str) -> int:
    """Unix seconds of a datetime query parameter, as int(datetime.timestamp()) gives them."""
    if name not in query:
        raise invalid("missing", ["query", name], "Field required")
    text = query[name]
    try:
        if re.fullmatch(r"-?\d+(\.\d+)?", text):
            return int(float(text))
        moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        raise invalid("datetime_from_date_parsing", ["query", name],
                      "Input should be a valid datetime or date, invalid character in year", text) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)  # the Lambda runs in UTC
    return int(moment.timestamp())


def parse_limit(query: Dict[str, str]) -> int:
    text = query.get("limit", "200")
    if not re.fullmatch(r"-?\d+", text):
        raise invalid("int_parsing", ["query", "limit"],
                      "Input should be a valid integer, unable to parse string as an integer", text)
    value = int(text)
    if value < 1:
        raise invalid("greater_than_equal", ["query", "limit"], "Input should be greater than or equal to 1",
                      text, ge=1)
    if value > 5000:
        raise invalid("less_than_equal", ["query", "limit"], "Input should be less than or equal to 5000",
                      text, le=5000)
    return value


def parse_bool(query: Dict[str, str], name: str, default: bool) -> bool:
    if name not in query:
        return default
    text = query[name].lower()
    if text in ("1", "true", "t", "yes", "y", "on"):
        return True
    if text in ("0", "false", "f", "no", "n", "off"):
        return False
    raise invalid("bool_parsing", ["query", name], "Input should be a valid boolean, unable to interpret input",
                  query[name])


def basic_credentials(header: Optional[str]) -> Optional[Tuple[str, str]]:
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ("", "")
    client_id, _, secret = decoded.partition(":")
    return client_id, secret


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def redirect_allowed(uri: str, registered: List[str]) -> bool:
    for pattern in registered:
        if pattern == uri:
            return True
        if "*" in pattern and re.fullmatch(re.escape(pattern).replace(r"\*", r"\d+"), uri):
            return True
    return False


# ---------------------------------------------------------------------------
# The HTTP server
# ---------------------------------------------------------------------------


class Headers(dict):
    """Request headers, looked up without regard to case as HTTP requires."""

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        return super().get(key.lower(), default)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "FakeServer"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet
        pass

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def _body(self) -> bytes:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            data = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline().strip():
                        pass
                    return data
                data += self.rfile.read(size)
                self.rfile.readline()
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _send(self, status: int, body: Any = None, headers: Optional[Dict[str, str]] = None) -> None:
        headers = dict(headers or {})
        if isinstance(body, (bytes, str)):
            data = body.encode("utf-8") if isinstance(body, str) else body
            headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        elif body is None:
            data = b""
        else:
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _handle(self, method: str) -> None:
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        body = self._body()
        fake: FakeState = self.server.fake
        try:
            headers_in = Headers({k.lower(): v for k, v in self.headers.items()})
            status, answer, headers = self.server.route(method, url.path, query, headers_in, body)
        except HttpError as error:
            status, answer, headers = error.status, error.body, error.headers
        except Exception as exc:  # what FastAPI answers for an unhandled exception
            print(f"fake_cloud: {exc!r}", file=sys.stderr)
            status, answer, headers = 500, "Internal Server Error", {}
        if url.path.startswith("/v4/"):
            with fake.lock:
                fake.requests.append({
                    "method": method, "path": url.path, "query": query,
                    "authorization": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                    "body": body.decode("utf-8", "replace"), "status": status,
                })
        self._send(status, answer, headers)


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], fake: FakeState) -> None:
        super().__init__(address, Handler)
        self.fake = fake

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"

    # -- routing -----------------------------------------------------------------

    def route(self, method: str, path: str, query: Dict[str, str], headers: Dict[str, str],
              body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        if path.startswith("/__fake/"):
            return self.control(method, path, body)
        if path == f"/{POOL_ID}/.well-known/openid-configuration" and method == "GET":
            return 200, self.discovery(), {}
        if path == "/oauth2/authorize" and method == "GET":
            return self.authorize(query)
        if path == "/oauth2/token" and method == "POST":
            return self.token(headers, body)
        if path == "/oauth2/revoke" and method == "POST":
            return self.revoke(headers, body)
        if path.startswith("/v4/"):
            return self.api(method, path[3:], query, headers, body)
        raise detail(404, "Not Found")

    # -- OAuth -------------------------------------------------------------------

    def discovery(self) -> Dict[str, Any]:
        base = self.url
        issuer = f"{base}/{POOL_ID}"
        return {
            "authorization_endpoint": f"{base}/oauth2/authorize",
            "code_challenge_methods_supported": ["S256"],
            "end_session_endpoint": f"{base}/logout",
            "id_token_signing_alg_values_supported": ["RS256"],
            "issuer": issuer,
            "jwks_uri": f"{issuer}/.well-known/jwks.json",
            "response_types_supported": ["code", "token"],
            "revocation_endpoint": f"{base}/oauth2/revoke",
            "scopes_supported": ["openid", "email", "phone", "profile"],
            "subject_types_supported": ["public"],
            "token_endpoint": f"{base}/oauth2/token",
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
            "userinfo_endpoint": f"{base}/oauth2/userInfo",
        }

    def authorize(self, query: Dict[str, str]) -> Tuple[int, Any, Dict[str, str]]:
        fake = self.fake
        with fake.lock:
            fake.oauth_requests.append({"endpoint": "authorize", "query": dict(query)})
            client = fake.clients.get(query.get("client_id", ""))
            redirect = query.get("redirect_uri", "")
            if client is None:
                return 400, "invalid_request: unknown client_id", {}
            if not redirect_allowed(redirect, client["redirect_uris"]):
                return 400, "redirect_mismatch", {}  # Cognito shows an error page, without redirecting

            def back(params: Dict[str, str]) -> Tuple[int, Any, Dict[str, str]]:
                if "state" in query:
                    params["state"] = query["state"]
                return 302, None, {"Location": f"{redirect}?{urlencode(params)}"}

            if query.get("response_type") != "code":
                return back({"error": "unsupported_response_type"})
            if not query.get("code_challenge") or query.get("code_challenge_method") != "S256":
                return back({"error": "invalid_request", "error_description": "PKCE S256 is required"})
            scopes = query.get("scope", "").split()
            if any(scope not in client["scopes"] for scope in scopes):
                return back({"error": "invalid_scope"})
            if fake.settings["deny_authorize"]:
                return back({"error": "access_denied", "error_description": "The user denied the request"})
            code = secrets.token_urlsafe(24)
            fake.codes[code] = {"client_id": query["client_id"], "redirect_uri": redirect,
                                "challenge": query["code_challenge"], "user": fake.settings["login_user"],
                                "scope": " ".join(scopes), "expires_at": time.time() + 300}
            return back({"code": code})

    def _client(self, headers: Dict[str, str], form: Dict[str, str]) -> str:
        """The authenticated client's id, as Cognito checks it: client_secret_basic or _post, or a public client."""
        fake = self.fake
        basic = basic_credentials(headers.get("Authorization"))
        if basic is not None:
            client_id, secret = basic
            client = fake.clients.get(client_id)
            if client is None or client["secret"] is None or not secrets.compare_digest(client["secret"], secret):
                raise HttpError(401, {"error": "invalid_client"})
            return client_id
        client_id = form.get("client_id", "")
        client = fake.clients.get(client_id)
        if client is None:
            raise HttpError(400, {"error": "invalid_client"})
        if client["secret"] is not None:
            given = form.get("client_secret")
            if given is None or not secrets.compare_digest(client["secret"], given):
                raise HttpError(400, {"error": "invalid_client"})
        return client_id

    def token(self, headers: Dict[str, str], body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        fake = self.fake
        form = {k: v[0] for k, v in parse_qs(body.decode("utf-8"), keep_blank_values=True).items()}
        no_store = {"Cache-Control": "no-store", "Pragma": "no-cache"}
        with fake.lock:
            fake.oauth_requests.append({"endpoint": "token", "form": {k: v for k, v in form.items()},
                                        "basic": basic_credentials(headers.get("Authorization")) is not None})
            if "application/x-www-form-urlencoded" not in (headers.get("Content-Type") or ""):
                raise HttpError(400, {"error": "invalid_request"})
            client_id = self._client(headers, form)
            grant = form.get("grant_type")
            if grant == "authorization_code":
                code = fake.codes.pop(form.get("code", ""), None)
                if not form.get("code_verifier") or not form.get("redirect_uri"):
                    raise HttpError(400, {"error": "invalid_request"})
                if (code is None or code["client_id"] != client_id or code["expires_at"] < time.time()
                        or code["redirect_uri"] != form["redirect_uri"]
                        or not secrets.compare_digest(code["challenge"], s256(form["code_verifier"]))):
                    raise HttpError(400, {"error": "invalid_grant"})
                return 200, fake.issue(code["user"], client_id, code["scope"], None), no_store
            if grant == "refresh_token":
                refresh = form.get("refresh_token", "")
                entry = fake.refresh_tokens.get(refresh)
                if entry is None or entry["revoked"] or entry["client_id"] != client_id:
                    raise HttpError(400, {"error": "invalid_grant", "error_description": "Invalid Refresh Token"})
                return 200, fake.issue(entry["user"], client_id, entry["scope"], refresh), no_store
            raise HttpError(400, {"error": "unsupported_grant_type"})

    def revoke(self, headers: Dict[str, str], body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        fake = self.fake
        form = {k: v[0] for k, v in parse_qs(body.decode("utf-8"), keep_blank_values=True).items()}
        with fake.lock:
            fake.oauth_requests.append({"endpoint": "revoke", "form": dict(form),
                                        "basic": basic_credentials(headers.get("Authorization")) is not None})
            client_id = self._client(headers, form)
            token = form.get("token")
            if not token:
                raise HttpError(400, {"error": "invalid_request"})
            entry = fake.refresh_tokens.get(token)
            if entry is not None and entry["client_id"] == client_id:
                entry["revoked"] = True
                for access in fake.access_tokens.values():
                    if access["refresh"] == token:
                        access["revoked"] = True
            return 200, None, {}

    # -- API v4 --------------------------------------------------------------------

    def api(self, method: str, path: str, query: Dict[str, str], headers: Dict[str, str],
            body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        with self.fake.lock:
            failures = self.fake.settings["fail_next"]
            failure = failures.pop(0) if failures else None
            slow = float(self.fake.settings["slow"] or 0)
        if slow:
            time.sleep(slow)
        if failure is not None and not failure.get("pass"):  # {"pass": true} lets one request through
            raise HttpError(int(failure["status"]), failure.get("body"), failure.get("headers"))
        routes = [
            (re.compile(r"/([^/]+)/([^/]+)/(telemetry|events)/"), ("GET",), self.rows),
            (re.compile(r"/([^/]+)/([^/]+)/state/([^/]+)"), ("GET", "PATCH"), self.shadow),
            (re.compile(r"/([^/]+)/([^/]+)/timetable/"), ("GET", "POST"), self.timetable),
        ]
        for pattern, methods, handler in routes:
            match = pattern.fullmatch(path)
            if match:
                if method not in methods:
                    raise detail(405, "Method Not Allowed")
                return handler(method, match.groups(), query, headers, body)
        for pattern, _, _ in routes:  # FastAPI's redirect_slashes
            other = path[:-1] if path.endswith("/") else path + "/"
            if pattern.fullmatch(other):
                return 307, None, {"Location": f"{self.url}/v4{other}"}
        raise detail(404, "Not Found")

    def authorized(self, headers: Dict[str, str], kind: str, device_id: str) -> Device:
        """auth.py: the token, then the rate limit, then the device's sites and the user's."""
        fake = self.fake
        header = headers.get("Authorization") or ""
        scheme, _, token = header.partition(" ")
        if not header or scheme.lower() != "bearer":
            raise detail(401, "Not authenticated", {"WWW-Authenticate": "Bearer"})
        user = fake.user_of(token.strip())
        if user is None:
            raise detail(401, "Token verification failed: Signature has expired.")
        fake.count_request(user)
        if kind not in DEVICE_TYPES:
            raise detail(400, "Invalid device type")
        device = fake.devices.get((kind, device_id))
        if device is None or not device.owners:
            raise detail(404, f"{kind} device not found or unassigned")
        if user not in device.owners:
            raise detail(403, "User is not authorized to access this device")
        return device

    def rows(self, method: str, groups: Tuple[str, ...], query: Dict[str, str], headers: Dict[str, str],
             body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        kind, device_id, route = groups
        fake = self.fake
        with fake.lock:
            device = self.authorized(headers, kind, device_id)
            start, end = parse_time(query, "start_time"), parse_time(query, "end_time")
            limit = parse_limit(query)
            order = query.get("order", "asc")
            if order not in ("asc", "desc"):
                raise invalid("enum", ["query", "order"], "Input should be 'asc' or 'desc'", order,
                              expected="'asc' or 'desc'")
            times = sorted((t for t in device.tables[route] if start <= t <= end), reverse=order == "desc")
            token = query.get("next_token")
            if token:
                after = int(json.loads(token)["time"])  # a bad token fails as in API v4: 500
                times = [t for t in times if (t > after if order == "asc" else t < after)]
            cap = fake.settings["page_cap"]
            size = min(limit, int(cap)) if cap else limit
            page = times[:size]
            answer: Dict[str, Any] = {"items": [api_item(device.tables[route][t], DEVICE_TYPES[kind], route)
                                                for t in page]}
            if len(page) == size and page:  # DynamoDB stops at the limit and gives the last key
                answer["next_token"] = json.dumps({"id": device_id, "time": page[-1]})
            return 200, answer, {}

    def shadow(self, method: str, groups: Tuple[str, ...], query: Dict[str, str], headers: Dict[str, str],
               body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        kind, device_id, name = groups
        fake = self.fake
        with fake.lock:
            device = self.authorized(headers, kind, device_id)
            if name not in ("main", "relays"):
                raise invalid("enum", ["path", "name"], "Input should be 'main' or 'relays'", name,
                              expected="'main' or 'relays'")
            shadow_name = MAIN_SHADOW[kind] if name == "main" else "relays"
            if method == "GET":
                if fake.settings["iot_error"]:
                    raise detail(502, "IoT error: An error occurred (ServiceUnavailableException)")
                shadow = device.shadows.get(shadow_name)
                if shadow is None:
                    raise detail(404, "Shadow not found")
                return 200, _crawl(shadow["reported"], set(), {}, {}), {}
            if not body.strip():
                raise invalid("missing", ["body"], "Field required")
            try:
                desired = json.loads(body)
            except ValueError:
                raise invalid("json_invalid", ["body", 0], "JSON decode error") from None
            if not isinstance(desired, dict):
                raise invalid("dict_type", ["body"], "Input should be a valid dictionary", desired)
            if fake.settings["iot_error"]:
                raise detail(502, "IoT error: An error occurred (ServiceUnavailableException)")
            shadow = device.shadows.setdefault(shadow_name, {"reported": {}, "desired": {}})
            shadow["desired"].update(desired)
            if shadow_name == "relays" and fake.settings["relay_online"]:
                self.later(lambda: self.relay_applies(device, shadow))
            return 200, {"state": {"desired": _crawl(desired, set(), {}, {})}}, {}

    def later(self, action: Any) -> None:
        timer = threading.Timer(float(self.fake.settings["apply_delay"]), action)
        timer.daemon = True
        timer.start()

    def relay_applies(self, device: Device, shadow: Dict[str, Any]) -> None:
        with self.fake.lock:
            desired, shadow["desired"] = shadow["desired"], {}
            if desired:
                shadow.setdefault("refused", []).extend(apply_relay_command(shadow["reported"], desired))

    def timetable(self, method: str, groups: Tuple[str, ...], query: Dict[str, str], headers: Dict[str, str],
                  body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        kind, device_id = groups[0], groups[1]
        fake = self.fake
        with fake.lock:
            device = self.authorized(headers, kind, device_id)
            if kind != "smart-relay":
                raise detail(400, "Timetables are only supported for smart-relay")
            if method == "GET":
                return 200, self.timetable_status(device), {}
            deliver = parse_bool(query, "deliver", True)
            part = multipart_file(headers.get("Content-Type") or "", body)
            if part is None:
                raise invalid("missing", ["body", "file"], "Field required")
            name, data = part
            validate_file_name(name)
            entries = validate_timetable(data)
            if entries == 0:
                data = b"\n"
            if not deliver:
                device.files[name] = data
                return 200, {"status": "STORED", "device_id": device_id, "file_name": name, "entries": entries}, {}
            ota = device.shadows.get("ota_timetable", {}).get("reported", {}).get("ota") or {}
            if ota.get("status") == "downloading":
                raise detail(409, "The device is still downloading a timetable")
            now = datetime.now(timezone.utc)
            ota_id = f"tt-{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
            device.files[name] = data
            device.shadows["ota_timetable"] = {"reported": {"ota": {"otaId": ota_id, "status": "downloading"}},
                                               "desired": {}}
            if fake.settings["relay_online"]:
                self.later(lambda: self.relay_takes_timetable(device, ota_id, name))
            return 200, {"status": "SENT", "device_id": device_id, "file_name": name, "entries": entries,
                         "ota_id": ota_id}, {}

    def relay_takes_timetable(self, device: Device, ota_id: str, name: str) -> None:
        with self.fake.lock:
            device.shadows["ota_timetable"]["reported"]["ota"] = {"otaId": ota_id, "status": "succeeded"}
            main = device.shadows.setdefault("hanbreaker", {"reported": {}, "desired": {}})
            main["reported"]["timetableFileName"] = name

    def timetable_status(self, device: Device) -> Dict[str, Any]:
        firmware = device.shadows.get("hanbreaker", {}).get("reported")
        ota = device.shadows.get("ota_timetable", {}).get("reported")
        last_upload = (ota or {}).get("ota") or None
        if firmware is None:
            return {"status": "NO_DATA", "device_id": device.id, "last_upload": last_upload}
        name = firmware.get("timetableFileName")
        if not name or name == "unknown":
            return {"status": "NO_TIMETABLE_ACTIVE", "device_id": device.id, "last_upload": last_upload}
        result = {"status": "ACTIVE", "device_id": device.id, "active_filename": name, "last_upload": last_upload}
        if name in device.files:
            result["download_url"] = (f"{self.url}/__fake/s3/ota/timetable/{device.id}/{name}"
                                      "?X-Amz-Expires=3600&X-Amz-Signature=fake")
        return result

    # -- test controls ---------------------------------------------------------------

    def control(self, method: str, path: str, body: bytes) -> Tuple[int, Any, Dict[str, str]]:
        fake = self.fake
        with fake.lock:
            if path == "/__fake/state" and method == "GET":
                return 200, self.snapshot(), {}
            if path == "/__fake/requests" and method == "GET":
                return 200, list(fake.requests), {}
            if path == "/__fake/oauth" and method == "GET":
                return 200, list(fake.oauth_requests), {}
            if path == "/__fake/map" and method == "POST":
                spec = json.loads(body)
                return 200, api_item(spec["row"], DEVICE_TYPES.get(spec["type"], spec["type"]), spec["kind"]), {}
            if path.startswith("/__fake/s3/") and method == "GET":
                parts = path.split("/")
                device = fake.devices.get(("smart-relay", parts[-2]))
                if device is None or parts[-1] not in device.files:
                    raise detail(404, "NoSuchKey")
                return 200, device.files[parts[-1]], {"Content-Type": "application/x-ndjson"}
            if path == "/__fake/control" and method == "POST":
                self.apply_controls(json.loads(body or b"{}"))
                return 200, self.snapshot(), {}
        raise detail(404, "Not Found")

    def apply_controls(self, actions: Dict[str, Any]) -> None:
        fake = self.fake
        if actions.get("reset"):
            fake.reset()
        fake.settings.update(actions.get("settings") or {})
        fake.static_tokens.update(actions.get("tokens") or {})
        for spec in actions.get("devices") or []:
            fake.add_device(spec["type"], spec["id"], spec.get("owners", []))
        for spec in actions.get("rows") or []:
            fake.devices[(spec["type"], spec["id"])].add_rows(spec["kind"], spec["rows"])
        for spec in actions.get("shadows") or []:
            device = fake.devices[(spec["type"], spec["id"])]
            shadow = device.shadows.setdefault(spec["name"], {"reported": {}, "desired": {}})
            if spec.get("delete"):
                del device.shadows[spec["name"]]
            elif "reported" in spec:
                shadow["reported"] = spec["reported"]
        for spec in actions.get("groups") or []:  # change one relay group's reported state
            reported = fake.devices[("smart-relay", spec["id"])].shadows["relays"]["reported"]
            group = reported[f"group_{spec['group']}"]
            for key in ("relayMode", "relayState"):
                if key in spec:
                    group[key] = spec[key]
        for client_id, spec in (actions.get("clients") or {}).items():
            fake.clients[client_id] = {"secret": spec.get("secret"), "scopes": spec.get("scopes", list(ALL_SCOPES)),
                                       "redirect_uris": spec.get("redirect_uris", ["http://localhost:*/callback"])}
        if actions.get("expire_access_tokens"):
            for entry in fake.access_tokens.values():
                entry["expires_at"] = 0
        if actions.get("clear_requests"):
            fake.requests.clear()
            fake.oauth_requests.clear()
            fake.usage.clear()

    def snapshot(self) -> Dict[str, Any]:
        fake = self.fake
        return {
            "settings": dict(fake.settings),
            "devices": [{"type": d.kind, "id": d.id, "owners": d.owners,
                         "rows": {k: len(v) for k, v in d.tables.items()},
                         "shadows": copy.deepcopy(d.shadows), "files": sorted(d.files)}
                        for d in fake.devices.values()],
            "access_tokens": sum(1 for e in fake.access_tokens.values() if not e["revoked"]),
            "refresh_tokens": {"active": sum(1 for e in fake.refresh_tokens.values() if not e["revoked"]),
                               "revoked": sum(1 for e in fake.refresh_tokens.values() if e["revoked"])},
        }


class FakeCloud:
    """The fake on a local port, served by a background thread::

        cloud = FakeCloud().start()
        print(cloud.base_url)   # http://127.0.0.1:<port>/v4
        cloud.stop()
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0, apply_delay: float = 0.2) -> None:
        self.state = FakeState(apply_delay)
        self.server = FakeServer((host, port), self.state)
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def url(self) -> str:
        return self.server.url

    @property
    def base_url(self) -> str:
        return self.url + "/v4"

    @property
    def issuer(self) -> str:
        return f"{self.url}/{POOL_ID}"

    def start(self) -> "FakeCloud":
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="fake-cloud", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def control(self, **actions: Any) -> Dict[str, Any]:
        with self.state.lock:
            self.server.apply_controls(actions)
            return self.server.snapshot()

    def requests(self) -> List[Dict[str, Any]]:
        with self.state.lock:
            return list(self.state.requests)

    def info(self) -> Dict[str, Any]:
        return {"url": self.url, "port": self.port, "base_url": self.base_url, "issuer": self.issuer}


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="A fake of the iON cloud (API v4 and its OAuth endpoints).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 (the default) picks a free port")
    parser.add_argument("--apply-delay", type=float, default=0.2,
                        help="seconds before the simulated relay acts on a command (default 0.2)")
    args = parser.parse_args(argv)
    fake = FakeCloud(args.host, args.port, args.apply_delay)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(json.dumps(fake.info()), flush=True)
    try:
        fake.server.serve_forever(poll_interval=0.05)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        fake.server.server_close()


if __name__ == "__main__":
    main()
