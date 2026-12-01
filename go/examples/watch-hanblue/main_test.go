package main

// The example runs against the simulator, so it keeps working as the package
// changes. The Python package's tests/test_examples.py has the same case.

import (
	"bytes"
	"strings"
	"testing"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

func TestWatchHANblue(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Device: "hanblue", Phases: 3})
	var out, errs bytes.Buffer
	if code := run([]string{sim.Address(), "-count", "1"}, &out, &errs); code != 0 {
		t.Fatalf("exit %d: %s", code, errs.String())
	}
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 2 || lines[0] != "The HANblue reads the meter every 60 s." {
		t.Fatalf("printed %q", lines)
	}
	if !strings.Contains(lines[1], " W  imported ") || !strings.Contains(lines[1], "L3 ") {
		t.Errorf("printed %q", lines[1])
	}
}
