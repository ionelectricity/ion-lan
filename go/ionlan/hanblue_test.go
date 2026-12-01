package ionlan

// HANblue against the simulator: readings, info and Watch. The Python
// package's tests/test_hanblue.py has the same cases.

import (
	"context"
	"iter"
	"testing"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

func connectHANblue(t *testing.T, sim *simtest.Sim) *HANblue {
	t.Helper()
	hanblue, err := NewHANblue(sim.Address(), HANblueOptions{})
	if err != nil {
		t.Fatal(err)
	}
	hanblue.minInterval = tick
	t.Cleanup(func() { _ = hanblue.Close() })
	return hanblue
}

func watchMeter(h *HANblue, interval time.Duration) func(context.Context) iter.Seq2[MeterReading, error] {
	return func(ctx context.Context) iter.Seq2[MeterReading, error] { return h.Watch(ctx, interval) }
}

func TestReadingAndInfo(t *testing.T) {
	ctx := testContext(t)
	hanblue := connectHANblue(t, simtest.Start(t, simtest.Options{Device: "hanblue", Phases: 3}))
	reading := must[MeterReading](t)(hanblue.Read(ctx))
	if len(reading.Phases) != 3 {
		t.Fatalf("phases %+v", reading.Phases)
	}
	for i, p := range reading.Phases {
		if p.Phase != i+1 || p.PowerFactor == nil || *p.PowerFactor != 0.93 {
			t.Errorf("phase %+v", p)
		}
	}
	if reading.SupplyOn == nil || !*reading.SupplyOn || reading.Time == nil {
		t.Errorf("supply %v, time %v", reading.SupplyOn, reading.Time)
	}
	if reading.ActivePower == nil || *reading.ActivePower <= 0 || reading.EnergyImported == nil || *reading.EnergyImported <= 4_000_000 {
		t.Errorf("power %v W, energy %v Wh", reading.ActivePower, reading.EnergyImported)
	}
	if len(reading.Tariffs) != 6 || reading.Tariffs[5].Tariff != 6 {
		t.Errorf("tariffs %+v", reading.Tariffs)
	}
	info := must[HANblueInfo](t)(hanblue.Info(ctx))
	if info != (HANblueInfo{DeviceID: "sim-hanblue-0001", CloudConnected: true, ReadInterval: time.Minute}) {
		t.Errorf("info %+v", info)
	}
}

func TestSinglePhaseMeter(t *testing.T) {
	hanblue := connectHANblue(t, simtest.Start(t, simtest.Options{Device: "hanblue", Phases: 1}))
	reading := must[MeterReading](t)(hanblue.Read(testContext(t)))
	if len(reading.Phases) != 1 || reading.Phases[0].Voltage == nil || !(225 < *reading.Phases[0].Voltage && *reading.Phases[0].Voltage < 240) {
		t.Errorf("phases %+v", reading.Phases)
	}
}

func TestNoReadingYet(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Device: "hanblue"})
	sim.Control(t, map[string]any{"snapshot": map[string]any{}}) // what the HANblue sends before its first meter read
	_, err := connectHANblue(t, sim).Read(testContext(t))
	wantError(t, err, ErrNoData, "no meter reading yet")
}

func TestWatchYieldsEachMeterReadingOnce(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Device: "hanblue", Refresh: time.Second}) // the meter's time moves in whole seconds
	readings, errs := take(stream(t, watchMeter(connectHANblue(t, sim), tick)), 2, 3500*time.Millisecond)
	if len(readings) != 2 || len(errs) != 0 {
		t.Fatalf("%d readings, errors %v", len(readings), errs)
	}
	if !readings[0].Time.Before(*readings[1].Time) {
		t.Errorf("times %v, %v", readings[0].Time, readings[1].Time)
	}
}

func TestWatchWaitsForTheFirstReading(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Device: "hanblue"})
	sim.Control(t, map[string]any{"snapshot": map[string]any{}})
	s := stream(t, watchMeter(connectHANblue(t, sim), tick))
	readings, errs := take(s, 1, 200*time.Millisecond)
	if len(readings) != 0 || len(errs) < 2 { // it goes on asking
		t.Fatalf("%d readings, errors %v", len(readings), errs)
	}
	wantError(t, errs[0], ErrNoData, "no meter reading yet")
	sim.Control(t, map[string]any{"snapshot": nil}) // the HANblue reads the meter
	readings, _ = take(s, 1, 3*time.Second)
	if len(readings) != 1 || readings[0].ActivePower == nil {
		t.Errorf("readings %+v", readings)
	}
}

func TestWatchWithoutAMeterClockComparesValues(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Device: "hanblue"})
	sim.Control(t, map[string]any{"snapshot": map[string]any{"total": map[string]any{"activePower": 1000000}}}) // a meter without a clock
	s := stream(t, watchMeter(connectHANblue(t, sim), tick))
	first, _ := take(s, 1, 3*time.Second)
	if len(first) != 1 || first[0].Time != nil || *first[0].ActivePower != 1000 {
		t.Fatalf("readings %+v", first)
	}
	if again, _ := take(s, 1, 300*time.Millisecond); len(again) != 0 { // several polls of the same values
		t.Errorf("the same values again: %+v", again)
	}
	sim.Control(t, map[string]any{"snapshot": map[string]any{"total": map[string]any{"activePower": 2000000}}})
	changed, _ := take(s, 1, 3*time.Second)
	if len(changed) != 1 || *changed[0].ActivePower != 2000 {
		t.Errorf("readings %+v", changed)
	}
}

func TestWatchIntervalAndSettings(t *testing.T) {
	hanblue := must[*HANblue](t)(NewHANblue("10.0.0.2", HANblueOptions{}))
	for _, interval := range []time.Duration{9900 * time.Millisecond, -time.Second} {
		for _, err := range hanblue.Watch(testContext(t), interval) {
			wantError(t, err, ErrInvalidArgument, "at least 10 s")
			break
		}
	}
	if hanblue.URL() != "http://10.0.0.2:80" || hanblue.Host() != "10.0.0.2" {
		t.Errorf("URL %q, host %q", hanblue.URL(), hanblue.Host())
	}
	if url := must[*HANblue](t)(NewHANblue("10.0.0.2:8081", HANblueOptions{})).URL(); url != "http://10.0.0.2:8081" {
		t.Errorf("URL %q", url)
	}
	_, err := NewHANblue("https://10.0.0.2", HANblueOptions{})
	wantError(t, err, ErrInvalidArgument, "plain HTTP only")
	_, err = NewHANblue("10.0.0.2", HANblueOptions{Timeout: -time.Second})
	wantError(t, err, ErrInvalidArgument)
}

func TestWrongKindOfDevice(t *testing.T) {
	ctx := testContext(t)
	relay := simtest.Start(t, simtest.Options{})
	_, err := connectHANblue(t, relay).Read(ctx)
	wantError(t, err, ErrDevice, "doesn't support")
	meter := simtest.Start(t, simtest.Options{Device: "hanblue"})
	_, err = connect(t, meter, Options{}).Read(ctx)
	wantError(t, err, ErrDevice, "redirected")
}
