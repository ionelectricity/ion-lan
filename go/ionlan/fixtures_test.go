package ionlan

// Decoding the shared fixtures in the repository's fixtures/ folder. The Python
// and JavaScript packages decode the same cases, so the three agree on every
// field, unit and edge case: the JSON of each Go result has the fixture's keys
// and values.

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"testing"
	"time"
)

var fixturesDir = filepath.Join("..", "..", "fixtures")

type fixtureCase map[string]json.RawMessage

func (c fixtureCase) name() string {
	var s string
	_ = json.Unmarshal(c["name"], &s)
	return s
}

func (c fixtureCase) value(t *testing.T, key string) any {
	t.Helper()
	raw, ok := c[key]
	if !ok {
		t.Fatalf("the case has no %q", key)
	}
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatalf("%s: %v", key, err)
	}
	return v
}

func (c fixtureCase) text(key string) (string, bool) {
	raw, ok := c[key]
	if !ok {
		return "", false
	}
	var s *string
	if json.Unmarshal(raw, &s) != nil || s == nil {
		return "", false
	}
	return *s, true
}

func loadCases(t *testing.T, file string) []fixtureCase {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(fixturesDir, file))
	if os.IsNotExist(err) {
		t.Skip("these tests need the repository's fixtures/ folder")
	}
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Cases []fixtureCase `json:"cases"`
	}
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if len(doc.Cases) == 0 {
		t.Fatalf("%s has no cases", file)
	}
	return doc.Cases
}

// sameAsFixture checks a result's JSON against a fixture's expected value: the
// same keys, the same values, numbers within 1e-9.
func sameAsFixture(t *testing.T, result any, expected any) {
	t.Helper()
	data, err := json.Marshal(result)
	if err != nil {
		t.Fatalf("encoding the result: %v", err)
	}
	var actual any
	if err := json.Unmarshal(data, &actual); err != nil {
		t.Fatal(err)
	}
	for _, problem := range compareJSON(actual, expected, "result") {
		t.Error(problem)
	}
}

func compareJSON(actual, expected any, path string) []string {
	switch e := expected.(type) {
	case map[string]any:
		a, ok := actual.(map[string]any)
		if !ok {
			return []string{fmt.Sprintf("%s: expected an object, got %v", path, actual)}
		}
		var problems, extra, missing []string
		for k := range a {
			if _, ok := e[k]; !ok {
				extra = append(extra, k)
			}
		}
		for k := range e {
			if _, ok := a[k]; !ok {
				missing = append(missing, k)
			}
		}
		if len(extra) > 0 || len(missing) > 0 {
			sort.Strings(extra)
			sort.Strings(missing)
			return []string{fmt.Sprintf("%s: unexpected keys %v, missing keys %v", path, extra, missing)}
		}
		keys := make([]string, 0, len(e))
		for k := range e {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			problems = append(problems, compareJSON(a[k], e[k], path+"."+k)...)
		}
		return problems
	case []any:
		a, ok := actual.([]any)
		if !ok {
			return []string{fmt.Sprintf("%s: expected a list, got %v", path, actual)}
		}
		if len(a) != len(e) {
			return []string{fmt.Sprintf("%s: %d items, expected %d", path, len(a), len(e))}
		}
		var problems []string
		for i := range e {
			problems = append(problems, compareJSON(a[i], e[i], fmt.Sprintf("%s[%d]", path, i))...)
		}
		return problems
	case float64:
		a, ok := actual.(float64)
		if !ok || !(math.Abs(a-e) <= math.Max(1e-12*math.Max(math.Abs(a), math.Abs(e)), 1e-9)) {
			return []string{fmt.Sprintf("%s: %v, expected %v", path, actual, e)}
		}
		return nil
	default: // strings, booleans, null
		if !reflect.DeepEqual(actual, expected) {
			return []string{fmt.Sprintf("%s: %#v, expected %#v", path, actual, expected)}
		}
		return nil
	}
}

func expectKind(t *testing.T, err error, want string) {
	t.Helper()
	if err == nil {
		t.Fatalf("no error; expected %s", want)
	}
	if got := kindName(err); got != want {
		t.Fatalf("%s (%v); expected %s", got, err, want)
	}
}

func TestFixtureRelayInfo(t *testing.T) {
	for _, c := range loadCases(t, "relay-info.json") {
		t.Run(c.name(), func(t *testing.T) {
			info, err := relayInfo(c.value(t, "device_info"), c.value(t, "page_info"))
			if err != nil {
				t.Fatal(err)
			}
			sameAsFixture(t, info, c.value(t, "expected"))
		})
	}
}

func decodeFixtureReading(t *testing.T, c fixtureCase) (RelayReading, []RelayGroup, error) {
	groups, err := groupMap(c.value(t, "groups"))
	if err != nil {
		return RelayReading{}, nil, err
	}
	reading, err := relayReading(c.value(t, "page"), groups, c.value(t, "relays"), c.value(t, "modes"))
	if err != nil {
		return RelayReading{}, nil, err
	}
	alone, err := relayGroups(groups, c.value(t, "relays"), c.value(t, "modes"))
	return reading, alone, err
}

func TestFixtureRelayReadings(t *testing.T) {
	for _, c := range loadCases(t, "relay-readings.json") {
		t.Run(c.name(), func(t *testing.T) {
			reading, groups, err := decodeFixtureReading(t, c)
			if want, ok := c.text("expected_error"); ok {
				expectKind(t, err, want)
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			sameAsFixture(t, reading, c.value(t, "expected"))
			if !reflect.DeepEqual(groups, reading.Groups) {
				t.Errorf("the groups alone %+v differ from the reading's %+v", groups, reading.Groups)
			}
		})
	}
}

func TestFixtureRelayHarmonics(t *testing.T) {
	for _, c := range loadCases(t, "relay-harmonics.json") {
		t.Run(c.name(), func(t *testing.T) {
			h, err := relayHarmonics(c.value(t, "page"))
			if want, ok := c.text("expected_error"); ok {
				expectKind(t, err, want)
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			sameAsFixture(t, h, c.value(t, "expected"))
		})
	}
}

func TestFixtureRelayEvents(t *testing.T) {
	for _, c := range loadCases(t, "relay-events.json") {
		t.Run(c.name(), func(t *testing.T) {
			log, _ := c.text("log")
			e, err := relayEvent(log, c.value(t, "record"))
			if err != nil {
				t.Fatal(err)
			}
			sameAsFixture(t, e, c.value(t, "expected"))
		})
	}
}

func TestFixtureRelayErrors(t *testing.T) {
	for _, c := range loadCases(t, "relay-errors.json") {
		t.Run(c.name(), func(t *testing.T) {
			var status int
			if err := json.Unmarshal(c["status"], &status); err != nil {
				t.Fatal(err)
			}
			body, _ := c.text("body")
			got, err := parseAnswer(status, []byte(body), "the request")
			want, isError := c.text("error")
			if !isError {
				if err != nil {
					t.Fatal(err)
				}
				var expected any
				if err := json.Unmarshal([]byte(body), &expected); err != nil {
					t.Fatal(err)
				}
				if !reflect.DeepEqual(got, expected) {
					t.Fatalf("%v, expected %v", got, expected)
				}
				return
			}
			expectKind(t, err, want)
		})
	}
}

func TestFixtureMeterReadings(t *testing.T) {
	for _, c := range loadCases(t, "hanblue-readings.json") {
		t.Run(c.name(), func(t *testing.T) {
			m, err := meterReading(c.value(t, "snapshot"))
			if want, ok := c.text("expected_error"); ok {
				expectKind(t, err, want)
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			sameAsFixture(t, m, c.value(t, "expected"))
		})
	}
}

func TestFixtureHANblueInfo(t *testing.T) {
	for _, c := range loadCases(t, "hanblue-info.json") {
		t.Run(c.name(), func(t *testing.T) {
			info, err := hanblueInfo(c.value(t, "cloud_status"))
			if err != nil {
				t.Fatal(err)
			}
			sameAsFixture(t, info, c.value(t, "expected"))
		})
	}
}

// Seconds in the JSON, to the last digit of Python's: a power-quality event's
// duration is duration_ms / 1000 there, and a HANblue's read interval the
// number it sent. The fixtures compare numbers within 1e-9, which would let a
// last digit through.
func TestSecondsInJSONAsPython(t *testing.T) {
	for ms := int64(0); ms <= 100_000; ms++ {
		if got, want := jsonSeconds(time.Duration(ms)*time.Millisecond), float64(ms)/1000; got != want {
			t.Fatalf("%d ms: %v s, Python writes %v", ms, got, want)
		}
	}
	written := func(value any, key string) string {
		t.Helper()
		text, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(text, &fields); err != nil {
			t.Fatal(err)
		}
		return string(fields[key])
	}
	if got := written(&PowerQualityEvent{Duration: 1118 * time.Millisecond}, "duration"); got != "1.118" {
		t.Errorf("1118 ms: %s", got)
	}
	for _, sent := range []string{"10", "60", "10.274", "12.5"} {
		var seconds float64
		_ = json.Unmarshal([]byte(sent), &seconds)
		info, err := hanblueInfo(map[string]any{"publish_frequency": seconds})
		if err != nil {
			t.Fatal(err)
		}
		if got := written(info, "read_interval"); got != sent {
			t.Errorf("read interval %s s: %s", sent, got)
		}
	}
}
