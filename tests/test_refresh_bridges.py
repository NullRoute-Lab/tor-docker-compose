import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "utils"))
import refresh_bridges as refresh


def record(kind, octet):
    transport = "obfs4" if kind.startswith("obfs4") else kind
    prefix = "" if kind == "vanilla" else transport + " "
    host = f"[2001:db8::{octet}]" if kind.endswith("ipv6") else f"192.0.2.{octet}"
    return f"{prefix}{host}:443 {'A' * 40}"


class RefreshTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.target = Path(directory.name) / "tor"
        self.target.mkdir()
        self.old = "1" * 40
        self.new = "2" * 40
        (self.target / refresh.MARKER).write_text(self.old + "\n")
        self.before = {k: [record(k, i) for i in range(1, 21)] for k in refresh.KINDS}
        self.after = {k: rows[1:] + [record(k, 21)] for k, rows in self.before.items()}
        for kind, rows in self.before.items():
            # The operator excluded one public row and added a private one.
            path = self.target / refresh.template(kind)
            active = rows[:1] + rows[2:] + [record(kind, 99)]
            path.write_text("ExitNodes {de}\n" + "".join(f"Bridge {r}\n" for r in active) + "NewCircuitPeriod 51\n")
            path.chmod(0o600)
        source = patch.object(refresh, "Collector", autospec=True).start()
        self.addCleanup(patch.stopall)
        self.source = source.return_value
        self.source.rev = self.new
        self.source.lists.side_effect = lambda rev: self.before if rev == self.old else self.after
        self.verify = patch.object(refresh, "verify", autospec=True).start()
        self.args = argparse.Namespace(template_dir=self.target, collector_dir=None, tor_image=None, accept_removals=None)

    def apply(self):
        with contextlib.redirect_stdout(io.StringIO()):
            refresh.refresh(self.args)

    def snapshot(self):
        return {p.name: (p.stat().st_mode, hashlib.sha256(p.read_bytes()).digest()) for p in self.target.iterdir()}

    def test_three_way_reconciliation(self):
        self.apply()
        self.assertEqual(self.verify.call_count, 4)
        for kind in refresh.KINDS:
            path = self.target / refresh.template(kind)
            rows = set(path.read_text().splitlines())
            self.assertNotIn("Bridge " + record(kind, 1), rows)   # Removed by publisher
            self.assertNotIn("Bridge " + record(kind, 2), rows)   # Excluded locally
            self.assertIn("Bridge " + record(kind, 21), rows)
            self.assertIn("Bridge " + record(kind, 99), rows)
            self.assertIn("ExitNodes {de}", rows)
            self.assertIn("NewCircuitPeriod 51", rows)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.target / refresh.MARKER).read_text().strip(), self.new)
        installed = self.snapshot()
        self.apply()
        self.assertEqual(installed, self.snapshot())

    def test_fourth_validation_fails_atomically(self):
        self.verify.side_effect = [None, None, None, refresh.RefreshError("bad torrc")]
        before = self.snapshot()
        with self.assertRaises(refresh.RefreshError):
            self.apply()
        self.assertEqual(before, self.snapshot())

    def test_large_loss_uses_exact_reviewed_commit(self):
        self.after["vanilla"] = self.after["vanilla"][:4]
        before = self.snapshot()
        for self.args.accept_removals in (None, self.old):
            with self.assertRaises(refresh.RefreshError):
                self.apply()
            self.assertEqual(before, self.snapshot())
        self.args.accept_removals = self.new
        self.apply()

    def test_empty_and_malformed_public_files(self):
        for data in [b"", b"\r\n", b"<html>Error</html>", b"ExitNodes {us}"]:
            with self.assertRaises(refresh.RefreshError):
                refresh.public_rows("vanilla", data)


class DownloadFailureTest(unittest.TestCase):
    def test_last_download_failed_empty_or_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tor"
            target.mkdir()
            for kind in refresh.KINDS:
                (target / refresh.template(kind)).write_text("last known good")
            (target / refresh.MARKER).write_text(refresh.FLOOR)
            data = {"bridges-" + k: record(k, 1).encode() for k in refresh.KINDS}
            tree = [{"type": "blob", "path": name,
                     "sha": hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest()}
                    for name, blob in data.items()]
            args = argparse.Namespace(template_dir=target, collector_dir=None, tor_image=None, accept_removals=None)
            for failure in ("network", "empty", "wrong content"):
                def fetch(url):
                    if "/git/ref/" in url:
                        return json.dumps({"object": {"sha": refresh.FLOOR}}).encode()
                    if "/compare/" in url:
                        return b'{"ahead_by":0}'
                    if "/git/trees/" in url:
                        return json.dumps({"tree": tree}).encode()
                    name = url.rsplit("/", 1)[-1]
                    if name == "bridges-vanilla":
                        if failure == "network":
                            raise refresh.RefreshError("failed download")
                        return b"" if failure == "empty" else b"wrong"
                    return data[name]
                with patch.object(refresh, "download", side_effect=fetch), self.assertRaises(refresh.RefreshError):
                    refresh.refresh(args)
                self.assertEqual((target / refresh.MARKER).read_text(), refresh.FLOOR)
                self.assertTrue(all(p.read_text() == "last known good" for p in target.glob("*.cfg")))


class ScannerGuardTest(unittest.TestCase):
    def test_stopped_and_changed_boot(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy2(root / "run_local_scan.sh", tmp)
            scanner = tmp / "utils/tor-relay-scanner"
            scanner.mkdir(parents=True)
            (tmp / "update_templates.sh").write_text("echo refresh >> actions\n")
            (scanner / "start.sh").write_text("echo scan >> actions\n")
            docker = tmp / "docker"
            docker.write_text('#!/bin/sh\nif [ "$1" = inspect ]; then head -1 states; sed -i "1d" states; else echo "$*" >> actions; fi\n')
            docker.chmod(0o700)
            env = {"PATH": f"{tmp}:/usr/bin:/bin"}
            for states, expected in [
                    (["abc exited t private hup always"], []),
                    (["abc running t private hup always", "abc exited t private hup always"], ["refresh", "scan"]),
                    (["abc running t private hup always", "def running u private hup always"], ["refresh", "scan"]),
                    (["abc running t shared hup always"] * 2, ["refresh", "scan"]),
                    (["abc running t private hup always"] * 2, ["refresh", "scan", "exec --user 0 abc sh -c kill -HUP 1"])]:
                (tmp / "actions").write_text("")
                (tmp / "states").write_text("\n".join(states) + "\n")
                subprocess.run(["bash", "run_local_scan.sh"], env=env, cwd=tmp, check=True, capture_output=True)
                self.assertEqual((tmp / "actions").read_text().splitlines(), expected)


if __name__ == "__main__":
    unittest.main()
