# ion-lan

Read and control iON devices over your local network, from Python, JavaScript or Go:

- **iON Smart Relay**: four monitored circuits, whose relays switch in relay groups (each channel is in one group; as the relay leaves the factory, each channel is a group of its own).
- **HANblue**: a reader for the electricity meter's customer port.

The clients talk to the device directly. They need no cloud account and no internet connection, and they return typed results in SI units.

| Package | For | Folder | Install |
|---|---|---|---|
| `ion-lan` | Python 3.9 or newer | [python/](python/) | `pip install ion-lan` |
| `@ionelectricity/lan` | Node.js 18 or newer, with TypeScript types | [js/](js/) | `npm install @ionelectricity/lan` |
| `github.com/ion-intelligent-electricity/ion-lan/go` (package `ionlan`) | Go 1.23 or newer, standard library only | [go/](go/) | `go get github.com/ion-intelligent-electricity/ion-lan/go/ionlan` |

None of the packages is published yet. Each package's README says how to install it from this repository in the meantime.

## A first look

Python:

```python
from ion_lan import RelayMode, SmartRelay

with SmartRelay("192.168.1.50") as relay:
    reading = relay.read()
    print(reading.active_power, "W", [(g.group, g.mode) for g in reading.groups])
    relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)  # a group on its schedule ignores commands
    relay.turn_on(2)                              # returns once the relay reports group 2 on
    for event in relay.events():                  # relay changes, voltage events, power-ups
        print(event)
```

JavaScript:

```js
import { RelayMode, SmartRelay } from '@ionelectricity/lan';

const relay = new SmartRelay('192.168.1.50');
const reading = await relay.read();
console.log(reading.activePower, 'W', reading.groups.map((g) => [g.group, g.mode]));
await relay.setMode(RelayMode.MANUAL_OVERRIDE, 2);  // a group on its schedule ignores commands
await relay.turnOn(2);                              // resolves once the relay reports group 2 on
for await (const event of relay.events()) console.log(event);
```

Go:

```go
relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
if err != nil {
	log.Fatal(err)
}
reading, err := relay.Read(ctx)
fmt.Println(reading.ActivePower, "W", reading.Groups)
relay.SetMode(ctx, ionlan.RelayModeManualOverride, 2) // a group on its schedule ignores commands
relay.TurnOn(ctx, 2)                                  // returns once the relay reports group 2 on
for event, err := range relay.Events(ctx, nil, 0) {   // relay changes, voltage events, power-ups
	fmt.Println(event, err)
}
```

The three packages do the same things under the same names, each in its language's style:

- read the relay's measurements and harmonics, and the meter's readings;
- switch relay groups and set their modes (schedule, manual override, demand management), with the relay's rules built in: which modes take commands, locked groups and their release, the pause after a mode change, waiting until the relay reports the change;
- watch for new readings;
- follow the relay's event log, with a cursor that picks up where a stopped program left off;
- raise one error class for each kind of problem (in Go, one error kind, which `errors.Is` tells apart).

They return the same values, which [docs/data-model.md](docs/data-model.md) lists, and the Go module's results encode to the same JSON as the Python package's.

## What's in this repository

| Folder | What it holds |
|---|---|
| [python/](python/) | The Python package `ion-lan` (imported as `ion_lan`), with its tests and examples |
| [js/](js/) | The npm package `@ionelectricity/lan`, written in TypeScript, with its tests and examples |
| [go/](go/) | The Go module, with the package `ionlan`, its tests and examples |
| [simulator/](simulator/) | A simulator of both devices, built on Python's standard library, which the test suites use |
| [fixtures/](fixtures/) | Device answers, with the values every package must decode from them |
| [docs/](docs/) | What the packages return, in every language at once ([data-model.md](docs/data-model.md)), what may change between versions ([compatibility.md](docs/compatibility.md)), and what changed ([CHANGELOG.md](docs/CHANGELOG.md)) |
| [drivers/](drivers/) | Drivers built on the packages, each in a folder of its own ([drivers/README.md](drivers/README.md)) |

## Trying it without a device

Start a simulated relay:

```
python3 simulator/ion_sim.py relay --port 8080
```

Then, in another terminal, run an example against it. The Python examples need the package installed (`pip install -e python`); the JavaScript ones need it built (`cd js && npm install && npm run build`):

```
python3 python/examples/read_relay.py 127.0.0.1:8080
node js/examples/read-relay.js 127.0.0.1:8080
cd go && go run ./examples/read-relay 127.0.0.1:8080
```

`python3 simulator/ion_sim.py --help` lists the simulator's options: the relay groups (`--groups 1,1,1,2`), schedule overrides, a relay that is starting, a passcode, HTTPS, mTLS and the HANblue. It imitates the devices' firmware closely enough for the tests, but it is a test tool, not a description of the devices.

## Development

The test suites start the simulator on local ports and make throwaway certificates, so they need Python 3.9 or newer, and the Python and JavaScript ones the `openssl` command (or Python's `cryptography` package), besides their own toolchain:

```
cd python
python3 -m venv .venv && .venv/bin/pip install -e . pytest anyio
.venv/bin/python -m pytest

cd ../js
npm install
npm test

cd ../go
go test ./...
```

Every suite reads [fixtures/](fixtures/), so the packages decode every device answer to the same values. A change to what the devices send, or to what the packages return, starts with a case there, and then goes into every package.

## Licence

MIT. See [LICENSE](LICENSE).
