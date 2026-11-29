# Changelog

## 0.2.0 (in progress, branch marathon/pip-npm-drivers)

The relay firmware replaced its two build variants with relay groups and its bitmask commands with `/api/relays` and `/api/relays/modes`. 0.2.0 follows it; there are no users yet, so the interface changes without a deprecation period. The full interface is in the internal spec (`prompts-for-november-marathon/pip-npm-drivers/SPEC.md`, section 3).

Status of each part (drivers: build on a part once it says **ready**):

- Simulator and fixtures with relay groups: not started
- Python package: not started
- JavaScript package: not started
- Docs (README, data model, compatibility): not started

## 0.1.0 (2026-10-31)

First version, never published: the relay's v1 LAN API (variants, bitmask commands) and the HANblue.
