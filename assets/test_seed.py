import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import check_seed
import seed


class ColdStartTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.list = self.root / "preseed"
        self.source = Path("psiphon-seed")

    def test_pins_match_signed_seed(self):
        key = json.loads(Path("psiphon/psiphon.config").read_bytes())["RemoteServerListSignaturePublicKey"]
        count = check_seed.verify(check_seed.SEED.read_bytes(), key.encode())
        self.assertTrue(seed.prepare(self.root, self.source))
        data = self.list.read_bytes()
        self.assertEqual(len(data.splitlines()), count)
        self.assertEqual(hashlib.sha256(data).hexdigest(), seed.DECODED)
        self.assertIn(seed.DECODED, Path("assets/client.sh").read_text())
        self.assertEqual(self.list.stat().st_mode & 0o777, 0o600)
        self.assertFalse(seed.prepare(self.root, self.source))

    def test_live_state_or_missing_list_never_overwritten(self):
        state = self.root / seed.STATE
        state.mkdir()
        (state / "datastore").mkdir()
        db = state / "datastore/psiphon.boltdb"
        db.write_bytes(b"fixture")
        self.assertFalse(seed.prepare(self.root, self.source))
        self.assertEqual(db.read_bytes(), b"fixture")
        self.assertFalse(self.list.exists())

    def test_missing_corrupt_or_symlink_input(self):
        source = self.root / "seed"
        package = source / seed.STATE / "remote_server_list"
        package.parent.mkdir(parents=True)
        self.assertFalse(seed.prepare(self.root, source))
        package.write_bytes(b"invalid")
        self.assertFalse(seed.prepare(self.root, source))
        package.unlink()
        package.symlink_to(check_seed.SEED.resolve())
        self.assertFalse(seed.prepare(self.root, source))
        self.assertFalse(self.list.exists())

    def test_do_not_follow_destination_symlink(self):
        self.list.symlink_to(self.root / "alternate")
        self.assertFalse(seed.prepare(self.root, self.source))
        self.assertTrue(self.list.is_symlink())
        self.assertFalse(self.list.exists())


if __name__ == "__main__":
    unittest.main()
