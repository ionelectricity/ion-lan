package main

// The example runs against the simulator, so it keeps working as the package
// changes. The Python package's tests/test_examples.py has the same case.

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

func TestLogEventsResumes(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	cursor := filepath.Join(t.TempDir(), "cursor.json")
	var out, errs bytes.Buffer
	if code := run([]string{"-from-oldest", "-count", "1", "-cursor", cursor, sim.Address()}, &out, &errs); code != 0 {
		t.Fatalf("exit %d: %s", code, errs.String())
	}
	if !strings.Contains(out.String(), "  power up") {
		t.Errorf("printed %q", out.String())
	}
	if saved, err := os.ReadFile(cursor); err != nil || string(saved) != `{"system":1,"power_quality":0}` {
		t.Errorf("saved %s (%v)", saved, err)
	}
	out.Reset()
	if code := run([]string{"-count", "1", "-cursor", cursor, sim.Address()}, &out, &errs); code != 0 { // resumes
		t.Fatalf("exit %d: %s", code, errs.String())
	}
	if !strings.Contains(out.String(), "  clock synchronized") {
		t.Errorf("printed %q", out.String())
	}
}

func TestLogEventsStopsOnAnErrorThatWaitingWontFix(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Passcode: "01234567"})
	var out, errs bytes.Buffer
	cursor := filepath.Join(t.TempDir(), "cursor.json")
	if code := run([]string{"-cursor", cursor, sim.Address()}, &out, &errs); code != 1 || !strings.Contains(errs.String(), "passcode") {
		t.Errorf("exit %d, stderr %q", code, errs.String())
	}
}
