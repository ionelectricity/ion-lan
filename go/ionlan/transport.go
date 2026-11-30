package ionlan

// HTTP or HTTPS to one device, ported from the Python package's _transport.py.
// The transport finds out whether the device uses HTTPS, sets up TLS (a CA for
// the device's certificate, a client certificate for mTLS), adds the passcode,
// sends one request at a time, retries when the device is busy or drops a
// connection, and turns every failure into one of the package's errors.

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	defaultTimeout = 10 * time.Second // for each request
	// keepAlive is how long an idle connection is kept; the devices close theirs
	// after about 5 s.
	keepAlive = 4 * time.Second
	// maxAnswer bounds what a device may answer, as a guard against another kind
	// of server.
	maxAnswer = 4 << 20
)

// Options configures a SmartRelay. The zero value suits a relay on plain HTTP or
// with a certificate this computer trusts, and no passcode.
type Options struct {
	// Port is the relay's port, when it isn't the default: 443 for HTTPS, 80 for
	// HTTP. An address with a port ("192.168.1.50:8443") sets it too.
	Port int
	// Scheme is "https" or "http", or "" (the default) to find out on the first
	// request: HTTPS first, then plain HTTP when nothing on the port speaks TLS.
	// "https" never falls back to plain HTTP. An address that starts with
	// "https://" or "http://" sets it too.
	Scheme string
	// Passcode is the relay's 8-digit passcode, if it requires one. It is a
	// string, so leading zeros count.
	Passcode string
	// CACertPEM is the certificate authority that signed the relay's HTTPS
	// certificate, in PEM. The relay's certificate must be signed by it; its host
	// name isn't checked, because relays are reached by IP address and their
	// certificates name a .local wildcard that no address matches.
	CACertPEM []byte
	// InsecureSkipVerify accepts any HTTPS certificate. For a test bench only.
	InsecureSkipVerify bool
	// ClientCertificate is for a relay that requires one (mTLS). Load it with
	// tls.LoadX509KeyPair or tls.X509KeyPair.
	ClientCertificate *tls.Certificate
	// Timeout bounds the wait for each answer. Default 10 s.
	Timeout time.Duration
	// CommandTimeout bounds the wait for the relay to report a switch or a mode
	// change. Default 10 s; the relay itself gives up after 10 s. A context with
	// an earlier deadline shortens it.
	CommandTimeout time.Duration
	// Logger gets the warnings of Events: records skipped because they can't be
	// read, and records lost or a cursor that doesn't fit the relay's logs. Nil
	// logs nothing.
	Logger Logger
}

// Logger is what the clients log to: *slog.Logger is one.
type Logger interface {
	Warn(msg string, args ...any)
	Debug(msg string, args ...any)
}

// HANblueOptions configures a HANblue. The HANblue serves plain HTTP on the
// local network and asks for no passcode.
type HANblueOptions struct {
	// Port is the HANblue's port, when it isn't 80. An address with a port sets
	// it too.
	Port int
	// Timeout bounds the wait for each answer. Default 10 s.
	Timeout time.Duration
}

type transport struct {
	host               string // without brackets
	fixedScheme        string // "https" or "http" when given, else ""
	givenPort          int    // 0 when neither the address nor the options name one
	tlsPort, plainPort int
	timeout            time.Duration
	client             *http.Client
	passcode           string
	clientCert         bool
	userAgent          string
	busyRetries        int
	busyDelay          time.Duration
	notReadyDelay      time.Duration // 0.5, 1 and 2 s: a relay takes seconds to start

	turn chan struct{} // one request at a time: holding its only slot is having the turn

	state  sync.Mutex
	scheme string // "" until the first request finds out
	port   int    // 0 until known
}

func newTransport(address string, o Options) (*transport, error) {
	scheme, host, addressPort, err := splitAddress(address)
	if err != nil {
		return nil, err
	}
	switch o.Scheme {
	case "", "http", "https":
	default:
		return nil, newError(ErrInvalidArgument, "Scheme must be \"https\", \"http\" or \"\", not %q", o.Scheme)
	}
	if scheme != "" {
		if o.Scheme != "" && o.Scheme != scheme {
			return nil, newError(ErrInvalidArgument, "%q says %s, but Scheme is %q", address, scheme, o.Scheme)
		}
	} else {
		scheme = o.Scheme
	}
	port := o.Port
	if port == 0 {
		port = addressPort
	} else if addressPort != 0 && addressPort != port {
		return nil, newError(ErrInvalidArgument, "%q names port %d, but Port is %d", address, addressPort, port)
	}
	if port < 0 || port > 65535 {
		return nil, newError(ErrInvalidArgument, "Port must be a number from 1 to 65535, not %d", port)
	}
	if o.Timeout < 0 {
		return nil, newError(ErrInvalidArgument, "Timeout must be positive, not %v", o.Timeout)
	}
	timeout := o.Timeout
	if timeout == 0 {
		timeout = defaultTimeout
	}
	config, err := tlsConfig(o)
	if err != nil {
		return nil, err
	}
	t := &transport{
		host: host, fixedScheme: scheme, givenPort: port, tlsPort: 443, plainPort: 80, timeout: timeout,
		passcode: o.Passcode, clientCert: o.ClientCertificate != nil,
		userAgent:   "ion-lan-go/" + Version,
		busyRetries: 3, busyDelay: 250 * time.Millisecond, notReadyDelay: 500 * time.Millisecond,
		turn: make(chan struct{}, 1),
	}
	if port != 0 {
		t.tlsPort, t.plainPort = port, port
	}
	switch scheme {
	case "https":
		t.scheme, t.port = "https", t.tlsPort
	case "http":
		t.scheme, t.port = "http", t.plainPort
	}
	t.client = &http.Client{
		Transport: &http.Transport{
			Proxy:               nil, // never send LAN traffic to a proxy set in the environment
			DialContext:         (&net.Dialer{KeepAlive: 5 * time.Second}).DialContext,
			TLSClientConfig:     config,
			TLSHandshakeTimeout: timeout,
			// One connection per device: the relay's HTTPS server takes only two clients at a time.
			MaxIdleConns:        1,
			MaxIdleConnsPerHost: 1,
			MaxConnsPerHost:     1,
			IdleConnTimeout:     keepAlive,
		},
		// The firmware never redirects API calls; a redirect means another kind of device.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	return t, nil
}

// tlsConfig is what to trust, and the client certificate for mTLS.
func tlsConfig(o Options) (*tls.Config, error) {
	if len(o.CACertPEM) > 0 && o.InsecureSkipVerify {
		return nil, newError(ErrInvalidArgument, "set CACertPEM to check the device's certificate, or InsecureSkipVerify to skip the check, not both")
	}
	config := &tls.Config{MinVersion: tls.VersionTLS12}
	if o.ClientCertificate != nil {
		config.Certificates = []tls.Certificate{*o.ClientCertificate}
	}
	switch {
	case o.InsecureSkipVerify:
		config.InsecureSkipVerify = true
	case len(o.CACertPEM) > 0:
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(o.CACertPEM) {
			return nil, newError(ErrTLS, "can't load the CA certificate: CACertPEM holds no PEM certificate")
		}
		// Check the chain against the CA, but not the host name.
		config.InsecureSkipVerify = true
		config.VerifyConnection = func(state tls.ConnectionState) error {
			if len(state.PeerCertificates) == 0 {
				return &untrustedError{errors.New("the device sent no certificate")}
			}
			intermediates := x509.NewCertPool()
			for _, c := range state.PeerCertificates[1:] {
				intermediates.AddCert(c)
			}
			_, err := state.PeerCertificates[0].Verify(x509.VerifyOptions{Roots: pool, Intermediates: intermediates})
			if err != nil {
				return &untrustedError{err}
			}
			return nil
		}
	}
	return config, nil
}

type untrustedError struct{ err error }

func (e *untrustedError) Error() string { return e.err.Error() }
func (e *untrustedError) Unwrap() error { return e.err }

// splitAddress splits "host", "host:port", "[IPv6]:port" or
// "http(s)://host:port" into scheme, host and port. The scheme is "" when the
// address doesn't say, and the port 0.
func splitAddress(address string) (scheme, host string, port int, err error) {
	text := strings.TrimSpace(address)
	if text == "" {
		return "", "", 0, newError(ErrInvalidArgument, "give the device's address, for example \"192.168.1.50\"")
	}
	for _, name := range []string{"https", "http"} {
		if strings.HasPrefix(strings.ToLower(text), name+"://") {
			scheme, text = name, text[len(name)+3:]
			break
		}
	}
	text = strings.TrimRight(text, "/")
	if strings.ContainsAny(text, "/?#@") {
		return "", "", 0, newError(ErrInvalidArgument, "%q: give only the device's address, without a path", address)
	}
	invalid := newError(ErrInvalidArgument, "%q is not a valid address", address)
	switch {
	case strings.HasPrefix(text, "["): // [IPv6] or [IPv6]:port
		end := strings.Index(text, "]")
		if end < 0 {
			return "", "", 0, invalid
		}
		host, rest := text[1:end], text[end+1:]
		if rest != "" {
			if !strings.HasPrefix(rest, ":") {
				return "", "", 0, invalid
			}
			if port, err = portNumber(rest[1:], address); err != nil {
				return "", "", 0, err
			}
		}
		text = host
	case strings.Count(text, ":") == 1: // host:port
		i := strings.Index(text, ":")
		if port, err = portNumber(text[i+1:], address); err != nil {
			return "", "", 0, err
		}
		text = text[:i]
	}
	if text == "" {
		return "", "", 0, newError(ErrInvalidArgument, "%q has no host", address)
	}
	return scheme, text, port, nil
}

func portNumber(text, address string) (int, error) {
	n, err := strconv.Atoi(text)
	if err != nil || strings.TrimLeft(text, "0123456789") != "" || n <= 0 || n >= 65536 {
		return 0, newError(ErrInvalidArgument, "%q has no valid port number", address)
	}
	return n, nil
}

func urlHost(host string) string {
	if strings.Contains(host, ":") {
		return "[" + host + "]"
	}
	return host
}

func (t *transport) known() (string, int) {
	t.state.Lock()
	defer t.state.Unlock()
	return t.scheme, t.port
}

func (t *transport) setKnown(scheme string, port int) {
	t.state.Lock()
	t.scheme, t.port = scheme, port
	t.state.Unlock()
}

// url is the device's base URL; only its address (and the port, if one was
// given) while the scheme is unknown.
func (t *transport) url() string {
	scheme, port := t.known()
	host := urlHost(t.host)
	switch {
	case scheme != "":
		return fmt.Sprintf("%s://%s:%d", scheme, host, port)
	case t.givenPort != 0:
		return fmt.Sprintf("%s:%d", host, t.givenPort)
	}
	return host
}

func (t *transport) close() { t.client.CloseIdleConnections() }

// request sends one request and returns the JSON value the device answered. A
// busy device, and a relay that is still starting, are asked again a few times,
// with growing pauses. When ctx ends, the error is ctx's own.
func (t *transport) request(ctx context.Context, r request) (any, error) {
	var content []byte
	if r.body != nil {
		var err error
		if content, err = json.Marshal(r.body); err != nil {
			return nil, err
		}
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	select { // wait for the request before, if any
	case t.turn <- struct{}{}:
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	defer func() { <-t.turn }()
	for attempt := 0; ; attempt++ {
		status, body, err := t.send(ctx, r.method, r.path, content)
		if err != nil {
			return nil, err
		}
		data, err := t.parse(status, body, r.path)
		if err == nil {
			return data, nil
		}
		var delay time.Duration
		switch {
		case errors.Is(err, ErrDeviceNotReady): // its relay routes answer 503 for a while
			if attempt >= t.busyRetries {
				return nil, newError(ErrDeviceNotReady,
					"the relay was still starting after %d tries: it hasn't read its relays since it powered up; try again in a few seconds", attempt+1)
			}
			delay = t.notReadyDelay << attempt
		case errors.Is(err, ErrDeviceBusy):
			if attempt >= t.busyRetries {
				return nil, newError(ErrDeviceBusy, "the device was still busy after %d tries", attempt+1)
			}
			delay = t.busyDelay << attempt
		default:
			return nil, err
		}
		if err := sleep(ctx, delay); err != nil {
			return nil, err
		}
	}
}

func (t *transport) parse(status int, body []byte, path string) (any, error) {
	if status == 401 {
		if t.passcode != "" {
			return nil, newError(ErrAuthentication, "the device refused the passcode")
		}
		return nil, newError(ErrAuthentication, "the device requires a passcode: set Options.Passcode (8 digits)")
	}
	return parseAnswer(status, body, path)
}

// failure is a failed attempt, before it becomes one of the package's errors.
type failure struct {
	cause      error
	scheme     string
	port       int
	kind       string
	connecting bool     // failed while connecting or during the TLS handshake: the request never reached the device
	earlier    *failure // the HTTPS attempt, when plain HTTP was tried after it
}

// noTLSServer reports whether nothing on the port speaks TLS, so plain HTTP is
// worth a try.
func (f *failure) noTLSServer() bool {
	return f.kind == "refused" || f.kind == "not_tls" || (f.kind == "closed" && f.connecting)
}

func (t *transport) send(ctx context.Context, method, path string, content []byte) (int, []byte, error) {
	for attempt := 1; ; attempt++ {
		status, body, f := t.once(ctx, method, path, content)
		if f == nil {
			return status, body, nil
		}
		if err := ctx.Err(); err != nil {
			return 0, nil, err
		}
		if f.kind == "closed" && !f.connecting && attempt == 1 {
			continue // the device closed a connection it had kept open: try on a new one
		}
		if f.kind == "refused" && t.fixedScheme == "" {
			t.setKnown("", 0) // look for HTTPS again on the next request
		}
		return 0, nil, t.failureError(f)
	}
}

func (t *transport) once(ctx context.Context, method, path string, content []byte) (int, []byte, *failure) {
	if scheme, port := t.known(); scheme != "" {
		return t.attempt(ctx, scheme, port, method, path, content)
	}
	status, body, f := t.attempt(ctx, "https", t.tlsPort, method, path, content)
	if f == nil {
		t.setKnown("https", t.tlsPort)
		return status, body, nil
	}
	if !f.noTLSServer() || ctx.Err() != nil {
		return 0, nil, f
	}
	earlier := f
	status, body, f = t.attempt(ctx, "http", t.plainPort, method, path, content)
	if f != nil {
		f.earlier = earlier
		return 0, nil, f
	}
	t.setKnown("http", t.plainPort)
	return status, body, nil
}

func (t *transport) attempt(ctx context.Context, scheme string, port int, method, path string, content []byte) (int, []byte, *failure) {
	actx, cancel := context.WithTimeout(ctx, t.timeout)
	defer cancel()
	var connected bool
	var mu sync.Mutex
	trace := &httptrace.ClientTrace{GotConn: func(httptrace.GotConnInfo) { mu.Lock(); connected = true; mu.Unlock() }}
	var body io.Reader
	if content != nil {
		body = bytes.NewReader(content)
	}
	url := fmt.Sprintf("%s://%s:%d%s", scheme, urlHost(t.host), port, path)
	req, err := http.NewRequestWithContext(httptrace.WithClientTrace(actx, trace), method, url, body)
	if err != nil {
		return 0, nil, &failure{cause: err, scheme: scheme, port: port, kind: "other"}
	}
	req.Header.Set("User-Agent", t.userAgent)
	req.Header.Set("Accept", "application/json")
	if content != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if t.passcode != "" {
		req.Header.Set("X-API-Key", t.passcode)
	}
	fail := func(err error) *failure {
		mu.Lock()
		reached := connected
		mu.Unlock()
		return &failure{cause: err, scheme: scheme, port: port, kind: classify(err, reached), connecting: !reached}
	}
	resp, err := t.client.Do(req)
	if err != nil {
		return 0, nil, fail(err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxAnswer))
	if err != nil {
		return 0, nil, fail(err)
	}
	return resp.StatusCode, data, nil
}

// TLS alerts a device sends when it refuses the client certificate, and when it
// wants one and got none, in the words of Go's crypto/tls: certificate_unknown
// (46) is "unknown certificate", and no_certificate (41), which Go has no words
// for, is "alert(41)".
var (
	certRefusedAlerts = []string{
		"unknown certificate authority", "access denied", "bad certificate", "unknown certificate",
		"expired certificate", "revoked certificate", "unsupported certificate",
	}
	certRequiredAlerts = []string{"certificate required", "alert(41)"}
)

// classify says why a request failed, in one word the transport acts on.
// reached is whether the connection (and its TLS handshake) was set up.
func classify(err error, reached bool) string {
	var netErr net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &netErr) && netErr.Timeout()) {
		if reached {
			return "timeout"
		}
		return "connect_timeout"
	}
	var untrusted *untrustedError
	var verification *tls.CertificateVerificationError
	var unknownAuthority x509.UnknownAuthorityError
	var invalid x509.CertificateInvalidError
	var hostname x509.HostnameError
	if errors.As(err, &untrusted) || errors.As(err, &verification) || errors.As(err, &unknownAuthority) ||
		errors.As(err, &invalid) || errors.As(err, &hostname) {
		return "untrusted"
	}
	var header tls.RecordHeaderError
	if errors.As(err, &header) || errors.Is(err, http.ErrSchemeMismatch) { // the latter: an HTTP answer to TLS
		return "not_tls"
	}
	if alert, ok := remoteAlert(err); ok {
		for _, a := range certRequiredAlerts {
			if strings.Contains(alert, a) {
				return "cert_required"
			}
		}
		for _, a := range certRefusedAlerts {
			if strings.Contains(alert, a) {
				return "cert_refused"
			}
		}
		return "tls"
	}
	var dns *net.DNSError
	switch {
	case errors.As(err, &dns):
		return "dns"
	case errors.Is(err, syscall.ECONNREFUSED):
		return "refused"
	case errors.Is(err, syscall.ECONNRESET), errors.Is(err, syscall.ECONNABORTED), errors.Is(err, syscall.EPIPE),
		errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF):
		return "closed"
	case errors.Is(err, syscall.EHOSTUNREACH), errors.Is(err, syscall.ENETUNREACH), errors.Is(err, syscall.EHOSTDOWN),
		errors.Is(err, syscall.ENETDOWN), errors.Is(err, syscall.EADDRNOTAVAIL):
		return "unreachable"
	}
	message := err.Error()
	switch {
	case strings.Contains(message, "server closed idle connection"), strings.Contains(message, "connection reset"),
		strings.Contains(message, "broken pipe"):
		return "closed"
	case strings.Contains(message, "tls: "):
		return "tls"
	}
	return "other"
}

// remoteAlert is the text of a TLS alert the device sent, such as "bad
// certificate".
func remoteAlert(err error) (string, bool) {
	var op *net.OpError
	for e := err; errors.As(e, &op); e = op.Err {
		if op.Op == "remote error" && op.Err != nil {
			return strings.TrimPrefix(op.Err.Error(), "tls: "), true
		}
		if op.Err == nil {
			break
		}
	}
	return "", false
}

// detail is the most telling part of an error, for messages.
func detail(err error) string {
	if alert, ok := remoteAlert(err); ok {
		return alert
	}
	var untrusted *untrustedError
	if errors.As(err, &untrusted) {
		return untrusted.err.Error()
	}
	var verification *tls.CertificateVerificationError
	if errors.As(err, &verification) && verification.Err != nil {
		return verification.Err.Error()
	}
	var op *net.OpError
	if errors.As(err, &op) && op.Err != nil {
		return op.Err.Error()
	}
	return err.Error()
}

func (t *transport) failureError(f *failure) error {
	host := urlHost(t.host)
	where := fmt.Sprintf("%s:%d", host, f.port)
	d := detail(f.cause)
	var e *Error
	switch f.kind {
	case "untrusted":
		e = newError(ErrTLS, "the device at %s uses HTTPS, but its certificate isn't trusted (%s); set Options.CACertPEM to the iON certificate authority, or Options.InsecureSkipVerify to skip the check", where, d)
	case "not_tls":
		e = newError(ErrTLS, "the device at %s doesn't use HTTPS; set Options.Scheme to \"http\" or leave it empty", where)
	case "cert_required":
		e = newError(ErrAuthentication, "the device at %s requires a client certificate: set Options.ClientCertificate", where)
	case "cert_refused":
		e = newError(ErrAuthentication, "the device at %s refused the client certificate (%s)", where, d)
	case "tls":
		if !t.clientCert && strings.Contains(d, "handshake failure") {
			// What a TLS 1.2 server says when it requires a client certificate and got none.
			e = newError(ErrAuthentication, "the device at %s refused the TLS handshake (%s); it probably requires a client certificate: set Options.ClientCertificate", where, d)
		} else {
			e = newError(ErrTLS, "the HTTPS connection to %s failed (%s)", where, d)
		}
	case "refused":
		if f.earlier != nil && f.earlier.kind == "refused" {
			e = newError(ErrDeviceConnection, "%s refused connections on port %d (HTTPS) and port %d (HTTP); check the address, and that the device is on", host, f.earlier.port, f.port)
		} else {
			e = newError(ErrDeviceConnection, "%s refused the connection: nothing listens on that port", where)
		}
	case "dns":
		e = newError(ErrDeviceConnection, "can't find %s: the name doesn't resolve (%s); use the device's IP address: .local names don't work on every network", t.host, d)
	case "unreachable":
		e = newError(ErrDeviceConnection, "can't reach %s (%s); is this computer on its network?", host, d)
	case "connect_timeout":
		e = newError(ErrDeviceConnection, "connecting to %s timed out; check the address and the power", where)
	case "timeout":
		e = newError(ErrDeviceConnection, "the device at %s didn't answer within %s", where, seconds(t.timeout))
	case "closed":
		hint := ""
		if f.scheme == "https" { // TLS 1.3 refuses a client certificate by closing the connection
			if t.clientCert {
				hint = "; it may have refused the client certificate"
			} else {
				hint = "; if it requires a client certificate, set Options.ClientCertificate"
			}
		}
		e = newError(ErrDeviceConnection, "the device at %s closed the connection without answering%s", where, hint)
	default:
		e = newError(ErrDeviceConnection, "the request to %s failed: %s", where, d)
	}
	if f.kind == "timeout" || f.kind == "connect_timeout" {
		// The request's own timeout ran out, not the caller's context, so the
		// error mustn't match context.DeadlineExceeded as the network error does.
		return e.withCause(&deviceTimeout{after: t.timeout})
	}
	return e.withCause(f.cause)
}

// deviceTimeout is the cause of the error for a device that didn't connect or
// answer within Options.Timeout. It is a net.Error whose Timeout method reports
// true, and unlike the network error it replaces, it doesn't match
// context.DeadlineExceeded: only the caller's context ending does.
type deviceTimeout struct{ after time.Duration }

func (e *deviceTimeout) Error() string   { return "timed out after " + seconds(e.after) }
func (e *deviceTimeout) Timeout() bool   { return true }
func (e *deviceTimeout) Temporary() bool { return true }

// seconds writes a duration as the other packages do: "10 s", "0.5 s".
func seconds(d time.Duration) string { return strconv.FormatFloat(d.Seconds(), 'g', -1, 64) + " s" }

// sleep waits d, or returns ctx's error when ctx ends first.
func sleep(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return ctx.Err()
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}
