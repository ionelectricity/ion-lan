package ionlan

// SmartRelay.Watch and Events against the simulator. The Python package's
// tests/test_relay_streams.py has the same cases.

import (
	"context"
	"encoding/json"
	"errors"
	"iter"
	"reflect"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

// tick is the polling interval in these tests, shortened from 3 s.
const tick = 50 * time.Millisecond

func streamSim(t *testing.T, o simtest.Options) *simtest.Sim {
	t.Helper()
	if o.ApplyDelay == 0 {
		o.ApplyDelay = 100 * time.Millisecond
	}
	return relaySim(t, o)
}

func connectStreams(t *testing.T, sim *simtest.Sim, o Options) *SmartRelay {
	t.Helper()
	relay := connect(t, sim, o)
	relay.minInterval, relay.confirmInterval, relay.modeChangeGap = tick, tick, 100*time.Millisecond
	relay.recordRetryDelay = 10 * time.Millisecond
	return relay
}

func watch(relay *SmartRelay, interval time.Duration) func(context.Context) iter.Seq2[RelayReading, error] {
	return func(ctx context.Context) iter.Seq2[RelayReading, error] { return relay.Watch(ctx, interval) }
}

func events(relay *SmartRelay, start *EventCursor) func(context.Context) iter.Seq2[RelayEvent, error] {
	return func(ctx context.Context) iter.Seq2[RelayEvent, error] { return relay.Events(ctx, start, tick) }
}

type logIndex struct {
	log   EventLog
	index int
}

func positions(events []RelayEvent) []logIndex {
	out := make([]logIndex, len(events))
	for i, e := range events {
		out[i] = logIndex{e.Header().Log, e.Header().Index}
	}
	return out
}

func TestWatchYieldsEachNewReadingOnce(t *testing.T) {
	relay := connectStreams(t, streamSim(t, simtest.Options{}), Options{})
	readings, errs := take(stream(t, watch(relay, tick)), 3, 3*time.Second) // two polls for every refresh
	if len(readings) != 3 || len(errs) != 0 {
		t.Fatalf("%d readings, errors %v", len(readings), errs)
	}
	for i := 1; i < 3; i++ {
		if !readings[i].Time.After(readings[i-1].Time) {
			t.Errorf("times %v, %v", readings[i-1].Time, readings[i].Time)
		}
	}
}

func TestWatchRepeatsStaleReadings(t *testing.T) {
	sim := streamSim(t, simtest.Options{})
	sim.Control(t, map[string]any{"refresh": 1e9}) // the measurements stop changing
	relay := connectStreams(t, sim, Options{})
	if readings, _ := take(stream(t, watch(relay, tick)), 3, 500*time.Millisecond); len(readings) != 1 {
		t.Errorf("%d readings", len(readings))
	}
	sim.Control(t, map[string]any{"data_state": "very_old"})
	stale, _ := take(stream(t, watch(relay, tick)), 3, 3*time.Second)
	if len(stale) != 3 {
		t.Fatalf("%d readings", len(stale))
	}
	for _, r := range stale {
		if !r.Stale {
			t.Errorf("not stale: %+v", r)
		}
	}
}

func TestWatchRidesOutAnOutage(t *testing.T) {
	sim := streamSim(t, simtest.Options{})
	relay := connectStreams(t, sim, Options{})
	must[RelayReading](t)(relay.Read(testContext(t))) // the group map is read once, before the outage
	sim.Control(t, map[string]any{"drop": 2})         // the next reading fails, and so does its retry
	readings, errs := take(stream(t, watch(relay, tick)), 1, 3*time.Second)
	if len(readings) != 1 || len(errs) != 1 {
		t.Fatalf("%d readings, errors %v", len(readings), errs)
	}
	wantError(t, errs[0], ErrDeviceConnection, "closed the connection")
}

func TestStreamsEndOnErrorsThatWaitingWontFix(t *testing.T) {
	sim := streamSim(t, simtest.Options{Passcode: "01234567"})
	relay := connectStreams(t, sim, Options{Passcode: "76543210"})
	readings, errs := take(stream(t, watch(relay, tick)), 1, 2*time.Second)
	if len(readings) != 0 || len(errs) != 1 { // the error, and then nothing more
		t.Fatalf("Watch: %d readings, errors %v", len(readings), errs)
	}
	wantError(t, errs[0], ErrAuthentication, "refused the passcode")
	found, errs := take(stream(t, events(relay, nil)), 1, 2*time.Second)
	if len(found) != 0 || len(errs) != 1 {
		t.Fatalf("Events: %d events, errors %v", len(found), errs)
	}
	wantError(t, errs[0], ErrAuthentication, "refused the passcode")
}

func TestIntervalsAndCursorsAreChecked(t *testing.T) {
	relay := must[*SmartRelay](t)(NewSmartRelay("10.0.0.2", Options{}))
	ctx := testContext(t)
	first := func(seq iter.Seq2[RelayEvent, error]) error {
		for _, err := range seq {
			return err
		}
		return nil
	}
	for _, interval := range []time.Duration{2900 * time.Millisecond, -3 * time.Second, time.Nanosecond} {
		for _, err := range relay.Watch(ctx, interval) {
			wantError(t, err, ErrInvalidArgument, "at least 3 s")
			break
		}
		wantError(t, first(relay.Events(ctx, nil, interval)), ErrInvalidArgument, "at least 3 s")
	}
	for _, start := range []EventCursor{{System: 1, PowerQuality: -1}, {System: -1}} {
		wantError(t, first(relay.Events(ctx, &start, 0)), ErrInvalidArgument, "start cursor")
	}
}

func TestEventsFromNowOn(t *testing.T) {
	sim := streamSim(t, simtest.Options{})
	relay := connectStreams(t, sim, Options{})
	sim.Control(t, map[string]any{"pq_event": map[string]any{"channel": 1, "type": "SWELL"}}) // earlier: not reported
	s := stream(t, events(relay, nil))
	until(t, func() bool { // the stream has counted the records
		state := sim.State(t)
		return state["max_in_flight"].(float64) > 0 && state["in_flight"].(float64) == 0
	})
	sim.Control(t, map[string]any{"pq_event": map[string]any{"channel": 2, "type": "DIP", "duration": 80, "value": 190.5}})
	found, errs := take(s, 1, 3*time.Second)
	if len(found) != 1 || len(errs) != 0 {
		t.Fatalf("events %v, errors %v", found, errs)
	}
	event, ok := found[0].(*PowerQualityEvent)
	if !ok {
		t.Fatalf("%T", found[0])
	}
	if event.Channel != 2 || event.Kind != PowerQualityKindDip || event.Duration != 80*time.Millisecond || event.Voltage != 190.5 {
		t.Errorf("%+v", event)
	}
	if *event.Cursor != (EventCursor{System: 2, PowerQuality: 2}) {
		t.Errorf("cursor %+v", *event.Cursor)
	}
}

func TestEventsFromBothLogsInOrderAndResumable(t *testing.T) {
	ctx := testContext(t)
	sim := streamSim(t, simtest.Options{})
	relay := connectStreams(t, sim, Options{})
	must[RelayReading](t)(relay.SetMode(ctx, RelayModeManualOverride, 3))
	sim.Control(t, map[string]any{"pq_event": map[string]any{"channel": 1, "type": "INTERRUPT", "duration": 1500, "value": 0.0}})
	time.Sleep(20 * time.Millisecond)
	must[RelayReading](t)(relay.TurnOn(ctx, 3))
	time.Sleep(20 * time.Millisecond)
	sim.Control(t, map[string]any{"system_event": "TIMECHANGED"})
	time.Sleep(20 * time.Millisecond)
	sim.Control(t, map[string]any{"pq_event": map[string]any{"channel": 4, "type": "SWELL", "value": 255.0}})

	found, errs := take(stream(t, events(relay, &EventCursor{})), 6, 3*time.Second)
	if len(found) != 6 || len(errs) != 0 {
		t.Fatalf("%d events, errors %v", len(found), errs)
	}
	resumed, _ := take(stream(t, events(relay, found[2].Header().Cursor)), 3, 3*time.Second) // as after a restart

	for i := 1; i < len(found); i++ {
		if found[i].Header().Time.Before(found[i-1].Header().Time) {
			t.Errorf("event %d came before event %d", i, i-1)
		}
	}
	got := positions(found)
	sort.Slice(got, func(i, j int) bool {
		if got[i].log != got[j].log {
			return got[i].log < got[j].log
		}
		return got[i].index < got[j].index
	})
	want := []logIndex{
		{EventLogPowerQuality, 0}, {EventLogPowerQuality, 1},
		{EventLogSystem, 0}, {EventLogSystem, 1}, {EventLogSystem, 2}, {EventLogSystem, 3},
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("events %v", got)
	}
	var kinds []DeviceEventKind
	for _, e := range found {
		switch e := e.(type) {
		case *RelayChanged:
			if !reflect.DeepEqual(e.Changes, []RelayChange{{Channel: 3, On: true}}) ||
				!reflect.DeepEqual(e.Before, []bool{true, true, false, false}) || !reflect.DeepEqual(e.After, []bool{true, true, true, false}) {
				t.Errorf("relay change %+v", e)
			}
		case *DeviceEvent:
			kinds = append(kinds, e.Kind)
		}
	}
	if !reflect.DeepEqual(kinds, []DeviceEventKind{DeviceEventKindPowerUp, DeviceEventKindClockSynchronized, DeviceEventKindClockChanged}) {
		t.Errorf("device events %v", kinds)
	}
	if last := found[5].Header().Cursor; *last != (EventCursor{System: 4, PowerQuality: 2}) {
		t.Errorf("last cursor %+v", *last)
	}
	if !reflect.DeepEqual(positions(resumed), positions(found[3:])) {
		t.Errorf("resumed with %v, expected %v", positions(resumed), positions(found[3:]))
	}
}

func TestEventsResumeAfterAnOutageWithoutRepeats(t *testing.T) {
	sim := streamSim(t, simtest.Options{})
	relay := connectStreams(t, sim, Options{})
	s := stream(t, events(relay, &EventCursor{}))
	found, _ := take(s, 1, 3*time.Second)                                    // the next record is already read ahead
	sim.Control(t, map[string]any{"drop": 2, "system_event": "TIMECHANGED"}) // the next poll fails
	more, errs := take(s, 2, 3*time.Second)
	found = append(found, more...)
	want := []logIndex{{EventLogSystem, 0}, {EventLogSystem, 1}, {EventLogSystem, 2}}
	if !reflect.DeepEqual(positions(found), want) {
		t.Errorf("events %v", positions(found))
	}
	if len(errs) != 1 {
		t.Fatalf("errors %v", errs)
	}
	wantError(t, errs[0], ErrDeviceConnection)
}

func TestUnreadableRecordsAreSkipped(t *testing.T) {
	sim := streamSim(t, simtest.Options{})
	sim.Control(t, map[string]any{"damage": []any{map[string]any{"log": "EVENTS", "index": 1}}, "system_event": "TIMECHANGED"})
	logger := &testLogger{}
	relay := connectStreams(t, sim, Options{Logger: logger})
	found, errs := take(stream(t, events(relay, &EventCursor{})), 2, 3*time.Second)
	if len(found) != 2 || found[0].Header().Index != 0 || found[1].Header().Index != 2 || len(errs) != 0 {
		t.Fatalf("events %v, errors %v", positions(found), errs)
	}
	if last := found[1].Header().Cursor; *last != (EventCursor{System: 3}) {
		t.Errorf("last cursor %+v", *last)
	}
	if !logger.said("WARN", "skipped a record", "system event log", "index 1") {
		t.Errorf("logged:\n%s", logger)
	}
}

func TestOverwrittenRecordsAreReported(t *testing.T) {
	saved := logSize[powerQualityLog]
	logSize[powerQualityLog] = 4 // a small log, so it wraps around
	t.Cleanup(func() { logSize[powerQualityLog] = saved })
	sim := streamSim(t, simtest.Options{})
	sim.Control(t, map[string]any{"log_sizes": map[string]int{"EVEPQI": 4}, "pq_burst": 10})
	logger := &testLogger{}
	relay := connectStreams(t, sim, Options{Logger: logger})
	found, _ := take(stream(t, events(relay, &EventCursor{System: 2, PowerQuality: 3})), 4, 3*time.Second)
	var indexes []int
	for _, e := range found {
		indexes = append(indexes, e.Header().Index)
	}
	if !sameInts(indexes, []int{6, 7, 8, 9}) {
		t.Errorf("events %v", positions(found))
	}
	if !logger.said("WARN", "overwritten before they were read", "power-quality log", "lost 3") {
		t.Errorf("logged:\n%s", logger)
	}
}

func TestACursorFromAnotherRelayStartsOver(t *testing.T) {
	logger := &testLogger{}
	relay := connectStreams(t, streamSim(t, simtest.Options{}), Options{Logger: logger})
	found, _ := take(stream(t, events(relay, &EventCursor{System: 500})), 2, 3*time.Second)
	if want := []logIndex{{EventLogSystem, 0}, {EventLogSystem, 1}}; !reflect.DeepEqual(positions(found), want) {
		t.Errorf("events %v", positions(found))
	}
	if !logger.said("WARN", "fewer records than the cursor expects", "cursor 500") {
		t.Errorf("logged:\n%s", logger)
	}
}

func TestALogThatDoesNotAnswerIsTriedAgainNotSkipped(t *testing.T) {
	sim := streamSim(t, simtest.Options{})
	sim.Control(t, map[string]any{"unanswered": 4}) // more failures than one poll's three tries
	logger := &testLogger{}
	relay := connectStreams(t, sim, Options{Logger: logger})
	found, errs := take(stream(t, events(relay, &EventCursor{})), 2, 3*time.Second)
	if want := []logIndex{{EventLogSystem, 0}, {EventLogSystem, 1}}; !reflect.DeepEqual(positions(found), want) {
		t.Errorf("events %v", positions(found)) // nothing lost
	}
	if len(errs) != 1 {
		t.Fatalf("errors %v", errs)
	}
	wantError(t, errs[0], ErrDeviceBusy, "couldn't read record 0 of its system event log")
	if logger.said("skipped") {
		t.Errorf("logged:\n%s", logger)
	}
}

func TestEventCursorsAsJSON(t *testing.T) {
	relay := connectStreams(t, streamSim(t, simtest.Options{}), Options{})
	found, _ := take(stream(t, events(relay, &EventCursor{})), 1, 3*time.Second)
	if len(found) != 1 {
		t.Fatal("no event")
	}
	data := string(must[[]byte](t)(json.Marshal(found[0])))
	for _, want := range []string{`"cursor":{"system":1,"power_quality":0}`, `"type":"device_event"`, `"kind":"power_up"`} {
		if !strings.Contains(data, want) {
			t.Errorf("%s doesn't have %s", data, want)
		}
	}
}

// One client shared by goroutines that read, set modes, switch, watch, follow
// the events and close its connection, all at once (run with -race): a client
// is safe for that, and still sends one request at a time.
func TestOneClientManyGoroutines(t *testing.T) {
	sim := relaySim(t, simtest.Options{Groups: []int{1, 1, 2, 3}})
	relay := connectStreams(t, sim, Options{CommandTimeout: 3 * time.Second})
	ctx, cancel := context.WithTimeout(testContext(t), 2*time.Second)
	defer cancel()
	var wg sync.WaitGroup
	var mu sync.Mutex
	var unexpected []error
	report := func(err error) {
		switch {
		case err == nil, ctx.Err() != nil:
		case errors.Is(err, ErrRelayMode), errors.Is(err, ErrCommandTimeout):
			// The two commanding goroutines get in each other's way: a mode
			// change still under way, a command for a group the other moves.
		default:
			mu.Lock()
			unexpected = append(unexpected, err)
			mu.Unlock()
		}
	}
	run := func(f func()) {
		wg.Add(1)
		go func() { defer wg.Done(); f() }()
	}
	for range 3 {
		run(func() {
			for ctx.Err() == nil {
				_, err := relay.Read(ctx)
				report(err)
				_, err = relay.ReadGroups(ctx)
				report(err)
				_ = relay.URL()
			}
		})
	}
	for i := range 2 {
		run(func() {
			for n := 0; ctx.Err() == nil; n++ {
				_, err := relay.SetMode(ctx, RelayModeManualOverride)
				report(err)
				_, err = relay.TurnOn(ctx, 1+i)
				report(err)
				_, err = relay.Switch(ctx, map[int]bool{1: n%2 == 0, 3: n%2 == 1})
				report(err)
			}
		})
	}
	run(func() {
		for _, err := range relay.Watch(ctx, tick) {
			report(err)
		}
	})
	run(func() {
		for _, err := range relay.Events(ctx, &EventCursor{}, tick) {
			report(err)
		}
	})
	run(func() {
		for ctx.Err() == nil {
			_ = relay.Close()
			time.Sleep(150 * time.Millisecond)
		}
	})
	wg.Wait()
	for _, err := range unexpected {
		t.Error(err)
	}
	if most := sim.State(t)["max_in_flight"]; most != 1.0 {
		t.Errorf("%v requests at once", most)
	}
}
