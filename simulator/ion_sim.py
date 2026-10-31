#!/usr/bin/env python3
"""Simulated iON Smart Relay and HANblue meter reader, for tests and demos.

Standard library only, Python 3.9 or newer. Both test suites start it, and it
lets you try the libraries without hardware::

    python3 simulator/ion_sim.py relay --port 8080
    python3 simulator/ion_sim.py relay --variant three_phase --passcode 12345678
    python3 simulator/ion_sim.py hanblue --port 8081

It answers like the devices' current firmware, quirks included: small request
bodies, switch commands ignored on channels that follow the timetable, a delay
before a relay moves, circular event logs and "busy" answers. It is test
tooling, not a description of the device API, which is private and will
change. Use the client libraries instead.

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
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

CHANNELS = 4

# Values on the wire.
CODE_OFF = 8  # relay register: commanded off
CODE_ON = 9  # relay register: commanded on
MODE_TIMETABLE = 0
MODE_MANUAL = 1
MODE_KEEP = 255  # leave this channel's mode as it is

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


def int_list(value: Any) -> bool:
    """True for a list of four integers, the only shape the device accepts."""
    return (
        isinstance(value, list)
        and len(value) == CHANNELS
        and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
    )


def busy() -> Reply:
    return 500, {"error": {"code": "BUSY", "message": "BUSY"}}


def no_data() -> Reply:
    return 500, {"error": {"code": "NO_DATA", "message": "NO DATA"}}


class Device:
    """What both simulated devices share: injected faults and test control."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.busy = 0  # answer the next n API requests with BUSY
        self.drop = 0  # close the connection on the next n API requests
        self.delay = 0.0  # seconds to wait before each API answer
        self.in_flight = 0  # API requests being answered right now
        self.max_in_flight = 0  # the most at any one time, for tests of request queuing

    def take_fault(self) -> Optional[str]:
        with self.lock:
            if self.drop > 0:
                self.drop -= 1
                return "drop"
            if self.busy > 0:
                self.busy -= 1
                return "busy"
            return None

    def control(self, actions: Mapping[str, Any]) -> None:
        with self.lock:
            for name in ("busy", "drop"):
                if name in actions:
                    setattr(self, name, int(actions[name]))
            if "delay" in actions:
                self.delay = float(actions["delay"])

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> Reply:
        raise NotImplementedError

    def state(self) -> Dict[str, Any]:
        raise NotImplementedError

    def close(self) -> None:
        """Stop any background work."""


class RelayDevice(Device):
    """An iON Smart Relay: four monitored channels, each with a relay.

    four_single_phase: four independent circuits. three_phase: channels 1-3
    are L1-L3 and channel 4 the neutral, and the relays switch together. Like
    the firmware, the simulator accepts per-channel commands on both.
    """

    # Load per channel while its relay is on: amps, power factor, and +1 for
    # a consumer or -1 for a generator (an inverter exporting power).
    LOADS = {
        "four_single_phase": [(4.2, 0.95, 1), (1.6, 0.98, -1), (9.8, 0.90, 1), (0.7, 0.85, 1)],
        "three_phase": [(5.1, 0.95, 1), (4.8, 0.94, 1), (5.4, 0.96, 1), (0.5, 0.0, 0)],
    }

    def __init__(
        self,
        variant: str = "four_single_phase",
        passcode: Optional[str] = None,
        refresh: float = 3.0,
        apply_delay: float = 1.0,
        serial: str = "SIM00001",
        firmware: str = "1.4.2",
        seed: int = 0,
    ) -> None:
        super().__init__()
        if variant not in self.LOADS:
            raise ValueError(f"unknown variant {variant!r}")
        self.variant = variant
        self.passcode = passcode
        self.refresh = refresh  # seconds between live-data updates
        self.apply_delay = apply_delay  # seconds before a relay follows its target
        self.serial = serial
        self.firmware = firmware
        self.rng = random.Random(seed)
        start = [True, True, False, False] if variant == "four_single_phase" else [True] * CHANNELS
        self.on = list(start)  # what the relays are
        self.modes = [MODE_TIMETABLE] * CHANNELS
        self.manual = list(start)  # target in manual mode
        self.timetable = list(start)  # target while following the timetable
        self.pending_since: List[Optional[float]] = [None] * CHANNELS
        self.locked = [False] * CHANNELS  # a tripped channel ignores its target
        self.data_state = "fresh"
        self.energy_in = [125000.0, 0.0, 830500.0, 4200.0]  # Wh
        self.energy_out = [0.0, 64000.0, 0.0, 0.0]
        self.logs: Dict[str, List[Dict[str, Any]]] = {SYSTEM_LOG: [], PQ_LOG: []}
        self.log_sizes = {SYSTEM_LOG: SYSTEM_LOG_SIZE, PQ_LOG: PQ_LOG_SIZE}
        self.file_reader = threading.Lock()  # the device reads one log record at a time
        self.file_read_time = 0.05
        self.damaged: set = set()  # (log, index) of records that fail their checksum
        self.unanswered = 0  # the next n record reads fail as if the measuring chip didn't answer
        self.commands: List[Dict[str, Any]] = []  # relay commands received, for tests
        self._live: Dict[str, Any] = {}
        self._live_slot: Optional[int] = None
        booted = now_ms()
        self.log_system("POWERUP", booted)
        self.log_system("SYNCHRONIZED", booted + 50)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="relay-sim", daemon=True)
        self._thread.start()

    # Relay mechanics

    def target(self, ch: int) -> bool:
        return self.manual[ch] if self.modes[ch] == MODE_MANUAL else self.timetable[ch]

    def _touch(self, ch: int) -> None:
        """Note when a channel's target first differs from its relay."""
        if self.target(ch) == self.on[ch]:
            self.pending_since[ch] = None
        elif self.pending_since[ch] is None:
            self.pending_since[ch] = time.monotonic()

    def codes(self) -> List[int]:
        return [CODE_ON if on else CODE_OFF for on in self.on]

    def _run(self) -> None:
        while not self._stop.wait(0.02):
            self.tick()

    def tick(self) -> None:
        """Move the relays whose target has waited apply_delay seconds."""
        with self.lock:
            now = time.monotonic()
            due = [
                ch
                for ch in range(CHANNELS)
                if self.pending_since[ch] is not None
                and not self.locked[ch]
                and now - self.pending_since[ch] >= self.apply_delay
            ]
            if not due:
                return
            old = self.codes()
            for ch in due:
                self.on[ch] = self.target(ch)
                self.pending_since[ch] = None
            self.log_system("RELAYCHANGED", now_ms(), old, self.codes())

    def close(self) -> None:
        self._stop.set()

    # Logs

    def log_system(
        self, kind: str, ms: int, old: Optional[List[int]] = None, new: Optional[List[int]] = None
    ) -> None:
        if kind == "RELAYCHANGED":  # the four relay codes before and after, then four zero bytes
            oldvalue = bytes((old or self.codes()) + [0] * 4).hex().upper()
            newvalue = bytes((new or self.codes()) + [0] * 4).hex().upper()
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
        for ch, (amps, pf, sign) in enumerate(self.LOADS[self.variant]):
            neutral = self.variant == "three_phase" and ch == 3
            volts = 0.4 if neutral else 230.0 + 2.5 * math.sin(t / 97.0 + ch)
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
                "relay": CODE_ON if self.on[ch] else CODE_OFF,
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
            "relayManualState": list(self.modes),
            "fwStatus": "FW_IDLE",
            "fwCurrentRecordNumber": 0,
            "fwTotalRecords": 0,
            "fwVersion": self.firmware,
        }

    def page_info(self) -> Dict[str, Any]:
        index = [0] * 16  # records written to each log since the device was made
        index[6] = len(self.logs[PQ_LOG])
        index[7] = len(self.logs[SYSTEM_LOG])
        return {"serial_number": self.serial, "versao": self.firmware, "clock": iso_utc(now_ms()), "index": index}

    # HTTP API

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> Reply:
        if not path.startswith("/api/"):
            return (200, "<!doctype html><title>iON Smart Relay</title>") if method == "GET" else (404, None)
        if method == "GET" and path == "/api/deviceInfo":  # open even when a passcode is set
            return 200, {
                "deviceMode": "4F" if self.variant == "four_single_phase" else "3F+N",
                "interfaces": ["eth", "wifi"],
                "authEnabled": self.passcode is not None,
            }
        if self.passcode is not None and headers.get("X-API-Key") != self.passcode:
            return 401, {"error": "Unauthorized"}
        routes = {
            ("POST", "/api/readInfo"): self.read_info,
            ("POST", "/api/readFile"): self.read_file,
            ("POST", "/api/enableRelayComand"): self.set_modes,
            ("POST", "/api/relayComand"): self.switch,
            ("GET", "/api/timetableInfo"): self.timetable_info,
        }
        handler = routes.get((method, path))
        if handler is None:
            return (405, None) if any(p == path for _, p in routes) else (404, None)
        return handler(body)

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

    def set_modes(self, body: bytes) -> Reply:
        request = parse_json(body) if len(body) < 256 else {}
        values = request.get("relayMode")
        if not int_list(values):
            return 500, None
        with self.lock:
            self.commands.append({"at": time.monotonic(), "body": request})
            for ch, value in enumerate(values):
                if value == MODE_KEEP:
                    continue
                mode = MODE_MANUAL if value else MODE_TIMETABLE
                if mode == MODE_MANUAL and self.modes[ch] == MODE_TIMETABLE:
                    self.manual[ch] = self.on[ch]  # manual control starts from the present state
                self.modes[ch] = mode
                self._touch(ch)
            return 200, {"relayMode": list(self.modes)}

    def switch(self, body: bytes) -> Reply:
        request = parse_json(body) if len(body) < 256 else {}
        if int_list(request.get("setRelay")):
            mask, on = request["setRelay"], True
        elif int_list(request.get("resetRelay")):
            mask, on = request["resetRelay"], False
        else:
            return 500, None
        with self.lock:
            self.commands.append({"at": time.monotonic(), "body": request})
            before = [row["relay"] for row in self.live()["m_data"]]
            for ch, selected in enumerate(mask):
                if selected and self.modes[ch] == MODE_MANUAL:  # timetable channels ignore it
                    self.manual[ch] = on
                    self._touch(ch)
            return 200, {"relays": before}

    def timetable_info(self, body: bytes) -> Reply:
        hour = int(time.time()) // 3600 * 3600
        everything = [1] * CHANNELS
        later = [0, 0, 1, 1] if self.variant == "four_single_phase" else everything
        return 200, [
            {"time": hour, "command": "SET", "relays": everything, "type": "LAST"},
            {"time": hour + 6 * 3600, "command": "RESET", "relays": later, "type": "FUTURE"},
        ]

    # Test control

    def control(self, actions: Mapping[str, Any]) -> None:
        """Actions: busy, drop, delay (see Device); lock and unlock (channel
        lists: a locked channel never follows its target, like a tripped
        relay); timetable ({channel: on}); pq_event (an event or a list);
        pq_burst (n random events); system_event (a type or a list);
        damage ([{"log": "EVENTS", "index": 3}]: those records fail their
        checksum); unanswered (the next n record reads fail as if the
        measuring chip didn't answer); log_sizes ({log: records kept});
        passcode; data_state; apply_delay; file_read_time; refresh (seconds between
        new readings); clear_commands."""
        super().control(actions)
        with self.lock:
            if "unanswered" in actions:
                self.unanswered = int(actions["unanswered"])
            for record in actions.get("damage", []):
                self.damaged.add((str(record["log"]), int(record["index"])))
            for log, size in actions.get("log_sizes", {}).items():
                self.log_sizes[str(log)] = int(size)
            for ch in actions.get("lock", []):
                self.locked[int(ch) - 1] = True
            for ch in actions.get("unlock", []):
                self.locked[int(ch) - 1] = False
            for ch, on in actions.get("timetable", {}).items():
                self.timetable[int(ch) - 1] = bool(on)
                self._touch(int(ch) - 1)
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
                "variant": self.variant,
                "on": list(self.on),
                "modes": list(self.modes),
                "manual": list(self.manual),
                "timetable": list(self.timetable),
                "pending": [p is not None for p in self.pending_since],
                "locked": list(self.locked),
                "counts": {name: len(records) for name, records in self.logs.items()},
                # "at" is a monotonic clock in seconds: compare entries, not wall time.
                "commands": [dict(c, at=round(c["at"], 3)) for c in self.commands],
            }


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
            phases[f"l{n + 1}"] = {"voltage": dv * 100, "activeCurrent": da * 100, "activePower": p * 1000}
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
        """Actions: busy, drop, delay (see Device); snapshot (served as it is
        until set to null); supply_on; mqtt_connected; refresh."""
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
            return {"device": "hanblue", "phases": self.phases, "supply_on": self.supply_on, "snapshot": self.snapshot()}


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
    parser.add_argument("--variant", choices=sorted(RelayDevice.LOADS), default="four_single_phase", help="relay only")
    parser.add_argument("--passcode", help="relay only: require this passcode in the X-API-Key header")
    parser.add_argument("--phases", type=int, choices=[1, 3], default=3, help="HANblue only")
    parser.add_argument("--refresh", type=float, help="seconds between new readings (relay 3, HANblue 60)")
    parser.add_argument("--apply-delay", type=float, default=1.0, help="relay only: seconds before a relay moves")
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

    device: Device
    if args.device == "relay":
        device = RelayDevice(args.variant, args.passcode, args.refresh or 3.0, args.apply_delay)
    else:
        device = HANblueDevice(args.phases, args.refresh or 60.0)
    if args.tls13 and not args.cert:
        parser.error("--tls13 needs --cert and --key")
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
