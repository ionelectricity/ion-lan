# ion-lan

Read and control iON devices over your local network, from Python or JavaScript:

- **iON Smart Relay**: four monitored circuits, each with a relay. It comes as a four-channel single-phase relay or as a three-phase relay.
- **HANblue**: a reader for the electricity meter's customer port.

The clients talk to the device directly. They need no cloud account and no internet connection, and they return typed results in SI units.

| Package | For | Folder | Install |
|---|---|---|---|
| `ion-lan` | Python 3.9 or newer | [python/](python/) | `pip install ion-lan` |
| `@ionelectricity/lan` | Node.js 18 or newer, with TypeScript types | [js/](js/) | `npm install @ionelectricity/lan` |

Neither package is published yet. Each package's README says how to install it from this repository in the meantime.

## A first look

Python:

```python
from ion_lan import RelayMode, SmartRelay

with SmartRelay("192.168.1.50") as relay:
    print(relay.read().active_power, "W")
    relay.set_mode(RelayMode.MANUAL, 2)   # a channel on its timetable ignores commands
    relay.turn_on(2)                      # returns once the relay reports channel 2 on
    for event in relay.events():          # relay changes, voltage events, power-ups
        print(event)
```

JavaScript:

```js
import { SmartRelay } from '@ionelectricity/lan';

const relay = new SmartRelay('192.168.1.50');
console.log((await relay.read()).activePower, 'W');
await relay.setMode('manual', 2);         // a channel on its timetable ignores commands
await relay.turnOn(2);                    // resolves once the relay reports channel 2 on
for await (const event of relay.events()) console.log(event);
```

The two packages do the same things under the same names, each in its language's style:

- read the relay's measurements and harmonics, and the meter's readings;
- switch relays, with the relay's rules about modes and timing built in;
- watch for new readings;
- follow the relay's event log, with a cursor that picks up where a stopped program left off;
- raise one error class for each kind of problem.

They return the same values, which [docs/data-model.md](docs/data-model.md) lists.

## What's in this repository

| Folder | What it holds |
|---|---|
| [python/](python/) | The Python package `ion-lan` (imported as `ion_lan`), with its tests and examples |
| [js/](js/) | The npm package `@ionelectricity/lan`, written in TypeScript, with its tests and examples |
| [simulator/](simulator/) | A simulator of both devices, built on Python's standard library, which both test suites use |
| [fixtures/](fixtures/) | Device answers, with the values both packages must decode from them |
| [docs/](docs/) | What the packages return, in both languages at once ([data-model.md](docs/data-model.md)), and what may change between versions ([compatibility.md](docs/compatibility.md)) |

## Trying it without a device

Start a simulated relay:

```
python3 simulator/ion_sim.py relay --port 8080
```

Then, in another terminal, run an example against it. The Python examples need the package installed (`pip install -e python`); the JavaScript ones need it built (`cd js && npm install && npm run build`):

```
python3 python/examples/read_relay.py 127.0.0.1:8080
node js/examples/read-relay.js 127.0.0.1:8080
```

`python3 simulator/ion_sim.py --help` lists the simulator's options: the three-phase variant, a passcode, HTTPS, mTLS and the HANblue. It imitates the devices' firmware closely enough for the tests, but it is a test tool, not a description of the devices.

## Development

Both test suites start the simulator on local ports and make throwaway certificates, so they need Python 3.9 or newer and the `openssl` command, besides their own toolchain:

```
cd python
python3 -m venv .venv && .venv/bin/pip install -e . pytest anyio
.venv/bin/python -m pytest

cd ../js
npm install
npm test
```

Both suites read [fixtures/](fixtures/), so the two packages decode every device answer to the same values. A change to what the devices send, or to what the packages return, starts with a case there, and then goes into both packages.

## Licence

MIT. See [LICENSE](LICENSE).
