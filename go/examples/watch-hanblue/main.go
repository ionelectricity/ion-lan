// Watch-hanblue prints each new reading of the meter a HANblue is plugged into.
//
//	go run ./examples/watch-hanblue 192.168.1.60
//	go run ./examples/watch-hanblue -count 1 192.168.1.60
//
// Stop it with Ctrl+C.
package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/ionlan"
)

func main() { os.Exit(run(os.Args[1:], os.Stdout, os.Stderr)) }

func run(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("watch-hanblue", flag.ContinueOnError)
	flags.SetOutput(stderr)
	flags.Usage = func() {
		fmt.Fprintln(stderr, "usage: watch-hanblue [-count n] address")
		flags.PrintDefaults()
	}
	count := flags.Int("count", 0, "stop after this many readings (0: don't stop)")
	positional, err := parse(flags, args)
	if err != nil || len(positional) != 1 {
		flags.Usage()
		return 2
	}

	hanblue, err := ionlan.NewHANblue(positional[0], ionlan.HANblueOptions{})
	if err != nil {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}
	defer hanblue.Close()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	info, err := hanblue.Info(ctx)
	if err != nil {
		fmt.Fprintln(stderr, "Error:", err)
		return 1
	}
	interval := info.ReadInterval
	if interval == 0 {
		interval = time.Minute
	}
	fmt.Fprintf(stdout, "The HANblue reads the meter every %g s.\n", interval.Seconds())

	shown := 0
	var last error
	for reading, err := range hanblue.Watch(ctx, max(interval, 10*time.Second)) {
		if last = err; err != nil {
			// Watch tries again after an error that waiting may fix (no reading yet, or
			// the HANblue can't be reached just now), and ends after any other.
			fmt.Fprintln(stderr, "Error:", err)
			continue
		}
		fmt.Fprintln(stdout, describe(reading))
		if shown++; *count > 0 && shown >= *count {
			break
		}
	}
	if last != nil && ctx.Err() == nil { // the error that ended the readings
		return 1
	}
	return 0
}

func describe(r ionlan.MeterReading) string {
	when := "?"
	if r.Time != nil {
		when = r.Time.UTC().Format("2006-01-02 15:04:05")
	}
	power := "?"
	if r.ActivePower != nil {
		power = fmt.Sprintf("%.0f W", *r.ActivePower)
	}
	var phases []string
	for _, p := range r.Phases {
		if p.Voltage != nil {
			phases = append(phases, fmt.Sprintf("L%d %.1f V", p.Phase, *p.Voltage))
		}
	}
	energy := fmt.Sprintf("imported %s  exported %s", kWh(r.EnergyImported), kWh(r.EnergyExported))
	return fmt.Sprintf("%s  %s  %s  %s", when, power, energy, strings.Join(phases, "  "))
}

func kWh(wh *float64) string {
	if wh == nil {
		return "?"
	}
	return fmt.Sprintf("%.3f kWh", *wh/1000)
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
