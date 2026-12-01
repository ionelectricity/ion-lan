package ionlan

// The transport against the simulator: HTTP, HTTPS, mTLS, passcodes, retries and
// failures. The Python package's tests/test_transport.py has the same cases.

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/ion-intelligent-electricity/ion-lan/go/internal/simtest"
)

func newTestTransport(t *testing.T, address string, o Options) *transport {
	t.Helper()
	tr, err := newTransport(address, o)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(tr.close)
	return tr
}

func answer(t *testing.T, tr *transport, r request) map[string]any {
	t.Helper()
	data, err := tr.request(testContext(t), r)
	if err != nil {
		t.Fatal(err)
	}
	m, ok := data.(map[string]any)
	if !ok {
		t.Fatalf("answer %v", data)
	}
	return m
}

func clientCert(t *testing.T, certPEM, keyPEM []byte) *tls.Certificate {
	t.Helper()
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		t.Fatal(err)
	}
	return &pair
}

func TestPlainHTTP(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	tr := newTestTransport(t, sim.Address(), Options{Scheme: "http"})
	if got := answer(t, tr, reqDeviceInfo)["fwVersion"]; got != "2.3.0" {
		t.Errorf("fwVersion %v", got)
	}
	if tr.url() != "http://"+sim.Address() {
		t.Errorf("url %q", tr.url())
	}
}

func TestFindsPlainHTTP(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	tr := newTestTransport(t, sim.Address(), Options{})
	if scheme, _ := tr.known(); scheme != "" || tr.url() != sim.Address() {
		t.Errorf("scheme %q, url %q before the first request", scheme, tr.url())
	}
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
	if scheme, port := tr.known(); scheme != "http" || port != sim.Port {
		t.Errorf("found %s on port %d", scheme, port)
	}
}

func TestFindsHTTPS(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{TLS: true})
	tr := newTestTransport(t, sim.Address(), Options{CACertPEM: sim.Certs.CAPEM})
	if got := answer(t, tr, reqDeviceInfo)["authEnabled"]; got != false {
		t.Errorf("authEnabled %v", got)
	}
	if scheme, _ := tr.known(); scheme != "https" {
		t.Errorf("scheme %q", scheme)
	}
	tr = newTestTransport(t, "https://"+sim.Address(), Options{CACertPEM: sim.Certs.CAPEM})
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
}

func TestUntrustedCertificateIsAnErrorNotAFallback(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{TLS: true})
	for _, scheme := range []string{"", "https"} {
		tr := newTestTransport(t, sim.Address(), Options{Scheme: scheme})
		_, err := tr.request(testContext(t), reqDeviceInfo)
		wantError(t, err, ErrTLS, "isn't trusted", "Options.CACertPEM")
		if found, _ := tr.known(); found == "http" {
			t.Error("fell back to plain HTTP")
		}
	}
	// A CA that didn't sign the device's certificate.
	other := simtest.MakeCerts(t)
	tr := newTestTransport(t, sim.Address(), Options{CACertPEM: other.CAPEM})
	_, err := tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrTLS, "isn't trusted")
}

func TestVerificationCanBeTurnedOff(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{TLS: true})
	tr := newTestTransport(t, sim.Address(), Options{InsecureSkipVerify: true})
	if got := answer(t, tr, reqDeviceInfo)["fwVersion"]; got != "2.3.0" {
		t.Errorf("fwVersion %v", got)
	}
}

func TestHTTPSRequiredButTheDeviceServesHTTP(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	tr := newTestTransport(t, sim.Address(), Options{Scheme: "https"})
	_, err := tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrTLS, "doesn't use HTTPS")
}

func TestClientCertificate(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{MTLS: true})
	c := sim.Certs
	tr := newTestTransport(t, sim.Address(), Options{CACertPEM: c.CAPEM, ClientCertificate: clientCert(t, c.ClientPEM, c.ClientKeyPEM)})
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
}

func TestClientCertificateMissingOrRefused(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{MTLS: true})
	c := sim.Certs
	tr := newTestTransport(t, sim.Address(), Options{CACertPEM: c.CAPEM})
	_, err := tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrAuthentication, "client certificate", "Options.ClientCertificate")
	tr = newTestTransport(t, sim.Address(), Options{CACertPEM: c.CAPEM, ClientCertificate: clientCert(t, c.StrangerPEM, c.StrangerKeyPEM)})
	_, err = tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrAuthentication, "refused the client certificate")
}

func TestClientCertificateMissingWithTLS13(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{MTLS: true, TLS13: true}) // refuses after the handshake, often by just closing
	tr := newTestTransport(t, sim.Address(), Options{CACertPEM: sim.Certs.CAPEM})
	_, err := tr.request(testContext(t), reqDeviceInfo)
	var e *Error
	if !errors.As(err, &e) || !(errors.Is(err, ErrAuthentication) || errors.Is(err, ErrDeviceConnection) || errors.Is(err, ErrTLS)) {
		t.Fatalf("%v", err)
	}
	wantError(t, err, e.Kind(), "Options.ClientCertificate")
}

func TestBadCertificateSettings(t *testing.T) {
	_, err := newTransport("127.0.0.1", Options{CACertPEM: []byte("not a certificate")})
	wantError(t, err, ErrTLS, "CA certificate")
	certs := simtest.MakeCerts(t)
	_, err = newTransport("127.0.0.1", Options{CACertPEM: certs.CAPEM, InsecureSkipVerify: true})
	wantError(t, err, ErrInvalidArgument, "not both")
}

func TestPasscode(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{Passcode: "01234567"})
	for passcode, says := range map[string]string{"": "requires a passcode", "76543210": "refused the passcode"} {
		tr := newTestTransport(t, sim.Address(), Options{Scheme: "http", Passcode: passcode})
		if got := answer(t, tr, reqDeviceInfo)["authEnabled"]; got != true { // this route stays open
			t.Errorf("authEnabled %v", got)
		}
		_, err := tr.request(testContext(t), reqInfoPage)
		wantError(t, err, ErrAuthentication, says)
	}
	tr := newTestTransport(t, sim.Address(), Options{Scheme: "http", Passcode: "01234567"})
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
}

func TestBusyDeviceIsAskedAgain(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	tr := newTestTransport(t, sim.Address(), Options{Scheme: "http"})
	tr.busyDelay = 10 * time.Millisecond
	sim.Control(t, map[string]any{"busy": 3})
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
	sim.Control(t, map[string]any{"busy": 10})
	_, err := tr.request(testContext(t), reqInfoPage)
	wantError(t, err, ErrDeviceBusy, "after 4 tries")
}

func TestDroppedConnectionIsRetriedOnce(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	tr := newTestTransport(t, sim.Address(), Options{}) // also while it looks for HTTPS
	sim.Control(t, map[string]any{"drop": 1})
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
	sim.Control(t, map[string]any{"drop": 2})
	_, err := tr.request(testContext(t), reqInfoPage)
	wantError(t, err, ErrDeviceConnection, "closed the connection")
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
}

func TestRefusedConnections(t *testing.T) {
	port := simtest.FreePort(t)
	tr := newTestTransport(t, fmt.Sprintf("127.0.0.1:%d", port), Options{Scheme: "http"})
	_, err := tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrDeviceConnection, "refused the connection")
	tr = newTestTransport(t, "127.0.0.1", Options{})
	tr.tlsPort, tr.plainPort = simtest.FreePort(t), simtest.FreePort(t)
	_, err = tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrDeviceConnection, fmt.Sprintf("port %d (HTTPS) and port %d (HTTP)", tr.tlsPort, tr.plainPort))
}

func TestFallsBackFromHTTPSOn443ToHTTPOn80(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	tr := newTestTransport(t, "127.0.0.1", Options{})
	tr.tlsPort, tr.plainPort = simtest.FreePort(t), sim.Port // stand-ins for 443 and 80
	if _, ok := answer(t, tr, reqInfoPage)["serial_number"]; !ok {
		t.Error("no serial number")
	}
	if scheme, port := tr.known(); scheme != "http" || port != sim.Port {
		t.Errorf("found %s on port %d", scheme, port)
	}
}

func TestTimeout(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	sim.Control(t, map[string]any{"delay": 0.6})
	tr := newTestTransport(t, sim.Address(), Options{Scheme: "http", Timeout: 200 * time.Millisecond})
	_, err := tr.request(testContext(t), reqDeviceInfo)
	wantError(t, err, ErrDeviceConnection, "didn't answer within 0.2 s")
	// A slow device isn't the caller's deadline.
	var netErr net.Error
	if errors.Is(err, context.DeadlineExceeded) || !errors.As(err, &netErr) || !netErr.Timeout() {
		t.Errorf("a slow device: %v", err)
	}
	// The context's deadline, when it comes first, is the context's own error.
	ctx, cancel := context.WithTimeout(testContext(t), 100*time.Millisecond)
	defer cancel()
	if _, err := tr.request(ctx, reqDeviceInfo); !errors.Is(err, context.DeadlineExceeded) || errors.Is(err, ErrDeviceConnection) {
		t.Errorf("%v", err)
	}
}

// The request's own timeout, while connecting or waiting for the answer, comes
// from the device, so neither kind matches context.DeadlineExceeded, which the
// network error under them does.
func TestDeviceTimeoutsAreNotTheContextsDeadline(t *testing.T) {
	tr := newTestTransport(t, "10.0.0.2", Options{Scheme: "http", Timeout: 500 * time.Millisecond})
	cause := &url.Error{Op: "Get", URL: "http://10.0.0.2:80/api/deviceInfo", Err: context.DeadlineExceeded}
	for _, kind := range []string{"timeout", "connect_timeout"} {
		err := tr.failureError(&failure{cause: cause, scheme: "http", port: 80, kind: kind, connecting: kind == "connect_timeout"})
		var netErr net.Error
		if !errors.Is(err, ErrDeviceConnection) || errors.Is(err, context.DeadlineExceeded) ||
			!errors.As(err, &netErr) || !netErr.Timeout() {
			t.Errorf("%s: %v", kind, err)
		}
	}
}

// alertingServer answers every TLS ClientHello with one fatal alert, as a
// device's TLS stack does when it refuses the client certificate or wants one.
func alertingServer(t *testing.T, code byte) string {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				_ = c.SetDeadline(time.Now().Add(5 * time.Second))
				hello := make([]byte, 4096)
				if _, err := c.Read(hello); err != nil {
					return
				}
				_, _ = c.Write([]byte{21, 3, 3, 0, 2, 2, code}) // an alert record: level fatal, then the alert
				_, _ = c.Read(hello)                            // until the client hangs up
			}()
		}
	}()
	return l.Addr().String()
}

// Alerts as Go's crypto/tls words them, from real alert records. TestClassify
// writes the words by hand, so it can't tell when they aren't Go's.
func TestTLSAlerts(t *testing.T) {
	certs := simtest.MakeCerts(t)
	certificate := clientCert(t, certs.ClientPEM, certs.ClientKeyPEM)
	for _, c := range []struct {
		alert    byte
		withCert bool
		kind     error
		says     string
	}{
		{41, false, ErrAuthentication, "requires a client certificate"},  // no_certificate
		{116, false, ErrAuthentication, "requires a client certificate"}, // certificate_required
		{42, true, ErrAuthentication, "refused the client certificate"},  // bad_certificate
		{46, true, ErrAuthentication, "refused the client certificate"},  // certificate_unknown
		{48, true, ErrAuthentication, "refused the client certificate"},  // unknown_ca
		{49, true, ErrAuthentication, "refused the client certificate"},  // access_denied
		{40, false, ErrAuthentication, "probably requires a client certificate"},
		{40, true, ErrTLS, "handshake failure"},
		{80, true, ErrTLS, "internal error"},
	} {
		o := Options{Scheme: "https", InsecureSkipVerify: true}
		if c.withCert {
			o.ClientCertificate = certificate
		}
		tr := newTestTransport(t, alertingServer(t, c.alert), o)
		_, err := tr.request(testContext(t), reqDeviceInfo)
		if err == nil || !errors.Is(err, c.kind) || !strings.Contains(err.Error(), c.says) {
			t.Errorf("alert %d: %v; expected %v saying %q", c.alert, err, c.kind, c.says)
		}
	}
}

func TestOneRequestAtATime(t *testing.T) {
	sim := simtest.Start(t, simtest.Options{})
	sim.Control(t, map[string]any{"delay": 0.03})
	tr := newTestTransport(t, sim.Address(), Options{Scheme: "http"})
	var wg sync.WaitGroup
	errs := make(chan error, 6)
	for range 6 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, err := tr.request(testContext(t), reqInfoPage)
			errs <- err
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Error(err)
		}
	}
	if most := sim.State(t)["max_in_flight"]; most != 1.0 {
		t.Errorf("%v requests at once", most)
	}
}

func TestSplitAddress(t *testing.T) {
	for address, want := range map[string]struct {
		scheme, host string
		port         int
	}{
		"192.168.1.50":            {"", "192.168.1.50", 0},
		"192.168.1.50:8080":       {"", "192.168.1.50", 8080},
		"https://10.0.0.2":        {"https", "10.0.0.2", 0},
		"HTTP://device.local:81/": {"http", "device.local", 81},
		"[fe80::1]:443":           {"", "fe80::1", 443},
		"fe80::1":                 {"", "fe80::1", 0},
		"  10.0.0.3  ":            {"", "10.0.0.3", 0},
	} {
		scheme, host, port, err := splitAddress(address)
		if err != nil || scheme != want.scheme || host != want.host || port != want.port {
			t.Errorf("%q: %q %q %d %v", address, scheme, host, port, err)
		}
	}
	for _, address := range []string{"", "10.0.0.2:0", "10.0.0.2:http", "http://10.0.0.2/api", "[fe80::1", "[fe80::1]x", ":80", "10.0.0.2:+80", "user@10.0.0.2"} {
		_, _, _, err := splitAddress(address)
		wantError(t, err, ErrInvalidArgument)
	}
}

func TestSettingsThatDisagree(t *testing.T) {
	for address, o := range map[string]Options{
		"https://10.0.0.2": {Scheme: "http"},
		"10.0.0.2:80":      {Port: 81},
		"10.0.0.3":         {Scheme: "HTTPS"},
	} {
		_, err := newTransport(address, o)
		wantError(t, err, ErrInvalidArgument)
	}
	for address, want := range map[string]struct {
		o   Options
		url string
	}{
		"https://10.0.0.2": {Options{}, "https://10.0.0.2:443"},
		"10.0.0.2":         {Options{Scheme: "http"}, "http://10.0.0.2:80"},
		"fe80::1":          {Options{Port: 8443}, "[fe80::1]:8443"},
		"10.0.0.4":         {Options{}, "10.0.0.4"},
	} {
		if got := newTestTransport(t, address, want.o).url(); got != want.url {
			t.Errorf("%q: %q, expected %q", address, got, want.url)
		}
	}
}

func TestClassify(t *testing.T) {
	syscallError := func(op string, errno syscall.Errno) error {
		return &net.OpError{Op: op, Net: "tcp", Err: os.NewSyscallError(op, errno)}
	}
	for _, c := range []struct {
		err  error
		want string
	}{
		{&net.DNSError{Err: "no such host", Name: "relay.local", IsNotFound: true}, "dns"},
		{syscallError("dial", syscall.ECONNREFUSED), "refused"},
		{syscallError("dial", syscall.EHOSTUNREACH), "unreachable"},
		{syscallError("read", syscall.ECONNRESET), "closed"},
		{tls.RecordHeaderError{Msg: "first record does not look like a TLS handshake"}, "not_tls"},
		{fmt.Errorf("Get: %w", http.ErrSchemeMismatch), "not_tls"},
		{&net.OpError{Op: "remote error", Err: errors.New("tls: bad certificate")}, "cert_refused"},
		{&net.OpError{Op: "remote error", Err: errors.New("tls: certificate required")}, "cert_required"},
		{&net.OpError{Op: "remote error", Err: errors.New("tls: handshake failure")}, "tls"},
		{errors.New("something else"), "other"},
	} {
		if got := classify(c.err, false); got != c.want {
			t.Errorf("%v: %s, expected %s", c.err, got, c.want)
		}
	}
	if got := classify(io.EOF, true); got != "closed" {
		t.Errorf("EOF: %s", got)
	}
	if got := classify(context.DeadlineExceeded, true); got != "timeout" {
		t.Errorf("a slow answer: %s", got)
	}
	if got := classify(context.DeadlineExceeded, false); got != "connect_timeout" {
		t.Errorf("a slow connection: %s", got)
	}
}
