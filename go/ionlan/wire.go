package ionlan

// The devices' LAN API: request paths and bodies, ported from the Python
// package's _wire.py and _hanblue_v1.py. When the firmware's API changes, this
// file changes and code that uses the clients doesn't.

import (
	"errors"
	"fmt"
	"time"
)

type request struct {
	method, path string
	body         any // a JSON body, or nil
}

var (
	reqDeviceInfo    = request{"GET", "/api/deviceInfo", nil}
	reqInfoPage      = request{"POST", "/api/readInfo", map[string]string{"page": "pageInfo"}}
	reqLivePage      = request{"POST", "/api/readInfo", map[string]string{"page": "pageMData"}}
	reqHarmonicsPage = request{"POST", "/api/readInfo", map[string]string{"page": "pageFFTData"}}
	// Which group each channel is in. Read only: grouping the channels is the
	// installer's job.
	reqGroupMap = request{"GET", "/api/relays/groups", nil}
	reqRelays   = request{"GET", "/api/relays", nil}
	reqModes    = request{"GET", "/api/relays/modes", nil}

	reqMeterReading = request{"GET", "/api/meter/snapshot", nil}
	reqCloudStatus  = request{"GET", "/api/cloud/status", nil}
)

const (
	systemLog       = "EVENTS"
	powerQualityLog = "EVEPQI"

	// hanblueMinInterval: the HANblue reads the meter at most this often.
	hanblueMinInterval = 10 * time.Second
	// hanblueDefaultInterval: how often it reads the meter, unless it was set to
	// something else.
	hanblueDefaultInterval = 60 * time.Second
)

var (
	eventLogs = []string{systemLog, powerQualityLog}
	logNames  = map[string]string{systemLog: "system event log", powerQualityLog: "power-quality log"}
	// Where the info page counts the records written to each log since the relay
	// was made.
	recordCountIndex = map[string]int{systemLog: 7, powerQualityLog: 6}
	// How many records each log keeps before the oldest is overwritten.
	logSize = map[string]int{systemLog: 4096, powerQualityLog: 1024}
)

// reqSwitch switches groups on (true) or off (false). The relay answers 202 and
// carries it out.
func reqSwitch(states map[int]bool) request {
	desired := map[string]bool{} // encoding/json writes map keys in order
	for g, on := range states {
		desired[fmt.Sprintf("group_%d", g)] = on
	}
	return request{"PATCH", "/api/relays", map[string]any{"desired": desired}}
}

// reqSetModes gives groups a mode: "schedule", "manual_override" or "managed".
// The relay answers 202.
func reqSetModes(modes map[int]RelayMode) request {
	body := map[string]string{}
	for g, m := range modes {
		body[fmt.Sprintf("group_%d", g)] = string(m)
	}
	return request{"PATCH", "/api/relays/modes", body}
}

// reqReadRecord reads one record of an event log.
func reqReadRecord(log string, index int) request {
	return request{"POST", "/api/readFile", map[string]any{"fn": log, "index": index, "addr": 1}}
}

// recordFault is what a device error on reqReadRecord means: "damaged" when the
// record failed its checksum (reading it again won't help), "unanswered" when
// the relay's measuring chip, which keeps the logs, didn't answer (try again
// later), "" for anything else.
func recordFault(err error) string {
	var e *Error
	if !errors.As(err, &e) || e.code != "ERROR" {
		return ""
	}
	if e.reported == "DATA ERROR" {
		return "damaged"
	}
	return "unanswered"
}

// refusal is the relay's reason when it refused a command in the group's
// present state (409).
func refusal(err error) (string, bool) {
	var e *Error
	if !errors.As(err, &e) || e.status != 409 {
		return "", false
	}
	if e.reported == "" {
		return "the relay refused the change", true
	}
	return e.reported, true
}

// recordCounts are the records written to each event log so far, from the info
// page.
func recordCounts(pageInfo any) map[string]int {
	counts, _ := mapping(pageInfo)["index"].([]any)
	found := map[string]int{}
	for log, position := range recordCountIndex {
		found[log] = 0
		if position < len(counts) {
			if v, ok := counts[position].(float64); ok && v >= 0 && v == float64(int64(v)) && v < 1<<53 {
				found[log] = int(v)
			}
		}
	}
	return found
}
