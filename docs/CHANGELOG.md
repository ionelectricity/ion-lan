# Changelog

## 0.2.0 (in progress, branch marathon/pip-npm-drivers)

The relay's firmware replaced its two build variants with relay groups, and its bitmask commands with `/api/relays` and `/api/relays/modes`, keyed by group and changed with PATCH. 0.2.0 follows it. Nothing was published before, so the interface changes without a deprecation period. Python names are given; JavaScript uses the same names in camelCase.

Status of each part (drivers: build on a part once it says **ready**):

- Simulator and fixtures with relay groups: ready (commit 5ca42d5). `python3 simulator/ion_sim.py relay --groups 1,1,1,2 [--timetable-overrides] [--not-ready 5]`; `/__sim/control` takes `{"fault": {"2": "overvoltage"}}`, `{"local_control": {"2": true}}`, `{"chip_mode": {"1": "managed_demandcontrol"}}`, `{"groups": [1, 2, 2, 3]}` (see `RelayDevice.control()`).
- Python package: ready (commit 08142c8; fixes from the review in 56a52da), the whole interface below, stubs included; with the command line (af9e99f) and the review's fixes, 165 tests pass on Python 3.9, 3.11 and 3.12. Install from a clone of this branch: `pip install -e <clone>/python`.
- JavaScript package: ready (commit 56bea0a; fixes from the review in 56a52da), the same interface in camelCase (`turnOn(groups?, {timeoutSeconds})`, `setMode(mode, groups?, options)` resolving to a reading, `readGroups()`, `reading.group(n)`, `RelayMode.COMMANDABLE`, the stubs and `discover()`); 135 tests pass on Node 18, 20, 22 and 24. Build from a clone of this branch: `cd <clone>/js && npm install && npm run build`.
- Go module: ready for review (branch `marathon/pip-npm-drivers-go`), the same interface in Go's style in [go/](../go), with nothing outside the standard library: `ionlan.NewSmartRelay(address, ionlan.Options{})`, `TurnOn(ctx, groups...)`, `Switch(ctx, map[int]bool{1: true})`, `SetMode(ctx, mode, groups...)` returning a reading, `Watch` and `Events` as iterators, errors told apart with `errors.Is(err, ionlan.ErrRelayLocked)`, the stubs and `Discover`. With the fixes from its review, 82 tests and the 56 fixture cases pass on Go 1.23 and 1.25 with the race detector, against the simulator. Use it from a clone with a `replace` directive: go/README.md says how.
- Docs (READMEs, data model, compatibility, this entry): ready.

### Relay groups

- Each channel is in one relay group (1 to 4); a group exists while a channel is in it, and its channels switch together. Readings have `groups`, a list of `RelayGroup` (`group`, `channels`, `on`, `pending`, `mode`, `mode_cause`, `mode_pending`, and `locked` and `switchable`), and each `ChannelReading` has its `group`. `reading.group(n)` raises `GroupError` for a group without channels. `read_groups()` reads only the groups.
- `turn_on(*groups)`, `turn_off(*groups)` and `switch({group: on})` address groups; no groups means every group. Before sending anything they raise `GroupError` for a group that doesn't exist, `RelayLockedError` for a locked group, and `RelayModeError` for a group whose mode doesn't take switch commands, naming the groups and their modes. They send one command and wait until each group reports its new state with no command pending; a command for a group that another command is still moving the other way waits for that one first. A group with a mode change under way takes no switch command (`RelayModeError`). In JavaScript an empty list of groups throws `GroupError` instead of meaning every group.
- `set_mode(mode, *groups, timeout=10)` takes `RelayMode.SCHEDULE`, `MANUAL_OVERRIDE` or `MANAGED` (`RelayMode.COMMANDABLE`). `MANUAL_OVERRIDE` also releases a locked group (`FAULT`, `LOCAL_CONTROL`), the only mode a locked group takes. It sends nothing when the groups have the mode already, turns the relay's refusal into `RelayModeError` with the relay's reason, waits until the change has settled, and returns a reading. The 3 s pause between a mode change and the next switch command stays.
- `RelayMode` has the firmware's modes: `SCHEDULE`, `MANUAL_OVERRIDE`, `MANAGED`, `SCHEDULE_OVERRIDE`, `LOCAL_CONTROL`, `TIMETABLE`, `FAULT` and `UNKNOWN`. A mode the package doesn't know reads as `UNKNOWN`.
- The group map is kept and read again every minute, or at once when the relay's answers name other groups (an installer regrouped the channels); a busy relay that can't give the map again leaves the kept one in use.
- New errors: `GroupError` (also a `ValueError` in Python), `RelayModeError` with `groups`, `RelayLockedError` (a `RelayModeError`), `DeviceNotReadyError` (a `DeviceBusyError`, for a relay that is still starting; asked again a few times first) and `NotSupportedError`. `CommandTimeoutError` names `groups`.

### Other changes

- `RelayInfo` has `firmware_version` (the firmware that runs the LAN API) and `controller_version` (the measuring chip's firmware).
- Not available yet, raising `NotSupportedError` until the firmware offers them: `upload_https_certificate()`, `https_certificate()`, `reset_https_certificate()`, `upload_mqtt_certificate()` and `discover()`.
- HANblue: each `PhaseReading` has its `power_factor`.
- Examples: `switch_group.py` and `switch-group.js` replace the channel examples.
- Python: a small command line, `python -m ion_lan` with `info`, `read`, `watch`, `switch` and `mode`.
- Test tooling: `make_certs.py` uses the `cryptography` package where the `openssl` command is missing.

### Go module

New: [go/](../go), the package `ionlan` (module `github.com/ion-intelligent-electricity/ion-lan/go`, Go 1.23 or newer). It follows the Python package's rules, and its results encode to the JSON of Python's `to_dict()`, cursors included. In Go's style:

- A context bounds every call. A command waits for the relay for `Options.CommandTimeout` (10 s by default), or until the context's deadline when that comes first; then its `ErrCommandTimeout` error also matches `context.DeadlineExceeded`.
- `Watch` and `Events` return iterators. They yield the errors that waiting may fix and go on, instead of logging them, so there is no `retry` option: break out of the loop instead.
- The error kinds are `Err` values that nest as the classes do (`ErrRelayLocked` is also an `ErrRelayMode`); `Error.Groups` names the groups. Arguments that can't be right give `ErrInvalidArgument`, where Python raises `ValueError`.
- There is no command line, no asyncio twin and no `monitor()`.

### Removed

`RelayVariant`, `variant()`, `RelayInfo.variant`, `RelayReading.variant`, `RelayReading.neutral_current`, `ChannelReading.mode`, `RelayMode.MANUAL`, `RelayMode.TIMETABLE` as a mode `set_mode()` takes (the relay now only reports it), `TimetableModeError`, switching by channel, and the three-phase rules. The packages no longer send the old bitmask commands.

## 0.1.0 (2026-10-31)

First version, never published: the relay's first LAN API (build variants, bitmask commands) and the HANblue.
