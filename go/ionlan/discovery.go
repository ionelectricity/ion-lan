package ionlan

// Finding iON devices on the local network, as the Python package's
// discovery.py. The devices don't announce themselves over mDNS under a service
// type this package can look for yet (firmware issue #104 asks for one, with TXT
// records, marked UNPLANNED).

import "context"

// Device is a client that Discover returns: a *SmartRelay or a *HANblue.
type Device interface {
	// Host returns the device's address, without scheme or port.
	Host() string
	// URL returns the device's base URL.
	URL() string
	// Close closes the connection to the device, if one is open.
	Close() error
}

var (
	_ Device = (*SmartRelay)(nil)
	_ Device = (*HANblue)(nil)
)

// Discover finds the iON Smart Relays and HANblues on the local network by mDNS,
// listening until ctx ends, and returns a client for each. Not available yet:
// the devices don't announce themselves in a way this package can look for, so
// it returns an ErrNotSupported error. Until then, give each device's IP
// address to NewSmartRelay or NewHANblue.
func Discover(ctx context.Context) ([]Device, error) {
	return nil, notSupported()
}
