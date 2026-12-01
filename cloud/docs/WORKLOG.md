# Worklog

## 2026-11-30: the ion-cloud packages for API v4

Branch `marathon/ion-cloud-chatgpt`. Sources read: this repository's LAN packages (conventions), [device-data.md](device-data.md) (payloads and units), and API v4 in sampaio96/han_blue `amplify/lambdas/api_v4` at `8ad1d5ce` (main.py, auth.py, mapper.py, schema.json, timetable_get.py, timetable_post.py; read only).

Added:

- `simulator/fake_cloud.py`: API v4's routes, errors (400, 401, 403, 404, 409, 422, 429, 5xx), pagination (a `next_token` whenever a page is full, so the last page can be empty; `page_cap` for short pages), the mapper's rewriting of rows, the relays shadow with the firmware's command rules, timetable upload and status; the user pool's discovery, authorize (signs a configured user in at once), token (PKCE S256, redirect URI, refresh, rotation, client_secret_basic) and revoke endpoints; test controls under `/__fake`.
- `python/`: `ion-cloud` with `IonCloud`, `AsyncIonCloud`, `OAuthSession`, `AsyncOAuthSession`, `StaticToken`, the token stores, decoders, errors.
- `js/`: `@ionelectricity/cloud` with the same, `IonCloud` and `OAuthSession` being asynchronous.
- `fixtures/api-*.json`: decoding cases both suites check; `.github/workflows/cloud.yml`.
- Docs: README files, [auth.md](auth.md), [data-model.md](data-model.md).

Versions and results:

| Where | Runtime | Tools | Result |
|---|---|---|---|
| Sandbox | Python 3.11.15 | httpx 0.29.0, pytest 9.2.0, anyio 4.16.0, ruff 0.17.6 | 134 passed; ruff clean |
| Sandbox | Python 3.9.25, 3.13.13 | the same packages | 134 passed each |
| Sandbox | Node.js 22.23.4, npm 11.4.2 | TypeScript 5.9.3, @types/node 18.19.130 | build and typings check clean; 80 passed |
| GitHub Actions, run 46350038672 (`780d56f`) | Python 3.9 (Ubuntu 24.04) to 3.13; Node.js 18.20.8, 20, 22, 24.22.3 | pytest 8.4.2 on 3.9 | every job passed, lint included: 134 and 80 tests |

Decisions:

- `limit` is API v4's rows per request (1000 by default, not API v4's 200: with 100 requests a minute, a month of relay telemetry is 44 requests instead of 216). `telemetry()` and `events()` always follow every page; stopping the loop stops the requests.
- `latest_telemetry()` asks for one row, newest first, from 1970 to a day past now, because a device's clock may run ahead (device-data.md 3.1 leaves open whether the meter keeps local time).
- Relay commands read the relays shadow first (one more request) to refuse what the firmware refuses: locked groups, `unlock` on an unlocked group, `timetable` groups, groups without channels. The shadow can lag behind the relay (device-data.md 2.4); `update_state()` stays available without those checks, apart from refusing `channel_N` keys and `groups` mixed with `group_N`.
- 409 from the timetable upload got its own class, `ConflictError`, besides the kinds asked for.
- Not decoded, kept in `raw`: the relay's `flag`, `pap`, `pam`, `phase`, harmonic subgroups and phasors, PQI `dvss`, system event `state`, the HANblue's reactive energy counters, every HANblue event. No totals for relays (variant unknown in the cloud data).
- Python's session comes in two classes, `OAuthSession` and `AsyncOAuthSession`, as the clients do; JavaScript has one. JavaScript prints the sign-in address and opens it only with `openBrowser: true`; Python opens it with `webbrowser`.
- actions/python-versions has no Python 3.9 build for Ubuntu 26.04 (`ubuntu-latest`), so that CI job runs on Ubuntu 24.04.

A review of the diff (a second agent, against the fake) found, and both packages now fix: a session that shared a token file with a rotating one cleared the file on `invalid_grant` (it now takes newer tokens from the store first, and never clears another client's record); the Python callback server served one connection at a time with no timeout, so an idle connection could stall the sign-in and, in `AsyncOAuthSession`, the event loop (it now serves each connection in a thread, with a 5 s timeout, and closes off the loop); the callback page said "Signed in" for a wrong state; `wait=True` gave up on the first failed read after the command was out; plain `http://` was accepted for any host. Left as they are, on purpose: `state()` returns the main shadows unfiltered (the docs warn about the PIN), a failed `revoke()` keeps the tokens so it can be retried, and JavaScript opens the browser only on request, as asked.

Not tested: the real API v4 and the real user pool (no app client exists, see [auth.md](auth.md)); opening a real browser; Windows and macOS; IPv6 loopback in the sandbox (it has none: the callback server falls back to 127.0.0.1 only, and GitHub's runners have both).
