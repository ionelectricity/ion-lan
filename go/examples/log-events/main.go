// Log-events prints an iON Smart Relay's events as they happen, and carries on
// where it stopped after a restart.
//
//	go run ./examples/log-events 192.168.1.50
//	go run ./examples/log-events -from-oldest -count 20 192.168.1.50
//
// The position after the last event printed is saved in a small JSON file
// (-cursor, events-cursor.json by default), as the Python example saves it. The
// next run starts there, so no event is missed or printed twice, even if the
// program was stopped for a while. Stop it with Ctrl+C.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"

	"github.com/ion-intelligent-electricity/ion-lan/go/ionlan"
)

func main() { os.Exit(run(os.Args[1:], os.Stdout, os.Stderr)) }

func run(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("log-events", flag.ContinueOnError)
	flags.SetOutput(stderr)
	flags.Usage = func() {
		fmt.Fprintln(stderr, "usage: log-events [-passcode 01234567] [-cursor file] [-from-oldest] [-count n] address")
		flags.PrintDefaults()
	}
	passcode := flags.String("passcode", "", "the relay's 8-digit passcode, if it requires one")
	cursorFile := flags.String("cursor", "events-cursor.json", "where to save the position")
	fromOldest := flags.Bool("from-oldest", false, "start with the oldest events the relay keeps")
	count := flags.Int("count", 0, "stop after this many events (0: don't stop)")
	positional, err := parse(flags, args)
	if err != nil || len(positional) != 1 {
		flags.Usage()
		return 2
	}

	var start *ionlan.EventCursor // nil: the events from now on
	if *fromOldest {
		start = &ionlan.EventCursor{}
	} else if data, err := os.ReadFile(*cursorFile); err == nil {
		start = &ionlan.EventCursor{}
		if err := json.Unmarshal(data, start); err != nil {
			fmt.Fprintf(stderr, "Error: %s: %v\n", *cursorFile, err)
			return 1
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}

	relay, err := ionlan.NewSmartRelay(positional[0], ionlan.Options{Passcode: *passcode})
	if err != nil {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}
	defer relay.Close()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()

	printed := 0
	var last error
	for event, err := range relay.Events(ctx, start, 0) {
		if last = err; err != nil {
			// Events tries again after an error that waiting may fix (the relay can't
			// be reached just now), and ends after any other.
			fmt.Fprintln(stderr, "Error:", err)
			continue
		}
		fmt.Fprintln(stdout, describe(event))
		saved, _ := json.Marshal(event.Header().Cursor)
		if err := os.WriteFile(*cursorFile, saved, 0o644); err != nil {
			fmt.Fprintln(stderr, "Error:", err)
			return 1
		}
		if printed++; *count > 0 && printed >= *count {
			break
		}
	}
	if last != nil && ctx.Err() == nil { // the error that ended the events
		return 1
	}
	return 0
}

func describe(event ionlan.RelayEvent) string {
	when := event.Header().Time.UTC().Format("2006-01-02 15:04:05")
	switch e := event.(type) {
	case *ionlan.RelayChanged:
		changes := make([]string, len(e.Changes))
		for i, c := range e.Changes {
			changes[i] = fmt.Sprintf("channel %d %s", c.Channel, map[bool]string{true: "on", false: "off"}[c.On])
		}
		if len(changes) == 0 {
			changes = []string{"no change"}
		}
		return fmt.Sprintf("%s  relays switched: %s", when, strings.Join(changes, ", "))
	case *ionlan.PowerQualityEvent:
		return fmt.Sprintf("%s  %s on channel %d: %.1f V for %g s", when, e.Kind, e.Channel, e.Voltage, e.Duration.Seconds())
	case *ionlan.DeviceEvent:
		return fmt.Sprintf("%s  %s", when, strings.ReplaceAll(string(e.Kind), "_", " "))
	}
	return fmt.Sprintf("%s  %s", when, event.Type()) // a type of event added after this program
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
