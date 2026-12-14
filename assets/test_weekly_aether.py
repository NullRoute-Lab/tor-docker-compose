import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.fspath(Path(__file__).resolve().parents[1] / "ops"))
import weekly_aether as update  # noqa: E402

REV = "1" * 40
IMAGE = "sha256:" + "2" * 64
TAG = b"compose-assets-aether-2.5.0"
PINS = "".join(f"{digest * 64}  aether-linux-{arch}-musl{suffix}\n"
               for arch in update.PLATFORMS for digest, suffix in (("3", ""), ("4", ".tar.gz"))).encode()


class HostStage(unittest.TestCase):
    def setUp(self):
        for name, result in (("inspect", IMAGE), ("hashes", ["3" * 64, "5" * 64]),
                             ("smoke", None), ("download", None), ("docker", None)):
            mock = patch.object(update, name, return_value=result)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.download.side_effect = [TAG, PINS]

    def test_noop_no_archive_or_build(self):
        self.assertEqual(update.stage(REV, IMAGE), IMAGE)
        self.assertEqual(self.download.call_count, 2)
        self.docker.assert_not_called()
        self.smoke.assert_called_once_with(IMAGE, "2.5.0")

    def test_legacy_keeps_local(self):
        self.download.side_effect = [b"compose-assets-v1"]
        self.assertEqual(update.stage(REV, IMAGE), IMAGE)
        self.docker.assert_not_called()

    def test_tamper(self):
        self.hashes.return_value = ["9" * 64, "5" * 64]
        self.download.side_effect = [TAG, PINS, b"tampered"]
        with patch.object(update, "sandbox", return_value="aether 2.4.0"):
            with self.assertRaisesRegex(ValueError, "archive checksum"):
                update.stage(REV, IMAGE)
        self.docker.assert_not_called()

    def test_downgrade_and_existing_tag_changes(self):
        self.hashes.return_value = ["9" * 64, "5" * 64]
        for version in ("2.6.0", "2.5.0"):
            self.download.side_effect = [TAG, PINS]
            with patch.object(update, "sandbox", return_value="aether " + version):
                with self.assertRaisesRegex(ValueError, "downgrade"):
                    update.stage(REV, IMAGE)

    def test_invalid_inputs(self):
        for invalid in [PINS + PINS, PINS.splitlines()[0], b"x", PINS.replace(b"linux", b"..")]:
            with self.assertRaises(ValueError):
                update.pins(invalid, "x86_64")
        with self.assertRaises(ValueError):
            update.stage("main", IMAGE)
        self.download.assert_not_called()
