"""Viewer input boundaries with synthetic capture rows and no sockets."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
ICT = timezone(timedelta(hours=7))
START = datetime(2026, 1, 1, 10, tzinfo=ICT)
CARS = (1, 2, 3, 5)


def row(second, code):
    pins = [17] + [24 + i for i in range(6) if code & (1 << i)]
    mask = (1 << 52) - 1 - sum(1 << (p - 2) for p in pins)
    stamp = (START + timedelta(seconds=second)).strftime("%H:%M:%S")
    return f"{stamp}.000  {100000 + 1000 * second:10d}  {mask:013X}  " + ",".join(f"D{p}" for p in pins) + "\n"


def head(car):
    return f"===== capture started 2026-01-01 10:00:00  lift={car}  port=TEST =====\n"


def beacon(car):
    return f"--- FW TEST LIFT={car} 10:00:01 ---\n"


class ReportInputs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        cls.addClassCleanup(os.chdir, os.getcwd())
        cls.folder = Path(root.name)
        settings = patch.dict(os.environ, LIFT_VIEW_CODE=str(REPO), LIFT_VIEW_ROOT=root.name)
        settings.start()
        cls.addClassCleanup(settings.stop)
        spec = importlib.util.spec_from_file_location("fixture_viewer", REPO / "viewer/lift_view.py")
        cls.v = importlib.util.module_from_spec(spec)
        # The tests advance the tracker themselves. Do not leave a worker
        # running on a temporary directory or alter another suite's module.
        with patch.object(sys, "path", sys.path[:]), patch.object(threading.Thread, "start"):
            spec.loader.exec_module(cls.v)
        if Path(cls.v.ln.__file__).resolve() != REPO / "lift_now.py":
            raise RuntimeError("expected the checkout's decoder")

    def setUp(self):
        v = self.v
        self.paths = {n: self.folder / f"capture_lift_{n}.log" for n in CARS}
        os.chdir(self.folder)
        self.assertEqual(list(CARS), v.LIFTS)
        v._clock.update(wall=None, mono=None)
        v._cache["t"] = None
        v._per_lift.clear()
        v._headers.clear()
        v._history.clear()
        v._st_why.clear()
        for n in CARS:
            self.write(n, head(n) + ("#" * 1023 + "\n") * 260 + beacon(n), 1, "wb")
        v._st = v.st_age.Tracker(self.folder, lifts=CARS, tz=ICT, background=False)
        self.calls = []
        for n in CARS:
            self.write(n, row(5, 2), 5)
        hook = patch.object(v._history, "request")
        hook.start()
        self.addCleanup(hook.stop)

    def write(self, n, text, second, mode="ab"):
        with self.paths[n].open(mode) as stream:
            stream.write(text.encode("ascii"))
        stamp = START.timestamp() + second
        os.utime(self.paths[n], (stamp, stamp))

    def read(self, second=10, *, send=False, short=False):
        with patch.object(self.v, "wall", return_value=START.timestamp() + second), \
                patch.object(self.v, "mono", return_value=second):
            if send:
                sent = []

                def transmit(body, content_type):
                    sent.append(json.loads(body))
                    return len(body) - int(short)

                handler = object.__new__(self.v.Handler)
                handler.path = "/api/now"
                handler._send = transmit
                handler.do_GET()
                self.assertEqual(len(sent), 1)
                result = sent[0]
            else:
                result = json.loads(self.v.current(publish=True))
        self.assertEqual(result["st_sampled_at"], self.v.st_age.iso_utc(
            int((START.timestamp() + second) * 1000)))
        return {r["lift"]: r for r in result["lifts"]}

    def require_valid(self, r, code, age):
        self.assertEqual((r["st_freshness"], r.get("code"), r["last_valid_st_age_s"]),
                         ("VALID", code, age))
        self.assertTrue(r["hearing"] and r["live"])

    def require_unknown(self, r):
        self.assertEqual(r["st_freshness"], "UNKNOWN")
        self.assertIsNone(r["last_valid_st_at"])
        self.assertIsNone(r["last_valid_st_age_s"])

    def first_open(self, ahead):
        # The write completes between the initial clock check and the
        # first file open. All subsequent observations see the same bytes.
        v = self.v
        current = [10.849]
        opened = []
        version = v.version

        def discover(n):
            if not opened:
                self.assertEqual(n, 1)
                opened.append(n)
                stamp = "10:00:10.866" if ahead else "10:00:10.865"
                self.write(1, row(10, 8).replace("10:00:10.000", stamp), 10.865)
                current[0] = 10.865
            return version(n)

        base = round(START.timestamp() * 1000)
        with patch.object(v, "version", side_effect=discover), \
                patch.object(v, "clock_ms", side_effect=lambda: base + round(current[0] * 1000)), \
                patch.object(v, "mono", side_effect=lambda: current[0]):
            body = json.loads(v.current(publish=True))
        self.assertEqual(opened, [1])
        self.assertEqual(body["st_sampled_at"], v.st_age.iso_utc(base + 10865))
        for car in body["lifts"][1:]:
            self.require_valid(car, 2, 5.865)
        return body["lifts"][0]

    def test_completed_row_before_first_open_uses_one_verified_clock(self):
        car = self.first_open(False)
        self.assertEqual(car["st_freshness"], "VALID")
        self.assertEqual(car["last_valid_st_age_s"], 0)
        self.assertEqual(self.v._cache["t"], 10.849)
        for n in CARS:
            self.assertEqual(self.v._per_lift[n][1], 10.865)

    def test_row_one_millisecond_beyond_the_input_clock_is_rejected(self):
        car = self.first_open(True)
        self.require_unknown(car)
        self.assertFalse(car["live"])

    def during_analysis(self, do):
        analyse = self.v.ln.analyse

        def interpose(lines, n, *args, **kwargs):
            if not self.calls:
                do()
            self.calls.append(n)
            return analyse(lines, n, *args, **kwargs)

        with patch.object(self.v.ln, "analyse", side_effect=interpose):
            result = self.read()
        self.assertEqual(self.calls, list(CARS))
        return result

    def test_append_during_decoding_is_reserved_for_the_next_sample(self):
        def append():
            for n in CARS:
                self.write(n, row(11, 8), 11)

        first = self.during_analysis(append)
        second = self.read(12)
        for n in CARS:
            self.require_valid(first[n], 2, 5)
            self.require_valid(second[n], 8, 1)

    def test_beacon_during_decoding_does_not_advance_the_st_clock(self):
        first = self.during_analysis(lambda: self.write(5, "--- FW TEST LIFT=5 10:00:11 ---\n", 11))
        self.require_valid(first[5], 2, 5)
        second = self.read(12)
        self.require_valid(second[5], 2, 7)
        self.assertEqual(first[5]["last_valid_st_at"], second[5]["last_valid_st_at"])
        self.assertEqual(self.read(95)[5]["st_freshness"], "STALE")

    def test_wrong_board_after_snapshot_revokes_the_next_report(self):
        first = self.during_analysis(lambda: self.write(3, "--- FW TEST LIFT=2 10:00:11 ---\n", 11))
        self.require_valid(first[3], 2, 5)
        other = self.read(12)
        self.require_unknown(other[3])
        self.assertFalse(other[3]["live"])
        for n in (1, 2, 5):
            self.require_valid(other[n], 2, 7)

    def test_change_while_collecting_sources_is_rejected(self):
        original = self.v._st.for_lift

        def interpose(n, sample):
            if n == 3:
                self.write(3, row(9, 8), 9)
            return original(n, sample)

        with patch.object(self.v._st, "for_lift", side_effect=interpose):
            first = self.read()
        self.require_unknown(first[3])
        self.assertFalse(first[3]["live"])
        for n in (1, 2, 5):
            self.require_valid(first[n], 2, 5)
        self.require_valid(self.read(12)[3], 8, 3)

    def test_rotation_during_collection_rejects_old_identity_at_the_same_size(self):
        original = self.v._st.for_lift

        def rotate(n, sample):
            if n == 5:
                self.paths[1].replace(self.folder / "previous.log")
                self.write(1, head(1) + ("#" * 1023 + "\n") * 260 + beacon(1) + row(5, 2), 5, "wb")
            return original(n, sample)

        with patch.object(self.v._st, "for_lift", side_effect=rotate):
            first = self.read()
        self.require_unknown(first[1])
        self.assertFalse(first[1]["live"])
        for n in (2, 3, 5):
            self.require_valid(first[n], 2, 5)

    def test_clock_rollback_while_decoding_rejects_entire_sample(self):
        start = round(START.timestamp() * 1000)
        with patch.object(self.v, "clock_ms", side_effect=[start + 10000, start + 10000, start + 9999]):
            first = self.read()
        for n in CARS:
            self.require_unknown(first[n])
            self.assertNotIn(n, self.v._per_lift)
        self.assertIsNone(self.v._cache["t"])

    def test_clock_rollback_during_discovery_is_not_erased(self):
        start = round(START.timestamp() * 1000)
        with patch.object(self.v, "clock_ms", side_effect=[start + 10000, start + 9999, start + 10000]):
            first = self.read()
        for n in CARS:
            self.require_unknown(first[n])
        self.assertIsNone(self.v._cache["t"])

    def test_monotonic_rollback_to_request_start_discards_the_input(self):
        v = self.v
        start = round(START.timestamp() * 1000)
        with patch.object(v, "clock_ms", return_value=start + 10000), \
                patch.object(v, "mono", side_effect=[10, 10.1, 10, 10.2]):
            body = json.loads(v.current(publish=True))
        for car in body["lifts"]:
            self.require_unknown(car)
        self.assertIsNone(v._cache["t"])

    def test_future_st_is_not_hidden_by_an_older_one(self):
        self.write(1, row(11, 8), 11)
        first = self.read()
        self.require_unknown(first[1])
        self.assertFalse(first[1]["live"])
        self.require_valid(self.read(12)[1], 8, 1)

    def test_motion_input_is_bounded_and_used_once(self):
        v = self.v
        normal = v.read_window(1, v.TAIL_BYTES)
        data = v._FrozenTail(1, v.version(1), START + timedelta(seconds=10))
        self.assertLessEqual(len(data.getvalue()), v.TAIL_BYTES + 1)
        self.assertEqual(data.decode(1, v.TAIL_BYTES), normal)
        self.assertTrue(data.closed)
        with self.assertRaises(ValueError):
            data.decode(1, v.TAIL_BYTES)

    def test_session_inside_tail_uses_its_absolute_offset(self):
        self.write(3, head(3) + beacon(3) + row(6, 8), 6)
        v = self.v
        normal = v.read_window(3, v.TAIL_BYTES)
        self.assertTrue(normal[1])
        data = v._FrozenTail(3, v.version(3), START + timedelta(seconds=10))
        self.assertEqual(data.decode(3, v.TAIL_BYTES), normal)
        self.require_valid(self.read()[3], 8, 4)

    def test_decoder_failure_does_not_leave_a_cache_entry_or_redo_io(self):
        v = self.v
        original = v.st_age.position_lines
        count = []

        def fail(reader, size, lift, *args):
            count.append(lift)
            if lift == 2:
                raise OSError("synthetic failure")
            return original(reader, size, lift, *args)

        with patch.object(v.st_age, "position_lines", side_effect=fail):
            first = self.read()
        self.assertEqual(count, list(CARS))
        self.require_unknown(first[2])
        self.assertFalse(first[2]["live"])
        self.assertNotIn(2, v._per_lift)
        self.assertIsNone(v._cache["t"])
        self.require_valid(self.read(12)[2], 2, 7)

    def test_unchanged_large_data_and_startup_fence(self):
        v = self.v
        v._st = v.st_age.Tracker(self.folder, lifts=CARS, tz=ICT, background=False)
        initial = self.read()
        for n in CARS:
            self.require_unknown(initial[n])
            self.assertTrue(initial[n]["live"])
        self.write(2, row(11, 8), 11)
        after = self.read(12)
        self.require_valid(after[2], 8, 1)
        for n in (1, 3, 5):
            self.require_unknown(after[n])

    def prepare_small(self, startup=False):
        v = self.v
        v._cache["t"] = None
        v._headers.clear()
        v._per_lift.clear()
        for n in CARS:
            self.write(n, head(n) + beacon(n), 1, "wb")
            if startup:
                self.write(n, row(5, 2) + f"--- FW TEST LIFT={n} 10:01:33 ---\n", 93)
        v._st = v.st_age.Tracker(self.folder, lifts=CARS, tz=ICT, background=False)
        if not startup:
            for n in CARS:
                self.write(n, row(5, 2), 5)
            self.require_valid(self.read(6)[5], 2, 1)

    def race_at_st(self, second, append):
        original = self.v._st.for_lift
        writes = []

        def interpose(n, sample):
            result = original(n, sample)
            if n == 5 and not writes:
                writes.append(n)
                append()
            return result

        with patch.object(self.v._st, "for_lift", side_effect=interpose):
            result = self.read(second, send=True)
        self.assertEqual(writes, [5])
        return result

    def test_verified_small_append_is_dated_from_its_own_row(self):
        self.prepare_small()
        result = self.race_at_st(10, lambda: self.write(5, row(9, 8), 9))
        self.require_valid(result[5], 8, 1)
        self.assertIsNone(self.v._cache["t"])

    def test_a_write_after_inputs_close_is_not_added_to_the_shared_sample(self):
        self.prepare_small()
        confirm = self.v._confirmed
        observed = []

        def inject(n, *args):
            result = confirm(n, *args)
            if n == 2:
                observed.append(result)
                self.write(3, row(9, 8), 9)
            return result

        with patch.object(self.v, "_confirmed", side_effect=inject):
            report = self.race_at_st(10, lambda: self.write(2, row(9, 8), 9))
        self.assertEqual(observed, [True])
        self.require_valid(report[2], 8, 1)
        self.require_unknown(report[3])
        self.assertFalse(report[3]["live"])
        self.assertNotIn(3, self.v._per_lift)
        self.require_valid(self.read(12)[3], 8, 3)

    def test_small_log_rewritten_prefix_is_rejected(self):
        self.prepare_small()
        original = self.paths[5].read_text(encoding="ascii")
        changed = original.replace("TEST", "EDIT") + row(9, 8)
        result = self.race_at_st(10, lambda: self.write(5, changed, 9, "wb"))[5]
        self.require_unknown(result)
        self.assertFalse(result["live"])

    def test_small_log_incomplete_line_is_rejected(self):
        self.prepare_small()
        result = self.race_at_st(10, lambda: self.write(5, row(9, 8).rstrip(), 9))[5]
        self.require_unknown(result)
        self.assertFalse(result["live"])

    def cross_startup(self, short):
        self.prepare_small(startup=True)
        prior = self.read(94, send=True, short=short)
        self.require_unknown(prior[5])
        self.assertTrue(prior[5]["live"])
        self.assertEqual(self.v._cache["sent"], not short)
        # A change on a different car bypasses the two-second body cache.
        self.write(1, row(94, 8), 94)
        result = self.race_at_st(95, lambda: self.write(5, "--- FW TEST LIFT=5 10:01:35 ---\n", 95))[5]
        self.require_unknown(result)
        self.assertIsNone(self.v._cache["t"])
        return result

    def test_beacon_can_only_confirm_contact_when_a_pre_start_row_turns_stale(self):
        result = self.cross_startup(short=False)
        self.assertTrue(result["live"] and result["hearing"])
        independent = self.read(96)[5]
        self.assertEqual((independent["st_freshness"], independent["last_valid_st_age_s"]), ("STALE", 91))

    def test_short_send_cannot_authorize_a_beacon_only_append(self):
        self.assertFalse(self.cross_startup(short=True)["live"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
