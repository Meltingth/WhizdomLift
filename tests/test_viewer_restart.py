"""Two isolated Viewer processes, one synthetic log and a simulated wall clock."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
START = datetime(2026, 12, 21, 10, tzinfo=timezone(timedelta(hours=7))).timestamp()
HEADER = "===== capture started 2026-12-21 10:00:00  lift=1  port=TEST =====\n"
BEACON = "--- FW TEST LIFT=1 10:00:%02d ---\n"
LOW = "10:00:05.000        5000  FFFFFFF7F7FFF  D17,D25\n"
HIGH = "10:00:08.000        8000  FFFFFFD7F7FFF  D17,D25,D27\n"
NEW = "10:00:18.000       18000  FFFFFFD7F7FFF  D17,D25,D27\n"
UNKNOWN = ["UNKNOWN", None, None]
RECOVERED = ["VALID", 2, "2026-12-21T03:00:18.000Z"]


def child(mode, scenario):
    root = Path(os.environ["LIFT_VIEW_ROOT"]).resolve()
    assert root.name.startswith("viewer_restart_") and root == Path.cwd()
    path = root / "capture_lift_1.log"

    def write(text, sec, how="ab"):
        dest = path.with_suffix(".replacement") if how == "replace" else path
        with dest.open("xb" if how == "replace" else how) as fp:
            fp.write(text.encode("ascii"))
        os.utime(dest, (START + sec,) * 2)
        if dest != path:
            dest.replace(path)

    data = HEADER + BEACON % 0 + LOW
    if scenario == "pair":
        data += HIGH
    if mode == "first":
        write(data, 8 if scenario == "pair" else 5, "xb")
    initial = hashlib.sha256(path.read_bytes()).hexdigest()
    sys.path.insert(0, str(REPO / "viewer"))
    import lift_view as lv
    assert Path(lv.__file__).resolve() == REPO / "viewer/lift_view.py"
    assert Path(lv.ln.__file__).resolve() == REPO / "lift_now.py"
    assert Path(lv.st_age.__file__).resolve() == REPO / "viewer/st_age.py"
    assert lv._st.initial_scan.wait(4)
    result = []
    with lv.ThreadingHTTPServer(("127.0.0.1", 0), lv.Handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def sample(sec, tick):
            lv.wall, lv.mono = lambda: START + sec, lambda: tick
            with op.open(f"http://127.0.0.1:{srv.server_port}/api/now", timeout=4.55) as response:
                r = json.load(response)["lifts"][0]
            result.append([r[k] for k in ("st_freshness", "last_valid_st_age_s", "last_valid_st_at")])

        try:
            if mode == "first":
                sample(125, 0)
                sample(10, 1)
                if scenario == "beacon":
                    write(BEACON % 11, 11)
                if scenario == "partial":
                    write(HIGH.rstrip(), 10)
                sample(12, 3)
            else:
                # The first HTTP response must be safe even if a diagnostic
                # report was already read in the same interpreter.
                lv.wall, lv.mono = lambda: START + 13, lambda: 4
                lv.current()
                sample(13, 4)
                if scenario == "replace":
                    write(data + HIGH, 8, "replace")
                elif scenario == "truncate":
                    write(HEADER + BEACON % 0, 0, "wb")
                elif scenario == "rewrite":
                    write(data.replace("TEST", "MOCK") + HIGH, 8, "wb")
                elif scenario == "partial":
                    write("\n", 14)
                sample(15, 6)
                write(BEACON % 16, 16)
                sample(17, 8)
                write(NEW, 18)
                sample(20, 11)
                # A previously valid append must lose its authority on rotation.
                write(data + NEW, 18, "replace")
                sample(21, 12)
                write(NEW.replace("18.000", "22.000").replace("18000", "22000"), 22)
                sample(23, 14)
        finally:
            srv.shutdown()
            thread.join()
    print(json.dumps(dict(pid=os.getpid(), start=initial,
                          end=hashlib.sha256(path.read_bytes()).hexdigest(), results=result)))


class Restart(unittest.TestCase):
    def run_pair(self, scenario):
        with tempfile.TemporaryDirectory(prefix="viewer_restart_") as folder:
            def run(mode):
                proc = subprocess.run([sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()),
                                       mode, scenario], cwd=folder, capture_output=True, text=True,
                                      env=dict(os.environ, LIFT_VIEW_ROOT=folder, LIFT_VIEW_CODE=str(REPO)),
                                      timeout=15)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return json.loads(proc.stdout.splitlines()[-1])

            a = run("first")
            b = run("second")
            print(scenario, a, b, flush=True)
            self.assertEqual(a["end"], b["start"])
            sec = 8 if scenario == "pair" else 5
            self.assertEqual(a["results"], [["STALE", 125 - sec, f"2026-12-21T03:00:0{sec}.000Z"],
                                            UNKNOWN, UNKNOWN])
            self.assertEqual(b["results"], [UNKNOWN, UNKNOWN, UNKNOWN, RECOVERED, UNKNOWN,
                                            ["VALID", 1, "2026-12-21T03:00:22.000Z"]])

    def test_beacon_only(self):
        self.run_pair("beacon")

    def test_no_marker(self):
        self.run_pair("quiet")

    def test_two_preexisting_rows(self):
        self.run_pair("pair")

    def test_replacement(self):
        self.run_pair("replace")

    def test_truncation(self):
        self.run_pair("truncate")

    def test_rewrite(self):
        self.run_pair("rewrite")

    def test_unfinished_before_boot(self):
        self.run_pair("partial")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("first", "second"):
        child(*sys.argv[1:])
    else:
        unittest.main(verbosity=2)
