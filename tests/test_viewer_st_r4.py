"""Position, stops and ST provenance on synthetic logs with a simulated ICT clock."""
import json
import os
import sys
import tempfile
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
LOST = "--- link lost 10:00:06: disconnected ---\n"
LOW = "10:00:05.000        5000  FFFFFFF7F7FFF  D17,D25\n"
HIGH = "10:00:08.000        8000  FFFFFFD7F7FFF  D17,D25,D27\n"
UP = ("10:00:03.000        3000  FFFFFFDFF3FFF  D16,D17,D27\n"
      "10:00:05.000        5000  FFFFFFD7F3FFF  D16,D17,D25,D27\n")
STOP = "10:00:08.950        8950  FFFFFFD7F7FFF  D17,D25,D27\n"
RECOVERY = "10:00:12.000       12000  FFFFFFD7F7FFF  D17,D25,D27\n"
BAD_MOTION = "10:00:06.000        6000  FFFFFFD7F3FFF  D16,D17,D25\n"
SETTLING = UP + STOP + BEACON.replace("10:00:00", "10:00:08")
PADDING = ("#" * 1022 + "\n") * 257  # CRLF fixture, beyond the 256 KiB recent window


class Position(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory(prefix="viewer_position_")
        cls.addClassCleanup(root.cleanup)
        cls.addClassCleanup(os.chdir, os.getcwd())
        cls.path = Path(root.name) / "capture_lift_1.log"
        cls.enterClassContext(patch.dict(os.environ, LIFT_VIEW_ROOT=root.name, LIFT_VIEW_CODE=str(REPO)))
        sys.path.insert(0, str(REPO / "viewer"))
        import lift_view as lv
        cls.lv = lv
        if (Path(lv.__file__).resolve() != REPO / "viewer/lift_view.py" or
                Path(lv.ln.__file__).resolve() != REPO / "lift_now.py" or
                Path(lv.st_age.__file__).resolve() != REPO / "viewer/st_age.py" or
                Path(lv.ROOT).resolve() != cls.path.parent):
            raise RuntimeError("expected isolated viewer and fixture")

    def setUp(self):
        lv = self.lv
        lv.LIFTS = [1]
        lv._clock.update(wall=None, mono=None)
        lv._cache["t"] = None
        lv._per_lift.clear()
        lv._history.clear()
        self.write(HEADER + BEACON, 0, mode="wb")
        lv._st = lv.st_age.Tracker(self.path.parent, lifts=(1,), tz=ICT, background=False)
        lv._st.for_lift(1, int(START.timestamp() * 1000))

    def write(self, text, second, mode="ab"):
        with self.path.open(mode) as f:
            f.write(text.replace("\n", "\r\n").encode("ascii"))
        t = START.timestamp() + second
        os.utime(self.path, (t, t))

    def report(self, second):
        with patch.object(self.lv, "wall", return_value=START.timestamp() + second), \
                patch.object(self.lv, "mono", return_value=second):
            return json.loads(self.lv.current())["lifts"][0]

    def assert_high(self, second, age):
        r = self.report(second)
        self.assertEqual((r["code"], r["floor"], r["live"]), (10, "8", True))
        self.assertEqual((r["st_freshness"], r["last_valid_st_age_s"]), ("VALID", age))

    def test_valid_control(self):
        self.write(LOW + HIGH, 8)
        self.assert_high(10, 2)

    def check_rejected(self, tail):
        self.write(LOW + tail, 8)
        r = self.report(10)
        self.assertEqual((r.get("code"), r.get("floor")), (2, "1"))
        self.assertEqual(r["last_valid_st_at"], "2026-12-21T03:00:05.000Z")
        self.assertEqual((r["st_freshness"], r["last_valid_st_age_s"]), ("VALID", 5))
        self.assertFalse(r.get("running"))
        self.assertIsNone(r.get("direction"))
        self.assertFalse(r.get("stops"))
        return r

    def test_bad_pins(self):
        self.check_rejected(HIGH.replace(",D27", ""))
        self.write(RECOVERY, 12)
        self.assert_high(14, 2)

    def test_overflow(self):
        self.check_rejected(HIGH.replace("      8000", "4294967296"))
        self.write(RECOVERY, 12)
        self.assert_high(14, 2)

    def test_unfinished_then_complete(self):
        self.check_rejected(HIGH.rstrip())
        self.write("\n", 10)
        self.assert_high(10.1, 2.1)

    def test_link_loss_requires_reconfirmation(self):
        r = self.check_rejected(LOST + HIGH)
        self.assertFalse(r["live"])
        self.write(BEACON.replace("10:00:00", "10:00:11") + RECOVERY, 12)
        self.assert_high(14, 2)

    def test_wrong_session(self):
        self.write(LOW + HEADER.replace("lift=1", "lift=2") + BEACON + HIGH, 8)
        r = self.report(10)
        self.assertIsNone(r.get("code"))
        self.assertIsNone(r.get("floor"))
        self.assertFalse(r["live"])
        self.assertEqual(r["st_freshness"], "UNKNOWN")
        self.write(HEADER.replace("10:00:00", "10:00:11") +
                   BEACON.replace("10:00:00", "10:00:11") + RECOVERY, 12)
        self.assert_high(14, 2)

    def test_wrong_session_beyond_recent_window(self):
        self.write(HEADER.replace("lift=1", "lift=2") + PADDING + BEACON + HIGH, 8)
        r = self.report(10)
        self.assertIsNone(r.get("code"))
        self.assertIsNone(r.get("floor"))
        self.assertFalse(r["live"])
        self.assertEqual(r["st_freshness"], "UNKNOWN")

    def test_other_lift_beacon_invalidates_pending_motion(self):
        self.write(UP + "--- FW TEST LIFT=2 10:00:07 ---\n" + HIGH, 8)
        r = self.report(10)
        self.assertIsNone(r.get("code"))
        self.assertFalse(r.get("running"))
        self.assertFalse(r.get("stops"))
        self.assertEqual(r["st_freshness"], "UNKNOWN")
        self.write(BEACON.replace("10:00:00", "10:00:11") + RECOVERY, 12)
        self.assert_high(14, 2)

    def test_unidentified_or_conflicting_firmware_marker(self):
        for body in ("FW LIFT=2", "FW TEST LIFT=2 LIFT=1", "FW TEST"):
            with self.subTest(body=body):
                self.lv._clock.update(wall=None, mono=None)
                self.write(HEADER + BEACON + LOW + "--- " + body + " 10:00:07 ---\n" + HIGH, 8, "wb")
                r = self.report(10)
                self.assertIsNone(r.get("code"))
                self.assertEqual(r["st_freshness"], "UNKNOWN")
                self.write(BEACON.replace("10:00:00", "10:00:11") + RECOVERY, 12)
                self.assert_high(14, 2)

    def test_board_restart_within_same_session(self):
        self.write(LOW + "--- board restarted (clock went backwards: 5000 -> 30) 10:00:07 ---\n"
                   + HIGH.replace("8000", "1030"), 8)
        self.assert_high(10, 2)

    def test_bad_stop_cannot_end_motion(self):
        self.write(UP + HIGH.replace(",D27", ""), 8)
        r = self.report(10)
        self.assertEqual((r["running"], r["direction"], r["stops"]), (True, "up", []))
        self.write(RECOVERY, 12)
        r = self.report(14)
        self.assertEqual((r["running"], r["direction"]), (False, None))
        self.assertEqual([s["at"] for s in r["stops"]], ["2026-12-21 10:00:12"])

    def test_bad_motion_cannot_create_stop(self):
        self.write(LOW + BAD_MOTION + HIGH, 8)
        r = self.report(10)
        self.assertFalse(r["running"])
        self.assertIsNone(r["direction"])
        self.assertEqual(r["stops"], [])

    def test_background_history_filters_invalid_motion_but_keeps_good_stop(self):
        self.write(LOW + BAD_MOTION + HIGH +
                   "10:00:11.000       11000  FFFFFFD7F3FFF  D16,D17,D25,D27\n" +
                   RECOVERY + PADDING + "--- FW TEST LIFT=1 10:00:13 ---\n" +
                   "10:00:14.000       14000  FFFFFFD7F7FFF  D17,D25,D27\n", 14)
        deadline = time.monotonic() + 3
        r = self.report(16)
        while not r.get("stops") and time.monotonic() < deadline:
            time.sleep(0.05)
            self.lv._cache["t"] = None
            r = self.report(16)
        self.assertEqual([s["at"] for s in r.get("stops", [])], ["2026-12-21 10:00:12"])

    def test_report_cache_expires_at_stop_deadline(self):
        self.write(SETTLING, 8.99)
        self.assertTrue(self.report(8.99)["running"])
        self.assertTrue(self.report(9.199)["running"])
        r = self.report(9.200)
        self.assertEqual((r["running"], r["direction"], len(r["stops"])), (False, None, 1))

    def test_stop_settles_despite_same_second_beacon(self):
        self.write(SETTLING, 8.99)
        for elapsed in (0, 2.2, 4.4, 6.6, 8.8, 11):
            with self.subTest(elapsed=elapsed):
                second = 8.99 + elapsed
                r = self.report(second)
                fresh = self.lv.ln.status(1, quick=True, tail_bytes=1 << 20, stops=6,
                                          now=START.replace(tzinfo=None) + timedelta(seconds=second))
                for field in ("code", "floor", "running", "direction", "stops"):
                    self.assertEqual(r[field], fresh[field], field)
                self.assertEqual((r["running"], r["direction"], len(r["stops"])),
                                 (True, "up", 0) if not elapsed else (False, None, 1))
                self.assertEqual(r["last_valid_st_at"], "2026-12-21T03:00:08.950Z")


if __name__ == "__main__":
    unittest.main(verbosity=2)
