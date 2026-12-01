package ionlan

// Shared test helpers: simulated devices with the clients' pauses shortened, and
// reading the polling methods' iterators with a time limit.

import (
	"context"
	"errors"
	"fmt"
	"iter"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

// gap is the pause after a mode change in these tests, shortened from 3 s.
const gap = 300 * time.Millisecond

// testContext is a context that ends with the test, at the latest after 30 s.
func testContext(t *testing.T) context.Context {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	t.Cleanup(cancel)
	return ctx
}

// relaySim is a simulated relay that refreshes its readings every 0.1 s and
// moves 0.2 s after a command, unless o says otherwise.
func relaySim(t *testing.T, o simtest.Options) *simtest.Sim {
	t.Helper()
	if o.Refresh == 0 {
		o.Refresh = 100 * time.Millisecond
	}
	if o.ApplyDelay == 0 {
		o.ApplyDelay = 200 * time.Millisecond
	}
	return simtest.Start(t, o)
}

// connect is a client for a simulated relay, over plain HTTP unless the
// simulator serves HTTPS, with the pauses shortened.
func connect(t *testing.T, sim *simtest.Sim, o Options) *SmartRelay {
	t.Helper()
	if o.Scheme == "" && sim.Certs == nil {
		o.Scheme = "http"
	}
	relay, err := NewSmartRelay(sim.Address(), o)
	if err != nil {
		t.Fatal(err)
	}
	relay.confirmInterval, relay.modeChangeGap = 50*time.Millisecond, gap
	relay.t.notReadyDelay = 50 * time.Millisecond
	t.Cleanup(func() { _ = relay.Close() })
	return relay
}

// must fails the test on an error.
func must[T any](t *testing.T) func(T, error) T {
	return func(value T, err error) T {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
		return value
	}
}

// wantError checks that err is of kind (errors.Is) and that its message says
// each of says.
func wantError(t *testing.T, err error, kind error, says ...string) *Error {
	t.Helper()
	if err == nil {
		t.Fatalf("no error; expected %v", kind)
	}
	if !errors.Is(err, kind) {
		t.Fatalf("%q is not %v", err, kind)
	}
	if testing.Verbose() {
		t.Log(err)
	}
	for _, s := range says {
		if !strings.Contains(err.Error(), s) {
			t.Errorf("%q doesn't say %q", err, s)
		}
	}
	var e *Error
	errors.As(err, &e)
	return e
}

// sameInts reports whether two lists of numbers are equal, nil and empty alike.
func sameInts(a, b []int) bool {
	return fmt.Sprint(a) == fmt.Sprint(b)
}

type yielded[T any] struct {
	value T
	err   error
}

// stream ranges over what seq returns for a context of its own, in a goroutine,
// and hands on what it yields. Its context ends with the test, and the goroutine
// with it.
func stream[T any](t *testing.T, seq func(ctx context.Context) iter.Seq2[T, error]) <-chan yielded[T] {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	out, done := make(chan yielded[T]), make(chan struct{})
	go func() {
		defer close(done)
		defer close(out)
		for value, err := range seq(ctx) {
			select {
			case out <- yielded[T]{value, err}:
			case <-ctx.Done():
				return
			}
		}
	}()
	t.Cleanup(func() {
		cancel()
		<-done
	})
	return out
}

// take is the next count values a stream yields, or fewer if timeout passes
// first, and the errors it yielded meanwhile.
func take[T any](s <-chan yielded[T], count int, timeout time.Duration) ([]T, []error) {
	var values []T
	var errs []error
	deadline := time.After(timeout)
	for len(values) < count {
		select {
		case y, ok := <-s:
			if !ok {
				return values, errs
			}
			if y.err != nil {
				errs = append(errs, y.err)
			} else {
				values = append(values, y.value)
			}
		case <-deadline:
			return values, errs
		}
	}
	return values, errs
}

// until waits for condition, for up to 3 s.
func until(t *testing.T, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for !condition() {
		if time.Now().After(deadline) {
			t.Fatal("timed out")
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// testLogger keeps what the clients log.
type testLogger struct {
	mu    sync.Mutex
	lines []string
}

func (l *testLogger) log(level, msg string, args ...any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.lines = append(l.lines, fmt.Sprintf("%s %s %v", level, msg, args))
}

func (l *testLogger) Warn(msg string, args ...any)  { l.log("WARN", msg, args...) }
func (l *testLogger) Debug(msg string, args ...any) { l.log("DEBUG", msg, args...) }

// said reports whether a line logged says each of says.
func (l *testLogger) said(says ...string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
next:
	for _, line := range l.lines {
		for _, s := range says {
			if !strings.Contains(line, s) {
				continue next
			}
		}
		return true
	}
	return false
}

func (l *testLogger) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return strings.Join(l.lines, "\n")
}
