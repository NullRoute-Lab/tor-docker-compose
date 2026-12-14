import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zlib

import aether_release as release
import check_seed as seed


class GuardTests(unittest.TestCase):
    def test_numeric_version_order_and_stability(self):
        self.assertGreater(release.select("2.10.0"), release.select("2.9.9"))
        for bad in ["2.1.0;echo", "3.0.0", "2.5.0-rc", "2.05.0", "../1.0"]:
            with self.assertRaises(ValueError):
                release.select(bad)

    def test_refuse_missing_duplicate_and_symlink(self):
        for entries in [("other",), ("aether", "aether"), ("link",)]:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                for name in entries:
                    entry = tarfile.TarInfo(name)
                    if name == "link":
                        entry.name, entry.type, entry.linkname = "aether", tarfile.SYMTYPE, "/tmp/test"
                    archive.addfile(entry)
            with self.assertRaises(ValueError):
                release.unpack(buffer.getvalue(), ["aether"])

    def test_seed_rejects_tampered_content_and_trailing_data(self):
        key = json.loads(Path("psiphon/psiphon.config").read_bytes())["RemoteServerListSignaturePublicKey"].encode()
        raw = seed.SEED.read_bytes()
        self.assertGreater(seed.verify(raw, key), 0)
        data = json.loads(zlib.decompress(raw))
        data["data"] += "x"
        for bad in [raw[:-1], raw + raw, zlib.compress(json.dumps(data).encode())]:
            with self.assertRaises(ValueError):
                seed.verify(bad, key)

    def test_immutable_release(self):
        with tempfile.TemporaryDirectory() as directory:
            release_dir = Path(directory)
            artifact = release_dir / "candidate.tar.gz"
            artifact.write_bytes(b"published bytes")
            entry = {"name": artifact.name, "digest": "sha256:" + release.sha(artifact.read_bytes())}
            response = json.dumps({"assets": [entry], "isDraft": False})
            with patch("aether_release.subprocess.check_output", return_value=response):
                self.assertFalse(release.verify_release(release_dir, "test"))
                artifact.write_bytes(b"replacement bytes")
                with self.assertRaisesRegex(ValueError, "release mismatch"):
                    release.verify_release(release_dir, "test")


if __name__ == "__main__":
    unittest.main()
