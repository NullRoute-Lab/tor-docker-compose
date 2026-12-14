from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "utils"))
import select_bridges as sb


class SelectionTests(unittest.TestCase):
    def test_diversity_rotation_and_verified_preference(self):
        rows = [f"192.0.2.{i}:443 {i:040x}" for i in range(1, 100)]
        selected = sb.choose(rows, [], {}, "one", 0)
        self.assertEqual(len(selected), sb.CAP)
        self.assertEqual(sb.choose(rows, selected, {}, "one", 0), selected)
        other = sb.choose(rows, selected, {}, "one", 1)
        self.assertGreaterEqual(len(set(other) & set(selected)), sb.CAP - 2)
        key = sb.identity(rows[-1])
        probe = dict(checked=1, guard_sha256=key, ok=True, latency_ms=300)
        scores = sb.observe({}, {"probes": {"9000": probe}}, 1)
        self.assertEqual(sb.choose(rows, other, scores, "one", 2)[0], rows[-1])
        self.assertEqual(sb.observe(scores, {}, 8 * sb.DAY), {})

    def test_no_guessing(self):
        self.assertFalse(sb.observe({}, {"probes": {"9000": {"ok": True}}}, 1))
        self.assertFalse(sb.observe({}, {"probes": {"9000": {"ok": False}}}, 1))

    def test_backend_speed_must_not_be_guessed_as_guard_speed(self):
        p = dict(checked=1, guard_sha256="g", ok=True, latency_ms=300, speed_bps=99999)
        for key in (None, "other", "g"):
            p["speed_guard_sha256"] = key
            value = sb.observe({}, {"probes": {"9000": p}}, 1)["g"]["speed"]
            self.assertEqual(value, 99999 if key == "g" else 0)
