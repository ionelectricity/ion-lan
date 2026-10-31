# Fixtures

Device responses with the values both libraries must decode from them. The Python and JavaScript test suites load every file here, so the two packages agree on every field, unit and edge case.

Each file holds a `cases` list. A case has the raw device response(s) and an `expected` object: the decoded model with snake_case keys, times as ISO 8601 UTC strings with milliseconds, and numbers in SI units (energy in Wh). Numbers are compared with a tolerance of 1e-9.

| File | What it covers |
|---|---|
| `relay-info.json` | Device identity, variant and clock |
| `relay-readings.json` | Live readings of both relay variants, totals, stale data |
| `relay-harmonics.json` | The spectrum of each channel, values of 1 or more, stale data, malformed answers |
| `relay-events.json` | Relay changes, device events and power-quality events from the event logs |
| `relay-errors.json` | Error answers and the exception each one becomes |
| `hanblue-readings.json` | Meter readings, three-phase and single-phase, with fields missing |
| `hanblue-info.json` | Meter reader identity and cloud link |

The raw responses follow the device firmware on 2026-10-30. When the firmware changes what it sends, add a case here first.
