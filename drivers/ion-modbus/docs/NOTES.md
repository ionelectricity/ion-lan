# Notes: ion-modbus

A Modbus TCP server for iON Smart Relays and HANblue meter readers, on ion-lan 0.2.0 and pymodbus 3.16. Built in November 2026 on branch `marathon/pip-npm-drivers` of ion-lan, in `drivers/ion-modbus/`, so that `git subtree split --prefix=drivers/ion-modbus` can move it to a repository of its own. Nothing is published.

## Plan

1. [x] Package, licence (AGPL-3.0-only, from ion-telegraf), INI configuration: `8ec8f82`.
2. [x] Register map, defined once and rendered into the README: `4f5a172`.
3. [x] Units (polling, values, write checks, commands), the pymodbus glue, the command line: `52d3dee`.
4. [x] Tests against ion-lan's simulator with pymodbus's client: `57f7672`, `ed4ce3d`.
5. [x] README: `354b5b0`. CI on Python 3.12: `2aa0fc4`.
6. [x] A behavioural review of the driver, and its fixes: `75b2dbb`.
7. [x] These notes, banned-word scan.

## Decisions

**pymodbus.** pymodbus 3.16's datastores (SimDevice, and the deprecated ModbusDeviceContext, which it converts to SimDevice) keep their own copy of every register, filled by the application, and give an action hook the raw register list. The driver has no copy to keep in step: `server.Datastore` subclasses `ModbusServerContext`, skips its `__init__` and sets `old_simulator`, which makes the server call the context's `async_getValues()` and `async_setValues()` directly, and hands each request to its unit. This leans on pymodbus internals, so pymodbus is held to `>=3.16,<3.17` (3.16.2 is the latest, 2026-11-03), and 4.0 will need another way in (its SimDevice action, or whatever replaces this context). pymodbus reads the value back after FC 5 and FC 6 for the answer; the datastore answers with what was written, as Modbus wants an echo. FC 22 and FC 23 work through the same two calls.

**The map.** Four tables, as Modbus has, with the same bases in each: group *n* at 100 + 10 × (*n* − 1), channel *n* at 200 + 30 × (*n* − 1); a HANblue's phases at 100 and tariffs at 200. Coils and discrete inputs both carry a group's `on`: the coil reads the state the group is switched to (the latest command's while one waits), the discrete input the reported state. Register 0 is a map version, register 1 the device kind. Addresses between documented points read 0, so a client can read a block at once; past the end, ILLEGAL DATA ADDRESS. All four channels' registers fit in one read (200 to 319).

- float32 high word first, NaN for no value, as suggested. **Energy counters are float64**, not float32: a float32 can't hold every watt-hour above 2^24 Wh (16.8 MWh), so a HANblue on a meter at 100 MWh would step in 8 Wh, and a 15-minute delta of an energy manager would be off by a few percent.
- Times are uint32 Unix seconds (0 for none): PLCs convert those more easily than a float64.
- Serial number, firmware versions and the HANblue's ID: 32 ASCII characters each.
- Mode codes 1 to 7 follow ion-lan's RelayMode; 0 is `none` (no group, no reading, no change under way, or a mode that can't be written), 255 `unknown`. Cause codes 1 to 13 are the firmware's causes in its own order (the relay byte's high nibble); 255 a cause the driver doesn't know.
- HANblue `supply_on` and `cloud_connected` are input registers (1, 0, or 65535 when unknown), as asked, and discrete inputs as well, like the relay's flags.
- Unit ids 1 to 247, one per device, no default; a unit id no device has answers GATEWAY PATH UNAVAILABLE (0A).

**Exceptions.** 01 ILLEGAL FUNCTION for any write while `writes = off` (the function isn't allowed on this server); 02 ILLEGAL DATA ADDRESS for addresses outside the map or not writable, and for a group that doesn't exist; 03 ILLEGAL DATA VALUE for a mode other than 1, 2 or 3; 04 SERVER DEVICE FAILURE for what the iON rules refuse in the group's state (wrong mode, locked); 06 SERVER DEVICE BUSY when retrying shortly may work (a mode change under way that no queued command will finish, or 16 commands waiting); 0B GATEWAY TARGET DEVICE FAILED TO RESPOND for a write while the driver has no current reading. Reads of an unreachable device still answer, with `reachable` 0 and NaN.

**Writes.** Checked at once against the latest reading and the commands still waiting (so mode then switch, or release then switch, can be written back to back), answered at once, and carried out by one worker per relay, in order, with ion-lan, whose own per-client lock and 3 s pause after a mode change then hold. Two configuration sections for one device are refused, since each would get its own client. A write of what a point reads already sends nothing and sets `command_result` to `done`, so a PLC can write its outputs every cycle. Holding register `mode` reads the commandable mode in force, or 0: so `schedule_override` reads 0, and writing 1 ends the override (ion-lan sends `schedule`). Refusals are logged once per address while the message stays the same.

**Locks.** Only coil `release` releases a lock: a `mode` write of 2 to a locked group is refused, as in the other iON drivers. Because ion-lan's `set_mode(MANUAL_OVERRIDE)` releases a locked group, the worker reads the groups again before a mode command and refuses it for a locked group; before a release it reads them too, does nothing for a group that isn't locked any more, and refuses one that locked again, another way, since the release was written. Switches rely on ion-lan's own check. The gap that remains is in Open for Gustavo.

**Reachability.** The first failed poll makes the unit unreachable (NaN, `reachable` 0), as Home Assistant's coordinator does, and the log says so once; identity texts keep their last values. A relay whose measurements are stale has them read NaN while its groups stay current. A HANblue that answers but hasn't read the meter yet is reachable, with NaN values. The first reading comes at once at start, then every interval (at least 3 s for relays and 10 s for HANblues; 3 and 10 by default). A unit loop that stops on an error (none is known) starts again and serves no values meanwhile; the server stops listening before it stops the units, and logs the commands it drops.

**Deviations from the design.** Energy counters are float64 (above). Coil `on` reads the state the group is switched to, and the discrete input `on` the reported one, so the two differ while a command is under way. HANblue booleans are in registers and in discrete inputs. A write that finds its value in effect is taken and sets `done` (not refused, so PLCs can write every cycle), unless the rules refuse it. The CI workflow also runs on pull requests touching the same paths, as ion-prometheus's does. The queue limit (16 commands per relay) is the driver's choice; the command timeout is ion-lan's and the relay's 10 s.

**Other.** Modbus device identification (FC 43) gives ProductCode and ProductName `ion-modbus` and the version, and no vendor name. The configuration refuses unknown keys and sections, `[DEFAULT]` included, and `ca_cert` with `verify = off`; passcodes stay out of `repr()`, logs and `--check`. Tests use anyio's pytest plugin, which comes with ion-lan's httpx, not pytest-asyncio.

## How to test

```sh
git clone -q -b marathon/pip-npm-drivers https://github.com/ion-intelligent-electricity/ion-lan.git
cd ion-lan/drivers/ion-modbus
python3.12 -m venv .venv
.venv/bin/pip install -e ../../python
.venv/bin/pip install -e . pytest ruff
.venv/bin/python -m pytest      # 89 tests, about 30 s
.venv/bin/ruff check .
```

The simulator tests run `simulator/ion_sim.py` of the clone in a process of its own on a free port (`ION_LAN_SIMULATOR` names another), drive it with `POST /__sim/control` and check `GET /__sim/state`, as another program would. They shorten ion-lan's waits through the client's private settings, as ion-lan's own tests do (`tests/helpers.py`), and poll every 0.2 s. `tests/test_units.py` uses a stand-in client for what the simulator can't time.

Before a push, run the marathon's banned-word scan (its pattern is in the topic's prompt) with `git grep -niE` over `drivers/ion-modbus` and `.github/workflows/ion-modbus.yml`, and over the commit messages.

## Status

- 2026-11-30 16:20 UTC: done to the end of the plan. 89 tests pass on Python 3.10.20, 3.12.13 and 3.14.4 here (pymodbus 3.16.2, ion-lan 0.2.0 at `ae3e533`) and on Python 3.12.16 in CI (workflow `ion-modbus`, run 46459795707 on `75b2dbb`, and on PR #1); ruff is clean; the banned-word scan finds nothing in the files or the commit messages.

**Tested** against the simulator, over Modbus with pymodbus's client: identity, measurements, totals, groups and channels at the documented addresses; reserved and out-of-range addresses; an unknown unit; a relay that can't be reached and one that goes away; a wrong passcode; stale measurements; mode then switch (the commands and the pause in `/__sim/state`); writes that change nothing; refusals for schedule, managed, locked groups (manual_override included), missing groups, writes off, bad values and unwritable addresses, each sending nothing; release, release then switch, and a release on an unlocked group; a mode change another app started; a timeout and what follows it; locks the driver hasn't seen yet; a release whose lock changed; regrouping, with and without a command waiting; the queue's limit; several coils in one write; the HANblue on three phases and one, with values missing, without a reading yet, unreachable, and its refusals. Without a device: encodings, layouts, every point's value, the README's map, the configuration's errors, the command line (a real run stopped by SIGTERM, a taken port, a certificate that can't be loaded). The README's pymodbus example and modpoll commands, run by hand once against the simulator with modpoll 3.16.

**Not tested:** a real PLC, SCADA or energy manager; a real relay or HANblue; HTTPS or mTLS to a relay (ion-lan's tests cover its transport; the driver passes the options on); the firmware's issue #94 behaviour itself (the simulator follows the issue's text); port 502 as root; IPv6; Windows; days-long runs.

## Open for Gustavo

- **Writes off by default.** Modbus TCP has no authentication, so `writes = off` and `bind = 127.0.0.1` are the defaults, and the server warns when writes are on and it listens beyond loopback. Confirm, or say if writes should be on by default.
- **Port and unit ids.** Port 5020 by default, since 502 needs root or CAP_NET_BIND_SERVICE; unit ids have no default and must be given, 1 to 247. Say if 502 should be the default (for a systemd service with the capability), or if units should default to, say, 1 up for relays and 101 up for HANblues.
- **Firmware it needs.** Through ion-lan 0.2.0 the driver needs the relay firmware's group keys and PATCH (PRs #86 to #90) and `manual_override` as the release of a lock (issue #94). The relay's main branch has neither yet; until then commands are refused.
- **The lock gap.** The firmware takes `manual_override` for a locked group as its release, and ion-lan's `set_mode()` reads the groups again right before sending it. A protection that trips in the few milliseconds between the driver's read and ion-lan's would be released by a `mode` write of 2, and a switch written after it would then go through; the review showed it with an injected trip. ion-lan could close most of it (`set_mode(..., release=False)` and a `release()` that skip locked and unlocked groups on the read right before the PATCH; this driver may not change ion-lan), and the firmware all of it, with a release that is its own request, so that a plain `manual_override` never clears a lock. The other iON drivers have the same gap.
- **The repository.** `ionelectricity/ion-modbus` doesn't exist yet. Once created, split the folder into it, and change `[project.urls]` in pyproject.toml and the README's clone instructions, which point at ion-lan's repository today (private, so the links work for collaborators only).
- **Switch commands for `managed` groups** are refused, as in ion-lan and the other drivers, although the firmware takes them.
- **The map before it is published:** float64 for energy (a deviation from the suggested float32, for the reason above), ratios for power factor and THD as in ion-lan (not %), the bases and strides, and `map_version` 1. Once published, the addresses should only grow.
- **Licence.** AGPL-3.0-only, as the other drivers; ion-lan is MIT.
- **CI** runs Python 3.12 only, as asked; the package claims 3.10 and newer, which pass here.
