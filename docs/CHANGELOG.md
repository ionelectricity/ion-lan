# Changelog

## 0.2.0 (in progress, branch marathon/pip-npm-drivers)

The relay firmware replaced its two build variants with relay groups and its bitmask commands with `/api/relays` and `/api/relays/modes`. 0.2.0 follows it; there are no users yet, so the interface changes without a deprecation period. The full interface is in the internal spec (`prompts-for-november-marathon/pip-npm-drivers/SPEC.md`, section 3).

Status of each part (drivers: build on a part once it says **ready**):

- Simulator and fixtures with relay groups: ready (commit 5ca42d5). `python3 simulator/ion_sim.py relay --groups 1,1,1,2 [--timetable-overrides] [--not-ready 5]`; `/__sim/control` takes `{"fault": {"2": "overvoltage"}}`, `{"local_control": {"2": true}}`, `{"chip_mode": {"1": "managed_demandcontrol"}}`, `{"groups": [1, 2, 2, 3]}` (see `RelayDevice.control()`).
- Python package: ready (commit 08142c8), the full interface of SPEC section 3 including the stubs; 157 tests pass on Python 3.9, 3.11 and 3.12. Install from a clone of this branch: `pip install -e <clone>/python`.
- JavaScript package: ready (commit 56bea0a), the same interface in camelCase (`turnOn(groups?, {timeoutSeconds})`, `setMode(mode, groups?, options)` resolving to a reading, `readGroups()`, `reading.group(n)`, `RelayMode.COMMANDABLE`, the stubs and `discover()`); 132 tests pass on Node 18, 22 and 24. Build from a clone of this branch: `cd <clone>/js && npm install && npm run build`.
- Docs (README, data model, compatibility): not started

## 0.1.0 (2026-10-31)

First version, never published: the relay's v1 LAN API (variants, bitmask commands) and the HANblue.
