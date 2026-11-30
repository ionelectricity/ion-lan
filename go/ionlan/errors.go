package ionlan

import (
	"errors"
	"fmt"
)

// Version is the version of this package. The Python and JavaScript packages
// of the same repository have the same version and support the same devices.
const Version = "0.2.0"

// A kind of error. The Err values are kinds; errors.Is matches an *Error against
// its kind and the kinds that contain it.
type kind struct {
	name   string // the class of the Python and JavaScript packages
	parent *kind
}

func (k *kind) Error() string { return "ionlan: " + k.name }

// The kinds of error, with the names the Python and JavaScript packages give
// them. Test an error with errors.Is(err, ionlan.ErrDeviceBusy).
var (
	// ErrDeviceConnection: the device can't be reached or the connection broke.
	// Often temporary: the device is off, on another network or restarting.
	ErrDeviceConnection error = &kind{name: "DeviceConnectionError"}
	// ErrTLS: the HTTPS connection could not be set up, for example because the
	// device's certificate isn't trusted. Retrying won't help: a setting has to
	// change.
	ErrTLS error = &kind{name: "TLSError"}
	// ErrAuthentication: the device refused the passcode or the client
	// certificate.
	ErrAuthentication error = &kind{name: "AuthenticationError"}
	// ErrDeviceBusy: the device was still busy after a few retries.
	ErrDeviceBusy error = errDeviceBusy
	// ErrDeviceNotReady: the relay is still starting; it hasn't read its relays
	// since it powered up. It was asked again a few times; try again in a few
	// seconds. Also an ErrDeviceBusy.
	ErrDeviceNotReady error = &kind{name: "DeviceNotReadyError", parent: errDeviceBusy}
	// ErrNoData: the device has no data for this request yet.
	ErrNoData error = &kind{name: "NoDataError"}
	// ErrDevice: the device reported an error, sent an answer this package can't
	// read, or isn't the kind of device the client is for.
	ErrDevice error = &kind{name: "DeviceError"}
	// ErrNotSupported: the relay's firmware doesn't offer this over the local
	// network yet.
	ErrNotSupported error = &kind{name: "NotSupportedError"}
	// ErrInvalidArgument: an argument that can't be right, such as a timeout of
	// zero. Nothing was sent. The Python package raises ValueError for these.
	ErrInvalidArgument error = errInvalidArgument
	// ErrChannel: a channel number that doesn't exist; channels are numbered 1
	// to 4. Also an ErrInvalidArgument.
	ErrChannel error = &kind{name: "ChannelError", parent: errInvalidArgument}
	// ErrGroup: a relay group that doesn't exist. Groups are numbered 1 to 4, and
	// a group exists while at least one channel is in it. Also an
	// ErrInvalidArgument.
	ErrGroup error = &kind{name: "GroupError", parent: errInvalidArgument}
	// ErrRelayMode: the groups' modes don't allow the command. A group that
	// follows its schedule or demand management ignores switch commands, for
	// example, and the relay refuses some mode changes. Nothing was sent, or the
	// relay refused it. Error.Groups are the groups concerned.
	ErrRelayMode error = errRelayMode
	// ErrRelayLocked: a group is locked. A protection tripped (fault), or
	// someone switched it by hand on the panel (local control). It takes no
	// command until SetMode(ctx, RelayModeManualOverride, group) releases it.
	// Also an ErrRelayMode.
	ErrRelayLocked error = &kind{name: "RelayLockedError", parent: errRelayMode}
	// ErrCommandTimeout: the relay accepted a command but didn't report the
	// change in time. Error.Groups are the groups that didn't get there.
	ErrCommandTimeout error = &kind{name: "CommandTimeoutError"}
)

var (
	errDeviceBusy      = &kind{name: "DeviceBusyError"}
	errInvalidArgument = &kind{name: "InvalidArgumentError"}
	errRelayMode       = &kind{name: "RelayModeError"}
)

// Error is the error type of every error this package returns, except the
// context's own error when the context of a call ends. Its kind is one of the
// Err values: test it with errors.Is(err, ionlan.ErrGroup), and get at the
// Error itself with errors.As.
//
// The wording of the message isn't part of the interface: tell errors apart by
// their kind and by Groups.
type Error struct {
	kind *kind
	msg  string
	// Groups are the relay groups the error concerns, for ErrRelayMode,
	// ErrRelayLocked and ErrCommandTimeout; nil otherwise.
	Groups []int
	cause  error

	// What the device's answer said, when it said it: its HTTP status and the
	// error code and message in its body. The wire logic reads them.
	status   int
	code     string
	reported string
}

func (e *Error) Error() string { return "ionlan: " + e.msg }

// Kind returns the error's kind: one of the Err values, such as ErrDeviceBusy.
func (e *Error) Kind() error { return e.kind }

// Unwrap returns the error that caused this one, if any: a network error, or the
// context's error when a command's wait ended with its deadline. For a device
// that didn't answer within Options.Timeout, it is a net.Error whose Timeout
// method reports true, and which doesn't match context.DeadlineExceeded.
func (e *Error) Unwrap() error { return e.cause }

// Is reports whether the error is of kind target or of a kind that contains it.
func (e *Error) Is(target error) bool {
	k, ok := target.(*kind)
	if !ok {
		return false
	}
	for current := e.kind; current != nil; current = current.parent {
		if current == k {
			return true
		}
	}
	return false
}

func newError(k error, format string, args ...any) *Error {
	return &Error{kind: k.(*kind), msg: fmt.Sprintf(format, args...)}
}

func (e *Error) withGroups(groups []int) *Error {
	e.Groups = append([]int(nil), groups...)
	return e
}

func (e *Error) withCause(cause error) *Error {
	e.cause = cause
	return e
}

// kindName is the class name of err's kind, as the fixtures name it, or "" when
// err isn't an *Error.
func kindName(err error) string {
	var e *Error
	if errors.As(err, &e) && e.kind != nil {
		return e.kind.name
	}
	return ""
}

// transient reports whether waiting may fix err: a connection that failed, a
// busy device, or no data yet. Polling loops wait these out.
func transient(err error) bool {
	return errors.Is(err, ErrDeviceConnection) || errors.Is(err, ErrDeviceBusy) || errors.Is(err, ErrNoData)
}
