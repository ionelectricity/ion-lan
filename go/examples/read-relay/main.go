// Read-relay prints an iON Smart Relay's details, its relay groups and a table
// of its four channels.
//
//	go run ./examples/read-relay 192.168.1.50
//	go run ./examples/read-relay -passcode 01234567 192.168.1.50
package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/ionlan"
)

func main() { os.Exit(run(os.Args[1:], os.Stdout, os.Stderr)) }

func run(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("read-relay", flag.ContinueOnError)
	flags.SetOutput(stderr)
	flags.Usage = func() {
		fmt.Fprintln(stderr, "usage: read-relay [-passcode 01234567] address")
		flags.PrintDefaults()
	}
	passcode := flags.String("passcode", "", "the relay's 8-digit passcode, if it requires one")
	positional, err := parse(flags, args)
	if err != nil || len(positional) != 1 {
		flags.Usage()
		return 2
	}

	relay, err := ionlan.NewSmartRelay(positional[0], ionlan.Options{Passcode: *passcode})
	if err != nil {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}
	defer relay.Close()
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	info, err := relay.Info(ctx)
	if err != nil {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}
	reading, err := relay.Read(ctx)
	if err != nil {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}

	fmt.Fprintf(stdout, "Relay %s (firmware %s, measuring chip %s) at %s\n",
		info.SerialNumber, orUnknown(info.FirmwareVersion), orUnknown(info.ControllerVersion), relay.URL())
	stale := ""
	if reading.Stale {
		stale = " (stale)"
	}
	fmt.Fprintf(stdout, "Measured at %s UTC%s\n\n", reading.Time.UTC().Format("2006-01-02 15:04:05"), stale)
	for _, g := range reading.Groups {
		mode := string(g.Mode)
		if g.ModeCause != "" {
			mode += " (" + g.ModeCause + ")"
		}
		var notes []string
		if g.Locked() {
			notes = append(notes, "locked")
		}
		if g.ModePending != "" {
			notes = append(notes, "to "+string(g.ModePending))
		}
		extra := ""
		if len(notes) > 0 {
			extra = " [" + strings.Join(notes, ", ") + "]"
		}
		channels := make([]string, len(g.Channels))
		for i, c := range g.Channels {
			channels[i] = fmt.Sprint(c)
		}
		noun := "channel"
		if len(channels) > 1 {
			noun = "channels"
		}
		fmt.Fprintf(stdout, "Group %d: %s %s, %s, %s%s\n", g.Group, noun, strings.Join(channels, ", "), onOff(g.On), mode, extra)
	}
	fmt.Fprintln(stdout, "\nChannel  Group  Relay  Voltage   Current     Power    Imported")
	for _, c := range reading.Channels {
		fmt.Fprintf(stdout, "%7d  %5d  %-5s %7.1f V %7.2f A %7.0f W %8.1f kWh\n",
			c.Channel, c.Group, onOff(c.RelayOn), c.Voltage, c.Current, c.ActivePower, c.EnergyImported/1000)
	}
	fmt.Fprintf(stdout, "\nTotal: %.0f W\n", reading.ActivePower)
	return 0
}

func onOff(on bool) string {
	if on {
		return "on"
	}
	return "off"
}

func orUnknown(version string) string {
	if version == "" {
		return "?"
	}
	return version
}

// parse parses flags that come before, between or after the other arguments,
// and returns the others.
func parse(flags *flag.FlagSet, args []string) ([]string, error) {
	var positional []string
	for {
		if err := flags.Parse(args); err != nil {
			return nil, err
		}
		if flags.NArg() == 0 {
			return positional, nil
		}
		positional = append(positional, flags.Arg(0))
		args = flags.Args()[1:]
	}
}
