# Compatibility

How the packages change between versions, and what stays the same: the Python package, the npm package and the Go module.

## Versions

The packages use [semantic versioning](https://semver.org), and carry the same version number: `ion-lan` 0.2.0, `@ionelectricity/lan` 0.2.0 and the Go module at 0.2.0 (`ionlan.Version`) come out together and support the same devices. The Go module lives in the folder `go/`, so its versions are tagged `go/v0.2.0`. Until version 1.0, a minor release (0.3.0) may change the interface, and its release notes ([CHANGELOG.md](CHANGELOG.md)) say how; a patch release (0.2.1) doesn't. From 1.0 on, only a major release changes it.

0.2.0 is such a minor release: the relay's firmware replaced its two build variants with relay groups, so commands now name groups instead of channels, and the modes are the firmware's new ones. Nothing was published before it, so it changes the interface without a deprecation period.

## What the interface is

The interface is what the packages export: the clients, their methods and options, the results and their fields, the fixed sets and the errors, as the package READMEs and [data-model.md](data-model.md) describe them.

- In Python, it is the names in `ion_lan.__all__`, imported from `ion_lan` itself.
- In JavaScript, it is what the package's main entry exports, as its type declarations describe it. Members the declarations mark `private` aren't part of it, and the package's other files can't be imported: its `exports` field allows only the main entry.
- In Go, it is the exported names of the package `ionlan`. The module's `internal/` packages and its examples aren't part of it.

These aren't part of the interface, and may change in any release:

- In Python, everything outside `ion_lan.__all__`: the modules whose names start with an underscore, such as `ion_lan._transport`, attributes such as `relay._confirm_interval`, and the module where a class is defined. Import names from `ion_lan`, not from `ion_lan.relay`.
- The wording of error messages and log messages. Tell errors apart by their class, and by properties such as `groups`, not by their text.
- How the packages talk to the devices: the requests they send, how often, and in what order.
- The simulator and the fixtures, which are test tools.

## What may be added

A minor release may add:

- fields to results, and options to methods;
- values to the fixed sets, such as a new kind of power-quality event, or a mode that the relay reports;
- methods, and new types of events from `events()`.

Code that reads results should ignore fields it doesn't know. Code that branches on `kind` or `type` should handle values it doesn't know, for example by skipping them. TypeScript code that checks that a `switch` covers every value (with `never`) stops compiling until it handles the new value, which shows where to look. In Go, a type switch over events needs a `default` case for types it doesn't know, and a new field breaks only struct literals written without field names.

A device event that a package version doesn't know yet still comes through: its `kind` is `other`, and `raw_type` (`rawType`) holds the device's own name for it. A mode the relay reports that a package version doesn't know reads as `unknown`, and such a group takes no switch command.

Methods for what the relay's firmware doesn't offer over the local network yet are there already, and raise `NotSupportedError`: the HTTPS and MQTT certificate methods, and `discover()`. When the firmware offers one, a minor release makes it work, on the firmware that has it; on older firmware it keeps raising `NotSupportedError`. Code that catches that error works on both.

## Devices and firmware

The packages are written for the relay's firmware with relay groups (November 2026: the group keys of `/api/relays`, partial updates with PATCH, and `manual_override` as the release of a locked group) and for the HANblue's firmware of the same month, on single-phase and three-phase meters. They are tested against the simulator in this repository, which imitates that firmware. The relay's older firmware, with build variants, isn't supported: no relays with it are in the field.

The devices update their firmware over the network. When an update changes what a device sends, a release of the packages follows, and code that uses them stays as it is. The change starts as a case in [../fixtures](../fixtures), so both packages learn it the same way.

Rules that the relay enforces may relax in newer firmware. For example, firmware built with schedule overrides takes switch commands for a group on its schedule, but a client can't tell how the firmware was built, so `turn_on()` (`turnOn()`) raises `RelayModeError` for such a group. When the firmware says what it was built with, a release will switch the group instead. Code that calls `set_mode(RelayMode.MANUAL_OVERRIDE, ...)` first, as the READMEs show, works either way.

### A WebSocket API later

Today the clients poll: `watch()` reads the live page and the groups' state every few seconds, and `events()` checks the event logs' record counts and reads each new record. If the relay gets a WebSocket API that pushes readings, state changes and events as they happen, it slots in under the same methods:

- The client finds out once per connection whether the relay offers it, as it finds out whether the relay uses HTTPS, and falls back to polling on firmware without it.
- `watch()`, `events()` and `monitor()` yield the same results from the pushed messages: a reading when the relay refreshes its measurements, and the events as the relay logs them, each with the same cursor, so a program resumes after a restart as it does now. Events that happened while no connection was open still come from the logs, by the cursor.
- The switch methods and `set_mode()` (`setMode()`) send their command as now, and wait for the pushed state instead of polling for it. They still return a reading once the relay reports the change, and raise `CommandTimeoutError` when it doesn't come.
- `interval` (`intervalSeconds`) then sets how often a reading is passed on at most, not how often the relay is asked.

The wire details stay inside the private modules (`_wire.py` and `wire.ts` today), so no code that uses the packages changes.

## Runtimes

The Python package runs on Python 3.9 or newer, with httpx 0.24 or newer, below 1.0. The JavaScript package runs on Node.js 18 or newer and has no dependencies; it doesn't run in a browser. The Go module needs Go 1.23 or newer (its polling methods return iterators) and nothing outside the standard library.

Dropping a runtime version counts as a change to the interface: it comes in a minor release before 1.0, and in a major release after.
