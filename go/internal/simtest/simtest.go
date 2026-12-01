// Package simtest starts the repository's simulator (simulator/ion_sim.py) for
// the tests: a simulated iON Smart Relay or HANblue on 127.0.0.1, in a child
// process.
//
// It needs python3, or the interpreter the PYTHON environment variable names.
// Without one, the tests that need the simulator are skipped, unless
// IONLAN_NEED_SIMULATOR is set (as in CI): then they fail.
package simtest

import (
	"bufio"
	"bytes"
	"crypto/tls"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// Options says which device to simulate, and how.
type Options struct {
	// Device is "relay" (the default) or "hanblue".
	Device string
	// Groups is the group of each channel, such as {1, 1, 1, 2}; nil for one
	// group per channel. Relay only.
	Groups []int
	// TimetableOverrides lets a group on its schedule take switch commands until
	// the schedule's next event. Relay only.
	TimetableOverrides bool
	// NotReady is how long the relay answers its relay routes with 503, as while
	// it starts.
	NotReady time.Duration
	// Passcode is the passcode the relay requires; "" for none.
	Passcode string
	// Phases is 1 or 3 (the default). HANblue only.
	Phases int
	// Refresh is the time between new readings; 0 for the simulator's default
	// (relay 3 s, HANblue 60 s).
	Refresh time.Duration
	// ApplyDelay is how long the relays take to move, and a mode change to
	// settle; 0 for the simulator's default (1 s).
	ApplyDelay time.Duration
	// TLS serves HTTPS, with a certificate from Certs. MTLS also requires a client
	// certificate signed by its CA. TLS13 allows TLS 1.3 (the devices speak TLS
	// 1.2).
	TLS, MTLS, TLS13 bool
}

// Sim is a running simulator. It stops when the test that started it ends.
type Sim struct {
	// URL is its base URL, such as "http://127.0.0.1:50123".
	URL string
	// Port is the port it listens on.
	Port int
	// Certs are its certificates, for TLS and MTLS; nil otherwise.
	Certs *Certs

	client *http.Client
}

// Address is "127.0.0.1:port", the address to give the clients.
func (s *Sim) Address() string { return net.JoinHostPort("127.0.0.1", strconv.Itoa(s.Port)) }

// Root is the repository's root folder, found from the working directory, or ""
// when the simulator isn't there.
func Root() string {
	dir, err := os.Getwd()
	if err != nil {
		return ""
	}
	for {
		if _, err := os.Stat(filepath.Join(dir, "simulator", "ion_sim.py")); err == nil {
			return dir
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

// python is the interpreter for the simulator, or "" when there is none.
func python() string {
	name := os.Getenv("PYTHON")
	if name == "" {
		name = "python3"
	}
	path, err := exec.LookPath(name)
	if err != nil {
		return ""
	}
	return path
}

func unavailable(t testing.TB, why string) {
	t.Helper()
	if os.Getenv("IONLAN_NEED_SIMULATOR") != "" {
		t.Fatal(why)
	}
	t.Skip(why)
}

func secondsArg(d time.Duration) string { return strconv.FormatFloat(d.Seconds(), 'f', -1, 64) }

// Start starts a simulated device and waits until it listens.
func Start(t testing.TB, o Options) *Sim {
	t.Helper()
	root, interpreter := Root(), python()
	if root == "" {
		unavailable(t, "needs the repository's simulator/ folder")
	}
	if interpreter == "" {
		unavailable(t, "needs python3 for the simulator (or set PYTHON)")
	}
	device := o.Device
	if device == "" {
		device = "relay"
	}
	args := []string{filepath.Join(root, "simulator", "ion_sim.py"), device}
	if o.Groups != nil {
		parts := make([]string, len(o.Groups))
		for i, g := range o.Groups {
			parts[i] = strconv.Itoa(g)
		}
		args = append(args, "--groups", strings.Join(parts, ","))
	}
	if o.TimetableOverrides {
		args = append(args, "--timetable-overrides")
	}
	if o.NotReady > 0 {
		args = append(args, "--not-ready", secondsArg(o.NotReady))
	}
	if o.Passcode != "" {
		args = append(args, "--passcode", o.Passcode)
	}
	if o.Phases != 0 {
		args = append(args, "--phases", strconv.Itoa(o.Phases))
	}
	if o.Refresh > 0 {
		args = append(args, "--refresh", secondsArg(o.Refresh))
	}
	if o.ApplyDelay > 0 {
		args = append(args, "--apply-delay", secondsArg(o.ApplyDelay))
	}
	sim := &Sim{}
	if o.TLS || o.MTLS {
		sim.Certs = MakeCerts(t)
		args = append(args, "--cert", sim.Certs.File("server.pem"), "--key", sim.Certs.File("server.key"))
		if o.MTLS {
			args = append(args, "--client-ca", sim.Certs.File("ca.pem"))
		}
		if o.TLS13 {
			args = append(args, "--tls13")
		}
	}

	cmd := exec.Command(interpreter, args...)
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	var stderr lockedBuffer
	cmd.Stderr = &stderr
	if err := cmd.Start(); err != nil {
		t.Fatalf("can't start the simulator: %v", err)
	}
	first, exited := make(chan string, 1), make(chan struct{})
	go func() {
		// The first line says the simulator listens; read the rest so it never blocks.
		lines := bufio.NewReader(stdout)
		if line, err := lines.ReadString('\n'); err == nil {
			first <- line
		}
		_, _ = io.Copy(io.Discard, lines)
		_ = cmd.Wait()
		close(exited)
	}()
	t.Cleanup(func() {
		if cmd.Process.Signal(syscall.SIGTERM) != nil { // no SIGTERM on Windows
			_ = cmd.Process.Kill()
		}
		select {
		case <-exited:
		case <-time.After(5 * time.Second):
			_ = cmd.Process.Kill()
			<-exited
		}
	})
	var ready struct {
		Ready bool   `json:"ready"`
		URL   string `json:"url"`
		Port  int    `json:"port"`
	}
	select {
	case got := <-first:
		if err := json.Unmarshal([]byte(got), &ready); err != nil || !ready.Ready {
			t.Fatalf("the simulator said %q", got)
		}
	case <-exited:
		t.Fatalf("the simulator exited: %s", stderr.String())
	case <-time.After(15 * time.Second):
		t.Fatalf("the simulator didn't start: %s", stderr.String())
	}
	sim.URL, sim.Port = ready.URL, ready.Port
	transport := &http.Transport{Proxy: nil, DisableKeepAlives: true}
	if sim.Certs != nil {
		config := &tls.Config{InsecureSkipVerify: true} // the simulator's own test routes
		if o.MTLS {
			pair, err := tls.X509KeyPair(sim.Certs.ClientPEM, sim.Certs.ClientKeyPEM)
			if err != nil {
				t.Fatal(err)
			}
			config.Certificates = []tls.Certificate{pair}
		}
		transport.TLSClientConfig = config
	}
	sim.client = &http.Client{Transport: transport, Timeout: 10 * time.Second}
	return sim
}

// Control sends test actions to the simulator, such as {"busy": 3} or
// {"fault": {"2": "overvoltage"}}; simulator/ion_sim.py lists them.
func (s *Sim) Control(t testing.TB, actions map[string]any) {
	t.Helper()
	s.call(t, "POST", "/__sim/control", actions)
}

// State is what the simulator says about itself: its groups, modes, the
// commands it got ("commands") and how often each route was asked ("requests").
func (s *Sim) State(t testing.TB) map[string]any {
	t.Helper()
	state, _ := s.call(t, "GET", "/__sim/state", nil).(map[string]any)
	return state
}

// Command is a command the relay got.
type Command struct {
	Method, Path string
	Body         any
	At           float64 // seconds on the simulator's monotonic clock
}

// Commands are the commands the relay got, in order.
func (s *Sim) Commands(t testing.TB) []Command {
	t.Helper()
	var commands []Command
	list, _ := s.State(t)["commands"].([]any)
	for _, item := range list {
		c, _ := item.(map[string]any)
		method, _ := c["method"].(string)
		path, _ := c["path"].(string)
		at, _ := c["at"].(float64)
		commands = append(commands, Command{Method: method, Path: path, Body: c["body"], At: at})
	}
	return commands
}

// Requests is how often the simulator was asked each route, such as
// "GET /api/relays/groups".
func (s *Sim) Requests(t testing.TB) map[string]int {
	t.Helper()
	counts := map[string]int{}
	found, _ := s.State(t)["requests"].(map[string]any)
	for route, n := range found {
		if f, ok := n.(float64); ok {
			counts[route] = int(f)
		}
	}
	return counts
}

// Send is a request to the device from outside the library, as another app
// would send it. It returns the JSON answer.
func (s *Sim) Send(t testing.TB, method, path string, body any) any {
	t.Helper()
	return s.call(t, method, path, body)
}

func (s *Sim) call(t testing.TB, method, path string, body any) any {
	t.Helper()
	var content io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			t.Fatal(err)
		}
		content = bytes.NewReader(data)
	}
	request, err := http.NewRequest(method, s.URL+path, content)
	if err != nil {
		t.Fatal(err)
	}
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	response, err := s.client.Do(request)
	if err != nil {
		t.Fatalf("%s %s: %v", method, path, err)
	}
	defer response.Body.Close()
	data, err := io.ReadAll(response.Body)
	if err != nil {
		t.Fatal(err)
	}
	var answer any
	if len(bytes.TrimSpace(data)) > 0 {
		if err := json.Unmarshal(data, &answer); err != nil {
			t.Fatalf("%s %s answered %d: %s", method, path, response.StatusCode, data)
		}
	}
	if response.StatusCode >= 300 {
		t.Fatalf("%s %s answered %d: %s", method, path, response.StatusCode, data)
	}
	return answer
}

// FreePort is a local port nothing listens on.
func FreePort(t testing.TB) int {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := listener.Addr().(*net.TCPAddr).Port
	if err := listener.Close(); err != nil {
		t.Fatal(err)
	}
	return port
}

type lockedBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *lockedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}
