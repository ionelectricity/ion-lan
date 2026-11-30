# Fixtures

Device responses with the values both libraries must decode from them. The Python and JavaScript test suites load every file here, so the two packages agree on every field, unit and edge case.

Each file holds a `cases` list. A case has the raw device response(s) and an `expected` object: the decoded model with snake_case keys, times as ISO 8601 UTC strings with milliseconds, and numbers in SI units (energy in Wh). Numbers are compared with a tolerance of 1e-9. A case with `expected_error` names the error the answers must raise instead.

| File | What it covers |
|---|---|
| `relay-info.json` | Device identity, both chips' firmware versions and the clock |
| `relay-readings.json` | Live readings with relay groups: the live page, the group map, the relays' states and the groups' modes, read together; modes with causes, pending commands and mode changes, locked groups, answers that disagree during a regroup |
| `relay-harmonics.json` | The spectrum of each channel, values of 1 or more, stale data, malformed answers |
| `relay-events.json` | Relay changes, device events and power-quality events from the event logs |
| `relay-errors.json` | Error answers and the exception each one becomes |
| `hanblue-readings.json` | Meter readings, three-phase and single-phase, with fields missing |
| `hanblue-info.json` | Meter reader identity and cloud link |

The raw responses follow the relay firmware with relay groups (November 2026) and the HANblue firmware of the same month. When the firmware changes what it sends, add a case here first.
