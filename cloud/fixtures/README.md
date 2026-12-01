# Fixtures

What both cloud packages must decode, and to what. The Python and JavaScript test suites load every `api-*.json` file here, so the two packages agree on every field, unit and edge case.

| File | What it holds |
|---|---|
| `cloud-hanbreaker-event-*.json` | Relay event messages as the relay publishes them, copied from the firmware's documentation ([../docs/device-data.md](../docs/device-data.md), section 4) |
| `api-relay-telemetry.json` | Relay telemetry items: HB's 24 keys per channel, every value of the relay mode byte, missing and unknown keys, the relay's own message |
| `api-hanblue-telemetry.json` | HANblue Central telemetry items: three-phase, single-phase exporting, sparse |
| `api-relay-events.json` | Relay event items: the three event messages above, every power-quality and system event type, unknown messages |
| `api-relay-groups.json` | The relays shadow's reported state: every reported mode, locked groups, causes, channels moved between groups |

Each `api-*.json` file holds a `cases` list. A case has the input, `item` (an item as API v4 returns it: `time` renamed `timestamp` and turned into ISO 8601 text at every depth, whole numbers as integers) or `reported` (a relays shadow), and `expected`: the decoded result with snake_case keys, times as ISO 8601 UTC text with milliseconds, and numbers in SI units (energy in Wh), compared with a tolerance of 1e-9. A case with `source` names one of the relay's own messages instead: the tests give it the `id` and pass it through the fake cloud's copy of API v4's rewriting (`cloud/simulator/fake_cloud.py`, `api_item`) before decoding.

The telemetry and shadow inputs are built from the key tables of device-data.md, not captured from devices: neither firmware tree has a complete example.
