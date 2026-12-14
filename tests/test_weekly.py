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

    def test_candidate_reuse_and_repair(self):
        image = "sha256:" + "2" * 64
        base = self.current[2]
        tag = "local/warp2:" + image[7:]
        with patch.object(weekly, "docker") as docker, \
                patch.object(weekly.aether, "inspect", return_value=image) as inspect, \
                patch.object(weekly.aether, "stage", return_value=image) as stage:
            def attempt(revision="a"*40, installed=base):
                return weekly.staged_image("warp2", revision, installed, stage)
            self.assertEqual(attempt(), tag)
            self.assertEqual(attempt(), tag)
            self.assertEqual(stage.call_count, 1)
            docker.assert_called_once_with("tag", image, tag)
            inspect.side_effect = [ValueError("missing image"), image]
            self.assertEqual(attempt(), tag)
            inspect.side_effect = None
            self.assertEqual(stage.call_count, 2)
            receipt = weekly.ROOT / ".runtime/warp2.json"
            receipt.write_text("{")
            self.assertEqual(attempt(), tag)
            self.assertEqual(stage.call_count, 3)
            receipt.write_text(receipt.read_text().replace(image, base))
            self.assertEqual(attempt(), tag)
            self.assertEqual(attempt(revision="b"*40), tag)
            self.assertEqual(attempt(revision="b"*40, installed="sha256:"+"3"*64), tag)
            self.assertEqual(stage.call_count, 6)

    def test_unavailable_route_does_not_accumulate_slots(self):
        with patch.object(weekly, "healthy", return_value=False):
            with self.assertRaises(ValueError):
                weekly.rollout("warp2", self.old, "new", self.current, self.current)
        self.assertFalse((weekly.ROOT / "revisions").exists())

    def test_psiphon_reuses_pinned_digest_but_rechecks_platform(self):
        digest = "sha256:" + "a" * 64
        tag = weekly.PSI + "@" + digest
        entry = {"platform": {"os": "linux", "architecture": "arm64"}, "digest": digest}
        meta = {"Architecture": "arm64", "Os": "linux", "RepoDigests": [tag]}
        def command(*args, **kwargs):
            if args[0] == "buildx":
                return json.dumps({"manifests": [entry]}).encode()
            if args[0] == "image":
                return json.dumps([meta])
            self.assertEqual(args[0], "run")
        with patch.object(weekly.platform, "machine", return_value="aarch64"), \
                patch.object(weekly, "docker", side_effect=command):
            self.assertEqual(weekly.resolve("psiphon2", "old", "id"), tag)
            meta["Architecture"] = "amd64"
            with self.assertRaises(ValueError):
                weekly.resolve("psiphon2", "old", "id")

    def test_operator_stop_wins_over_oom_or_crash(self):
        state = dict(Restarting=True, OOMKilled=False, Paused=False)
        labels = {"com.docker.compose.service": "nr-warp2"}
        def inspect(*args):
            return json.dumps([{"State": state, "Config": {"Labels": labels}}])
        with patch.object(weekly, "docker", side_effect=inspect):
            self.assertTrue(weekly.candidate_failed("warp2"))
            state.update(Restarting=False)
            self.assertFalse(weekly.candidate_failed("warp2"))
            state.update(OOMKilled=True)
            self.assertTrue(weekly.candidate_failed("warp2"))
            weekly.STOP.touch()
            self.assertFalse(weekly.candidate_failed("warp2"))

    def test_warp_does_not_depend_on_core(self):
        with patch.object(weekly, "status", return_value=None) as status:
            self.assertTrue(weekly.dependency_unchanged("warp2", self.current))
            status.assert_not_called()
            self.assertFalse(weekly.dependency_unchanged("aether2", self.current))

    def test_stop_interrupted_inside_recovery_scope(self):
        def stop(*args, **kwargs):
            if args[0] == "stop":
                raise TimeoutError
        with patch.object(weekly, "status", return_value=self.current), \
                patch.object(weekly, "healthy", return_value=True), \
                patch.object(weekly, "docker", side_effect=stop), patch.object(weekly, "up") as up:
            with self.assertRaises(TimeoutError):
                weekly.rollout("aether2", self.old, "new", self.current, self.current)
            up.assert_called_once_with("nr-aether2")
