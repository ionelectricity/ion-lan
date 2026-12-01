// Switch-group switches a relay group of an iON Smart Relay on or off.
//
//	go run ./examples/switch-group 192.168.1.50 2 on
//	go run ./examples/switch-group -back-to-schedule 192.168.1.50 2 off
//
// A relay switches its channels in groups (as an installer set them up; as the
// relay leaves the factory, each channel is a group of its own). The group is
// put in manual override first, so the relay takes the command. With
// -back-to-schedule it returns to its schedule afterwards, which switches it to
// whatever state the schedule says. A locked group (a protection tripped, or it
// was switched by hand on the panel) is left alone unless -release is given.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/ionlan"
)

func main() { os.Exit(run(os.Args[1:], os.Stdout, os.Stderr)) }

func run(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("switch-group", flag.ContinueOnError)
	flags.SetOutput(stderr)
	flags.Usage = func() {
		fmt.Fprintln(stderr, "usage: switch-group [-passcode 01234567] [-release] [-back-to-schedule] address group on|off")
		flags.PrintDefaults()
	}
	passcode := flags.String("passcode", "", "the relay's 8-digit passcode, if it requires one")
	release := flags.Bool("release", false, "release the group if it is locked")
	backToSchedule := flags.Bool("back-to-schedule", false, "return the group to its schedule afterwards")
	positional, err := parse(flags, args)
	if err != nil || len(positional) != 3 {
		flags.Usage()
		return 2
	}
	number, err := strconv.Atoi(positional[1])
	state := positional[2]
	if err != nil || number < 1 || number > 4 || (state != "on" && state != "off") {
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
	switch err := switchGroup(ctx, relay, number, state == "on", *release, *backToSchedule, stdout); {
	case errors.Is(err, errLocked): // said already
		return 1
	case err != nil:
		fmt.Fprintln(stderr, "Error:", err) // an ErrRelayLocked one if the group was locked meanwhile
		return 1
	}
	return 0
}

var errLocked = errors.New("the group is locked")

func switchGroup(ctx context.Context, relay *ionlan.SmartRelay, number int, on, release, backToSchedule bool, out io.Writer) error {
	reading, err := relay.Read(ctx)
	if err != nil {
		return err
	}
	group, err := reading.Group(number)
	if err != nil {
		return err
	}
	channels := make([]string, len(group.Channels))
	for i, c := range group.Channels {
		channels[i] = strconv.Itoa(c)
	}
	fmt.Fprintf(out, "Group %d (channels %s) is in %s.\n", number, strings.Join(channels, ", "), group.Mode)
	if group.Locked() && !release {
		fmt.Fprintln(out, "It is locked. Check the installation, then run again with -release.")
		return errLocked
	}
	if _, err := relay.SetMode(ctx, ionlan.RelayModeManualOverride, number); err != nil { // also releases a locked group
		return err
	}
	if on {
		reading, err = relay.TurnOn(ctx, number)
	} else {
		reading, err = relay.TurnOff(ctx, number)
	}
	if err != nil {
		return err
	}
	if group, err = reading.Group(number); err != nil {
		return err
	}
	fmt.Fprintf(out, "Group %d is %s.\n", number, map[bool]string{true: "on", false: "off"}[group.On])
	if backToSchedule {
		if _, err := relay.SetMode(ctx, ionlan.RelayModeSchedule, number); err != nil {
			return err
		}
		fmt.Fprintf(out, "Group %d follows its schedule again.\n", number)
	}
	return nil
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
