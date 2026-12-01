package ionlan_test

// Examples for the documentation. They need a device, so they are compiled but
// not run; the folder examples/ has whole programs, tested against the
// simulator.

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"log/slog"
	"os"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/ionlan"
)

func ExampleNewSmartRelay() {
	relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
	if err != nil {
		log.Fatal(err)
	}
	defer relay.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	reading, err := relay.Read(ctx)
	if err != nil {
		log.Fatal(err)
	}
	for _, c := range reading.Channels {
		fmt.Printf("channel %d (group %d): %.0f W, %.1f kWh imported\n", c.Channel, c.Group, c.ActivePower, c.EnergyImported/1000)
	}
	for _, g := range reading.Groups {
		fmt.Printf("group %d: on %v, mode %s\n", g.Group, g.On, g.Mode)
	}
}

// A relay that requires HTTPS with a client certificate (mTLS) and a passcode.
func ExampleOptions() {
	ca, err := os.ReadFile("ion-ca.pem")
	if err != nil {
		log.Fatal(err)
	}
	certificate, err := tls.LoadX509KeyPair("client.pem", "client.key")
	if err != nil {
		log.Fatal(err)
	}
	relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{
		Scheme:            "https",
		CACertPEM:         ca,
		ClientCertificate: &certificate,
		Passcode:          "01234567",
		Logger:            slog.Default(), // warnings about event records that can't be read
	})
	if err != nil {
		log.Fatal(err)
	}
	defer relay.Close()
	info, err := relay.Info(context.Background())
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println(info.SerialNumber, info.FirmwareVersion)
}

func ExampleSmartRelay_SetMode() {
	relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
	if err != nil {
		log.Fatal(err)
	}
	defer relay.Close()
	ctx := context.Background()

	// A group on its schedule ignores switch commands: put it in manual override
	// first. TurnOn then waits the 3 s the relay needs after a mode change.
	if _, err := relay.SetMode(ctx, ionlan.RelayModeManualOverride, 2); err != nil {
		log.Fatal(err)
	}
	reading, err := relay.TurnOn(ctx, 2) // returns once the relay reports group 2 on
	if err != nil {
		log.Fatal(err)
	}
	group, _ := reading.Group(2)
	fmt.Println("group 2 on:", group.On)

	// Back to the schedule, which switches the group as the schedule says.
	if _, err := relay.SetMode(ctx, ionlan.RelayModeSchedule, 2); err != nil {
		log.Fatal(err)
	}
}

func ExampleError() {
	relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
	if err != nil {
		log.Fatal(err)
	}
	defer relay.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()

	_, err = relay.TurnOff(ctx, 1, 2)
	var e *ionlan.Error
	switch {
	case err == nil:
		fmt.Println("groups 1 and 2 are off")
	case errors.Is(err, ionlan.ErrRelayLocked): // also an ErrRelayMode
		errors.As(err, &e)
		fmt.Println("locked, so nothing was sent; groups:", e.Groups)
	case errors.Is(err, ionlan.ErrRelayMode):
		fmt.Println("not in manual override, so nothing was sent:", err)
	case errors.Is(err, ionlan.ErrCommandTimeout):
		errors.As(err, &e)
		fmt.Println("sent, but these groups didn't switch in time:", e.Groups)
	case errors.Is(err, ionlan.ErrDeviceConnection):
		fmt.Println("the relay can't be reached:", err)
	default:
		log.Fatal(err)
	}
}

func ExampleSmartRelay_Events() {
	relay, err := ionlan.NewSmartRelay("192.168.1.50", ionlan.Options{})
	if err != nil {
		log.Fatal(err)
	}
	defer relay.Close()

	// Carry on after the last event an earlier run handled.
	var start *ionlan.EventCursor
	if saved, err := os.ReadFile("cursor.json"); err == nil {
		start = &ionlan.EventCursor{}
		if err := json.Unmarshal(saved, start); err != nil {
			log.Fatal(err)
		}
	}
	for event, err := range relay.Events(context.Background(), start, 0) {
		if err != nil {
			log.Print(err) // the relay can't be reached just now, for example: Events tries again
			continue
		}
		switch e := event.(type) {
		case *ionlan.RelayChanged:
			for _, c := range e.Changes {
				fmt.Println(e.Time, "channel", c.Channel, "on:", c.On)
			}
		case *ionlan.PowerQualityEvent:
			fmt.Println(e.Time, e.Kind, "on channel", e.Channel, e.Voltage, "V for", e.Duration)
		case *ionlan.DeviceEvent:
			fmt.Println(e.Time, e.Kind)
		}
		cursor, _ := json.Marshal(event.Header().Cursor)
		if err := os.WriteFile("cursor.json", cursor, 0o644); err != nil {
			log.Fatal(err)
		}
	}
}

func ExampleHANblue_Watch() {
	hanblue, err := ionlan.NewHANblue("192.168.1.60", ionlan.HANblueOptions{})
	if err != nil {
		log.Fatal(err)
	}
	defer hanblue.Close()
	for reading, err := range hanblue.Watch(context.Background(), 0) {
		if err != nil {
			log.Print(err) // no reading yet, or the HANblue can't be reached: Watch tries again
			continue
		}
		if reading.ActivePower != nil {
			fmt.Println(*reading.ActivePower, "W")
		}
	}
}
