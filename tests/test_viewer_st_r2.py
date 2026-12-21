"""Round-2 findings from the Dell review of feat/viewer-st-age @194c3bb - simulated data only.

Runs against the code in viewer/ next to this file, or against another copy given by
VIEWER_DIR (the "before" run points it at 194c3bb). Never reads a real capture log,
never opens a serial port; the HTTP checks serve simulated logs on an ephemeral
127.0.0.1 port of a child process and close it.

    python tests/test_viewer_st_r2.py            # after
    VIEWER_DIR=<copy of 194c3bb>/viewer python tests/test_viewer_st_r2.py   # before
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWER = os.environ.get("VIEWER_DIR", os.path.join(REPO, "viewer"))
sys.path[0:0] = [VIEWER, REPO]
import st_age  # noqa: E402

TZ = timezone(timedelta(hours=7))
fails = 0
NEW_API = hasattr(st_age, "LogState")


def ok(cond, name, detail=""):
    global fails
    fails += 0 if cond else 1
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name, "" if cond else "   " + str(detail)))


def L(y, mo, d, h, mi, s, ms=0):
    return datetime(y, mo, d, h, mi, s, ms * 1000)


def to_ms(local):
    return int(round(local.replace(tzinfo=TZ).astimezone(timezone.utc).timestamp() * 1000))


def mask_for(closed):
    m = (1 << 52) - 1
    for p in closed:
        m &= ~(1 << (p - 2))
    return "%013X" % m


def row(at, code=2, running=False):
    pos = {24: 1, 25: 2, 26: 4, 27: 8, 28: 16, 29: 32}
    closed = sorted({p for p, w in pos.items() if code & w} | {17} | ({16} if running else set()))
    return "%s  %10s  %s  %s" % (at.strftime("%H:%M:%S.") + "%03d" % (at.microsecond // 1000), 123456,
                                 mask_for(closed), ",".join("D%d" % p for p in closed))


def beacon(at, lift):
    return "--- FW IODebug 1.2.2 2026-08-31 LIFT=%s %s ---" % (lift, at.strftime("%H:%M:%S"))


def header(at, lift):
    return "===== capture started %s  lift=%s  port=COM7 =====" % (at.strftime("%Y-%m-%d %H:%M:%S"), lift)


def path_of(root, lift):
    return os.path.join(root, "capture_lift_%d.log" % lift)


def write(root, lift, lines, mtime):
    p = path_of(root, lift)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    touch(p, mtime)
    return p


def append(p, lines, mtime):
    with open(p, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    touch(p, mtime)


def touch(p, mtime):
    ts = mtime.replace(tzinfo=TZ).timestamp()
    os.utime(p, (ts, ts))


def fresh(root, lift, sample):
    return st_age.fields(st_age.parse(path_of(root, lift), lift, TZ), to_ms(sample))[0]


def tracker(root):
    if NEW_API:
        return st_age.Tracker(root, tz=TZ, background=False)
    return st_age.Tracker(root, TZ)


def via(tr, lift, sample):
    return tr.for_lift(lift, to_ms(sample))[0]


def not_valid(f):
    return f["st_freshness"] != "VALID"


def unknown_or_stale_old(f, old_iso):
    """Not VALID; if it has a time, it is the old row's time."""
    return f["st_freshness"] == "UNKNOWN" and f["last_valid_st_at"] is None and f["last_valid_st_age_s"] is None or \
        (f["st_freshness"] == "STALE" and f["last_valid_st_at"] == old_iso)


print("code under test:", VIEWER, "(new API)" if NEW_API else "(194c3bb API)")

# --- 1. an old ST must not become new across a day ------------------------------------
root = tempfile.mkdtemp(prefix="r2_1_")
H = L(2026, 12, 20, 10, 0, 0)
R = L(2026, 12, 20, 10, 0, 5)
E = L(2026, 12, 21, 10, 0, 10)
old_iso = st_age.iso_utc(to_ms(R))
p = write(root, 1, [header(H, 1), beacon(H, 1), row(R)], R)
f = fresh(root, 1, E)
ok(f == {"last_valid_st_at": old_iso, "last_valid_st_age_s": 86405.0, "st_freshness": "STALE"},
   "1a: mtime at the row, evaluated a day later: STALE 86405", f)
tr = tracker(root)
f_run = via(tr, 1, E)
touch(p, E)                                                     # only the mtime moves to the evaluation time
f_after_touch_run = via(tr, 1, E)
f_after_touch_new = via(tracker(root), 1, E)
f_after_touch_fresh = fresh(root, 1, E)
for name, g in (("running Tracker", f_after_touch_run), ("new Tracker", f_after_touch_new), ("fresh parse", f_after_touch_fresh)):
    ok(not_valid(g) and unknown_or_stale_old(g, old_iso),
       "1a: mtime moved to the evaluation time, content unchanged -> never VALID (%s)" % name, g)
root = tempfile.mkdtemp(prefix="r2_1b_")
p = write(root, 1, [header(H, 1), beacon(H, 1), row(R)], R)
tr = tracker(root)
via(tr, 1, E)
append(p, [beacon(L(2026, 12, 21, 10, 0, 10), 1)], L(2026, 12, 21, 10, 0, 10))   # only a beacon, next day
for name, g in (("running Tracker", via(tr, 1, E)), ("new Tracker", via(tracker(root), 1, E)), ("fresh parse", fresh(root, 1, E))):
    ok(not_valid(g) and unknown_or_stale_old(g, old_iso),
       "1b: a beacon the next day, no new ST -> never VALID 5 (%s)" % name, g)

# --- 1c. a small clock step back across midnight must not shift the date -----------------
root = tempfile.mkdtemp(prefix="r2_1c_")
H2 = L(2026, 12, 20, 23, 50, 0)
lines = [header(H2, 1), beacon(H2, 1), row(L(2026, 12, 21, 0, 0, 2)),
         beacon(L(2026, 12, 20, 23, 59, 58), 1),               # NTP sets the clock back 4 s across midnight
         row(L(2026, 12, 20, 23, 59, 59)), row(L(2026, 12, 21, 0, 0, 30))]
write(root, 1, lines, L(2026, 12, 21, 0, 0, 30))
f = fresh(root, 1, L(2026, 12, 21, 0, 0, 40))
ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 0, 0, 30))) and f["st_freshness"] == "VALID",
   "1c: a 4 s clock step back across midnight: the dates stay right, the newest row is VALID 10 s", f)

# --- 2. the cache must give what a fresh reader gives -------------------------------------
root = tempfile.mkdtemp(prefix="r2_2_")
T0 = L(2026, 12, 21, 10, 0, 0)
p = write(root, 1, [header(T0, 1), beacon(T0, 1), row(L(2026, 12, 21, 10, 0, 5)), beacon(L(2026, 12, 21, 10, 0, 50), 1)],
          L(2026, 12, 21, 10, 0, 50))
S = L(2026, 12, 21, 10, 0, 55)
tr = tracker(root)
via(tr, 1, S)
append(p, [beacon(L(2026, 12, 21, 10, 0, 10), 1)], L(2026, 12, 21, 10, 0, 51))       # a beacon whose time went back
g_run, g_new, g_fresh = via(tr, 1, S), via(tracker(root), 1, S), fresh(root, 1, S)
ok(g_run == g_new == g_fresh, "2: after a backwards beacon, the running Tracker = a new Tracker = a fresh parse",
   (g_run, g_new, g_fresh))
root = tempfile.mkdtemp(prefix="r2_2b_")
p = write(root, 1, [header(T0, 1), beacon(T0, 1), row(L(2026, 12, 21, 10, 0, 5))], L(2026, 12, 21, 10, 0, 5))
tr = tracker(root)
via(tr, 1, S)
append(p, [beacon(L(2026, 12, 21, 23, 0, 0), 1)], L(2026, 12, 21, 23, 0, 1))          # 13 h of silence, then a beacon
S2 = L(2026, 12, 21, 23, 0, 5)
g_run, g_new, g_fresh = via(tr, 1, S2), via(tracker(root), 1, S2), fresh(root, 1, S2)
ok(g_run == g_new == g_fresh, "2: after a long silence, running = new = fresh", (g_run, g_new, g_fresh))
append(p, [header(L(2026, 12, 21, 23, 1, 0), 1), beacon(L(2026, 12, 21, 23, 1, 0), 1)], L(2026, 12, 21, 23, 1, 1))
S3 = L(2026, 12, 21, 23, 1, 5)
g_run, g_new, g_fresh = via(tr, 1, S3), via(tracker(root), 1, S3), fresh(root, 1, S3)
ok(g_run == g_new == g_fresh and g_run["st_freshness"] == "UNKNOWN",
   "2: after a new session with no row yet, running = new = fresh = UNKNOWN", (g_run, g_new, g_fresh))

# --- 3. a header for another lift, near or far ----------------------------------------------
for name, n_beacons in (("short file", 3), ("header before the last 64 KiB", 1700)):
    root = tempfile.mkdtemp(prefix="r2_3_")
    t = L(2026, 12, 21, 9, 0, 0)
    lines = [header(t, 2)]
    for i in range(n_beacons):
        lines.append(beacon(t + timedelta(seconds=30 * i), 1))
    last = t + timedelta(seconds=30 * n_beacons)
    lines.append(row(last))
    write(root, 1, lines, last)
    size = os.path.getsize(path_of(root, 1))
    g, g2 = fresh(root, 1, last + timedelta(seconds=5)), via(tracker(root), 1, last + timedelta(seconds=5))
    ok(g["st_freshness"] == "UNKNOWN" and g2 == g,
       "3: the newest header says lift=2 in lift 1's log (%s, %d KiB): UNKNOWN" % (name, size // 1024), (g, g2))

# a correct header far back is still found; one beyond the read budget is not trusted
root = tempfile.mkdtemp(prefix="r2_3b_")
t = L(2026, 12, 21, 9, 0, 0)
lines = [header(t, 1)] + [beacon(t + timedelta(seconds=30 * i), 1) for i in range(1700)]
last = t + timedelta(seconds=30 * 1700)
lines.append(row(last))
write(root, 1, lines, last)
g = fresh(root, 1, last + timedelta(seconds=5))
ok(g["st_freshness"] == "VALID" and g["last_valid_st_age_s"] == 5.0,
   "3: the right header 86 KiB back is found: VALID 5", g)
if NEW_API:
    saved = st_age.READ_BUDGET
    st_age.READ_BUDGET = 32 << 10
    try:
        g = fresh(root, 1, last + timedelta(seconds=5))
        g2 = via(tracker(root), 1, last + timedelta(seconds=5))
    finally:
        st_age.READ_BUDGET = saved
    ok(g["st_freshness"] == "UNKNOWN" and g2 == g, "3: the header beyond the read budget (32 KiB here): UNKNOWN", (g, g2))

# a stop line whose time disagrees with the lines before it: the dates are not proven
root = tempfile.mkdtemp(prefix="r2_3c_")
t = L(2026, 12, 21, 9, 0, 0)
write(root, 1, [header(t, 1), beacon(t, 1), row(L(2026, 12, 21, 9, 0, 5)),
                "===== capture stopped 2026-12-22 09:00:10, 3 rows ====="], L(2026, 12, 21, 9, 0, 10))
g = fresh(root, 1, L(2026, 12, 21, 9, 0, 20))
ok(g["st_freshness"] == "UNKNOWN", "3: a stop line a day after its lines: UNKNOWN", g)
root = tempfile.mkdtemp(prefix="r2_3d_")
write(root, 1, [header(t, 1), beacon(t, 1), row(L(2026, 12, 21, 9, 0, 5)),
                "===== capture stopped 2026-12-21 08:50:00, 3 rows ====="], L(2026, 12, 21, 9, 0, 5))
g = fresh(root, 1, L(2026, 12, 21, 9, 0, 10))
ok(g["st_freshness"] == "UNKNOWN", "3: a stop line 10 min before its own rows (mtime agrees with the rows): UNKNOWN", g)
root = tempfile.mkdtemp(prefix="r2_3e_")
write(root, 1, [header(t, 1), beacon(t, 1), row(L(2026, 12, 21, 9, 0, 5)),
                "===== capture stopped 2026-12-21 09:00:06, 3 rows =====", row(L(2026, 12, 21, 9, 0, 7))],
      L(2026, 12, 21, 9, 0, 7))
g = fresh(root, 1, L(2026, 12, 21, 9, 0, 10))
ok(g["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 9, 0, 5))),
   "3: a row after a stop line with no new beacon is not taken (the newest proven row stays 09:00:05)", g)

# --- 4. the Viewer's caches against a system clock set back 120 s --------------------------
root = tempfile.mkdtemp(prefix="r2_4_")
end = L(2026, 12, 21, 16, 0, 0)
for n in (1, 2, 3, 5):
    write(root, n, [header(L(2026, 12, 21, 15, 0, 0), n), beacon(L(2026, 12, 21, 15, 0, 0), n), row(L(2026, 12, 21, 15, 59, 50))], end)
os.environ["LIFT_VIEW_ROOT"] = root
os.environ["LIFT_VIEW_CODE"] = REPO
here = os.getcwd()
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("lift_view_r2", os.path.join(VIEWER, "lift_view.py"))
lv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lv)
if NEW_API:
    lv._st = st_age.Tracker(root, lifts=lv.LIFTS, tz=TZ, background=False)


class FakeTime:
    """time.time() and time.monotonic() under test control."""

    def __init__(self, wall, mono):
        self.w, self.m = wall, mono

    def time(self):
        return self.w

    def monotonic(self):
        return self.m

    def sleep(self, s):
        self.w += s
        self.m += s


ft = FakeTime(end.replace(tzinfo=TZ).timestamp(), 1000.0)
lv.time = ft
if hasattr(lv, "_cache"):
    lv._cache["t"] = None if NEW_API else 0.0
b1 = json.loads(lv.current())
ft.w -= 120.0                       # the system clock is set back 120 s ...
ft.m += 2.5                         # ... while 2.5 s really pass
b2 = json.loads(lv.current())
ok(b2["st_sampled_at"] != b1["st_sampled_at"],
   "4: 2.5 s after the clock was set back 120 s, the report is rebuilt (not held for ~122 s)",
   (b1["st_sampled_at"], b2["st_sampled_at"]))
ft.m += 0.5
b3 = json.loads(lv.current())
ok(b3 == b2, "4: within 2 s of monotonic time the body is served from cache")
ft.w -= 120.0                       # set back again, and only 0.3 s really pass
ft.m += 0.3
b3j = json.loads(lv.current())
ok(b3j["st_sampled_at"] != b2["st_sampled_at"],
   "4: a clock jump drops the cache even before it expires (values from before the jump are not proven)")
b2 = b3j
ft.m += 2.1
ft.w += 2.1
b4 = json.loads(lv.current())
ok(b4["st_sampled_at"] != b2["st_sampled_at"], "4: after 2.1 s of monotonic time it is rebuilt")
os.chdir(here)

if os.environ.get("R2_SKIP_LOAD"):                # quick runs (mutation check) skip the ~3 min load test
    print()
    print("%s, %d failure(s)  (load test skipped)" % ("PASS" if not fails else "FAIL", fails))
    sys.exit(1 if fails else 0)

# --- 6. four lifts, large simulated logs, answered within the Dell budget -------------------
BUDGET_S = 4.55
root = tempfile.mkdtemp(prefix="r2_6_")
now = datetime.now().replace(microsecond=0) - timedelta(minutes=10)
start = now - timedelta(days=11)
t_mk = time.time()
for n in (1, 2, 3, 5):
    pth = path_of(root, n)
    with open(pth, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(header(start, n) + "\n" + beacon(start, n) + "\n")
        # A realistic day: parked spells (a heartbeat row every 60 s, a beacon every 30 s) and
        # trips of single-step code changes every ~1.5 s with RUNNING closed - the real
        # sessions are 12-20 MB over 11 days (21 Dec).
        t = start + timedelta(seconds=10)
        target = (20 if n == 3 else 13) << 20
        rnd = __import__("random").Random(n)
        code, nextb = 2, t
        while fh.tell() < target and t < now - timedelta(minutes=5):
            park = rnd.randint(60, 600)
            end_park = t + timedelta(seconds=park)
            while t < end_park:
                while nextb <= t:                         # lines in time order, as the logger writes them
                    fh.write(beacon(nextb, n) + "\n")
                    nextb += timedelta(seconds=30)
                fh.write(row(t, code) + "\n")
                t += timedelta(seconds=60)
            dest = rnd.randint(1, 46)
            while code != dest:
                code += 1 if dest > code else -1
                t += timedelta(milliseconds=1500)
                while nextb <= t:
                    fh.write(beacon(nextb, n) + "\n")
                    nextb += timedelta(seconds=30)
                fh.write(row(t, code, running=True) + "\n")
            t += timedelta(seconds=3)
    # the newest lines at the real current time, so the answer is VALID while the test runs
    tail_t = datetime.now().replace(microsecond=0)
    with open(pth, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(beacon(tail_t, n) + "\n" + row(tail_t) + "\n")
    touch(pth, tail_t)
print("note: wrote 4 simulated logs (%d MB) in %.1f s" % (sum(os.path.getsize(path_of(root, n)) for n in (1, 2, 3, 5)) >> 20,
                                                          time.time() - t_mk))

launcher = r"""
import os, sys, importlib.util, http.server
viewer = sys.argv[1]
spec = importlib.util.spec_from_file_location("lift_view", os.path.join(viewer, "lift_view.py"))
lv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lv)
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lv.Handler)
print(srv.server_address[1], flush=True)
srv.serve_forever()
"""
lf = os.path.join(tempfile.mkdtemp(prefix="r2_launch_"), "sandbox_launcher.py")
open(lf, "w", encoding="utf-8").write(launcher)

# the Viewer as it runs today (b7c9b01, no ST), pointed at the same simulated logs
base_dir = tempfile.mkdtemp(prefix="r2_base_")
src = subprocess.run(["git", "-C", REPO, "show", "b7c9b01:viewer/lift_view.py"], capture_output=True, text=True).stdout
ok(bool(src), "6: the baseline Viewer is available for the timing comparison")
src = src.replace('ROOT = "D:/WhizdomLift"', 'ROOT = os.environ["LIFT_VIEW_ROOT"]').replace(
    'sys.path.insert(0, ROOT)', 'sys.path.insert(0, os.environ["LIFT_VIEW_CODE"])')
open(os.path.join(base_dir, "lift_view.py"), "w", encoding="utf-8").write(src)
open(os.path.join(base_dir, "board.html"), "wb").write(open(os.path.join(VIEWER, "board.html"), "rb").read())


def run_viewer(vdir, polls=3, gap=11.0):
    """(first answer s, first JSON, [steady answer s], final per-lift freshness or None)."""
    env = dict(os.environ, LIFT_VIEW_ROOT=root, LIFT_VIEW_CODE=REPO)
    proc = subprocess.Popen([sys.executable, "-I", "-B", lf, vdir], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env, text=True)
    try:
        port = int(proc.stdout.readline())
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def get():
            t0 = time.perf_counter()
            d = json.loads(op.open("http://127.0.0.1:%d/api/now" % port, timeout=60).read())
            return time.perf_counter() - t0, d
        first, d1 = get()
        steady, d = [], d1
        for _ in range(polls):
            time.sleep(gap)                           # past REFRESH_S: the old fields are recomputed
            for n in (1, 2, 3, 5):                    # the logs grow, as live ones do
                pth = path_of(root, n)
                tn = datetime.now().replace(microsecond=0)
                append(pth, [beacon(tn, n), row(tn)], tn)
            took, d = get()
            steady.append(took)
        final = {x["lift"]: x.get("st_freshness") for x in d["lifts"]}
        return first, d1, steady, final
    finally:
        proc.kill()
        proc.wait()


b_first, _, b_steady, _ = run_viewer(base_dir)
n_first, n_d1, n_steady, n_final = run_viewer(VIEWER)
print("note: baseline Viewer (no ST): first %.2f s, steady %s s" % (b_first, ["%.2f" % x for x in b_steady]))
print("note: this Viewer:            first %.2f s, steady %s s" % (n_first, ["%.2f" % x for x in n_steady]))
print("note: first answer per lift:", {x["lift"]: x.get("st_freshness") for x in n_d1["lifts"]})
ok(n_first - b_first <= 1.0, "6: the ST part adds at most 1 s to the first answer (%.2f s vs %.2f s without it)" % (n_first, b_first))
ok(max(n_steady) - max(b_steady) <= 1.0,
   "6: ... and at most 1 s to later answers (worst %.2f s vs %.2f s)" % (max(n_steady), max(b_steady)))
ok(n_final and all(v == "VALID" for v in n_final.values()), "6: once read, all four lifts are VALID", n_final)
over = [x for x in [n_first] + n_steady if x > BUDGET_S]
print("BUDGET %.2f s: %s" % (BUDGET_S, "within" if not over else
      "OVER in %d of %d answers (worst %.2f s) - the baseline Viewer without ST is over too (worst %.2f s): the time "
      "is the existing lift_now work on these simulated logs" % (len(over), 1 + len(n_steady), max(over),
                                                                 max([b_first] + b_steady))))

print()
print("%s, %d failure(s)" % ("PASS" if not fails else "FAIL", fails))
sys.exit(1 if fails else 0)
