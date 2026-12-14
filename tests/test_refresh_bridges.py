import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "utils"))
import refresh_bridges as refresh


def record(kind, octet):
    transport = "obfs4" if kind.startswith("obfs4") else kind
    prefix = "" if kind == "vanilla" else transport + " "
    host = f"[2606:4700:4700::{octet}]" if kind.endswith("ipv6") else f"8.8.8.{octet}"
    extra = ""
    if kind.startswith("obfs4"):
        extra = f" cert={'A' * 70} iat-mode=1"
    elif kind == "webtunnel":
        extra = " url=https://unit.example/fixture ver=0.0.1"
    return f"{prefix}{host}:443 {'A' * 40}{extra}"


class RefreshTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.target = Path(directory.name) / "tor"
        self.target.mkdir()
        self.old = "1" * 40
        self.new = "2" * 40
        (self.target.parent / refresh.MARKER).write_text(self.old + "\n")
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
        self.assertEqual((self.target.parent / refresh.MARKER).read_text().strip(), self.new)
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


    def test_concurrent_refreshes_exchange_once(self):
        with contextlib.redirect_stdout(io.StringIO()), ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(refresh.refresh, [self.args, self.args]))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(self.verify.call_count, 4)

    def test_legacy_marker_moved_out_of_template_directory(self):
        (self.target.parent / refresh.MARKER).rename(self.target / refresh.MARKER)
        self.apply()
        self.assertFalse((self.target / refresh.MARKER).exists())
        self.assertEqual((self.target.parent / refresh.MARKER).read_text().strip(), self.new)
        self.assertEqual((self.target.parent / refresh.PRIVATE).stat().st_mode & 0o777, 0o600)

    def test_offline_rollback(self):
        before = self.snapshot()
        self.apply()
        self.assertFalse((self.target / refresh.MARKER).exists())
        self.assertEqual(set(json.loads((self.target.parent / refresh.PRIVATE).read_text())),
                         set(refresh.KINDS))
        self.args.rollback = True
        with patch.object(refresh, "Collector", side_effect=AssertionError):
            self.apply()
        self.assertEqual(before, self.snapshot())
        self.assertEqual((self.target.parent / refresh.MARKER).read_text().strip(), self.old)

    def test_interruption_after_exchange_replays_metadata(self):
        original = refresh.exchange

        def crash(left, right):
            original(left, right)
            raise RuntimeError("power loss")

        with patch.object(refresh, "exchange", side_effect=crash), self.assertRaises(RuntimeError):
            self.apply()
        installed = self.snapshot()
        self.assertTrue((self.target.parent / refresh.PENDING).is_dir())
        with patch.object(refresh, "exchange", side_effect=AssertionError):
            self.apply()
        self.assertEqual(installed, self.snapshot())
        self.assertEqual((self.target.parent / refresh.MARKER).read_text().strip(), self.new)
        self.assertFalse((self.target.parent / refresh.PENDING).exists())

    def test_interruption_before_exchange_preserves_previous(self):
        before = self.snapshot()
        with patch.object(refresh, "exchange", side_effect=OSError), self.assertRaises(OSError):
            self.apply()
        self.assertEqual(before, self.snapshot())
        self.apply()
        self.args.rollback = True
        self.apply()
        self.assertEqual(before, self.snapshot())

    def test_noop_never_exchanges_or_validates_again(self):
        self.apply()
        with patch.object(refresh, "exchange", side_effect=AssertionError):
            self.apply()
        self.assertEqual(self.verify.call_count, 4)

    def test_first_migration_without_git(self):
        parent = self.target.parent
        (parent / refresh.MARKER).unlink()
        directory = parent / refresh.BASELINE
        directory.mkdir()
        for name, rows in self.before.items():
            (directory / ("bridges-" + name)).write_text("\n".join(rows))
        with patch.object(refresh, "run", side_effect=AssertionError):
            self.apply()
        for kind in refresh.KINDS:
            rows = (self.target / refresh.template(kind)).read_text().splitlines()
            self.assertIn("Bridge " + record(kind, 99), rows)
            self.assertNotIn("Bridge " + record(kind, 1), rows)

    def test_reject_symlink_before_install(self):
        path = self.target / refresh.template("vanilla")
        path.unlink()
        path.symlink_to(self.target / refresh.template("obfs4"))
        with self.assertRaises(refresh.RefreshError):
            self.apply()
        self.verify.assert_not_called()

    def test_private_addition_outlives_temporary_publication(self):
        self.after["vanilla"].append(record("vanilla", 99))
        self.apply()
        self.before = self.after
        self.old, self.new = self.new, "3" * 40
        self.source.rev = self.new
        self.after = dict(self.before)
        self.after["vanilla"] = self.before["vanilla"][:-1]
        self.apply()
        rows = (self.target / refresh.template("vanilla")).read_text().splitlines()
        self.assertIn("Bridge " + record("vanilla", 99), rows)


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.data = {"bridges-" + k: (record(k, 1) + "\n").encode() for k in refresh.KINDS}
        self.manifest = {"schema": 1, "upstream_sha": "1" * 40,
                         "files": {name: {"count": 1, "sha256": hashlib.sha256(data).hexdigest()}
                                   for name, data in self.data.items()}}
        self.data["feed.json"] = json.dumps(self.manifest).encode()
        self.tree = [{"type": "blob", "path": name, "size": len(blob), "mode": "100644",
                      "sha": hashlib.sha1(f"blob {len(blob)}\0".encode() + blob,
                                          usedforsecurity=False).hexdigest()}
                     for name, blob in self.data.items()]
        self.checked = datetime.now(timezone.utc).isoformat()
        self.patcher = patch.object(refresh, "download", side_effect=self.fetch)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def fetch(self, url):
        if "/git/ref/" in url:
            return json.dumps({"object": {"sha": refresh.FLOOR}}).encode()
        if "/actions/workflows/" in url:
            return json.dumps({"workflow_runs": [{"updated_at": self.checked, "conclusion": "success",
                                                  "head_sha": refresh.FLOOR}]}).encode()
        if "/git/trees/" in url:
            return json.dumps({"tree": self.tree, "truncated": False}).encode()
        self.assertIn("/" + refresh.FLOOR + "/", url)
        name = url.rsplit("/", 1)[-1]
        if self.data[name] is None:
            raise refresh.RefreshError("network error")
        return self.data[name]

    def test_single_revision_and_manifest(self):
        collector = refresh.Collector(None)
        lists = collector.lists(collector.rev)
        self.assertEqual(set(lists), set(refresh.KINDS))
        self.tree[0]["mode"] = "100755"
        with self.assertRaises(refresh.RefreshError):
            collector.lists(collector.rev)

    def test_stale_check(self):
        self.checked = "2000-01-01T00:00:00Z"
        with self.assertRaises(refresh.RefreshError):
            refresh.Collector(None)

    def test_partial_bad_or_missing_blob(self):
        collector = refresh.Collector(None)
        for bad in (None, b"", b"wrong data"):
            self.data["bridges-vanilla"] = bad
            with self.assertRaises(refresh.RefreshError):
                collector.lists(collector.rev)

    def test_manifest_count_disagreement(self):
        collector = refresh.Collector(None)
        self.manifest["files"]["bridges-obfs4"]["count"] = 2
        data = self.data["feed.json"] = json.dumps(self.manifest).encode()
        self.tree[-1]["sha"] = hashlib.sha1(f"blob {len(data)}\0".encode() + data,
                                             usedforsecurity=False).hexdigest()
        with self.assertRaisesRegex(refresh.RefreshError, "manifest count"):
            collector.lists(collector.rev)

    def test_strict_fields_and_directives(self):
        for kind, row in (
            ("obfs4", record("obfs4-ipv6", 1)),
            ("vanilla", record("vanilla", 1) + " 9.9.9.9:443"),
            ("webtunnel", record("webtunnel", 1).replace("https:", "http:")),
            ("obfs4", record("obfs4", 1).replace("cert=", "cert=wrong")),
            ("vanilla", record("vanilla", 1) + "\nExitNodes {de}"),
            ("obfs4", record("obfs4", 1) + "\n" + record("obfs4", 1)),
        ):
            with self.assertRaises(refresh.RefreshError):
                refresh.public_rows(kind, row.encode())


if __name__ == "__main__":
    unittest.main()


class VersionTest(unittest.TestCase):
    def test_weekly_grace_and_cache_repair(self):
        fixture = DownloadTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        from datetime import timedelta
        fixture.checked = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            collector = refresh.Collector(None)
            collector.cache = Path(tmp)
            original = collector.lists(collector.rev)
            self.assertEqual(collector.downloads, 4)
            self.assertEqual(collector.lists(collector.rev), original)
            self.assertEqual(collector.downloads, 4)
            (collector.cache / fixture.tree[0]["sha"]).write_bytes(b"bad")
            self.assertEqual(collector.lists(collector.rev), original)
            self.assertEqual(collector.downloads, 5)
        fixture.checked = (datetime.now(timezone.utc) - timedelta(days=11)).isoformat()
        with self.assertRaises(refresh.RefreshError):
            refresh.Collector(None)


class StatusBranchTests(unittest.TestCase):
    def test_receipt_requires_same_main_and_recent_check(self):
        rev, status = "1" * 40, "2" * 40
        checked = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as tmp, patch.object(refresh, "run"), \
                patch.object(refresh.Collector, "git", side_effect=[rev.encode(), status.encode()] * 3), \
                patch.object(refresh, "download") as fetch:
            for ref, when in [(status, checked), (rev, "2000-01-01T00:00:00Z"), (rev, checked)]:
                fetch.return_value = json.dumps(dict(revision=ref, checked_at=when,
                                                     feed_sha256="3"*64)).encode()
                if ref == rev and when == checked:
                    self.assertEqual(refresh.Collector(None, Path(tmp)).rev, rev)
                else:
                    with self.assertRaises(refresh.RefreshError):
                        refresh.Collector(None, Path(tmp))
