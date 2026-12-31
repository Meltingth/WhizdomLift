"""Integration regressions for the report clock, per-lift reads and stop history."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
ICT = timezone(timedelta(hours=7))
START = datetime(2026, 12, 21, 10, tzinfo=ICT)
HEADER = "===== capture started 2026-12-21 10:00:00  lift=1  port=TEST =====\n"
BEACON = "--- FW TEST LIFT=1 10:00:00 ---\n"


def row(second, code, running=False):
    pins = [17] + [24 + i for i in range(6) if code & (1 << i)]
    if running:
        pins.insert(0, 16)
    mask = (1 << 52) - 1 - sum(1 << (p - 2) for p in pins)
    stamp = (START + timedelta(seconds=second)).strftime("%H:%M:%S")
    return f"{stamp}.000  {100000 + 1000 * second:10d}  {mask:013X}  " + ",".join(f"D{p}" for p in pins) + "\n"


class Report(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        cls.addClassCleanup(os.chdir, os.getcwd())
        cls.path = Path(root.name) / "capture_lift_1.log"
        os.environ.update(LIFT_VIEW_CODE=str(REPO), LIFT_VIEW_ROOT=root.name)
        sys.path.insert(0, str(REPO / "viewer"))
        import lift_view
        cls.lv = lift_view
        if Path(lift_view.ln.__file__).resolve() != REPO / "lift_now.py":
            raise RuntimeError("expected checkout's reader")

    def setUp(self):
        lv = self.lv
        lv.LIFTS = [1]
        lv._cache["t"] = None
        lv._clock.update(wall=None, mono=None)
        lv._per_lift.clear()
        lv._st = lv.st_age.Tracker(self.path.parent, lifts=(1,), tz=ICT, background=False)
        self.write(HEADER + BEACON + row(5, 2), 5)

    def write(self, text, second, mode="wb"):
        with self.path.open(mode) as f:
            f.write(text.encode("ascii"))
        t = START.timestamp() + second
        os.utime(self.path, (t, t))

    def report(self, second, mono):
        with patch.object(self.lv, "wall", return_value=START.timestamp() + second), \
                patch.object(self.lv, "mono", return_value=mono):
            return json.loads(self.lv.current())["lifts"][0]

    def test_wall_rollback_without_a_stamped_marker(self):
        self.assertEqual(self.report(125, 0)["last_valid_st_age_s"], 120)
        self.assertEqual(self.report(10, 1)["st_freshness"], "UNKNOWN")
        self.write("--- FW TEST LIFT=1 10:00:11 ---\n", 11, "ab")
        self.assertEqual(self.report(12, 3)["st_freshness"], "UNKNOWN")
        self.write(row(13, 2), 13, "ab")
        self.assertEqual(self.report(15, 6)["last_valid_st_age_s"], 2)

    def test_replacing_reader_after_quiet_rollback(self):
        self.assertEqual(self.report(125, 0)["st_freshness"], "STALE")
        self.assertEqual(self.report(10, 1)["st_freshness"], "UNKNOWN")
        self.write("--- FW TEST LIFT=1 10:00:11 ---\n", 11, "ab")
        self.assertEqual(self.report(12, 3)["st_freshness"], "UNKNOWN")
        self.lv._st = self.lv.st_age.Tracker(self.path.parent, lifts=(1,), tz=ICT, background=False)
        self.lv._clock.update(wall=None, mono=None)
        self.lv._cache["t"] = None
        self.lv._per_lift.clear()
        self.assertEqual(self.report(13, 4)["st_freshness"], "UNKNOWN")
        self.write(row(14, 2), 14, "ab")
        self.assertEqual(self.report(15, 6)["last_valid_st_age_s"], 1)

    def test_short_rollback_at_threshold(self):
        self.assertEqual(self.report(95, 1)["st_freshness"], "STALE")
        self.assertEqual(self.report(94.9, 1.1)["st_freshness"], "UNKNOWN")

    def test_same_size_same_mtime_position_rewrite(self):
        self.assertEqual(self.report(10, 0)["code"], 2)
        size = self.path.stat().st_size
        self.write(HEADER + BEACON + row(5, 8), 5)
        self.assertEqual(self.path.stat().st_size, size)
        self.assertEqual(self.report(13, 3)["code"], 8)

    def test_cached_report_rechecks_embedded_header(self):
        pad = ("#" * 1023 + "\n") * 6
        self.write(pad + HEADER + BEACON + pad + row(5, 2), 5)
        self.assertEqual(self.report(10, 0)["st_freshness"], "VALID")
        self.write(pad + HEADER.replace("lift=1", "lift=2") + BEACON + pad + row(5, 2), 5)
        self.assertEqual(self.report(11, 1)["st_freshness"], "UNKNOWN")

    def test_position_cache_rechecks_embedded_header_even_without_age(self):
        pad = ("#" * 1023 + "\n") * 6
        for delay in (1, 3):
            with self.subTest(delay=delay):
                self.lv._clock.update(wall=None, mono=None)
                self.lv._cache["t"] = None
                self.lv._per_lift.clear()
                self.write(pad + HEADER + BEACON + pad + row(5, 2), 5)
                self.lv._st = self.lv.st_age.Tracker(self.path.parent, lifts=(1,), tz=ICT,
                                                      background=False)
                self.lv._st.begin_reporting(publish=True)
                first = self.report(10, 0)
                self.assertEqual((first["st_freshness"], first["code"]), ("UNKNOWN", 2))
                self.write(pad + HEADER.replace("lift=1", "lift=2") + BEACON + pad + row(5, 2), 5)
                changed = self.report(10 + delay, delay)
                self.assertIsNone(changed.get("code"))
                self.assertFalse(changed["live"])

    def test_session_changed_during_read(self):
        original = self.lv._st.for_lift

        def switch(*args):
            self.write(HEADER + BEACON + row(8, 8), 8, "ab")
            return original(*args)

        with patch.object(self.lv._st, "for_lift", side_effect=switch):
            r = self.report(10, 1)
        self.assertEqual(r["st_freshness"], "UNKNOWN")
        self.assertIsNone(r["last_valid_st_at"])
        self.assertIsNone(r["last_valid_st_age_s"])
        self.assertIsNone(r.get("code"))
        self.assertFalse(r["live"])
        self.assertEqual(self.report(13, 4)["code"], 8)

    def test_fresh_status_cannot_outlive_hearing_timeout(self):
        self.assertTrue(self.report(94, 0)["live"])
        self.assertFalse(self.report(97, 3)["live"])

    def test_deep_stops_return_without_blocking_the_response(self):
        trips = "".join(row(t, 3, True) + row(t + 2, 2) for t in range(2, 26, 4))
        self.write(HEADER + BEACON + row(1, 2) + trips + ("#" * 1023 + "\n") * 1025 +
                   "--- FW TEST LIFT=1 10:00:27 ---\n" + row(28, 2), 28)
        expected = self.lv.ln.status(1, now=START.replace(tzinfo=None) + timedelta(seconds=30),
                                     quick=True, tail_bytes=1 << 20, stops=6)
        self.assertEqual(len(expected["stops"]), 6)
        read = self.lv.read_window
        started, release = threading.Event(), threading.Event()

        def slow_history(n, size):
            if size > 1 << 20:
                started.set()
                if not release.wait(3):
                    raise TimeoutError("blocked report on deep history")
            return read(n, size)

        with patch.object(self.lv, "read_window", side_effect=slow_history):
            try:
                r = self.report(30, 0)
                self.assertEqual(r.get("code"), 2, r)
                self.assertTrue(started.wait(1))
            finally:
                release.set()
            limit = time.monotonic() + 3
            while len(r.get("stops", [])) < 6 and time.monotonic() < limit:
                time.sleep(0.05)
                self.lv._cache["t"] = None
                r = self.report(30, 0)
        for key, value in expected.items():
            self.assertEqual(r.get(key), value, key)
        # A quiet refresh must not lose the already proven six stops.
        later = self.report(41, 11)
        self.assertEqual(later["stops"], expected["stops"])
        self.assertEqual(later["for_s"], expected["for_s"] + 11)
        self.write(HEADER + BEACON + row(42, 8), 42, "ab")
        r = self.report(44, 14)
        self.assertEqual((r["code"], r["stops"]), (8, []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
