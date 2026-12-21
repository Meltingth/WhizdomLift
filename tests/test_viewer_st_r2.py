"""Round-2 findings from the Dell review of feat/viewer-st-age @194c3bb - simulated data only.

Runs against the code in viewer/ next to this file, or against another copy given by
VIEWER_DIR (the "before" run points it at 194c3bb). Never reads a real capture log,
never opens a serial port; the HTTP checks serve simulated logs on an ephemeral
127.0.0.1 port of a child process and close it.

    python -I -B tests/test_viewer_st_r2.py
"""
import io
import json
import os
import random
import shutil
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
TRANSPORT_S = 0.25                         # simulated channel setup, not a measured network latency
SIZES = {1: 13 << 20, 2: 13 << 20, 3: 20 << 20, 5: 13 << 20}
fixture = tempfile.TemporaryDirectory(prefix="r2_6_")
root = fixture.name
now = datetime.now(TZ).replace(tzinfo=None, microsecond=0) - timedelta(minutes=10)
start = now - timedelta(days=11)
t_mk = time.monotonic()
for n, target in SIZES.items():
    pth = path_of(root, n)
    with io.StringIO() as fh:
        # Keep the original mixed trips/park tail, including its fixed board counter
        # (few settled stops, so the legacy Viewer must search far back).
        fh.write(beacon(start, n) + "\n")
        t = start + timedelta(seconds=10)
        rnd = random.Random(n)
        code, nextb = 2, t
        while t < now - timedelta(minutes=5):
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
        body = fh.getvalue()
    # Fill the deficit with earlier, dated lines in the SAME session, as in
    # the audit. Ten ST rows and one beacon per 30 s, in chronological order.
    group_bytes = len(beacon(start, n)) + 1 + 10 * (len(row(start)) + 1)
    groups = max(0, (target - len(body) + group_bytes - 1) // group_bytes)
    t = start - timedelta(seconds=30 * groups)
    with open(pth, "x", encoding="ascii", newline="\n") as fh:
        fh.write(header(t, n) + "\n")
        suffix = row(t)[8:] + "\n"
        while t < start:
            fh.write(beacon(t, n) + "\n")
            for _ in range(10):
                fh.write(t.strftime("%H:%M:%S") + suffix)
                t += timedelta(seconds=3)
        fh.write(body)
    size = os.path.getsize(pth)
    ok(size >= target, "6: lift %d fixture %d bytes >= %d" % (n, size, target))
print("note: generated four simulated logs in %.1f s" % (time.monotonic() - t_mk))

launcher = r"""
import os, sys, importlib.util, http.server
from pathlib import Path
viewer = sys.argv[1]
spec = importlib.util.spec_from_file_location("lift_view", os.path.join(viewer, "lift_view.py"))
lv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lv)
code = Path(os.environ["LIFT_VIEW_CODE"]).resolve()
assert Path.cwd() == Path(os.environ["LIFT_VIEW_ROOT"]).resolve()
for name in ("lift_now", "lift_decode", "capture_status"):
    assert Path(sys.modules[name].__file__).resolve() == code / (name + ".py")
if sys.argv[2] == "candidate":
    assert Path(lv.st_age.__file__).resolve() == Path(viewer).resolve() / "st_age.py"
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lv.Handler)
print(srv.server_address[1], flush=True)
srv.serve_forever()
"""
lf = os.path.join(tempfile.mkdtemp(prefix="r2_launch_"), "sandbox_launcher.py")
open(lf, "w", encoding="utf-8").write(launcher)

# The comparison Viewer (b7c9b01, no ST), pointed at the same simulated logs.
base_dir = tempfile.mkdtemp(prefix="r2_base_")
src = subprocess.run(["git", "-C", REPO, "show", "b7c9b01364ca56af85beeb96335c1031b7af8bed:viewer/lift_view.py"],
                     capture_output=True, encoding="utf-8", check=True).stdout
ok(bool(src), "6: the baseline Viewer is available for the timing comparison")
src = src.replace('ROOT = "D:/WhizdomLift"', 'ROOT = os.environ["LIFT_VIEW_ROOT"]').replace(
    'sys.path.insert(0, ROOT)', 'sys.path.insert(0, os.environ["LIFT_VIEW_CODE"])')
open(os.path.join(base_dir, "lift_view.py"), "w", encoding="utf-8").write(src)
shutil.copyfile(os.path.join(VIEWER, "board.html"), os.path.join(base_dir, "board.html"))


def check_sample(d, last, code, previous, phase):
    """Simulate the receiver and check that a fresh time never covers an older position/ST."""
    stamp = datetime.fromisoformat(d["st_sampled_at"])
    age = time.time() - datetime.strptime(d["now"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()
    ok(-5 <= age < 10 and d["now"] == stamp.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
       "6: current report, matching local and UTC second", (age, d["now"], stamp))
    # A 2 s poll can land just before cache expiry, but even a cache hit must
    # agree with the input. A changed position cannot reuse the previous body.
    warming = phase in ("cold", "cache", "quiet")
    if previous is not None:
        ok((warming and d == previous) or d["st_sampled_at"] > previous["st_sampled_at"],
           "6: unchanged input may reuse a report, rebuilt samples advance")
    elapsed_ms = round(stamp.timestamp() * 1000) - to_ms(last)
    ok(0 <= elapsed_ms < 90000, "6: sampled after the latest simulated ST", elapsed_ms)
    expected = last.replace(tzinfo=TZ).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for lift in d["lifts"]:
        values = (lift["st_freshness"], lift["last_valid_st_at"], lift["last_valid_st_age_s"])
        exact = type(values[2]) in (int, float) and values == ("VALID", expected, elapsed_ms / 1000)
        ok(exact or (warming and values == ("UNKNOWN", None, None)),
           "6: %s lift %d exact ST%s" % (phase, lift["lift"], " or UNKNOWN" if warming else ""),
           (values, expected, elapsed_ms))
        ok(lift.get("last_line") == str(last) and lift.get("code") == code,
           "6: %s lift %d latest settled code %d" % (phase, lift["lift"], code),
           (lift.get("last_line"), lift.get("code"), last))


def run_viewer(vdir, label, folder):
    """Time the entire response, including simulated transport and JSON parsing.

    The diagnostic read limit lets even a rejected response finish for comparison.
    The candidate must meet BUDGET_S on every request, regardless of baseline speed.
    """
    for n in SIZES:
        shutil.copyfile(path_of(root, n), path_of(folder, n))
    env = dict(os.environ, LIFT_VIEW_ROOT=folder, LIFT_VIEW_CODE=REPO, VIEWER_DIR=vdir)
    proc = subprocess.Popen([sys.executable, "-I", "-B", lf, vdir, label], stdout=subprocess.PIPE,
                            cwd=folder, env=env, text=True)
    try:
        port = int(proc.stdout.readline())
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        times, reports, phases = [], [], []

        def get(phase, code, last):
            t0 = time.perf_counter()
            time.sleep(TRANSPORT_S)
            with op.open("http://127.0.0.1:%d/api/now" % port, timeout=30) as response:
                body = response.read()
                d = json.loads(body)
            elapsed = time.perf_counter() - t0
            times.append(elapsed)
            sizes = [os.path.getsize(path_of(folder, n)) for n in SIZES]
            states = [x.get("st_freshness") for x in d["lifts"]]
            print("%s #%d %s bytes=%s total=%.3fs (incl. %.2fs transport) took_s=%s %s now=%s ST=%s" %
                  (label, len(times), phase, sizes, elapsed, TRANSPORT_S, d["took_s"],
                   "OVER" if elapsed > BUDGET_S else "WITHIN", d["now"], states), flush=True)
            ok([x["lift"] for x in d["lifts"]] == list(SIZES), "6: four lift IDs in order")
            if label == "candidate":
                ok(elapsed <= BUDGET_S, "6: request #%d <= %.2f s" % (len(times), BUDGET_S), elapsed)
                check_sample(d, last, code, reports[-1] if reports else None, phase)
            phases.append("cache" if reports and d == reports[-1] else phase)
            reports.append(d)
            return body

        def grow(code):
            # A full second in the past so the new code has passed the debounce window.
            t = datetime.now(TZ).replace(tzinfo=None, microsecond=0) - timedelta(seconds=1)
            for n in SIZES:
                append(path_of(folder, n), [beacon(t, n), row(t, code)], t)
            return t

        # The child has loaded the Viewer before these first new rows arrive.
        last = grow(2)
        cold = get("cold", 2, last)
        start_poll = time.monotonic()
        cached = get("cache", 2, last)
        if label == "candidate":
            ok(cold == cached, "6: immediate cache hit preserves the entire report")
        for i in range(1, 7):                     # every two seconds through the 10 s cache expiry
            time.sleep(max(0, start_poll + 2 * i - time.monotonic()))
            get("quiet", 2, last)
        if label == "candidate":
            ok(reports[-1]["st_sampled_at"] > reports[0]["st_sampled_at"], "6: quiet samples progress")
        next_poll = time.monotonic() + 2
        for code in (3, 5, 6):
            time.sleep(max(0, next_poll - time.monotonic()))
            next_poll = time.monotonic() + 2
            last = grow(code)
            get("append", code, last)
            if time.monotonic() >= next_poll:    # avoid a burst after a slow diagnostic response
                next_poll = time.monotonic() + 2
        if label == "candidate":
            ok(reports[-1]["st_sampled_at"] > reports[-4]["st_sampled_at"], "6: samples advance during appends")
        time.sleep(11)                           # recovery after the last append, past REFRESH_S
        get("settled", code, last)
        if label == "candidate":
            ok(reports[-1]["st_sampled_at"] > reports[-2]["st_sampled_at"], "6: sample advances after expiry")
        final = {x["lift"]: x.get("st_freshness") for x in reports[-1]["lifts"]}
        return times, reports[0], phases, final
    finally:
        proc.terminate()
        proc.wait()
        proc.stdout.close()


with tempfile.TemporaryDirectory(prefix="r2_baseline_") as log_dir:
    b_times, _, b_phases, _ = run_viewer(base_dir, "baseline", log_dir)
with tempfile.TemporaryDirectory(prefix="r2_candidate_") as log_dir:
    n_times, n_d1, n_phases, n_final = run_viewer(VIEWER, "candidate", log_dir)
fixture.cleanup()
b_first, *b_steady = b_times
n_first, *n_steady = n_times
print("note: baseline Viewer (no ST): first %.2f s, steady %s s" % (b_first, ["%.2f" % x for x in b_steady]))
print("note: this Viewer:            first %.2f s, steady %s s" % (n_first, ["%.2f" % x for x in n_steady]))
print("note: first answer per lift:", {x["lift"]: x.get("st_freshness") for x in n_d1["lifts"]})
ok(n_first - b_first <= 1.0, "6: the ST part adds at most 1 s to the first answer (%.2f s vs %.2f s without it)" % (n_first, b_first))
ok(max(n_steady) - max(b_steady) <= 1.0,
   "6: ... and at most 1 s to later answers (worst %.2f s vs %.2f s)" % (max(n_steady), max(b_steady)))
for index, (candidate, baseline, phase) in enumerate(zip(n_times, b_times, n_phases, strict=True)):
    # Both limits apply. A slow baseline can miss polling slots and serve a
    # cached body when the candidate rebuilt one. Keep the ordinal comparison,
    # then compare the same work at this slot or its first baseline occurrence.
    ordinal = candidate - baseline
    ok(ordinal <= 1.0, "6: ordinal #%d delta %+.3f s <= 1 s" % (index + 1, ordinal))
    if phase not in b_phases:
        ok(False, "6: no baseline for phase %s at request #%d" % (phase, index + 1))
        continue
    ref = index if b_phases[index] == phase else b_phases.index(phase)
    delta = candidate - b_times[ref]
    ok(delta <= 1.0, "6: phase %s #%d vs baseline #%d delta %+.3f s <= 1 s" %
       (phase, index + 1, ref + 1, delta))
ok(n_final and all(v == "VALID" for v in n_final.values()), "6: once read, all four lifts are VALID", n_final)
over = [x for x in [n_first] + n_steady if x > BUDGET_S]
print("BUDGET %.2f s: %d failures of %d requests" % (BUDGET_S, len(over), len(n_steady) + 1))
print()
print("%s, %d failure(s)" % ("PASS" if not fails else "FAIL", fails))
sys.exit(1 if fails else 0)
