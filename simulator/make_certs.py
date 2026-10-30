#!/usr/bin/env python3
"""Make throwaway certificates for the simulator's HTTPS and mTLS modes.

    python3 simulator/make_certs.py OUTDIR

Needs the openssl command. Writes, valid for 30 days:
  ca.pem, ca.key            a test CA that signs the two certificates below
  server.pem, server.key    the simulated device (localhost, 127.0.0.1)
  client.pem, client.key    a client certificate for mTLS
  stranger.pem, stranger.key  a self-signed client certificate the CA did not sign
These are for tests only. Real devices use certificates from iON.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

KEY = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]
LEAF = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"


def openssl(*args: str, cwd: Path) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def make_certs(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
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


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(make_certs(Path(sys.argv[1])))
