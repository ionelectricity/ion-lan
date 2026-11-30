package ionlan

// What the clients' polling loops share, ported from the Python package's
// _polling.py: a steady schedule and interval checks.

import (
	"context"
	"time"
)

// schedule ticks every interval from when it was made. A tick missed while the
// caller was busy is skipped, so slow answers don't make the polls drift or
// bunch up.
type schedule struct {
	interval time.Duration
	next     time.Time
}

func newSchedule(interval time.Duration) *schedule {
	return &schedule{interval: interval, next: time.Now().Add(interval)}
}

// wait sleeps until the next tick, or returns ctx's error when ctx ends first.
func (s *schedule) wait(ctx context.Context) error {
	now := time.Now()
	if !s.next.After(now) {
		missed := now.Sub(s.next)/s.interval + 1
		s.next = s.next.Add(missed * s.interval)
	}
	err := sleep(ctx, s.next.Sub(now))
	s.next = s.next.Add(s.interval)
	return err
}

// pollInterval is the interval a polling method was given: fallback for 0, or
// an ErrInvalidArgument error when it is shorter than minimum.
func pollInterval(interval, minimum, fallback time.Duration, why string) (time.Duration, error) {
	if interval == 0 {
		return fallback, nil
	}
	if interval < minimum {
		return 0, newError(ErrInvalidArgument, "the interval must be at least %s, not %s: %s", seconds(minimum), seconds(interval), why)
	}
	return interval, nil
}
