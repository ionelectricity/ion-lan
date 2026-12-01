package simtest

// Throwaway certificates for the simulator's HTTPS and mTLS modes, as
// simulator/make_certs.py makes them, but made here, so the tests need no
// openssl.

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// Certs are a test CA, and the certificates it signed, in PEM. They are valid
// for a day. These are for tests only: real devices use certificates from iON.
type Certs struct {
	// Dir holds them as files: ca.pem, server.pem/.key, client.pem/.key and
	// stranger.pem/.key.
	Dir string
	// CAPEM is the CA that signed the server's and the client's certificates.
	CAPEM []byte
	// ServerPEM and ServerKeyPEM are the simulated device's (localhost,
	// 127.0.0.1).
	ServerPEM, ServerKeyPEM []byte
	// ClientPEM and ClientKeyPEM are a client certificate for mTLS.
	ClientPEM, ClientKeyPEM []byte
	// StrangerPEM and StrangerKeyPEM are a self-signed client certificate the CA
	// didn't sign.
	StrangerPEM, StrangerKeyPEM []byte
}

// File is the path of one of the files in Dir, such as "ca.pem".
func (c *Certs) File(name string) string { return filepath.Join(c.Dir, name) }

// MakeCerts makes a set of certificates in a folder of the test's.
func MakeCerts(t testing.TB) *Certs {
	t.Helper()
	c := &Certs{Dir: t.TempDir()}
	now := time.Now()
	template := func(serial int64, name string) *x509.Certificate {
		return &x509.Certificate{
			SerialNumber:          big.NewInt(serial),
			Subject:               pkix.Name{CommonName: name},
			NotBefore:             now.Add(-time.Hour),
			NotAfter:              now.Add(24 * time.Hour),
			BasicConstraintsValid: true,
		}
	}
	key := func() *ecdsa.PrivateKey {
		k, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
		if err != nil {
			t.Fatal(err)
		}
		return k
	}
	sign := func(cert, parent *x509.Certificate, k, signer *ecdsa.PrivateKey) ([]byte, []byte) {
		der, err := x509.CreateCertificate(rand.Reader, cert, parent, &k.PublicKey, signer)
		if err != nil {
			t.Fatal(err)
		}
		keyDER, err := x509.MarshalPKCS8PrivateKey(k)
		if err != nil {
			t.Fatal(err)
		}
		return pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}),
			pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
	}

	caKey := key()
	ca := template(1, "ion-lan test CA")
	ca.IsCA, ca.KeyUsage = true, x509.KeyUsageCertSign|x509.KeyUsageCRLSign
	c.CAPEM, _ = sign(ca, ca, caKey, caKey)

	server := template(2, "ion-lan simulated device")
	server.KeyUsage, server.ExtKeyUsage = x509.KeyUsageDigitalSignature, []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}
	server.DNSNames, server.IPAddresses = []string{"localhost"}, []net.IP{net.IPv4(127, 0, 0, 1)}
	serverKey := key()
	c.ServerPEM, c.ServerKeyPEM = sign(server, ca, serverKey, caKey)

	client := template(3, "ion-lan test client")
	client.KeyUsage, client.ExtKeyUsage = x509.KeyUsageDigitalSignature, []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}
	clientKey := key()
	c.ClientPEM, c.ClientKeyPEM = sign(client, ca, clientKey, caKey)

	stranger := template(4, "ion-lan stranger")
	stranger.KeyUsage, stranger.ExtKeyUsage = x509.KeyUsageDigitalSignature, []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}
	strangerKey := key()
	c.StrangerPEM, c.StrangerKeyPEM = sign(stranger, stranger, strangerKey, strangerKey)

	files := map[string][]byte{
		"ca.pem": c.CAPEM, "server.pem": c.ServerPEM, "server.key": c.ServerKeyPEM,
		"client.pem": c.ClientPEM, "client.key": c.ClientKeyPEM,
		"stranger.pem": c.StrangerPEM, "stranger.key": c.StrangerKeyPEM,
	}
	for name, data := range files {
		if err := os.WriteFile(c.File(name), data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return c
}
