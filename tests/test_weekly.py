import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import weekly


class Weekly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for key, path in (("ROOT", root), ("STACK", root/"stack.json"), ("STOP", root/"stopped")):
            ctx = patch.object(weekly, key, path)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.old = {"services": {"nr-aether2": {"image": "old", "volumes": [
            {"source": str(root), "target": "/config"}]}}}
        weekly.STACK.write_text(json.dumps(self.old))
        self.current = ("id", "boot", "sha256:" + "1"*64)

    def test_digest_platform(self):
        entry = {"platform": {"os": "linux", "architecture": "arm64"}, "digest": "sha256:"+"2"*64}
        raw = json.dumps({"manifests": [entry]})
        self.assertTrue(weekly.manifest(raw, "aarch64").endswith(entry["digest"]))
        with self.assertRaises(ValueError):
            weekly.manifest(raw, "x86_64")
        with self.assertRaises(ValueError):
            weekly.manifest(json.dumps({"manifests": [entry, entry]}), "aarch64")

    def test_noop_offline_and_manual_stop(self):
        with patch.object(weekly, "status", return_value=self.current) as status, \
                patch.object(weekly, "resolve", return_value="old") as resolve, \
                patch.object(weekly, "docker", return_value=json.dumps([{"Id": self.current[2]}])), \
                patch.object(weekly, "rollout") as rollout:
            weekly.update("aether2")
            resolve.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                weekly.update("aether2")
            status.return_value = None
            weekly.update("aether2")
            rollout.assert_not_called()

    def test_manual_stop_during_staging(self):
        with patch.object(weekly, "status", return_value=None), \
                patch.object(weekly, "healthy", return_value=True), patch.object(weekly, "docker") as docker:
            with self.assertRaises(ValueError):
                weekly.rollout("aether2", self.old, "new", self.current, self.current)
            docker.assert_not_called()

    def test_failed_candidate_returns_to_old_manifest(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as archive:
            archive.addfile(tarfile.TarInfo("test.toml"))
        with patch.object(weekly, "status", return_value=self.current), \
                patch.object(weekly, "healthy", side_effect=[True] + [False]*10), \
                patch.object(weekly.time, "sleep"), patch.object(weekly, "up") as up, \
                patch.object(weekly, "docker", return_value=buf.getvalue()):
            with self.assertRaises(ValueError):
                weekly.rollout("aether2", self.old, "new", self.current, self.current)
            self.assertEqual(up.call_count, 2)
            self.assertEqual(json.loads(weekly.STACK.read_bytes()), self.old)
