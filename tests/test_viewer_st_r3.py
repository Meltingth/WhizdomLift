"""Clock and file continuity regressions, using isolated synthetic logs only."""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

VIEWER = Path(__file__).resolve().parents[1] / "viewer"
sys.path.insert(0, str(VIEWER))
import st_age  # noqa: E402

if Path(st_age.__file__).resolve() != VIEWER / "st_age.py":
    raise RuntimeError("unexpected st_age module")

TZ = timezone(timedelta(hours=7))
START = datetime(2026, 12, 21, 10, tzinfo=TZ)
UNKNOWN = {"st_freshness": "UNKNOWN", "last_valid_st_at": None, "last_valid_st_age_s": None}


def sampled(sec):
    return int(START.timestamp()) * 1000 + round(sec * 1000)


def stamp(sec, fmt="%H:%M:%S"):
    return (START + timedelta(seconds=sec)).strftime(fmt)


def header(sec=0, lift=1):
    date = stamp(sec, "%Y-%m-%d %H:%M:%S")
    return f"===== capture started {date}  lift={lift}  port=TEST =====\n".encode()


def beacon(sec, lift=1):
    return f"--- FW TEST LIFT={lift} {stamp(sec)} ---\n".encode()


def row(sec, ms=0):
    return f"{stamp(sec)}.{ms:03d}      123456  FFFFFFFFFFFFF  -\n".encode()


def reading(utc, age, freshness="VALID"):
    return {"st_freshness": freshness, "last_valid_st_at": f"2026-12-21T{utc}Z",
            "last_valid_st_age_s": age}


NORMAL = header() + beacon(0) + row(5)
AT_FIVE = reading("03:00:05.000", 5)
AT_EIGHT = reading("03:00:08.000", 2)


class Continuity(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="r3_")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "capture_lift_1.log"
        self.state = st_age.LogState(self.path, 1, TZ)

    def write(self, data, sec, mode="wb"):
        with self.path.open(mode) as out:
            out.write(data)
        ts = sampled(sec) / 1000
        os.utime(self.path, (ts, ts))

    def check(self, sec, expected):
        while not self.state.refresh(256 << 10):
            pass
        for name, state in (("warm", self.state), ("cold", st_age.parse(self.path, 1, TZ))):
            with self.subTest(reader=name, sample=sec):
                actual, why = state.answer(sampled(sec))
                self.assertEqual(actual, expected, why)

    def test_backward_beacon_does_not_revive_stale_row(self):
        self.write(NORMAL + beacon(125), 125)
        self.check(125, reading("03:00:05.000", 120, "STALE"))
        self.write(beacon(10), 10, "ab")
        self.check(10, UNKNOWN)
        self.write(beacon(15), 15, "ab")
        self.check(16, UNKNOWN)
        self.write(row(17), 17, "ab")
        self.check(18, reading("03:00:17.000", 1))

    def test_rollback_across_midnight_and_recovery(self):
        midnight = 14 * 3600
        self.write(header(midnight - 120) + beacon(midnight - 120) +
                   row(midnight - 100) + beacon(midnight + 3), midnight + 3)
        self.check(midnight + 3, reading("16:58:20.000", 103, "STALE"))
        self.write(beacon(midnight - 20), midnight - 20, "ab")
        self.check(midnight - 20, UNKNOWN)
        self.write(row(midnight - 10) + beacon(midnight + 1), midnight + 1, "ab")
        self.check(midnight + 2, reading("16:59:50.000", 12))

    def test_marker_precision_does_not_imply_rollback(self):
        self.write(header() + beacon(0) + row(5, 900) + beacon(5), 5.9)
        self.check(10, reading("03:00:05.900", 4.1))

    def test_rollback_at_stop_marker_even_if_mtime_still_matches(self):
        self.write(NORMAL + beacon(125) + b"===== capture stopped 2026-12-21 10:00:10, 1 row =====\n", 125)
        self.check(10, UNKNOWN)

    def test_touch_does_not_redate_row(self):
        self.write(NORMAL, 5)
        self.check(86410, reading("03:00:05.000", 86405, "STALE"))
        self.write(b"", 86410, "ab")
        self.check(86410, UNKNOWN)

    def test_viewer_rollback_in_quiet_log_and_unread_tail(self):
        tr = st_age.Tracker(self.path.parent, lifts=(1,), tz=TZ, background=False)
        self.write(NORMAL, 5)
        self.assertEqual(tr.for_lift(1, sampled(125))[0], reading("03:00:05.000", 120, "STALE"))
        self.write(row(6), 6, "ab")  # the worker has not read this pre-rollback ST yet
        tr.clock_rollback()
        self.assertEqual(tr.for_lift(1, sampled(10))[0], UNKNOWN)
        self.write(beacon(7), 7, "ab")
        self.assertEqual(tr.for_lift(1, sampled(10))[0], UNKNOWN)
        self.write(row(8), 8, "ab")
        self.assertEqual(tr.for_lift(1, sampled(10))[0], AT_EIGHT)

    def test_post_rollback_truncation_recovers_on_new_st(self):
        tr = st_age.Tracker(self.path.parent, lifts=(1,), tz=TZ, background=False)
        self.write(NORMAL + beacon(125) * 100, 125)
        self.assertEqual(tr.for_lift(1, sampled(125))[0], reading("03:00:05.000", 120, "STALE"))
        tr.clock_rollback()
        self.write(header(7) + beacon(7), 7)
        self.assertEqual(tr.for_lift(1, sampled(10))[0], UNKNOWN)
        self.write(row(8), 8, "ab")
        self.assertEqual(tr.for_lift(1, sampled(10))[0], AT_EIGHT)

    def test_post_rollback_replacement_cannot_revive_old_st(self):
        tr = st_age.Tracker(self.path.parent, lifts=(1,), tz=TZ, background=False)
        self.write(NORMAL, 5)
        self.assertEqual(tr.for_lift(1, sampled(125))[0], reading("03:00:05.000", 120, "STALE"))
        tr.clock_rollback()
        copy = self.path.with_suffix(".new")
        copy.write_bytes(NORMAL)
        copy.replace(self.path)
        self.write(b"", 5, "ab")
        self.assertEqual(tr.for_lift(1, sampled(10))[0], UNKNOWN)
        self.write(row(8), 8, "ab")
        self.assertEqual(tr.for_lift(1, sampled(10))[0], AT_EIGHT)

    def test_conflicting_identity_cannot_validate_earlier_confirmed_row(self):
        for conflict in (beacon(8, 2), b"--- wrong board on TEST 10:00:08 ---\n"):
            with self.subTest(conflict=conflict):
                self.write(NORMAL + beacon(6), 6)
                self.check(7, reading("03:00:05.000", 2))
                self.write(conflict, 8, "ab")
                self.check(10, UNKNOWN)
                self.write(beacon(11), 11, "ab")
                self.check(12, UNKNOWN)
                self.check(95, reading("03:00:05.000", 90, "STALE"))
                self.write(row(96), 96, "ab")
                self.check(97, reading("03:01:36.000", 1))

    def test_initial_scan_signals_after_all_lifts_and_without_a_worker(self):
        self.write(NORMAL, 5)
        sync = st_age.Tracker(self.path.parent, lifts=(1,), tz=TZ, background=False)
        self.assertTrue(sync.initial_scan.is_set())
        for lift in (2, 3, 5):
            path = self.path.with_name(f"capture_lift_{lift}.log")
            path.write_bytes(header(lift=lift) + beacon(0, lift) * 80 + row(5))
            os.utime(path, (sampled(5) / 1000,) * 2)
        tr = st_age.Tracker(self.path.parent, tz=TZ, background=True, step_bytes=512, period_s=30)
        self.assertTrue(tr.initial_scan.wait(3))
        for state in tr.states.values():
            self.assertEqual(state.answer(sampled(10))[0], AT_FIVE)

    def test_unread_bytes_never_prove_an_answer(self):
        self.write(NORMAL, 5)
        self.check(10, AT_FIVE)
        self.write(header(8) + beacon(8), 8, "ab")
        self.assertEqual(self.state.answer(sampled(10))[0], UNKNOWN)

    def check_worker(self, data, expected):
        self.write(NORMAL, 5)
        tr = st_age.Tracker(self.path.parent, lifts=(1,), tz=TZ, background=True,
                            step_bytes=256 << 10, period_s=30)
        deadline = time.monotonic() + 3
        while not tr.full_reads and time.monotonic() < deadline:
            time.sleep(0.01)
        with tr.hold():
            self.assertEqual(tr.for_lift(1, sampled(10))[0], AT_FIVE)
            self.write(data, 8, "ab")
            self.assertEqual(tr.for_lift(1, sampled(10))[0], expected)
            self.assertEqual(st_age.parse(self.path, 1, TZ).answer(sampled(10))[0], expected)

    def test_held_worker_new_session(self):
        self.check_worker(header(8) + beacon(8), UNKNOWN)

    def test_held_worker_wrong_beacon(self):
        self.check_worker(beacon(8, 2), UNKNOWN)

    def test_held_worker_new_st(self):
        self.check_worker(row(8), AT_EIGHT)

    def test_partial_initial_header(self):
        self.write(NORMAL[:45], 0)
        self.check(0, UNKNOWN)
        self.write(NORMAL[45:], 5, "ab")
        self.check(10, AT_FIVE)

    def test_partial_appended_header(self):
        self.write(NORMAL, 5)
        self.check(10, AT_FIVE)
        self.write(header(7)[:45], 7, "ab")
        self.check(10, UNKNOWN)
        self.write(header(7)[45:] + beacon(7) + row(8), 8, "ab")
        self.check(10, AT_EIGHT)

    def test_damaged_session_marker_discards_prior_st(self):
        for newline in (b"\n", b"\r\n"):
            with self.subTest(newline=newline):
                self.write(NORMAL, 5)
                self.check(10, AT_FIVE)
                self.write(b"===== capture started" + newline + beacon(8), 8, "ab")
                self.check(10, UNKNOWN)

    def test_header_rewrite_preserves_size_mtime_and_last_4k(self):
        prefix = b"earlier session\n"
        tail = beacon(0) * 200 + row(5)
        self.assertGreater(len(tail), 4096)
        self.write(prefix + header() + tail, 5)
        self.check(10, AT_FIVE)
        self.write(prefix + header(lift=2) + tail, 5)
        self.check(10, UNKNOWN)
        self.write(prefix + header() + tail, 5)
        self.check(10, AT_FIVE)
        self.write(prefix[:-1] + b" " + header() + tail, 5)
        self.check(10, UNKNOWN)
        self.write(prefix + header() + tail, 5)
        self.check(10, AT_FIVE)

    def test_truncate_replace_and_switch(self):
        self.write(NORMAL, 5)
        self.check(10, AT_FIVE)
        self.write(row(8), 8)
        self.check(10, UNKNOWN)
        other = self.path.with_suffix(".new")
        other.write_bytes(NORMAL)
        other.replace(self.path)
        self.write(b"", 5, "ab")
        self.check(10, AT_FIVE)
        self.write(header(7) + beacon(7), 7, "ab")
        self.check(10, UNKNOWN)
        self.write(row(8), 8, "ab")
        self.check(10, AT_EIGHT)

    def test_growth_beyond_real_header_budget(self):
        self.write(NORMAL, 5)
        self.check(10, AT_FIVE)
        # At exactly 64 MiB the full header is in scope. One byte more excludes it.
        size = 64 << 20
        chunk = (b"#" * 1023 + b"\n") * 1024
        with self.path.open("ab") as out:
            for _ in range(63):
                out.write(chunk)
            out.write(chunk[len(NORMAL):])
        self.assertEqual(self.path.stat().st_size, size)
        self.write(b"", 5, "ab")
        self.check(10, AT_FIVE)
        self.write(b"\n", 5, "ab")
        self.check(10, UNKNOWN)
        reads = self.state.full_reads
        for _ in range(3):
            self.write(beacon(6), 6, "ab")
            self.state.refresh(256 << 10)
            self.assertEqual(self.state.answer(sampled(10))[0], UNKNOWN)
            self.assertEqual(self.state.full_reads, reads, "do not search 64 MiB per append")
        self.write(header(7) + beacon(7) + row(8), 8, "ab")
        self.check(10, AT_EIGHT)


if __name__ == "__main__":
    unittest.main(verbosity=2)
