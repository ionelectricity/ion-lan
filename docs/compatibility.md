# Compatibility

How the two packages change between versions, and what stays the same.

## Versions

Both packages use [semantic versioning](https://semver.org), and carry the same version number: `ion-lan` 0.2.0 and `@ionelectricity/lan` 0.2.0 come out together and support the same devices. Until version 1.0, a minor release (0.2.0) may change the interface, and its release notes say how; a patch release (0.1.1) doesn't. From 1.0 on, only a major release changes it.

## What the interface is

The interface is what the packages export: the clients, their methods and options, the results and their fields, the fixed sets and the errors, as the package READMEs and [data-model.md](data-model.md) describe them.

- In Python, it is the names in `ion_lan.__all__`, imported from `ion_lan` itself.
- In JavaScript, it is what the package's main entry exports, as its type declarations describe it. Members the declarations mark `private` aren't part of it, and the package's other files can't be imported: its `exports` field allows only the main entry.

These aren't part of the interface, and may change in any release:

- In Python, everything outside `ion_lan.__all__`: the modules whose names start with an underscore, such as `ion_lan._transport`, attributes such as `relay._confirm_interval`, and the module where a class is defined. Import names from `ion_lan`, not from `ion_lan.relay`.
- The wording of error messages and log messages. Tell errors apart by their class, and by properties such as `channels`, not by their text.
- How the packages talk to the devices: the requests they send, how often, and in what order.
- The simulator and the fixtures, which are test tools.

## What may be added

A minor release may add:

- fields to results, and options to methods;
- values to the fixed sets, such as a new kind of power-quality event;
- methods, and new types of events from `events()`.

Code that reads results should ignore fields it doesn't know. Code that branches on `kind` or `type` should handle values it doesn't know, for example by skipping them. TypeScript code that checks that a `switch` covers every value (with `never`) stops compiling until it handles the new value, which shows where to look.

A device event that a package version doesn't know yet still comes through: its `kind` is `other`, and `raw_type` (`rawType`) holds the device's own name for it.

## Devices and firmware

The packages are written for the devices' firmware of October 2026: both variants of the iON Smart Relay, and the HANblue on single-phase and three-phase meters. They are tested against the simulator in this repository, which imitates that firmware.

The devices update their firmware over the network. When an update changes what a device sends, a release of the packages follows, and code that uses them stays as it is. The change starts as a case in [../fixtures](../fixtures), so both packages learn it the same way.

When the devices get a new version of their LAN API, a release of the packages will use it on the devices that have it, and keep using the current one on the others. The client finds out which when it first connects, and code that uses the packages doesn't change. If the new API sends readings and events as they happen, `watch()`, `events()` and `monitor()` will use that, and yield the same results as now.

Rules that the relay enforces may relax in newer firmware. For example, if a firmware update lets switch commands override a channel's timetable, `turn_on()` (`turnOn()`) will switch that channel instead of raising `TimetableModeError`. Code that calls `set_mode()` (`setMode()`) first, as the READMEs show, works either way.

## Runtimes

The Python package runs on Python 3.9 or newer, with httpx 0.24 or newer, below 1.0. The JavaScript package runs on Node.js 18 or newer and has no dependencies; it doesn't run in a browser.

Dropping a runtime version counts as a change to the interface: it comes in a minor release before 1.0, and in a major release after.
