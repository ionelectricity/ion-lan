#!/usr/bin/env python3
"""Simulated iON Smart Relay and HANblue meter reader, for tests and demos.

Standard library only, Python 3.9 or newer. Both test suites start it, and it
lets you try the libraries without hardware::

    python3 simulator/ion_sim.py relay --port 8080
    python3 simulator/ion_sim.py relay --groups 1,1,1,2 --passcode 12345678
    python3 simulator/ion_sim.py hanblue --port 8081

It answers like the devices' firmware, quirks included: relay groups whose
channels switch together, a mode per group whose changes take a moment, switch
commands dropped by a group on its schedule, 503 answers while the relay
starts, small request bodies, circular event logs and "busy" answers. The
relay's old command routes answer 404, so the tests show that the libraries
don't use them. It is test tooling, not a description of the device API, which
is private and will change. Use the client libraries instead.

Paths under /__sim/ belong to no device. Tests use them to change the
simulated device: POST /__sim/control with a JSON object of actions (see the
control() methods), and GET /__sim/state.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import signal
import socket
import socketserver
import ssl
import struct
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

CHANNELS = 4

# The relay byte of each channel on the live page: bit 0 is the relay (1 = closed), bits 1-3
# the measuring chip's mode, bits 4-7 the cause of a protection trip or of demand management.
CHIP_AUTO = 0  # demand management drives the relay: "managed"
CHIP_TIMETABLE = 2  # the measuring chip's own timetable
CHIP_EXTERN = 4  # the network chip drives the relay: "schedule" or "manual_override"
CHIP_MANUAL = 6  # switched by hand on the panel: "local_control", locked
CHIP_FAULT = 7  # a protection tripped: locked
CAUSES = {
    "energycredit": 0x10,
    "demandcontrol": 0x20,
    "highfrequency": 0x30,
    "lowfrequency": 0x40,
    "highve": 0x50,
    "lowve": 0x60,
    "overvoltage": 0x70,
    "undervoltage": 0x80,
    "currentuserlimit": 0x90,
    "apparentpoweruserlimit": 0xA0,
    "maxcurrent": 0xB0,
    "maxapparentpower": 0xC0,
    "maxtemperature": 0xD0,
}
CAUSE_NAMES = {code: name for name, code in CAUSES.items()}
COMMANDABLE = ("schedule", "manual_override", "managed")

SYSTEM_LOG = "EVENTS"
PQ_LOG = "EVEPQI"
SYSTEM_LOG_SIZE = 4096  # records kept before the oldest is overwritten
PQ_LOG_SIZE = 1024
PQ_TYPES = ("INTERRUPT", "DIP", "SWELL", "RVC")
ARCHIVES = ("LOGD", "LOGM", "LOG10M", "LOG150C", "PQI0", "PQI1", "PQI2", "PQI3", "FFT")

Reply = Tuple[int, Any]  # HTTP status and body: dict or list (JSON), str (HTML) or None


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ms_hex(ms: int) -> str:
    """A time as the system log stores it: little-endian uint64 milliseconds."""
    return struct.pack("<Q", ms).hex().upper()


def clock_hex(ms: int) -> str:
    """The clock as the system log stores it: year, month, day, weekday
    (0 = Sunday), hour, minute, second, in UTC."""
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    raw = struct.pack(">HBBBBBB", d.year, d.month, d.day, d.isoweekday() % 7, d.hour, d.minute, d.second)
    return raw.hex().upper()


def whole_wh(mwh: float) -> int:
    """Meters count whole watt-hours; the meter reader reports them in mWh."""
    return int(mwh // 1000) * 1000


def fft_values(fundamental: float, thd: float, shape: Mapping[int, float]) -> List[float]:
    """51 spectrum values, the DC component then harmonics 1 to 50, with the given total
    harmonic distortion spread over the harmonics in `shape`. Each is printed as the relay
    prints it: an unsigned 16-bit fraction of 32768, shown as a signed one with 6 decimals,
    so a value of 1 or more comes out negative."""
    norm = math.sqrt(sum(size * size for size in shape.values()))
    values = [0.0] * 51
    values[1] = fundamental
    for harmonic, size in shape.items():
        values[harmonic] = fundamental * thd * size / norm
    printed = []
    for value in values:
        raw = min(max(int(round(value * 32768)), 0), 0xFFFF)
        signed = raw - 0x10000 if raw >= 0x8000 else raw
        printed.append(float("%.6f" % (signed / 32768)))
    return printed


def parse_json(body: bytes) -> Dict[str, Any]:
    try:
        value = json.loads(body)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def parse_groups(value: Any) -> List[int]:
    """The group of each channel, 0-based, from [1, 1, 1, 2] or "1,1,1,2"."""
    items = value.split(",") if isinstance(value, str) else value
    try:
        groups = [int(item) for item in items]
    except (TypeError, ValueError):
        groups = []
    if len(groups) != CHANNELS or not all(1 <= g <= CHANNELS for g in groups):
        raise ValueError(f"give the group (1 to 4) of each of the 4 channels, such as 1,1,1,2, not {value!r}")
    return [g - 1 for g in groups]


def chip_mode_name(chip: int, cause: int) -> str:
    """A mode the measuring chip reports, as the API names it."""
    suffix = f"_{CAUSE_NAMES[cause]}" if cause in CAUSE_NAMES else ""
    if chip == CHIP_FAULT:
        return "fault" + suffix
    if chip == CHIP_MANUAL:
        return "local_control"
    if chip == CHIP_TIMETABLE:
        return "timetable"
    if chip == CHIP_AUTO:
        return "managed" + suffix
    return "manual_override"


def busy() -> Reply:
    return 500, {"error": {"code": "BUSY", "message": "BUSY"}}


def no_data() -> Reply:
    return 500, {"error": {"code": "NO_DATA", "message": "NO DATA"}}


def refused(status: int, reason: str) -> Reply:
    """How the relay's group routes refuse a request."""
    return status, {"error": reason}


class Device:
    """What both simulated devices share: injected faults, request counts and test control."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.busy = 0  # answer the next n API requests with BUSY
        self.drop = 0  # close the connection on the next n API requests
        self.delay = 0.0  # seconds to wait before each API answer
        self.in_flight = 0  # API requests being answered right now
        self.max_in_flight = 0  # the most at any one time, for tests of request queuing
        self.requests: Dict[str, int] = {}  # "METHOD /path": how many came, for tests

    def take_fault(self) -> Optional[str]:
        with self.lock:
            if self.drop > 0:
                self.drop -= 1
                return "drop"
            if self.busy > 0:
                self.busy -= 1
                return "busy"
            return None

    def count(self, method: str, path: str) -> None:
        with self.lock:
            key = f"{method} {path}"
            self.requests[key] = self.requests.get(key, 0) + 1

    def control(self, actions: Mapping[str, Any]) -> None:
        with self.lock:
            for name in ("busy", "drop"):
                if name in actions:
                    setattr(self, name, int(actions[name]))
            if "delay" in actions:
                self.delay = float(actions["delay"])
            if actions.get("clear_requests"):
                self.requests.clear()

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> Reply:
        raise NotImplementedError

    def state(self) -> Dict[str, Any]:
        raise NotImplementedError

    def close(self) -> None:
        """Stop any background work."""


class RelayDevice(Device):
    """An iON Smart Relay: four monitored channels, each with a relay, in relay groups.

    Each channel belongs to a group, 1 to 4 (--groups, or "groups" in control()).
    A group exists while a channel is in it, its relays switch together, and it
    has one mode. Two chips share the work, as on the device. The measuring chip
    switches the relays, and either lets the network chip drive them or drives
    them itself: demand management ("managed"), its own timetable, a switch on
    the panel ("local_control") or a protection trip ("fault"). When the network
    chip drives a group, the group follows the schedule ("schedule"), the
    schedule with a switch command on top until the schedule's next event
    ("schedule_override", only with timetable_overrides) or switch commands
    ("manual_override").
    """

    # Load per channel while its relay is on: amps, power factor, and +1 for
    # a consumer or -1 for a generator (an inverter exporting power).
    LOADS = [(4.2, 0.95, 1), (1.6, 0.98, -1), (9.8, 0.90, 1), (0.7, 0.85, 1)]

    def __init__(
        self,
        groups: Sequence[int] = (1, 2, 3, 4),
        passcode: Optional[str] = None,
        refresh: float = 3.0,
        apply_delay: float = 1.0,
        timetable_overrides: bool = False,
        not_ready: float = 0.0,
        serial: str = "SIM00001",
        firmware: str = "2.3.0",
        controller: str = "1.4.2",
        seed: int = 0,
    ) -> None:
        super().__init__()
        self.passcode = passcode
        self.refresh = refresh  # seconds between live-data updates
        self.apply_delay = apply_delay  # seconds before relays follow a command, and a mode change settles
        self.timetable_overrides = timetable_overrides  # a group on its schedule takes switch commands
        self.ready_at = time.monotonic() + not_ready  # /api/relays and its modes answer 503 until then
        self.command_timeout = 10.0  # seconds before the relay gives up on a switch command
        self.transition_timeout = 10.0  # ... and on a mode change
        self.serial = serial
        self.firmware = firmware  # the network chip's firmware
        self.controller = controller  # the measuring chip's firmware
        self.rng = random.Random(seed)
        # Per channel, as the firmware keeps them. A group shows its first channel's values.
        self.group = parse_groups(groups)
        self.on = [True, True, False, False]  # what the relays are
        self.chip = [CHIP_EXTERN] * CHANNELS  # the measuring chip's mode
        self.cause = [0] * CHANNELS  # its cause, for a fault or demand management
        self.manual = [False] * CHANNELS  # the network chip's mode: manual (True) or schedule (False)
        self.manual_target = list(self.on)
        self.timetable = list(self.on)  # what the schedule wants now
        self.override = [False] * CHANNELS  # a switch command on top of the schedule
        self.override_target = list(self.on)
        self.pending: List[Optional[bool]] = [None] * CHANNELS  # a switch command not carried out yet
        self.pending_deadline = [0.0] * CHANNELS
        self.stuck = [False] * CHANNELS  # the measuring chip ignores every command, for timeouts
        # Per group: a mode change on its way (mode, when it settles, when the relay gives up),
        # and since when the relays have differed from what the group wants.
        self.transition: List[Optional[Tuple[str, float, float]]] = [None] * CHANNELS
        self.moving_since: List[Optional[float]] = [None] * CHANNELS
        self.data_state = "fresh"
        self.energy_in = [125000.0, 0.0, 830500.0, 4200.0]  # Wh
        self.energy_out = [0.0, 64000.0, 0.0, 0.0]
        self.logs: Dict[str, List[Dict[str, Any]]] = {SYSTEM_LOG: [], PQ_LOG: []}
        self.log_sizes = {SYSTEM_LOG: SYSTEM_LOG_SIZE, PQ_LOG: PQ_LOG_SIZE}
        self.file_reader = threading.Lock()  # the device reads one log record at a time
        self.file_read_time = 0.05
        self.damaged: set = set()  # (log, index) of records that fail their checksum
        self.unanswered = 0  # the next n record reads fail as if the measuring chip didn't answer
        self.commands: List[Dict[str, Any]] = []  # commands received, for tests
        self._live: Dict[str, Any] = {}
        self._live_slot: Optional[int] = None
        self._align_groups()
        booted = now_ms()
        self.log_system("POWERUP", booted)
        self.log_system("SYNCHRONIZED", booted + 50)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="relay-sim", daemon=True)
        self._thread.start()

    # Groups

    def members(self, g: int) -> List[int]:
        """The channels of group g (0-based), in order."""
        return [ch for ch in range(CHANNELS) if self.group[ch] == g]

    def existing(self) -> List[int]:
        """The groups with channels, in order."""
        return sorted(set(self.group))

    def groups_of(self, keys: Any) -> List[int]:
        """Existing groups (0-based) from a list or the keys of a mapping of group numbers."""
        found = []
        for key in keys:
            g = int(key) - 1
            if g in self.group and g not in found:
                found.append(g)
        return found

    def relay_byte(self, ch: int) -> int:
        return self.cause[ch] | (self.chip[ch] << 1) | int(self.on[ch])

    def relay_bytes(self) -> List[int]:
        return [self.relay_byte(ch) for ch in range(CHANNELS)]

    def target(self, ch: int) -> bool:
        """What the network chip wants a channel's relay to be."""
        if self.manual[ch]:
            return self.manual_target[ch]
        if self.override[ch]:
            return self.override_target[ch]
        return self.timetable[ch]

    def mode_name(self, g: int) -> str:
        """The group's mode, as GET /api/relays/modes reports it."""
        members = self.members(g)
        if not members:
            return "unknown"
        lead = members[0]
        if self.chip[lead] == CHIP_EXTERN:
            if self.manual[lead]:
                return "manual_override"
            return "schedule_override" if self.override[lead] else "schedule"
        return chip_mode_name(self.chip[lead], self.cause[lead])

    def locked(self, g: int) -> bool:
        return self.chip[self.members(g)[0]] in (CHIP_MANUAL, CHIP_FAULT)

    def reached(self, g: int, mode: str) -> bool:
        """Whether group g is in `mode`, a mode the API commands."""
        chip = self.chip[self.members(g)[0]]
        return chip == CHIP_AUTO if mode == "managed" else chip == CHIP_EXTERN

    def _set(self, g: int, **values: Any) -> None:
        for ch in self.members(g):
            for name, value in values.items():
                getattr(self, name)[ch] = value

    def _align_groups(self) -> None:
        """Every channel takes its group's state: that of the group's first channel."""
        for g in self.existing():
            lead, *rest = self.members(g)
            for ch in rest:
                for name in (
                    "on", "chip", "cause", "manual", "manual_target", "timetable", "override",
                    "override_target", "pending", "pending_deadline", "stuck",
                ):
                    getattr(self, name)[ch] = getattr(self, name)[lead]
        for g in range(CHANNELS):
            if g not in self.group:
                self.transition[g] = self.moving_since[g] = None

    def regroup(self, groups: Sequence[int]) -> None:
        """New groups (0-based, per channel). A channel takes the state of its new group's first channel."""
        with self.lock:
            before, old = list(self.on), self.relay_bytes()
            self.group = list(groups)
            self._align_groups()
            if self.on != before:
                self.log_system("RELAYCHANGED", now_ms(), old, self.relay_bytes())

    # Relay mechanics

    def _run(self) -> None:
        while not self._stop.wait(0.02):
            self.tick()

    def tick(self) -> None:
        """Settle mode changes, move relays, and end switch commands that are done or timed out."""
        with self.lock:
            now = time.monotonic()
            for g in range(CHANNELS):
                self._settle(g, now)
            for g in self.existing():
                self._move(g, now)
            for ch in range(CHANNELS):
                if self.pending[ch] is not None and (self.on[ch] == self.pending[ch] or now >= self.pending_deadline[ch]):
                    self.pending[ch] = None

    def _settle(self, g: int, now: float) -> None:
        step = self.transition[g]
        if step is None:
            return
        mode, due, deadline = step
        members = self.members(g)
        if not members or self.reached(g, mode) or now >= deadline:  # done, or the relay gave up
            self.transition[g] = None
            return
        if now < due or self.stuck[members[0]]:
            return
        # The measuring chip takes no command in its own timetable mode, and a locked group
        # takes only manual_override, which releases it. The relays stay as they are.
        chip = self.chip[members[0]]
        if mode == "managed":
            if chip == CHIP_EXTERN:
                self._set(g, chip=CHIP_AUTO, cause=0)
        elif chip == CHIP_AUTO or (chip in (CHIP_MANUAL, CHIP_FAULT) and mode == "manual_override"):
            self._set(g, chip=CHIP_EXTERN, cause=0)
        if self.reached(g, mode):
            self.transition[g] = None

    def _move(self, g: int, now: float) -> None:
        members = self.members(g)
        lead = members[0]
        want = self.target(lead)
        if self.chip[lead] != CHIP_EXTERN or self.stuck[lead] or all(self.on[ch] == want for ch in members):
            self.moving_since[g] = None
            return
        if self.moving_since[g] is None:
            self.moving_since[g] = now
        if now - self.moving_since[g] < self.apply_delay:
            return
        old = self.relay_bytes()
        self._set(g, on=want)
        self.moving_since[g] = None
        self.log_system("RELAYCHANGED", now_ms(), old, self.relay_bytes())

    def _trip(self, g: int, chip: int, cause: int, on: bool) -> None:
        """The measuring chip takes over a group, with its relays as given."""
        old, before = self.relay_bytes(), list(self.on)
        self._set(g, chip=chip, cause=cause, on=on)
        if self.on != before:
            self.log_system("RELAYCHANGED", now_ms(), old, self.relay_bytes())

    def close(self) -> None:
        self._stop.set()

    # Logs

    def log_system(
        self, kind: str, ms: int, old: Optional[List[int]] = None, new: Optional[List[int]] = None
    ) -> None:
        if kind == "RELAYCHANGED":  # the four relay bytes before and after, then four zero bytes
            oldvalue = bytes((old or self.relay_bytes()) + [0] * 4).hex().upper()
            newvalue = bytes((new or self.relay_bytes()) + [0] * 4).hex().upper()
        else:  # POWERUP, SYNCHRONIZED, TIMECHANGED: the clock before, the time after
            oldvalue, newvalue = clock_hex(ms), ms_hex(ms)
        record = {"utc": ms, "type": kind, "state": 0, "newvalue": newvalue, "oldvalue": oldvalue}
        self._append(SYSTEM_LOG, record)

    def log_pq(self, channel: int, kind: str, duration_ms: int, volts: float, dvss: float) -> None:
        record = {
            "utc": now_ms(),
            "duration": int(duration_ms),
            "channel": channel - 1,  # the log counts channels from 0
            "type": kind,
            "value": round(volts, 2),
            "dvss": round(dvss, 2),
        }
        self._append(PQ_LOG, record)

    def _append(self, log: str, record: Dict[str, Any]) -> None:
        with self.lock:
            records = self.logs[log]
            records.append({"index": len(records), **record})

    # Live data

    def live(self) -> Dict[str, Any]:
        """The live page. The device refreshes it every `refresh` seconds."""
        with self.lock:
            slot = int(time.time() // self.refresh)
            if slot != self._live_slot:
                self._live = self._measure(slot)
                self._live_slot = slot
            return self._live

    def _measure(self, slot: int) -> Dict[str, Any]:
        t = slot * self.refresh
        dt = 0.0 if self._live_slot is None else (slot - self._live_slot) * self.refresh
        rows = []
        for ch, (amps, pf, sign) in enumerate(self.LOADS):
            volts = 230.0 + 2.5 * math.sin(t / 97.0 + ch)
            current = amps * (1 + 0.03 * math.sin(t / 41.0 + 2 * ch)) if self.on[ch] else 0.0
            power = sign * volts * current * pf
            if power > 0:
                self.energy_in[ch] += power * dt / 3600
            else:
                self.energy_out[ch] -= power * dt / 3600
            watts = int(round(power))
            rows.append({
                "time": int(t * 1000),
                "eap": int(self.energy_in[ch]),
                "eam": int(self.energy_out[ch]),
                "freq": round(50.0 + 0.02 * math.sin(t / 13.0), 3),
                "vrms": round(volts, 2),
                "irms": round(current, 3),
                "pactive": watts,
                "papparent": int(round(volts * current)),
                "pfactor": round(pf * sign, 3) if current else 0.0,
                "pap": max(watts, 0),
                "pam": max(-watts, 0),
                "phase": 0.0,
                "vsgh1": round(volts, 2),
                "vsgh2n": round(volts * 0.02, 2),
                "vthds": round(0.021 + 0.004 * ch, 3),
                "isgh1": round(current, 3),
                "isgh2n": round(current * 0.1, 3),
                "ithds": 0.12 if current else 0.0,
                "flag": 0,
                "relay": self.relay_byte(ch),
                "vh1_real": round(volts, 2),
                "vh1_imag": 0.0,
                "ih1_real": round(current, 3),
                "ih1_imag": 0.0,
            })
        return {"vrms_pe": 0.52, "m_data": rows}

    # The real relay's spectrum scale isn't documented: these full-scale values only make
    # the simulated numbers plausible.
    VOLTS_FULL_SCALE = 650.0
    AMPS_FULL_SCALE = 64.0
    VOLTAGE_SHAPE = {3: 0.6, 5: 0.7, 7: 0.3, 9: 0.12, 11: 0.1, 13: 0.08}
    CURRENT_SHAPE = {3: 0.8, 5: 0.45, 7: 0.25, 9: 0.12, 11: 0.06}

    def spectrum(self) -> Dict[str, Any]:
        """The spectrum page: each channel's voltage and current, from the live data,
        with the live data's total harmonic distortion."""
        page: Dict[str, Any] = {}
        for ch, row in enumerate(self.live()["m_data"]):
            page[f"fft_v{ch}"] = fft_values(row["vrms"] / self.VOLTS_FULL_SCALE, row["vthds"], self.VOLTAGE_SHAPE)
            page[f"fft_i{ch}"] = fft_values(row["irms"] / self.AMPS_FULL_SCALE, row["ithds"], self.CURRENT_SHAPE)
        return page

    def meta(self) -> Dict[str, Any]:
        return {
            "dataState": self.data_state,
            "relayManualState": [1 if manual else 0 for manual in self.manual],
            "fwStatus": "FW_IDLE",
            "fwCurrentRecordNumber": 0,
            "fwTotalRecords": 0,
            "fwVersion": self.controller,
        }

    def page_info(self) -> Dict[str, Any]:
        index = [0] * 16  # records written to each log since the device was made
        index[6] = len(self.logs[PQ_LOG])
        index[7] = len(self.logs[SYSTEM_LOG])
        return {"serial_number": self.serial, "versao": self.controller, "clock": iso_utc(now_ms()), "index": index}

    # HTTP API

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> Reply:
        if not path.startswith("/api/"):
            return (200, "<!doctype html><title>iON Smart Relay</title>") if method == "GET" else (404, None)
        if path == "/api/deviceInfo":  # open even when a passcode is set
            if method != "GET":
                return 405, None
            return 200, {
                "interfaces": ["eth", "wifi"],
                "authEnabled": self.passcode is not None,
                "fwVersion": self.firmware,
                "ctrlVersion": self.controller,
            }
        if self.passcode is not None and headers.get("X-API-Key") != self.passcode:
            return 401, {"error": "Unauthorized"}
        routes: Dict[str, Dict[str, Any]] = {
            "/api/readInfo": {"POST": self.read_info},
            "/api/readFile": {"POST": self.read_file},
            "/api/relays": {"GET": self.get_relays, "PATCH": self.patch_relays},
            "/api/relays/modes": {
                "GET": self.get_modes,
                "POST": lambda b: self.set_modes(b, every_group=True),
                "PATCH": lambda b: self.set_modes(b, every_group=False),
            },
            "/api/relays/groups": {
                "GET": self.get_groups,
                "POST": lambda b: self.set_groups(b, every_channel=True),
                "PATCH": lambda b: self.set_groups(b, every_channel=False),
            },
        }
        # Unknown routes, among them the old command routes, answer 404: the clients must not use them.
        methods = routes.get(path)
        handler = None if methods is None else methods.get(method)
        if handler is None:
            # Like the device: its catch-all for GET answers 404 under /api/; other methods 405 on a known route.
            return (404, None) if methods is None or method == "GET" else (405, None)
        return handler(body)

    def ready(self) -> bool:
        """False while the relay starts: until it has read its measuring chip."""
        return time.monotonic() >= self.ready_at

    def read_info(self, body: bytes) -> Reply:
        if len(body) > 63:  # the device reads at most 63 bytes of this request
            return 404, None
        page = parse_json(body).get("page")
        with self.lock:
            if page == "pageInfo":
                data = self.page_info()
            elif page == "pageMData":
                data = dict(self.live())
            elif page == "pageFFTData":
                data = self.spectrum()
            else:  # the other pages are not simulated
                return 404, None
            data["_meta"] = self.meta()
            return 200, data

    def read_file(self, body: bytes) -> Reply:
        if len(body) > 127:
            return 404, None
        request = parse_json(body)
        name = request.get("fn")
        if name not in self.logs:
            return no_data() if name in ARCHIVES else (404, None)  # archives are not simulated
        if not self.file_reader.acquire(blocking=False):
            return busy()
        try:
            time.sleep(self.file_read_time)
            with self.lock:
                records = self.logs[name]
                index = request.get("index", len(records) - 1)
                oldest = max(0, len(records) - self.log_sizes[name])
                if not isinstance(index, int) or not oldest <= index < len(records):
                    return no_data()
                if (name, index) in self.damaged:  # what the device says when a record fails its checksum
                    return 500, {"error": {"code": "ERROR", "message": "DATA ERROR"}}
                if self.unanswered > 0:  # ... and when its measuring chip doesn't answer in time
                    self.unanswered -= 1
                    return 500, {"error": {"code": "ERROR", "message": "ERROR"}}
                key = "logevents" if name == SYSTEM_LOG else "logevepqi"
                return 200, {key: records[index]}
        finally:
            self.file_reader.release()

    def relays_answer(self) -> Dict[str, Any]:
        desired: Dict[str, Any] = {}
        reported: Dict[str, Any] = {}
        for g in self.existing():
            lead = self.members(g)[0]
            desired[f"group_{g + 1}"] = self.pending[lead]
            reported[f"group_{g + 1}"] = self.on[lead]
        return {"desired": desired, "reported": reported}

    def modes_answer(self) -> Dict[str, Any]:
        answer: Dict[str, Any] = {}
        for g in self.existing():
            step = self.transition[g]
            answer[f"group_{g + 1}"] = {"reported": self.mode_name(g), "desired": step[0] if step else None}
        return answer

    def get_relays(self, body: bytes) -> Reply:
        if not self.ready():
            return refused(503, "relay subsystem not ready")
        with self.lock:
            return 200, self.relays_answer()

    def patch_relays(self, body: bytes) -> Reply:
        """Switch groups: {"desired": {"group_1": true}}, or the same keys at the top level."""
        if not self.ready():
            return refused(503, "relay subsystem not ready")
        if len(body) > 255:
            return 500, None
        request = parse_json(body)
        scope = request["desired"] if isinstance(request.get("desired"), dict) else request
        with self.lock:
            wanted: Dict[int, bool] = {}
            for g in range(CHANNELS):
                value = scope.get(f"group_{g + 1}")
                if not isinstance(value, bool):
                    continue
                if g not in self.group:
                    return refused(400, f"group_{g + 1} has no channels")
                wanted[g] = value
            if not wanted:
                return refused(400, "no group_N commands")
            self.log_command("PATCH", "/api/relays", request)
            deadline = time.monotonic() + self.command_timeout
            for g, on in wanted.items():
                for ch in self.members(g):
                    if self.on[ch] == on:
                        self.pending[ch] = None
                        continue
                    self.pending[ch], self.pending_deadline[ch] = on, deadline
                    if self.manual[ch]:
                        self.manual_target[ch] = on
                    elif self.timetable_overrides:  # until the schedule's next event
                        self.override[ch], self.override_target[ch] = True, on
                    else:  # a group on its schedule drops the command, without a word
                        self.pending[ch] = None
            return 202, self.relays_answer()

    def get_modes(self, body: bytes) -> Reply:
        if not self.ready():
            return refused(503, "relay subsystem not ready")
        with self.lock:
            return 200, self.modes_answer()

    def set_modes(self, body: bytes, every_group: bool) -> Reply:
        """{"group_1": "manual_override", ...}: PATCH changes the groups given, POST takes every group.
        Nothing changes unless every group given can take its mode."""
        if not self.ready():
            return refused(503, "relay subsystem not ready")
        if len(body) > 383:
            return 500, None
        request = parse_json(body)
        with self.lock:
            wanted: Dict[int, str] = {}
            for g in self.existing():
                name = request.get(f"group_{g + 1}")
                if not isinstance(name, str):
                    continue
                if name not in COMMANDABLE:
                    return refused(409, f"group_{g + 1}: '{name}' not commandable")
                wanted[g] = name
            for g in self.existing():
                if g not in wanted:
                    if every_group:
                        return refused(400, f"group_{g + 1} mode is required")
                    continue
                if self.locked(g) and wanted[g] != "manual_override":
                    reason = f"group_{g + 1} is locked (fault/local_control); only 'manual_override' is accepted"
                    return refused(409, reason)
                step = self.transition[g]
                if step is not None and step[0] != wanted[g]:
                    return refused(409, f"group_{g + 1} has a pending transition to '{step[0]}'; try again shortly")
            if not wanted:
                return refused(400, "no group modes provided")
            self.log_command("POST" if every_group else "PATCH", "/api/relays/modes", request)
            now = time.monotonic()
            for g, name in wanted.items():
                self._command_mode(g, name, now)
            return 202, self.modes_answer()

    def _command_mode(self, g: int, mode: str, now: float) -> None:
        self._set(g, override=False)
        if mode == "managed":  # demand management drives the group: no switch command is kept
            self._set(g, pending=None)
        else:  # schedule follows the schedule's present state; manual_override keeps the relays as they are
            manual = mode == "manual_override"
            for ch in self.members(g):
                self.manual[ch] = manual
                if manual:
                    self.manual_target[ch], self.pending[ch] = self.on[ch], None
        if self.reached(g, mode):  # already driven that way: a change between schedule and manual is instant
            self.transition[g] = None
            return
        step = self.transition[g]
        due = step[1] if step is not None else now + self.apply_delay  # asked again: the same change
        self.transition[g] = (mode, due, now + self.transition_timeout)

    def groups_answer(self) -> Dict[str, Any]:
        return {f"channel_{ch + 1}": f"group_{self.group[ch] + 1}" for ch in range(CHANNELS)}

    def get_groups(self, body: bytes) -> Reply:
        with self.lock:
            return 200, self.groups_answer()

    def set_groups(self, body: bytes, every_channel: bool) -> Reply:
        """Installer setup, which the clients never send: {"channel_1": "group_1", ...}."""
        request = parse_json(body)
        with self.lock:
            groups = list(self.group)
            for ch in range(CHANNELS):
                value = request.get(f"channel_{ch + 1}")
                if value is None and not every_channel:
                    continue
                number = value[len("group_"):] if isinstance(value, str) and value.startswith("group_") else ""
                if not number.isdigit() or not 1 <= int(number) <= CHANNELS:
                    return 400, {"error": {"code": "ERROR", "message": "ERROR", "details": "Invalid group mapping"}}
                groups[ch] = int(number) - 1
            self.log_command("POST" if every_channel else "PATCH", "/api/relays/groups", request)
            self.regroup(groups)
            return 200, self.groups_answer()

    def log_command(self, method: str, path: str, body: Any) -> None:
        self.commands.append({"at": time.monotonic(), "method": method, "path": path, "body": body})

    # Test control

    def control(self, actions: Mapping[str, Any]) -> None:
        """Actions: busy, drop, delay, clear_requests (see Device);
        groups ([1, 1, 1, 2]: the group of each channel); timetable ({group: on}:
        the schedule's next event, which also ends a schedule_override); fault
        ({group: cause}: a protection trips and opens the relays; the cause is
        one of CAUSES or "" for none); local_control ({group: on}: someone
        switches the group on the panel); chip_mode ({group: "managed_demandcontrol"}:
        what the measuring chip reports, also "managed", "timetable", "local_control",
        "fault_<cause>"); stuck ([groups]: the measuring chip ignores every command
        for them, for timeouts; [] for none); timetable_overrides; not_ready
        (seconds of 503 answers from now); command_timeout and transition_timeout
        (seconds before the relay gives up); pq_event (an event or a list);
        pq_burst (n random events); system_event (a type or a list); damage
        ([{"log": "EVENTS", "index": 3}]: those records fail their checksum);
        unanswered (the next n record reads fail as if the measuring chip didn't
        answer); log_sizes ({log: records kept}); passcode; data_state;
        apply_delay; file_read_time; refresh (seconds between new readings);
        clear_commands."""
        super().control(actions)
        with self.lock:
            if "groups" in actions:
                self.regroup(parse_groups(actions["groups"]))
            if "unanswered" in actions:
                self.unanswered = int(actions["unanswered"])
            for record in actions.get("damage", []):
                self.damaged.add((str(record["log"]), int(record["index"])))
            for log, size in actions.get("log_sizes", {}).items():
                self.log_sizes[str(log)] = int(size)
            if "stuck" in actions:
                chosen = self.groups_of(actions["stuck"])
                self.stuck = [self.group[ch] in chosen for ch in range(CHANNELS)]
            timetable = actions.get("timetable", {})
            for g in self.groups_of(timetable):
                self._set(g, timetable=bool(timetable[_key(timetable, g)]), override=False)
            faults = actions.get("fault", {})
            for g in self.groups_of(faults):
                self._trip(g, CHIP_FAULT, CAUSES.get(str(faults[_key(faults, g)]), 0), on=False)
            local = actions.get("local_control", {})
            for g in self.groups_of(local):
                self._trip(g, CHIP_MANUAL, 0, on=bool(local[_key(local, g)]))
            chip_modes = actions.get("chip_mode", {})
            for g in self.groups_of(chip_modes):
                chip, cause = _chip_mode(str(chip_modes[_key(chip_modes, g)]))
                lead = self.members(g)[0]
                self._trip(g, chip, cause, on=False if chip == CHIP_FAULT else self.on[lead])
            if "timetable_overrides" in actions:
                self.timetable_overrides = bool(actions["timetable_overrides"])
            if "not_ready" in actions:
                self.ready_at = time.monotonic() + float(actions["not_ready"])
            for name in ("command_timeout", "transition_timeout"):
                if name in actions:
                    setattr(self, name, float(actions[name]))
            events = actions.get("pq_event", [])
            for e in events if isinstance(events, list) else [events]:
                self.log_pq(
                    int(e.get("channel", 1)),
                    str(e.get("type", "DIP")),
                    int(e.get("duration", 120)),
                    float(e.get("value", 196.0)),
                    float(e.get("dvss", 4.0)),
                )
            for _ in range(int(actions.get("pq_burst", 0))):
                self.log_pq(
                    self.rng.randint(1, CHANNELS),
                    self.rng.choice(PQ_TYPES),
                    self.rng.randint(10, 2000),
                    self.rng.uniform(150.0, 260.0),
                    self.rng.uniform(0.5, 9.0),
                )
            kinds = actions.get("system_event", [])
            for kind in kinds if isinstance(kinds, list) else [kinds]:
                self.log_system(str(kind), now_ms())
            for name in ("passcode", "data_state"):
                if name in actions:
                    setattr(self, name, actions[name])
            for name in ("apply_delay", "file_read_time", "refresh"):
                if name in actions:
                    setattr(self, name, float(actions[name]))
            if actions.get("clear_commands"):
                self.commands.clear()

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "device": "relay",
                "groups": [g + 1 for g in self.group],
                "on": list(self.on),
                "modes": {f"group_{g + 1}": self.mode_name(g) for g in self.existing()},
                "transitions": {f"group_{g + 1}": step[0] for g, step in enumerate(self.transition) if step},
                "manual": list(self.manual),
                "timetable": list(self.timetable),
                "pending": list(self.pending),
                "relay_bytes": self.relay_bytes(),
                "counts": {name: len(records) for name, records in self.logs.items()},
                # "at" is a monotonic clock in seconds: compare entries, not wall time.
                "commands": [dict(c, at=round(c["at"], 3)) for c in self.commands],
                "requests": dict(self.requests),
            }


def _key(mapping: Mapping[Any, Any], g: int) -> Any:
    """The key of group g (0-based) in a control mapping: "1" from JSON, or 1 from Python."""
    return str(g + 1) if str(g + 1) in mapping else g + 1


def _chip_mode(name: str) -> Tuple[int, int]:
    """The measuring chip's mode and cause for a reported mode name, such as "fault_overvoltage"."""
    for prefix, chip in (("managed", CHIP_AUTO), ("fault", CHIP_FAULT)):
        if name == prefix or name.startswith(prefix + "_"):
            cause = name[len(prefix) + 1:]
            if cause and cause not in CAUSES:
                raise ValueError(f"unknown cause {cause!r}")
            return chip, CAUSES.get(cause, 0)
    chips = {"timetable": CHIP_TIMETABLE, "local_control": CHIP_MANUAL, "extern": CHIP_EXTERN}
    if name not in chips:
        raise ValueError(f"unknown measuring-chip mode {name!r}")
    return chips[name], 0


class HANblueDevice(Device):
    """A HANblue meter reader on a single-phase or three-phase meter."""

    def __init__(self, phases: int = 3, refresh: float = 60.0) -> None:
        super().__init__()
        if phases not in (1, 3):
            raise ValueError("phases must be 1 or 3")
        self.phases = phases
        self.refresh = refresh  # seconds between meter reads
        self.fixed: Optional[Dict[str, Any]] = None  # a snapshot set by a test, served as it is
        self.cloud = {"thing_name": "sim-hanblue-0001", "publish_frequency": 60, "mqtt_connected": True}
        self.supply_on = True  # the meter's own breaker
        self.imported = [2_481_000_000.0, 1_203_000_000.0, 655_000_000.0]  # mWh, tariffs 1-3
        self.exported = [12_000_000.0, 3_000_000.0, 0.0]
        self.reactive = [310_000_000.0, 95_000_000.0]  # mvarh imported, exported
        self._snapshot: Dict[str, Any] = {}
        self._slot: Optional[int] = None

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> Reply:
        if method == "GET" and path == "/api/meter/snapshot":
            return 200, self.snapshot()
        if method == "GET" and path == "/api/cloud/status":
            return 200, dict(self.cloud)
        if method == "GET" and not path.startswith("/api/"):
            return 200, "<!doctype html><title>HANblue</title>"
        return 302, None  # the device sends unknown paths to its home page

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            if self.fixed is not None:
                return self.fixed
            slot = int(time.time() // self.refresh)
            if slot != self._slot:
                self._snapshot = self._measure(slot)
                self._slot = slot
            return self._snapshot

    def _measure(self, slot: int) -> Dict[str, Any]:
        """One meter read, in the units the meter reader sends: mV, mA, mW,
        mVA, mvar, mWh, mvarh and power factor in 1/10000."""
        t = slot * self.refresh
        dt = 0.0 if self._slot is None else (slot - self._slot) * self.refresh
        hour = datetime.fromtimestamp(t, timezone.utc).hour
        tariff = 1 if hour < 8 or hour >= 22 else (3 if 9 <= hour < 11 or 18 <= hour < 21 else 2)
        phases: Dict[str, Any] = {}
        watts = volt_amps = tenths_of_amps = 0
        for n in range(self.phases):
            dv = round(10 * (231.0 + 2.0 * math.sin(t / 300.0 + n)))  # tenths of a volt
            da = round(10 * (6.0 + 2.5 * math.sin(t / 600.0 + 2 * n))) if self.supply_on else 0
            p = round(dv * da / 100 * 0.93)
            phases[f"l{n + 1}"] = {
                "voltage": dv * 100,
                "activeCurrent": da * 100,
                "activePower": p * 1000,
                "powerFactor": 9300 if da else 0,
            }
            watts += p
            volt_amps += dv * da / 100
            tenths_of_amps += da
        reactive = math.sqrt(max(volt_amps**2 - watts**2, 0.0))
        self.imported[tariff - 1] += watts * dt / 3.6
        self.reactive[0] += reactive * dt / 3.6
        total = {
            "activePower": watts * 1000,
            "apparentPower": int(volt_amps * 1000),
            "reactivePower": int(reactive * 1000),
            "activeCurrent": tenths_of_amps * 100,
            "powerFactor": 9300 if watts else 0,
            "cumulativeEnergyImported": whole_wh(sum(self.imported)),
            "cumulativeEnergyExported": whole_wh(sum(self.exported)),
            "reactiveEnergyImported": whole_wh(self.reactive[0]),
            "reactiveEnergyExported": whole_wh(self.reactive[1]),
        }
        tariffs: Dict[str, Any] = {"activeTariff": tariff}
        for n in range(6):  # meters have six tariff registers; unused ones read zero
            imported = self.imported[n] if n < 3 else 0.0
            exported = self.exported[n] if n < 3 else 0.0
            tariffs[f"t{n + 1}"] = {"imported": whole_wh(imported), "exported": whole_wh(exported)}
        return {"time": int(t), "dcp": {"onOff": self.supply_on}, "total": total, "phases": phases, "tariffs": tariffs}

    def control(self, actions: Mapping[str, Any]) -> None:
        """Actions: busy, drop, delay, clear_requests (see Device); snapshot
        (served as it is until set to null); supply_on; mqtt_connected; refresh."""
        super().control(actions)
        with self.lock:
            if "snapshot" in actions:
                self.fixed = actions["snapshot"]
            if "supply_on" in actions:
                self.supply_on = bool(actions["supply_on"])
                self._slot = None
            if "mqtt_connected" in actions:
                self.cloud["mqtt_connected"] = bool(actions["mqtt_connected"])
            if "refresh" in actions:
                self.refresh = float(actions["refresh"])
                self._slot = None

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "device": "hanblue",
                "phases": self.phases,
                "supply_on": self.supply_on,
                "snapshot": self.snapshot(),
                "requests": dict(self.requests),
            }


# The device's own texts for errors it answers without a JSON body.
ERROR_TEXT = {
    404: "Nothing matches the given URI",
    405: "Request method for this URI is not handled by server",
    500: "Internal Server Error",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 5  # seconds an idle connection stays open
    server: "SimServer"

    def setup(self) -> None:
        if isinstance(self.request, ssl.SSLSocket):
            self.request.settimeout(self.timeout)
            self.request.do_handshake()  # here, so one slow client can't hold up the others
        super().setup()

    def handle(self) -> None:
        if not isinstance(self.request, ssl.SSLSocket) and self._starts_with_tls():
            # A device serving plain HTTP reads a TLS hello as a bad request and hangs up at once.
            self.wfile.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        super().handle()

    def _starts_with_tls(self) -> bool:
        try:
            return self.request.recv(1, socket.MSG_PEEK) == b"\x16"  # a TLS handshake record
        except OSError:
            return False

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_PATCH(self) -> None:
        self._serve("PATCH")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_DELETE(self) -> None:
        self._serve("DELETE")

    def _serve(self, method: str) -> None:
        device = self.server.device
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        if path == "/__sim/state" and method == "GET":
            return self._reply(200, self._sim_state())
        if path == "/__sim/control" and method == "POST":
            device.control(parse_json(body))
            return self._reply(200, self._sim_state())
        device.count(method, path)
        with device.lock:
            device.in_flight += 1
            device.max_in_flight = max(device.max_in_flight, device.in_flight)
        try:
            fault = device.take_fault()
            if fault == "drop":  # close the connection without answering
                self.close_connection = True
                return
            if device.delay:
                time.sleep(device.delay)
            status, payload = busy() if fault == "busy" else device.handle(method, path, self.headers, body)
        finally:
            with device.lock:
                device.in_flight -= 1
        self._reply(status, payload)

    def _sim_state(self) -> Dict[str, Any]:
        device = self.server.device
        with device.lock:
            # "now" is the clock of the commands' "at", for tests in another process.
            state = dict(device.state(), in_flight=device.in_flight, max_in_flight=device.max_in_flight)
            return dict(state, now=round(time.monotonic(), 3))

    def _reply(self, status: int, payload: Any) -> None:
        if isinstance(payload, (dict, list)):
            data, kind = json.dumps(payload, separators=(",", ":")).encode(), "application/json"
        else:
            text = payload if isinstance(payload, str) else ERROR_TEXT.get(status, "")
            data, kind = text.encode(), "text/html"
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        if status == 302:
            self.send_header("Location", "/")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        if self.server.verbose:
            super().log_message(format, *args)


class SimServer(ThreadingHTTPServer):
    """An HTTP or HTTPS server for one simulated device.

    In tests: server = SimServer(RelayDevice()).start(); ...; server.stop()
    """

    daemon_threads = True
    block_on_close = False  # stop() doesn't wait for connections a client left open
    allow_reuse_address = True

    def __init__(
        self,
        device: Device,
        host: str = "127.0.0.1",
        port: int = 0,
        tls: Optional[ssl.SSLContext] = None,
        verbose: bool = False,
    ) -> None:
        self.device = device
        self.verbose = verbose
        self.tls = tls is not None
        self._thread: Optional[threading.Thread] = None
        super().__init__((host, port), Handler)
        if tls is not None:
            self.socket = tls.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # skips HTTPServer's slow reverse DNS lookup
        self.server_name, self.server_port = self.server_address[0], self.server_address[1]

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        return f"{'https' if self.tls else 'http'}://{self.server_address[0]}:{self.port}"

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], OSError):  # failed TLS handshakes, clients that hang up
            return
        super().handle_error(request, client_address)

    def start(self) -> "SimServer":
        """Serve from a background thread. Returns the server."""
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread is not None:
            self.shutdown()
            self._thread.join()
        self.server_close()
        self.device.close()


def tls_context(cert: str, key: str, client_ca: Optional[str] = None, tls13: bool = False) -> ssl.SSLContext:
    """Server TLS settings. With client_ca, clients must show a certificate signed by it (mTLS).

    TLS 1.2 only, like the devices' TLS library in its default build, unless tls13. The
    difference shows with mTLS: TLS 1.2 refuses a client certificate during the handshake,
    TLS 1.3 after it, when the client may already have sent its request.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if not tls13:
        context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    if client_ca:
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(client_ca)
    return context


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Simulated iON Smart Relay or HANblue, for tests and demos.")
    parser.add_argument("device", choices=["relay", "hanblue"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 (the default) picks a free port")
    parser.add_argument(
        "--groups", default="1,2,3,4", help="relay only: the group of each channel, such as 1,1,1,2 (default 1,2,3,4)"
    )
    parser.add_argument(
        "--timetable-overrides",
        action="store_true",
        help="relay only: a group on its schedule takes switch commands until the next scheduled event",
    )
    parser.add_argument(
        "--not-ready", type=float, default=0.0, help="relay only: answer the relay routes with 503 for this many seconds"
    )
    parser.add_argument("--passcode", help="relay only: require this passcode in the X-API-Key header")
    parser.add_argument("--phases", type=int, choices=[1, 3], default=3, help="HANblue only")
    parser.add_argument("--refresh", type=float, help="seconds between new readings (relay 3, HANblue 60)")
    parser.add_argument(
        "--apply-delay", type=float, default=1.0, help="relay only: seconds before relays move or a mode change settles"
    )
    parser.add_argument("--cert", help="serve HTTPS with this certificate (PEM)")
    parser.add_argument("--key", help="the private key of --cert (PEM)")
    parser.add_argument("--client-ca", help="require client certificates signed by this CA (mTLS)")
    parser.add_argument("--tls13", action="store_true", help="allow TLS 1.3 (the devices speak TLS 1.2)")
    parser.add_argument("--verbose", action="store_true", help="log every request")
    args = parser.parse_args(argv)
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key go together")
    if args.client_ca and not args.cert:
        parser.error("--client-ca needs --cert and --key")
    if args.tls13 and not args.cert:
        parser.error("--tls13 needs --cert and --key")

    device: Device
    if args.device == "relay":
        try:
            groups = [g + 1 for g in parse_groups(args.groups)]
        except ValueError as exc:
            parser.error(f"--groups: {exc}")
        device = RelayDevice(
            groups, args.passcode, args.refresh or 3.0, args.apply_delay, args.timetable_overrides, args.not_ready
        )
    else:
        device = HANblueDevice(args.phases, args.refresh or 60.0)
    tls = tls_context(args.cert, args.key, args.client_ca, args.tls13) if args.cert else None
    server = SimServer(device, args.host, args.port, tls, args.verbose)

    def on_sigterm(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_sigterm)
    # Test harnesses read this first line to learn the port.
    print(json.dumps({"ready": True, "device": args.device, "url": server.url, "port": server.port}), flush=True)
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        device.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
