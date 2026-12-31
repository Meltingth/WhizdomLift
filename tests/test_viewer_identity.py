"""HTTP regressions for incomplete rows and ambiguous board identity, synthetic logs only."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
LIFTS = (1, 2, 3, 5)
BASE = datetime.fromisoformat("2026-12-21T10:00:00+07:00").timestamp()
FRAGMENT = "10:00:03.000        3000  FFFFFFF7F7FFF  D17,D25"
TRIP = ("10:00:05.000        5000  FFFFFFDFF3FFF  D16,D17,D27\n"
        "10:00:06.000        6000  FFFFFFD7F3FFF  D16,D17,D25,D27\n"
        "10:00:08.000        8000  FFFFFFD7F7FFF  D17,D25,D27\n")
RECOVERY = "10:00:13.000       13000  FFFFFFF7F7FFF  D17,D25\n"
EMPTY = (None, None, False, "UNKNOWN", None, None, [])


def session(n, sec=0):
    return f"===== capture started 2026-12-21 10:00:{sec:02d}  lift={n}  port=TEST =====\n"


def beacon(token, sec=2):
    return f"--- FW TEST LIFT={token} 10:00:{sec:02d} ---\n"


def valid(sec=13, age=2):
    return (2, "1", True, "VALID", f"2026-12-21T03:00:{sec:02d}.000Z", age, [])


class Identity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="viewer_identity_")
        cls.root = Path(folder.name)
        cls.addClassCleanup(folder.cleanup)
        cls.addClassCleanup(os.chdir, os.getcwd())
        cls.enterClassContext(patch.dict(os.environ, LIFT_VIEW_ROOT=folder.name, LIFT_VIEW_CODE=str(REPO)))
        for n in LIFTS:
            cls.append(n, session(n), 0)
        sys.path.insert(0, str(REPO / "viewer"))
        import lift_view as lv
        cls.lv = lv
        if (Path(lv.__file__).resolve() != REPO / "viewer/lift_view.py" or
                Path(lv.st_age.__file__).resolve() != REPO / "viewer/st_age.py" or
                Path(lv.ln.__file__).resolve() != REPO / "lift_now.py" or not lv._st.initial_scan.wait(4)):
            raise RuntimeError("isolated Viewer startup failed")
        server = cls.enterClassContext(lv.ThreadingHTTPServer(("127.0.0.1", 0), lv.Handler))
        cls.port = server.server_port
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(server.shutdown)

    @classmethod
    def append(cls, n, text, sec):
        path = cls.root / f"capture_lift_{n}.log"
        with path.open("ab") as log:
            log.write(text.encode("ascii"))
        os.utime(path, (BASE + sec,) * 2)

    def check(self, sec, expected=EMPTY, exceptions=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=4.55)
        try:
            with patch.object(self.lv, "wall", return_value=BASE + sec), \
                    patch.object(self.lv, "mono", return_value=sec):
                conn.request("GET", "/api/now")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                rows = json.load(response)["lifts"]
        finally:
            conn.close()
        self.assertEqual(tuple(r["lift"] for r in rows), LIFTS)
        for r in rows:
            n = r["lift"]
            with self.subTest(second=sec, lift=n):
                actual = (r.get("code"), r.get("floor"), r["live"], r["st_freshness"],
                          r["last_valid_st_at"], r["last_valid_st_age_s"], [s["code"] for s in r.get("stops", [])])
                self.assertEqual(actual, (exceptions or {}).get(n, expected))
                self.assertFalse(r.get("running"))
                self.assertIsNone(r.get("direction"))

    def setUp(self):
        for n in LIFTS:
            self.append(n, session(n), 0)
        self.check(1)

    def recover(self):
        for n in LIFTS:
            self.append(n, beacon(n, 12) + RECOVERY, 13)
        self.check(15, valid())

    def test_non_numeric_suffix_at_start(self):
        for n, suffix in zip(LIFTS, ("-2", ".5", "/1", ":3")):
            self.append(n, beacon(f"{n}{suffix}") + TRIP, 8)
        self.check(10)
        self.recover()

    def test_ambiguous_token_revokes_existing_beacon(self):
        for n, token in zip(LIFTS, ("1-2", "2.5", "3/1", "5 LIFT=1")):
            self.append(n, beacon(n) + beacon(token, 4) + TRIP, 8)
        self.check(10)
        self.recover()

    def test_malformed_tokens_do_not_block_other_lifts(self):
        for n, token in zip(LIFTS, ("2", "2x", "3 LIFT=3", "5")):
            self.append(n, beacon(token) + TRIP, 8)
        self.check(10, exceptions={5: (10, "8", True, "VALID", "2026-12-21T03:00:08.000Z", 2, [10])})

    def test_joined_boundaries_revoke_prior_identity(self):
        markers = ("--- link lost 10:00:04: offline ---\n", beacon(1, 4), session(2, 4), beacon(3, 4))
        for n, marker in zip(LIFTS, markers):
            self.append(n, beacon(n) + FRAGMENT + marker + TRIP, 8)
        self.check(10)
        for n in LIFTS:
            self.append(n, beacon(n, 12) + RECOVERY, 13)
        self.check(15, valid(), {3: EMPTY})
        self.append(3, session(3, 16) + beacon(3, 17) +
                    RECOVERY.replace("13.000", "18.000").replace("13000", "18000"), 18)
        self.check(20, valid(age=7), {3: valid(18)})

    def test_only_a_standalone_field_can_confirm_identity(self):
        for n, body in zip(LIFTS, ("A-LIFT=1", "LIFT=02", "LIFT=3 + 1", "LIFT=5 LIFT=5")):
            self.append(n, beacon(n) + f"--- FW TEST {body} 10:00:04 ---\n" + TRIP, 8)
        self.check(10)
        self.recover()

    def test_fragment_cannot_prove_even_its_own_lift(self):
        for n in LIFTS:
            self.append(n, beacon(n) + FRAGMENT + "\n", 3)
        self.check(5, valid(3))
        for n in LIFTS:
            self.append(n, FRAGMENT + beacon(n, 4).rstrip("\n"), 4)
        self.check(6)
        for n in LIFTS:
            self.append(n, "\n" + TRIP, 8)
        self.check(10)
        self.recover()

    def wait_for_reader(self):
        # A 257 KiB append is larger than the HTTP catch-up limit. Wait for
        # the real reader before testing recovery in a subsequent append.
        limit = time.monotonic() + 4
        while time.monotonic() < limit:
            with self.lv._st.lock:
                if all(state.caught_up() for state in self.lv._st.states.values()):
                    return
            time.sleep(0.02)
        self.fail("synthetic reader did not catch up")

    def test_joined_header_before_recent_window(self):
        # Only a clean new header can start a session, even if the torn
        # header is now outside the foreground position reader's window.
        padding = ("#" * 1023 + "\n") * 257
        for n in LIFTS:
            self.append(n, beacon(n) + FRAGMENT + session(n, 4) + padding + beacon(n, 5) + TRIP, 8)
        self.wait_for_reader()
        self.check(10)
        for n in LIFTS:
            self.append(n, session(n, 11), 11)
        self.recover()

    def test_replay_and_deep_history_exclude_unproved_stops(self):
        bad = (beacon("1-2"), beacon("2.5"), beacon("3/1"), FRAGMENT + beacon(5, 4))
        for n, event in zip(LIFTS, bad):
            self.append(n, beacon(n) + event + TRIP, 8)
        self.check(10)
        for n in LIFTS:
            path = self.root / f"capture_lift_{n}.log"
            raw = self.lv.st_age.parse(path, n, datetime.now().astimezone().tzinfo)
            self.assertEqual(raw.answer(int(BASE + 10) * 1000)[0], self.lv.st_age.UNKNOWN)
            self.append(n, ("#" * 1023 + "\n") * 257, 9)
        self.wait_for_reader()
        self.recover()
        for n in LIFTS:
            report, _ = self.lv.position(n, datetime.fromtimestamp(BASE + 15), history=True)
            self.assertEqual((report["code"], report["live"], report["stops"]), (2, True, []))

    def test_backward_header_scan_on_chunk_boundary(self):
        reader = self.lv.st_age
        prefix = session(1).encode()
        next_header = session(1, 4).encode()
        for shift in (0, 1, len(reader.HEADER_BYTES) - 1):
            suffix = next_header.ljust(reader.CHUNK + shift, b"#")
            for gap in (b"\n", b"X"):
                with self.subTest(shift=shift, gap=gap):
                    blob = prefix + gap + suffix
                    result = reader._scan_header(io.BytesIO(blob), len(blob), reader.READ_BUDGET)
                    expected = (len(prefix) + 1, next_header) if gap == b"\n" else (None, None)
                    self.assertEqual(result, expected)

    def test_torn_header_split_across_appends(self):
        for n in LIFTS:
            self.append(n, beacon(n) + FRAGMENT + session(n, 4)[:12], 4)
        self.check(5)
        for n in LIFTS:
            self.append(n, session(n, 4)[12:] + beacon(n, 5) + TRIP, 8)
        self.check(10)
        for n in LIFTS:
            self.append(n, session(n, 11), 11)
        self.recover()

    def test_missing_header_cannot_be_carried_to_a_new_revision(self):
        # The file may have been rewritten, even if the tail still matches
        # and the new version looks like a small append.
        key = "rewritten"
        self.addCleanup(self.lv._headers.pop, key, None)
        path = self.root / "rewritten.log"
        header = session(1).encode()
        tail = b"#" * self.lv.st_age.TAIL + b"\n"
        path.write_bytes(b"?" * len(header) + tail)
        with path.open("rb") as reader:
            self.assertEqual(self.lv.revision(reader, key)[1], (None, None))
        path.write_bytes(header + tail + beacon(1).encode())
        with path.open("rb") as reader:
            self.assertEqual(self.lv.revision(reader, key)[1], (0, header))

    def test_header_arrives_after_size_sample(self):
        # A background revision can sample an empty file just before the
        # writer appends a session. Its cached tail must end at that sample.
        path = self.root / "growing.log"
        path.write_bytes(b"")
        header = session(1).encode()
        key = "growing"
        self.addCleanup(self.lv._headers.pop, key, None)
        with path.open("rb") as reader:
            empty = os.fstat(reader.fileno())
            with path.open("ab") as writer:
                writer.write(header)
            with patch.object(self.lv, "os", wraps=os) as fake_os:
                fake_os.fstat.return_value = empty
                self.assertEqual(self.lv.revision(reader, key)[1], (None, None))
        with path.open("rb") as reader:
            self.assertEqual(self.lv.revision(reader, key)[1], (0, header))

    def test_ordinary_partial_row_recovers_on_line_feed(self):
        for n in LIFTS:
            self.append(n, beacon(n) + FRAGMENT, 3)
        self.check(4)
        for n in LIFTS:
            self.append(n, "\n", 5)
        self.check(5, valid(3))


if __name__ == "__main__":
    unittest.main(verbosity=2)
