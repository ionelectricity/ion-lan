package main

// The example runs against the simulator, so it keeps working as the package
// changes. The Python package's tests/test_examples.py has the same cases.
// Each takes a few seconds: the example waits the 3 s the relay needs between
// a mode change and a switch command.

import (
	"bytes"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

func quickRelay(groups []int) simtest.Options {
	return simtest.Options{Groups: groups, ApplyDelay: 50 * time.Millisecond, Refresh: 50 * time.Millisecond}
}

func TestSwitchGroup(t *testing.T) {
	t.Parallel()
	sim := simtest.Start(t, quickRelay([]int{1, 2, 2, 3}))
	var out, errs bytes.Buffer
	if code := run([]string{"-back-to-schedule", sim.Address(), "2", "off"}, &out, &errs); code != 0 {
		t.Fatalf("exit %d: %s", code, errs.String())
	}
	want := []string{
		"Group 2 (channels 2, 3) is in schedule.",
		"Group 2 is off.",
		"Group 2 follows its schedule again.",
	}
	if lines := strings.Split(strings.TrimSpace(out.String()), "\n"); !reflect.DeepEqual(lines, want) {
		t.Errorf("printed %q", lines)
	}
	modes := sim.State(t)["modes"]
	if want := map[string]any{"group_1": "schedule", "group_2": "schedule", "group_3": "schedule"}; !reflect.DeepEqual(modes, want) {
		t.Errorf("modes %v", modes)
	}
}

func TestSwitchGroupLeavesALockedGroupAlone(t *testing.T) {
	t.Parallel()
	sim := simtest.Start(t, quickRelay(nil))
	sim.Control(t, map[string]any{"local_control": map[string]bool{"1": false}})
	var out, errs bytes.Buffer
	if code := run([]string{sim.Address(), "1", "on"}, &out, &errs); code != 1 || !strings.Contains(out.String(), "It is locked.") {
		t.Fatalf("exit %d: %s%s", code, out.String(), errs.String())
	}
	out.Reset()
	if code := run([]string{sim.Address(), "1", "on", "-release"}, &out, &errs); code != 0 {
		t.Fatalf("exit %d: %s", code, errs.String())
	}
	if lines := strings.Split(strings.TrimSpace(out.String()), "\n"); lines[len(lines)-1] != "Group 1 is on." {
		t.Errorf("printed %q", lines)
	}
}

func TestBadArguments(t *testing.T) {
	var out, errs bytes.Buffer
	for _, args := range [][]string{nil, {"10.0.0.2", "5", "on"}, {"10.0.0.2", "1", "maybe"}, {"10.0.0.2", "1"}} {
		if code := run(args, &out, &errs); code != 2 {
			t.Errorf("%q: exit %d", args, code)
		}
	}
}
