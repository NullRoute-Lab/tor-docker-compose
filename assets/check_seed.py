"""Verify a Psiphon authenticated data package without printing its payload."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zlib

LIMIT = 4 << 20
KEY_DIGEST = "57dd879214d9a9e4519609883eec96a687799c99bbc4bcf5e015d8c3a06368f7"
URL_DIGEST = "d79b4cdd04edbb6a1362411c94cf018bb6520e9c9a7d418bf626318adccb601c"
SEED = Path("psiphon-seed/ca.psiphon.PsiphonTunnel.tunnel-core/remote_server_list")


def verify(blob, key):
    if not 1024 < len(blob) <= LIMIT or hashlib.sha256(key).hexdigest() != KEY_DIGEST:
        raise ValueError("unexpected seed size or signature key")
    inflater = zlib.decompressobj()
    raw = inflater.decompress(blob, 4 * LIMIT)
    if not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise ValueError("invalid compressed envelope")
    package = json.loads(raw)
    if set(package) != {"data", "signature", "signingPublicKeyDigest"}:
        raise ValueError("unexpected envelope")
    if base64.b64decode(package["signingPublicKeyDigest"], validate=True) != hashlib.sha256(key).digest():
        raise ValueError("unexpected signing key")
    payload = package["data"].encode()
    with tempfile.TemporaryDirectory() as work:
        pub, sig = (Path(work) / name for name in ("pub", "sig"))
        pub.write_bytes(base64.b64decode(key, validate=True))
        sig.write_bytes(base64.b64decode(package["signature"], validate=True))
        result = subprocess.run(["openssl", "dgst", "-sha256", "-keyform", "DER",
                                 "-verify", str(pub), "-signature", str(sig)],
                                input=payload, capture_output=True, timeout=10)
        if result.returncode or not payload.strip():
            raise ValueError("signature or payload rejected")
    return len(payload.splitlines())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--compare-current", action="store_true")
    args = parser.parse_args()
    settings = json.loads(Path("psiphon/psiphon.config").read_bytes())
    key = settings["RemoteServerListSignaturePublicKey"].encode()
    stored = SEED.read_bytes()
    count = verify(stored, key)
    print(f"Committed signed seed verified ({count} rows)")
    if args.compare_current:
        url = settings["RemoteServerListUrl"]
        if hashlib.sha256(url.encode()).hexdigest() != URL_DIGEST:
            raise ValueError("review changed feed")
        result = subprocess.run(["curl", "--disable", "--fail", "--silent", "--proto", "=https",
                                 "--max-time", "40", "--max-filesize", str(LIMIT), url],
                                capture_output=True, timeout=45)
        if result.returncode:
            raise ValueError("feed unavailable")
        current = verify(result.stdout, key)
        if current < count // 2:
            raise ValueError("review reduced signed seed")
        print(f"Publisher signature verified ({current} rows), changed={stored != result.stdout}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Signed seed check failed. Retain the previous verified cache.") from None
