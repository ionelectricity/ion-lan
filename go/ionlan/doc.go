// Package ionlan reads and controls iON devices over the local network:
//
//   - the iON Smart Relay ([SmartRelay]): four monitored circuits, whose relays
//     switch in relay groups (each channel is in one group; as the relay leaves
//     the factory, each channel is a group of its own);
//   - the HANblue ([HANblue]): a reader for the electricity meter's customer port.
//
// The clients talk to the device directly. They need no cloud account and no
// internet connection, and they return typed results in SI units, with energy
// in watt-hours.
//
// It is the Go counterpart of the Python package ion-lan and the npm package
// @ionelectricity/lan, from the same repository and at the same version. The
// three return the same values from the same device answers, under the same
// names: Python's active_power is ActivePower here, and the JSON of a result
// (encoding/json) has Python's keys, so Go, Python and JavaScript programs can
// exchange results. The repository's docs/data-model.md lists every field.
//
//	relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
//	if err != nil {
//		log.Fatal(err)
//	}
//	defer relay.Close()
//	reading, err := relay.Read(ctx)
//	if err != nil {
//		log.Fatal(err)
//	}
//	fmt.Println(reading.ActivePower, "W")
//	// A group on its schedule ignores switch commands: put it in manual override first.
//	if _, err := relay.SetMode(ctx, ionlan.RelayModeManualOverride, 2); err != nil {
//		log.Fatal(err)
//	}
//	if _, err := relay.TurnOn(ctx, 2); err != nil { // returns once the relay reports group 2 on
//		log.Fatal(err)
//	}
//
// # Errors
//
// Every error the package returns is an [*Error], except the context's own
// error when a call's context ends. errors.Is tells the kinds apart:
// errors.Is(err, ionlan.ErrRelayLocked). The kinds are those of the
// Python and JavaScript packages (ErrDeviceBusy is their DeviceBusyError), and
// they nest the same way: a relay that is still starting gives an error that is
// both ErrDeviceNotReady and ErrDeviceBusy. Arguments that can't be right, such
// as a group numbered 5, give ErrInvalidArgument (or its kinds ErrGroup and
// ErrChannel) before anything is sent.
//
// # Polling
//
// [SmartRelay.Watch], [SmartRelay.Events] and [HANblue.Watch] are iterators
// that poll the device until the context ends. An error that waiting may fix,
// such as a device that can't be reached just now, comes through the iterator
// and polling goes on; any other error is the iterator's last value.
//
// # What isn't offered yet
//
// The HTTPS and MQTT certificate methods and [Discover] return ErrNotSupported:
// the relay's firmware doesn't offer them over the local network yet.
package ionlan
