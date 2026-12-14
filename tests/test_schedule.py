"""Isolated scheduler tests. Never contact an engine or start a service."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Schedule(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for directory in ("ops", "utils", "pool/tor"):
            (root / directory).mkdir(parents=True)
        for path in ("ops/stack", "run_local_scan.sh"):
            shutil.copyfile(Path(__file__).resolve().parents[1] / path, root / path)
        (root / "docker").write_text("""#!/bin/bash
case $1 in
    inspect) echo "id ${STATE:-running} start image" ;;
    exec) exit 0 ;;
    *) touch forbidden; exit 1 ;;
esac
""")
        (root / "docker").chmod(0o700)
        for script, name in (("refresh_bridges", "remote"), ("select_bridges", "quality")):
            (root / "utils" / (script + ".py")).write_text(
                f'import os\nwith open("calls","a") as f: print("{name}",file=f)\n'
                f'raise SystemExit(int(os.getenv("FAIL") == "{name}"))\n')

    def attempt(self, command, **env):
        return subprocess.run(
            ["bash", "ops/stack", command], cwd=self.root, timeout=5,
            env={"PATH": str(self.root) + ":" + os.defpath, **env}).returncode

    def test_outage_and_recovery(self):
        self.assertNotEqual(self.attempt("daily", FAIL="remote"), 0)
        self.assertTrue((self.root / ".pending-daily").exists())
        self.assertEqual(self.attempt("daily-retry"), 0)
        self.assertEqual(self.attempt("daily-retry"), 0)
        self.assertEqual((self.root / "calls").read_text().split(), ["remote", "quality", "remote"])
        self.assertFalse((self.root / ".pending-daily").exists())
        self.assertFalse((self.root / "forbidden").exists())

    def test_failed_local_evaluation_is_retried(self):
        self.assertNotEqual(self.attempt("daily", FAIL="quality"), 0)
        self.assertEqual(self.attempt("daily-retry"), 0)
        self.assertEqual((self.root / "calls").read_text().split(), ["remote", "quality"] * 2)
        self.assertFalse((self.root / ".pending-selection").exists())

    def test_stopped_container_and_recorded_intent(self):
        self.assertEqual(self.attempt("daily", STATE="exited"), 0)
        (self.root / "stopped").touch()
        self.assertEqual(self.attempt("daily"), 0)
        self.assertNotEqual(self.attempt("retry"), 0)
        self.assertFalse((self.root / "calls").exists())
        self.assertFalse((self.root / "forbidden").exists())
