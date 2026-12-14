"""Offline update gates for the independent WARP Plus service."""
import hashlib
import io
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops"))
import weekly_warp as warp  # noqa: E402

REV = "1" * 40
IMAGE = "sha256:" + "2" * 64
NEXT = "sha256:" + "3" * 64
AETHER = "4" * 64
BINARY = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00" + bytes(64)
HASH = hashlib.sha256(BINARY).hexdigest()


def fixture(member="warp-plus", kind=stat.S_IFREG):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in (member, "README.md", "LICENSE"):
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (kind | 0o755) << 16
            archive.writestr(entry, BINARY)
    return buf.getvalue()


ZIP = fixture()
ARCHIVE = hashlib.sha256(ZIP).hexdigest()
LOCK = (f"1.2.7 compose-assets-warp-1.2.7\n{HASH}  warp-plus_linux-amd64\n"
        f"{'5' * 64}  warp-plus_linux-arm64\n").encode()
PINS = (f"{ARCHIVE}  warp-plus_linux-amd64.zip\n{'6' * 64}  warp-plus_linux-arm64.zip\n").encode()


class WarpCheck(unittest.TestCase):
    def setUp(self):
        for obj, name, result in ((warp.local, "inspect", IMAGE), (warp.local, "download", None),
                                  (warp.local, "hashes", [AETHER, HASH]), (warp.local, "docker", None),
                                  (warp, "cli", "-4 --bind --cache-dir --endpoint --wgconf"),
                                  (warp, "installed_version", "1.2.7"), (warp.platform, "machine", "x86_64")):
            item = patch.object(obj, name, return_value=result)
            setattr(self, name, item.start())
            self.addCleanup(item.stop)
        self.download.side_effect = [LOCK, PINS]

    def test_project_pins_both_platforms(self):
        for arch in ("amd64", "arm64"):
            _, _, archive, binary = warp.pins((ROOT / "warp/release.lock").read_bytes(),
                                              (ROOT / "warp/assets.sha256").read_bytes(), arch)
            self.assertNotEqual(archive, binary)

    def test_noop_does_not_download_archives_or_build(self):
        self.assertEqual(warp.stage(REV, IMAGE), IMAGE)
        self.assertEqual(self.download.call_count, 2)
        for call in self.download.call_args_list:
            self.assertIn(f"/{REV}/warp/", call.args[0])
        self.docker.assert_not_called()

    def test_reject_replacement_or_downgrade(self):
        self.hashes.return_value = [AETHER, "7" * 64]
        for version in ("1.2.7", "1.2.8"):
            self.download.side_effect = [LOCK, PINS]
            self.installed_version.return_value = version
            with self.assertRaisesRegex(ValueError, "downgrade"):
                warp.stage(REV, IMAGE)
        self.docker.assert_not_called()

    def test_refuse_wrong_platform_or_archive_structure(self):
        for blob, machine in ((ZIP, "aarch64"), (fixture("../warp-plus"), "x86_64"),
                              (fixture(kind=stat.S_IFLNK), "x86_64")):
            with self.assertRaises(ValueError):
                warp.executable(blob, HASH, machine)

    def test_incomplete_or_wrong_pins(self):
        for lock in [LOCK + LOCK, LOCK.replace(b"1.2.7 ", b"1.2.7-rc "),
                     LOCK.replace(b"arm64", b"amd64"), LOCK.replace(b"compose-assets", b"../")]:
            with self.assertRaises(ValueError):
                warp.pins(lock, PINS, "amd64")
        with self.assertRaises(ValueError):
            warp.stage("main", IMAGE)
        self.download.assert_not_called()

    def test_tampering_and_missing_flags(self):
        self.download.side_effect = [LOCK, PINS, b"tampered"]
        self.installed_version.return_value = "1.2.6"
        self.hashes.return_value = [AETHER, "7" * 64]
        with self.assertRaisesRegex(ValueError, "archive checksum"):
            warp.stage(REV, IMAGE)
        self.docker.assert_not_called()
        self.cli.return_value = "--bind"
        with self.assertRaisesRegex(ValueError, "flag"):
            warp.smoke(IMAGE)

    def test_upgrade_builds_only_warp_layer_and_checks_both_clients(self):
        def build(*args):
            self.assertEqual(args[:3], ("build", "--pull=false", "--network=none"))
            directory = Path(args[-1])
            self.assertEqual({p.name for p in directory.iterdir()}, {"Dockerfile", "warp-plus"})
            self.assertEqual((directory / "warp-plus").read_bytes(), BINARY)
            (directory / "id").write_text(NEXT)

        self.download.side_effect = [LOCK, PINS, ZIP]
        self.hashes.side_effect = [[AETHER, "7" * 64], [AETHER, HASH]]
        self.inspect.side_effect = [IMAGE, IMAGE, IMAGE, NEXT]
        self.installed_version.side_effect = ["1.2.6", "1.2.7"]
        self.docker.side_effect = build
        self.assertEqual(warp.stage(REV, IMAGE), NEXT)
        self.assertEqual(self.download.call_args.args[0],
                         "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/"
                         "compose-assets-warp-1.2.7/warp-plus_linux-amd64.zip")


if __name__ == "__main__":
    unittest.main()
