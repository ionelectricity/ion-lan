# ionlan for Go

Read and control iON devices over your local network, from Go 1.23 or newer:

- **iON Smart Relay**: four monitored circuits, whose relays switch in relay groups.
- **HANblue**: a reader for the electricity meter's customer port.

The package talks to the device directly. It needs no cloud account and no internet connection, nothing outside Go's standard library, and it returns typed results in SI units. It is the Go counterpart of the Python package `ion-lan` and the npm package `@ionelectricity/lan` in this repository, at the same version (0.2.0): from the same device answers it returns the same values, and its results encode to the same JSON as the Python package's `to_dict()`.

```go
relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
if err != nil {
	log.Fatal(err)
}
defer relay.Close()
reading, err := relay.Read(ctx)
if err != nil {
	log.Fatal(err)
}
for _, c := range reading.Channels {
	fmt.Println(c.Channel, c.RelayOn, c.ActivePower, "W")
}
```

## Install

The module is `github.com/ion-intelligent-electricity/ion-lan/go`, and the package `ionlan` in it:

```go
import "github.com/ion-intelligent-electricity/ion-lan/go/ionlan"
```

It isn't published yet, and the repository is private. Until it is published, use it from a clone:

```
git clone https://github.com/ion-intelligent-electricity/ion-lan.git
cd your-module
go mod edit -require=github.com/ion-intelligent-electricity/ion-lan/go@v0.0.0 \
            -replace=github.com/ion-intelligent-electricity/ion-lan/go=../ion-lan/go
```

## Connecting

`NewSmartRelay` takes the device's IP address. Its mDNS name (`something.local`) works too, but mDNS doesn't work on every network. A port or a scheme can go in the address: `"192.168.1.50:8080"`, `"https://192.168.1.50"`. Nothing is sent until the first request.

The relay serves its API over HTTP or HTTPS, depending on how it was set up. By default the client tries HTTPS first and uses plain HTTP when nothing on the HTTPS port speaks TLS. Set `Scheme` to `"https"` or `"http"` to skip that check, and `Port` for a port other than 443 or 80. With `"https"` the client never falls back to plain HTTP, and a certificate that isn't trusted is an error, never a reason to fall back.

```go
ca, _ := os.ReadFile("ca.pem")
certificate, _ := tls.LoadX509KeyPair("client.pem", "client.key")

ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})                     // HTTP or HTTPS, whichever the relay uses
ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{Passcode: "01234567"}) // a relay that requires its passcode
ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{Scheme: "https",       // HTTPS, checking the relay's certificate
	CACertPEM: ca})
ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{Scheme: "https",       // HTTPS with a client certificate (mTLS)
	CACertPEM: ca, ClientCertificate: &certificate})
ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{Scheme: "https",       // HTTPS without checking: test benches only
	InsecureSkipVerify: true})
```

The TLS settings alone don't make the client use HTTPS. With `Scheme` empty, when nothing on the HTTPS port speaks TLS (it refuses the connection, answers in plain HTTP or drops the handshake), the client asks over plain HTTP, passcode included. Set `Scheme` to `"https"` whenever you give a certificate.

- **Passcode**: the relay's 8-digit passcode, as a string, so leading zeros are kept.
- **CACertPEM**: the certificate authority that signed the relay's HTTPS certificate, in PEM. The client checks the relay's certificate against it, but not the host name, because the relay is reached by its IP address. Without it, the certificate must be trusted by your computer, and a relay with its factory certificate isn't: the error then says what to set.
- **ClientCertificate**: for a relay that only accepts clients with a certificate (mutual TLS).
- **Timeout**: how long to wait for each answer, 10 s by default. **CommandTimeout**: how long the switch methods and `SetMode` wait for the relay to report the change, 10 s by default.
- **Logger**: where `Events` reports records it skips or that were overwritten before it read them; `*slog.Logger` fits. Nil logs nothing.

Every method that talks to the device takes a `context.Context` first. When the context ends, the method returns at once with the context's error. Only when a context's deadline ends a command's wait for the relay is the error an `ErrCommandTimeout` one, which also matches `context.DeadlineExceeded`. A device that doesn't answer within `Timeout` gives an `ErrDeviceConnection` error, which doesn't match `context.DeadlineExceeded`.

A client keeps one connection and sends one request at a time. It is safe for use by several goroutines. `Close` closes the connection; the client can still be used, and opens a new one.

The HANblue serves plain HTTP and asks for no passcode: `NewHANblue(address, ionlan.HANblueOptions{})` takes only `Port` and `Timeout`.

## Reading the relay

`Read` returns a `RelayReading`: the four channels' measurements, the state of each relay group, and some totals. The relay refreshes its measurements every 3 seconds.

```go
reading, err := relay.Read(ctx)
fmt.Println(reading.Time, reading.ActivePower, "W") // when the relay measured (UTC); the total over the four channels
ch2, err := reading.Channel(2)                      // or reading.Channels[1]
fmt.Println(ch2.Voltage, ch2.Current, ch2.PowerFactor, ch2.EnergyImported, ch2.RelayOn, ch2.Group)
for _, g := range reading.Groups { // the groups that exist
	fmt.Println(g.Group, g.Channels, g.On, g.Mode, g.ModeCause)
}
```

Each `ChannelReading` has `Channel` (1 to 4), `Group`, `RelayOn`, `Voltage`, `Current`, `ActivePower`, `ApparentPower`, `PowerFactor`, `Frequency`, `EnergyImported`, `EnergyExported`, `VoltageTHD` and `CurrentTHD`. Active power and power factor are negative while the circuit exports, for example behind a solar inverter. `reading.Stale` is true when the measurements are more than 30 seconds old, which points to a fault inside the relay.

`ReadGroups` returns only the groups, and is quicker. `Info` returns the serial number, the versions of the firmware and of the measuring chip, the network interfaces, whether a passcode is required, and the relay's clock.

### Relay groups

The relay switches its channels in groups. Each channel is in one group, the channels of a group switch together, and each group has one mode. An installer sets the groups up; as the relay leaves the factory, each channel is a group of its own. A group exists while at least one channel is in it, so a relay has one to four groups, numbered 1 to 4.

A `RelayGroup` has `Group`, `Channels`, `On`, `Pending` (the state a switch command is still moving it to, or nil), `Mode`, `ModeCause`, `ModePending` (the mode a mode change is on its way to, or `""`), and the methods `Locked()` and `Switchable()`. `reading.Group(n)` returns an `ErrGroup` error for a group without channels.

| `RelayMode` | What drives the group |
|---|---|
| `RelayModeSchedule` | The relay's schedule. |
| `RelayModeManualOverride` | Switch commands: `TurnOn`, `TurnOff`, `Switch`. |
| `RelayModeManaged` | The relay's demand management, within its limits. `ModeCause` says why it acted, such as `"demandcontrol"`. |
| `RelayModeScheduleOverride` | A switch command on top of the schedule, until the schedule's next event. Only on firmware built for it. Takes switch commands. |
| `RelayModeTimetable` | The measuring chip's own timetable. |
| `RelayModeLocalControl` | Someone switched the group by hand on the panel. Locked. |
| `RelayModeFault` | A protection tripped; `ModeCause` says which, such as `"overvoltage"`. Locked. |
| `RelayModeUnknown` | A mode this package doesn't know. |

`SetMode` chooses one of the first three, `CommandableModes()`. The relay only reports the others.

### Harmonics

`ReadHarmonics` returns the spectrum of each channel's voltage and current: 51 values each, the DC component and then harmonics 1 to 50. They are magnitudes on the relay's own scale, from 0 to 1; divide by index 1, the fundamental, to get each harmonic as a share of it.

## Switching relay groups

A group takes switch commands only in manual override, so give it that mode first:

```go
relay.SetMode(ctx, ionlan.RelayModeManualOverride, 2) // group 2 now takes commands
relay.TurnOn(ctx, 2)                                  // returns once the relay reports group 2 on
relay.TurnOff(ctx, 2)
relay.SetMode(ctx, ionlan.RelayModeSchedule, 2)       // back to its schedule, and to the schedule's state

relay.SetMode(ctx, ionlan.RelayModeManualOverride)    // every group
relay.TurnOff(ctx, 1, 3)                              // several groups
relay.Switch(ctx, map[int]bool{1: true, 2: false})    // some on and some off
```

Without group numbers, `TurnOn`, `TurnOff` and `SetMode` apply to every group, so check a list you built before passing it: `TurnOn(ctx, chosen...)` with an empty `chosen` switches everything.

`SetMode` waits until the relay reports the new mode, and returns a reading; it sends nothing when the groups have the mode already. The relay needs 3 seconds between a mode change and a switch command; the switch methods wait for them, so your code needs no pause of its own.

The switch methods check the groups first, and send nothing when one of them can't take the command: `ErrGroup` for a group that doesn't exist, `ErrRelayLocked` for a locked group, `ErrRelayMode` for a group whose schedule or demand management drives it, or whose mode change is still under way. Then they send one command, wait until the relay reports each group in its new state with no command pending, and return a reading. A command for a group that another command is still moving the other way waits for that one first. When that takes longer than `CommandTimeout`, or the context's deadline comes first, the error is `ErrCommandTimeout`, whose `Groups` are the groups that didn't get there (with a context's deadline, the error also matches `context.DeadlineExceeded`). The relay keeps the command and may still carry it out.

### Releasing a locked group

A group is locked when a protection tripped (`RelayModeFault`) or when someone switched it by hand on the panel (`RelayModeLocalControl`). It takes no switch command and no other mode until `SetMode(ctx, ionlan.RelayModeManualOverride, group)` releases it, leaving its relays as they are. Check why the group locked before releasing it: a protection trips for a reason.

When the relay refuses a mode change, for example while another one is still under way, `SetMode` returns an `ErrRelayMode` error with the relay's reason.

## Watching for changes

`Watch` and `Events` return iterators (`iter.Seq2`) that poll the relay until the context ends or the loop stops:

```go
for reading, err := range relay.Watch(ctx, 5*time.Second) { // 0 means 3 s, the shortest
	if err != nil {
		log.Print(err) // the relay can't be reached just now: Watch tries again
		continue
	}
	fmt.Println(reading.Time, reading.ActivePower)
}
```

An error that waiting may fix (`ErrDeviceConnection`, `ErrDeviceBusy`, `ErrNoData`) comes through the loop, and the iterator tries again at the next interval; break out of the loop to stop on the first one. Any other error, such as a wrong passcode, is the iterator's last value. When the context ends, the loop ends without an error.

`Events` yields what happens on the relay, as it happens: `*RelayChanged` (relays switched, for whatever reason), `*PowerQualityEvent` (an interruption, a dip, a swell or a rapid voltage change on one channel) and `*DeviceEvent` (a power-up, or the clock set or synchronised). The relay keeps a log of its events, so none is lost between two checks, or while your program isn't running. Every event carries a cursor: save the last one, and pass it back as `start` to carry on after a restart.

```go
var start *ionlan.EventCursor // nil: the events from now on; &ionlan.EventCursor{}: the oldest the relay keeps
if saved, err := os.ReadFile("cursor.json"); err == nil {
	start = &ionlan.EventCursor{}
	json.Unmarshal(saved, start)
}
for event, err := range relay.Events(ctx, start, 0) {
	if err != nil {
		log.Print(err)
		continue
	}
	if change, ok := event.(*ionlan.RelayChanged); ok {
		for _, c := range change.Changes {
			fmt.Println(change.Time, "channel", c.Channel, "on:", c.On)
		}
	}
	cursor, _ := json.Marshal(event.Header().Cursor) // {"system":4,"power_quality":0}, as the Python package saves it
	os.WriteFile("cursor.json", cursor, 0o644)
}
```

The relay keeps up to 4096 system events and 1024 power-quality events. A record it can't read is skipped, with a warning to `Options.Logger`.

## The HANblue

```go
hanblue, err := ionlan.NewHANblue("192.168.1.60", ionlan.HANblueOptions{})
reading, err := hanblue.Read(ctx)
if reading.ActivePower != nil { // nil when the meter doesn't report it
	fmt.Println(*reading.ActivePower, "W")
}
for _, p := range reading.Phases {
	if p.Voltage != nil {
		fmt.Printf("L%d %.1f V\n", p.Phase, *p.Voltage)
	}
}
```

A `MeterReading` holds what the meter reports: power, current, power factor, the energy counters, each phase, the tariff in force and the counters of each tariff. A value the meter doesn't report is nil, and `reading.Time` is the meter's own clock. The HANblue reads the meter every 60 seconds unless it was set otherwise (`Info` says how often). `Read` returns an `ErrNoData` error until the HANblue has read the meter once. `hanblue.Watch(ctx, 0)` yields each new reading, checking every 60 seconds (at least 10).

## Errors

Every error the package returns is an `*ionlan.Error`, except the context's own error when a call's context ends. Its kind is one of the `Err` values, which `errors.Is` tells apart, and the kinds nest as the Python and JavaScript classes do:

| Kind | When |
|---|---|
| `ErrDeviceConnection` | The device can't be reached, didn't answer in time, or closed the connection. Often temporary. |
| `ErrTLS` | HTTPS couldn't be set up: the device's certificate isn't trusted, or `Scheme` is `"https"` for a device without HTTPS. |
| `ErrAuthentication` | The passcode is wrong or missing, or the client certificate is missing or refused. |
| `ErrDeviceBusy` | The device was still busy after a few retries. |
| `ErrDeviceNotReady` | The relay is still starting. Also an `ErrDeviceBusy`. Try again in a few seconds. |
| `ErrNoData` | The device has no data for this request yet. |
| `ErrDevice` | The device reported an error or sent an answer the package can't read, or it isn't the kind of device the client is for. |
| `ErrInvalidArgument` | An argument that can't be right, such as an interval of 1 s. Nothing was sent. Python raises `ValueError` for these. |
| `ErrGroup`, `ErrChannel` | A relay group or a channel that doesn't exist. Also an `ErrInvalidArgument`. |
| `ErrRelayMode` | A switch command for a group whose mode doesn't take it, or a mode change the relay refused. `Groups` names the groups. |
| `ErrRelayLocked` | A command for a locked group, other than its release. Also an `ErrRelayMode`. |
| `ErrCommandTimeout` | The relay accepted a command but didn't report the change in time. `Groups` names the groups. |
| `ErrNotSupported` | Something the relay's firmware doesn't offer over the local network yet. |

```go
_, err := relay.TurnOn(ctx, 2)
var e *ionlan.Error
switch {
case errors.Is(err, ionlan.ErrRelayLocked): // first: it is also an ErrRelayMode
	errors.As(err, &e)
	fmt.Println("locked:", e.Groups)
case errors.Is(err, ionlan.ErrRelayMode):
	fmt.Println(err) // names the groups' modes and what to call first
case err != nil:
	fmt.Println("failed:", err)
}
```

The wording of the messages isn't part of the interface: tell errors apart by their kind and `Groups`.

## Next to the Python and JavaScript packages

The same methods, in Go's style: Python's `turn_on(2)` is `TurnOn(ctx, 2)`, `active_power` is `ActivePower`, `to_dict()` is `json.Marshal`, `RelayMode.COMMANDABLE` is `CommandableModes()`, the `locked` and `switchable` properties are methods. Where they differ:

- A context bounds every call. The command timeout is `Options.CommandTimeout`, or the context's deadline when it comes first.
- `Watch` and `Events` yield errors that waiting may fix, instead of logging them, and have no `retry` option: break out of the loop instead.
- A missing value is a nil pointer, or `""` for `ModeCause` and `ModePending`, or 0 for `HANblueInfo.ReadInterval`. Durations are `time.Duration`. The JSON writes them as Python does: null, and seconds.
- An event cursor is saved with Python's key, `power_quality`, so Go and Python programs share cursor files.
- There is no command line and no asyncio twin; goroutines can share a client. JavaScript's `monitor()` has no counterpart.

[docs/data-model.md](../docs/data-model.md) lists every field, with its Python and JavaScript names; the Go name is the Python one in CamelCase, with `THD` and `ID` in capitals.

## Trying it without a device

The repository has a simulator of both devices, which the tests use. From a checkout of the repository, with Python 3 installed:

```
python3 simulator/ion_sim.py relay --port 8080
cd go && go run ./examples/read-relay 127.0.0.1:8080
```

## Examples

[examples/](examples) has small programs that run as they are, with `go run`:

| Example | What it does |
|---|---|
| [read-relay](examples/read-relay/main.go) | Prints the relay's details and a table of its channels |
| [switch-group](examples/switch-group/main.go) | Puts a relay group in manual override and switches it on or off; releases a locked group when asked |
| [log-events](examples/log-events/main.go) | Prints the relay's events, and carries on where it stopped after a restart |
| [watch-hanblue](examples/watch-hanblue/main.go) | Prints each new meter reading of a HANblue |

## What the package covers

It reads measurements and events, switches relay groups and sets their modes. It leaves out what belongs to installation and maintenance: grouping the channels, Wi-Fi and Bluetooth setup, firmware updates, resets, protection thresholds, timetables and cloud settings.

Some methods are there already for what the relay's firmware doesn't offer over the local network yet, and return an `ErrNotSupported` error until it does: `UploadHTTPSCertificate`, `HTTPSCertificate`, `ResetHTTPSCertificate`, `UploadMQTTCertificate`, and `Discover`, which will find the devices on the network.

## Development

```
cd go
go vet ./...
go test ./...
```

The tests decode the shared [fixtures](../fixtures), as the Python and JavaScript tests do, and run the clients and the examples against the simulator, which needs `python3` (or the interpreter `PYTHON` names). Without it those tests are skipped, unless `IONLAN_NEED_SIMULATOR` is set, as in CI. The tests make their throwaway certificates in Go, so they don't need `openssl`.

## Licence

MIT. See [LICENSE](LICENSE).
