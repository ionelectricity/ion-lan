#!/usr/bin/env python3
"""Make throwaway certificates for the simulator's HTTPS and mTLS modes.

    python3 simulator/make_certs.py OUTDIR

Needs the openssl command, or else the cryptography package. Writes, valid for 30 days:
  ca.pem, ca.key            a test CA that signs the two certificates below
  server.pem, server.key    the simulated device (localhost, 127.0.0.1)
  client.pem, client.key    a client certificate for mTLS
  stranger.pem, stranger.key  a self-signed client certificate the CA did not sign
These are for tests only. Real devices use certificates from iON.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

KEY = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]
LEAF = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"


def openssl(*args: str, cwd: Path) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def make_certs(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    if shutil.which("openssl") is None:
        return _with_cryptography(out)
    ca = ["-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign"]
    openssl("req", "-x509", *KEY, "-keyout", "ca.key", "-out", "ca.pem", "-days", "30", "-subj", "/CN=ion-lan test CA", *ca, cwd=out)
    leaves = {
        "server": ("/CN=ion-lan simulated device", "subjectAltName=DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"),
        "client": ("/CN=ion-lan test client", "extendedKeyUsage=clientAuth\n"),
    }
    for name, (subject, extra) in leaves.items():
        (out / f"{name}.ext").write_text(LEAF + extra)
        openssl("req", *KEY, "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", subject, cwd=out)
        openssl(
            "x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
            "-out", f"{name}.pem", "-days", "30", "-extfile", f"{name}.ext", cwd=out,
        )
        (out / f"{name}.csr").unlink()
        (out / f"{name}.ext").unlink()
    openssl("req", "-x509", *KEY, "-keyout", "stranger.key", "-out", "stranger.pem", "-days", "30", "-subj", "/CN=stranger", cwd=out)
    return out


def _with_cryptography(out: Path) -> Path:
    """The same certificates, made with the cryptography package, for a computer without openssl."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.timezone.utc)

    def name(common_name: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])

    def usage(sign_certificates: bool) -> x509.KeyUsage:
        flags = dict.fromkeys(
            ("content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "encipher_only", "decipher_only"),
            False,
        )
        return x509.KeyUsage(digital_signature=not sign_certificates, key_cert_sign=sign_certificates, crl_sign=sign_certificates, **flags)

    def certificate(subject: x509.Name, issuer: x509.Name, key: ec.EllipticCurvePrivateKey, ca: bool) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(usage(ca), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        )

    def write(stem: str, cert: x509.Certificate, key: ec.EllipticCurvePrivateKey) -> None:
        (out / f"{stem}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        pkcs8 = serialization.PrivateFormat.PKCS8
        (out / f"{stem}.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, pkcs8, serialization.NoEncryption()))

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = name("ion-lan test CA")
    ca = certificate(ca_name, ca_name, ca_key, ca=True).sign(ca_key, hashes.SHA256())
    write("ca", ca, ca_key)
    leaves = {
        "server": ("ion-lan simulated device", ExtendedKeyUsageOID.SERVER_AUTH),
        "client": ("ion-lan test client", ExtendedKeyUsageOID.CLIENT_AUTH),
    }
    for stem, (common_name, purpose) in leaves.items():
        key = ec.generate_private_key(ec.SECP256R1())
        builder = certificate(name(common_name), ca_name, key, ca=False)
        builder = builder.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        builder = builder.add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
        if stem == "server":
            names = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
        write(stem, builder.sign(ca_key, hashes.SHA256()), key)
    key = ec.generate_private_key(ec.SECP256R1())
    write("stranger", certificate(name("stranger"), name("stranger"), key, ca=False).sign(key, hashes.SHA256()), key)
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(make_certs(Path(sys.argv[1])))
