"""Decode the CI-authenticated public list for Psiphon's cold-start -serverList."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import zlib

STATE = "ca.psiphon.PsiphonTunnel.tunnel-core"
# Both digests must match the RSA-verified package checked by assets/check_seed.py.
COMPRESSED = "2e1ce174292d7ce7088ad71f1bc6ec8456c69451bbdb30408bd929d06f5a2e0a"
DECODED = "1eb3bf25a6974e788239ee7ada3e3e0b3a11a44ac36b63e22ec8a583e7783f7b"


def prepare(config=Path("/config"), source=Path("/seed")):
    target = config / "preseed"
    if os.path.lexists(config / STATE) or os.path.lexists(target):
        return False
    directory = source / STATE
    package = directory / "remote_server_list"
    if directory.is_symlink() or package.is_symlink() or not package.is_file():
        return False
    with os.fdopen(os.open(package, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return False
        raw = stream.read(4 << 20)
        if stream.read(1) or hashlib.sha256(raw).hexdigest() != COMPRESSED:
            return False
    # The compressed bytes were pinned before decompression. No publisher
    # code, network or authentication state is needed at startup.
    data = json.loads(zlib.decompress(raw))["data"].encode()
    if hashlib.sha256(data).hexdigest() != DECODED:
        return False
    with tempfile.NamedTemporaryFile(dir=config, prefix=".preseed-") as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        if os.path.lexists(config / STATE):
            return False
        try:
            os.link(temp.name, target)
        except FileExistsError:
            return False
    return True


if __name__ == "__main__":
    print("Prepared cold-start server list" if prepare() else "No seed changes")
