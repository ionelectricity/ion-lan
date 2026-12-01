package ionlan

// The relay's polling methods, ported from the Python package's relay.py: Watch
// for readings, Events for its event logs.

import (
	"context"
	"errors"
	"iter"
	"maps"
	"time"
)

const (
	// eventBatch is how many records are read ahead from each log.
	eventBatch = 16
	// recordAttempts is how often an event record is tried before it is skipped.
	recordAttempts = 3
)

// Watch returns an iterator over the relay's readings: one every interval (0
// means 3 s, the shortest: the relay refreshes its measurements every 3
// seconds), until ctx ends or the loop stops.
//
//	for reading, err := range relay.Watch(ctx, 5*time.Second) {
//		if err != nil {
//			log.Print(err) // the relay can't be reached just now: Watch tries again
//			continue
//		}
//		fmt.Println(reading.Time, reading.ActivePower)
//	}
//
// A reading the relay hasn't refreshed yet isn't yielded twice, unless it is
// stale: then it comes every time, so a stuck measurement shows.
//
// An error comes with a zero reading. One that waiting may fix (ErrDeviceConnection,
// ErrDeviceBusy, ErrNoData) doesn't end the iterator: it tries again at the next
// interval, so break out of the loop to stop on the first one instead. Any other
// error, such as a wrong passcode or an interval shorter than 3 s, is its last
// value. When ctx ends, the iterator ends without an error.
func (r *SmartRelay) Watch(ctx context.Context, interval time.Duration) iter.Seq2[RelayReading, error] {
	interval, err := pollInterval(interval, r.minInterval, relayMinInterval, why3s)
	return func(yield func(RelayReading, error) bool) {
		if err != nil {
			yield(RelayReading{}, err)
			return
		}
		s := newSchedule(interval)
		var last time.Time
		first := true
		for {
			reading, err := r.Read(ctx)
			if ctx.Err() != nil {
				return
			}
			if err != nil {
				if !yield(RelayReading{}, err) || !transient(err) {
					return
				}
			} else if first || !reading.Time.Equal(last) || reading.Stale {
				first, last = false, reading.Time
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

// Events returns an iterator over the relay's events as they happen: relays
// switching (*RelayChanged), voltage events (*PowerQualityEvent), and
// power-ups and clock changes (*DeviceEvent). It checks for new events every
// interval (0 means 3 s, the shortest), until ctx ends or the loop stops.
//
//	for event, err := range relay.Events(ctx, nil, 0) {
//		if err != nil {
//			log.Print(err)
//			continue
//		}
//		if change, ok := event.(*ionlan.RelayChanged); ok {
//			for _, c := range change.Changes {
//				fmt.Println(change.Time, "channel", c.Channel, "on:", c.On)
//			}
//		}
//	}
//
// The relay logs every event, so none is lost between polls, and they come in
// the order the relay logged them. Each event carries a cursor: save the last
// one and pass it back as start after a restart to carry on where you stopped.
// A nil start begins with the events that happen from now on; a cursor of zeros
// with the oldest events the relay still keeps (up to 4096 system events and
// 1024 power-quality events). A record the relay can't read (overwritten before
// it was read, or damaged) is skipped, with a warning to Options.Logger.
//
// Errors come as Watch's do, with a nil event: one that waiting may fix doesn't
// end the iterator, and the next poll carries on after the last event yielded.
func (r *SmartRelay) Events(ctx context.Context, start *EventCursor, interval time.Duration) iter.Seq2[RelayEvent, error] {
	interval, err := pollInterval(interval, r.minInterval, relayMinInterval, why3s)
	var from map[string]int
	if start != nil {
		if start.System < 0 || start.PowerQuality < 0 {
			err = newError(ErrInvalidArgument, "the start cursor must be an earlier event's cursor, not one with a negative position: %+v", *start)
		}
		from = map[string]int{systemLog: start.System, powerQualityLog: start.PowerQuality}
	}
	return func(yield func(RelayEvent, error) bool) {
		if err != nil {
			yield(nil, err)
			return
		}
		position := maps.Clone(from) // nil without a start: from now on
		s := newSchedule(interval)
		for {
			var stopped bool
			var err error
			position, stopped, err = r.readEvents(ctx, position, yield)
			if stopped || ctx.Err() != nil {
				return
			}
			if err != nil && (!yield(nil, err) || !transient(err)) {
				return
			}
			if s.wait(ctx) != nil {
				return
			}
		}
	}
}

type indexedEvent struct {
	index int // the record's number in its log
	event RelayEvent
}

// readEvents yields the events logged since position, merged from the two logs
// by time, and returns the position the next poll starts from. A nil position
// starts at the end of each log. stopped is true when yield asked to stop.
func (r *SmartRelay) readEvents(ctx context.Context, position map[string]int, yield func(RelayEvent, error) bool) (map[string]int, bool, error) {
	page, err := r.t.request(ctx, reqInfoPage)
	if err != nil {
		return position, false, err
	}
	counts := recordCounts(page)
	if position == nil {
		position = maps.Clone(counts) // begin at the end of each log: events from now on
	}
	for _, log := range eventLogs {
		position[log] = r.resumePoint(log, position[log], counts[log])
	}
	ahead := maps.Clone(position) // the next record to read from each log
	queued := map[string][]indexedEvent{}
	for {
		for _, log := range eventLogs { // keep the next record of every log at hand, to merge them by time
			for len(queued[log]) == 0 && ahead[log] < counts[log] { // past unreadable records
				next, found, err := r.readBatch(ctx, log, ahead[log], counts[log])
				if err != nil {
					return position, false, err
				}
				ahead[log], queued[log] = next, found
			}
		}
		pick := ""
		for _, log := range eventLogs { // the earliest; the system log's on a tie
			if len(queued[log]) > 0 && (pick == "" || queued[log][0].event.Header().Time.Before(queued[pick][0].event.Header().Time)) {
				pick = log
			}
		}
		if pick == "" {
			break
		}
		next := queued[pick][0]
		queued[pick] = queued[pick][1:]
		for _, log := range eventLogs { // the next record not yet yielded, in each log
			if len(queued[log]) > 0 {
				position[log] = queued[log][0].index
			} else {
				position[log] = ahead[log]
			}
		}
		cursor := EventCursor{System: position[systemLog], PowerQuality: position[powerQualityLog]}
		if !yield(next.event.withCursor(cursor), nil) {
			return position, true, nil
		}
	}
	maps.Copy(position, ahead) // past any records that were skipped at the end
	return position, false, nil
}

// resumePoint is where to read a log from: position, unless those records are
// gone or the log is shorter.
func (r *SmartRelay) resumePoint(log string, position, count int) int {
	oldest := max(0, count-logSize[log]) // the logs are circular: older records are overwritten
	switch {
	case position > count:
		r.warn("the relay's log has fewer records than the cursor expects, so it is read from its oldest record: the relay may have been reset or replaced",
			"host", r.Host(), "log", logNames[log], "records", count, "cursor", position)
		return oldest
	case position < oldest:
		if position > 0 { // 0 asks for everything the relay keeps, so nothing is lost
			r.warn("records of the relay's log were overwritten before they were read",
				"host", r.Host(), "log", logNames[log], "lost", oldest-position)
		}
		return oldest
	}
	return position
}

// readBatch reads up to eventBatch records of a log from index first: it returns
// the next index and the events read.
func (r *SmartRelay) readBatch(ctx context.Context, log string, first, end int) (int, []indexedEvent, error) {
	index, found := first, []indexedEvent(nil)
	for index < end && index < first+eventBatch {
		event, err := r.readRecord(ctx, log, index)
		if err != nil {
			return first, nil, err
		}
		if event != nil {
			found = append(found, indexedEvent{index, event})
		}
		index++
	}
	return index, found, nil
}

// readRecord reads one record, trying three times. It returns a nil event when
// the record itself can't be read (overwritten meanwhile, or damaged), so the
// stream skips it instead of stopping there for good. A relay that can't read
// its logs at all just now gives an ErrDeviceBusy error, so the stream tries
// again later from the same record.
func (r *SmartRelay) readRecord(ctx context.Context, log string, index int) (RelayEvent, error) {
	var problem error
	for attempt := 0; attempt < recordAttempts; attempt++ {
		if attempt > 0 {
			if err := sleep(ctx, r.recordRetryDelay*time.Duration(attempt)); err != nil {
				return nil, err
			}
		}
		answer, err := r.t.request(ctx, reqReadRecord(log, index))
		if err != nil {
			if errors.Is(err, ErrNoData) || (errors.Is(err, ErrDevice) && recordFault(err) != "") {
				problem = err
				continue
			}
			return nil, err // such as a firmware without this request: waiting won't help
		}
		event, err := relayEvent(log, answer)
		if err == nil {
			return event, nil
		}
		problem = err // the same record decodes the same way: no point reading it again
		break
	}
	if recordFault(problem) == "unanswered" {
		return nil, newError(ErrDeviceBusy, "the relay couldn't read record %d of its %s just now", index, logNames[log]).withCause(problem)
	}
	r.warn("skipped a record of the relay's log, which can't be read",
		"host", r.Host(), "log", logNames[log], "index", index, "error", problem)
	return nil, nil
}
