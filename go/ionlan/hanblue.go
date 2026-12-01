package ionlan

// The HANblue meter reader, ported from the Python package's hanblue.py: the
// readings of the electricity meter it's plugged into.

import (
	"context"
	"iter"
	"reflect"
	"time"
)

const whyHANblue = "the HANblue reads the meter at most every 10 s"

// HANblue is a HANblue meter reader on the local network. It reads the meter
// every 60 seconds unless set otherwise (HANblueInfo.ReadInterval says), and
// Read returns the latest reading.
//
// The HANblue serves plain HTTP on the local network and asks for no passcode.
// A HANblue is safe for use by several goroutines; it sends one request at a
// time.
type HANblue struct {
	t           *transport
	minInterval time.Duration // the tests shorten it
}

// NewHANblue returns a client for the HANblue at address: its IP address, such
// as "192.168.1.60", optionally with a port. Its mDNS name works too, but mDNS
// isn't reliable on every network. Nothing is sent yet.
func NewHANblue(address string, o HANblueOptions) (*HANblue, error) {
	scheme, _, _, err := splitAddress(address)
	if err != nil {
		return nil, err
	}
	if scheme == "https" {
		return nil, newError(ErrInvalidArgument, "%q says https, but the HANblue serves plain HTTP only", address)
	}
	t, err := newTransport(address, Options{Port: o.Port, Scheme: "http", Timeout: o.Timeout})
	if err != nil {
		return nil, err
	}
	return &HANblue{t: t, minInterval: hanblueMinInterval}, nil
}

// Host returns the HANblue's address, without scheme or port.
func (h *HANblue) Host() string { return h.t.host }

// URL returns the HANblue's base URL, such as "http://192.168.1.60:80".
func (h *HANblue) URL() string { return h.t.url() }

// Close closes the connection to the HANblue, if one is open. The HANblue can
// still be used: the next request opens a new connection. It returns nil.
func (h *HANblue) Close() error {
	h.t.close()
	return nil
}

// Read returns the meter's latest reading. Before the HANblue has read the
// meter, for example just after it started, the error is an ErrNoData one.
func (h *HANblue) Read(ctx context.Context) (MeterReading, error) {
	snapshot, err := h.t.request(ctx, reqMeterReading)
	if err != nil {
		return MeterReading{}, err
	}
	return meterReading(snapshot)
}

// Info returns the HANblue's cloud ID, its cloud link and how often it reads the
// meter.
func (h *HANblue) Info(ctx context.Context) (HANblueInfo, error) {
	status, err := h.t.request(ctx, reqCloudStatus)
	if err != nil {
		return HANblueInfo{}, err
	}
	return hanblueInfo(status)
}

// Watch returns an iterator over the meter's readings, checking every interval
// (0 means 60 s; at least 10 s), until ctx ends or the loop stops. To get every
// reading, match the HANblue's own read interval (HANblueInfo.ReadInterval).
//
//	for reading, err := range hanblue.Watch(ctx, 0) {
//		if err != nil {
//			log.Print(err) // no reading yet, or the HANblue can't be reached: Watch tries again
//			continue
//		}
//		fmt.Println(*reading.ActivePower, "W")
//	}
//
// A reading is yielded once, when it's new: when the meter's clock moved (back
// too: the meter's clock may have been set back), or, for a meter without a
// clock, when any value changed.
//
// An error comes with a zero reading. One that waiting may fix (ErrDeviceConnection,
// ErrDeviceBusy, ErrNoData) doesn't end the iterator; any other error is its
// last value. When ctx ends, the iterator ends without an error.
func (h *HANblue) Watch(ctx context.Context, interval time.Duration) iter.Seq2[MeterReading, error] {
	interval, err := pollInterval(interval, h.minInterval, hanblueDefaultInterval, whyHANblue)
	return func(yield func(MeterReading, error) bool) {
		if err != nil {
			yield(MeterReading{}, err)
			return
		}
		s := newSchedule(interval)
		var last *MeterReading
		for {
			reading, err := h.Read(ctx)
			if ctx.Err() != nil {
				return
			}
			if err != nil {
				if !yield(MeterReading{}, err) || !transient(err) {
					return
				}
			} else if isNew(reading, last) {
				last = &reading
				if !yield(reading, nil) {
					return
				}
			}
			if s.wait(ctx) != nil {
				return
			}
		}
	}
}

// isNew reports whether a reading is new: one with another meter time (earlier
// too), or without a meter clock, one with any value that differs.
func isNew(reading MeterReading, last *MeterReading) bool {
	if last == nil {
		return true
	}
	if reading.Time != nil && last.Time != nil {
		return !reading.Time.Equal(*last.Time)
	}
	return !reflect.DeepEqual(reading, *last)
}
