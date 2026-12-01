package main

// The example runs against the simulator, so it keeps working as the package
// changes. The Python package's tests/test_examples.py has the same cases.

import (
	"bytes"
	"strings"
	"testing"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

func TestReadRelay(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Groups: []int{1, 1, 1, 2}})
	sim.Control(t, map[string]any{"fault": map[string]string{"2": "overvoltage"}})
	var out, errs bytes.Buffer
	if code := run([]string{sim.Address()}, &out, &errs); code != 0 {
		t.Fatalf("exit %d: %s", code, errs.String())
	}
	text := out.String()
	for _, want := range []string{
		"Relay SIM00001 (firmware 2.3.0, measuring chip 1.4.2) at http://" + sim.Address(),
		"Group 1: channels 1, 2, 3, on, schedule\n",
		"Group 2: channel 4, off, fault (overvoltage) [locked]\n",
		"Channel  Group  Relay  Voltage   Current     Power    Imported\n",
		"\nTotal: ",
	} {
		if !strings.Contains(text, want) {
			t.Errorf("no %q in:\n%s", want, text)
		}
	}
	if n := strings.Count(text, " on "); n != 3 {
		t.Errorf("%d channels on:\n%s", n, text)
	}
}

func TestErrorsAreReportedNotRaised(t *testing.T) {
	var out, errs bytes.Buffer
	if code := run([]string{"127.0.0.1:1"}, &out, &errs); code != 1 || !strings.HasPrefix(errs.String(), "Error: ") {
		t.Errorf("exit %d, stderr %q", code, errs.String())
	}
	if code := run(nil, &out, &errs); code != 2 {
		t.Errorf("exit %d without an address", code)
	}
}
