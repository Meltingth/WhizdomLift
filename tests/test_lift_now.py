"""lift_now.py and lift_decode.floor_label - on synthetic logs, never a real port.

Each case writes a capture log into a temp folder, sets its mtime the way the
line-buffered logger leaves it, fixes "now", and checks what lift_now reports.
The capture verdict comes from capture_status.check() with a visible process,
so no PowerShell runs here.

The logs are written the way log_lift.py --listen writes them: header,
confirmed beacon and "listening", then rows, with a beacon every 30 s wherever
the board is heard. A stretch with no lines at all is left on purpose (quiet()).
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import capture_status as cs  # noqa: E402
import lift_now as ln  # noqa: E402
from lift_decode import CODE_TO_LABEL, floor_label  # noqa: E402

os.chdir(tempfile.mkdtemp())
fails = 0


def ok(cond, name, detail=""):
    global fails
    fails += 0 if cond else 1
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name, "" if cond else "   " + str(detail)))


def S(t):
    return t.strftime("%Y-%m-%d %H:%M:%S")


def sec(n):
    return timedelta(seconds=n)


def mins(n):
    return timedelta(minutes=n)


def hrs(n):
    return timedelta(hours=n)


# --- floor_label ------------------------------------------------------------
for code, label in CODE_TO_LABEL.items():
    ok(floor_label(code, 3) == label, "calibration point code %d -> %s" % (code, label),
       floor_label(code, 3))
for code in (0, 4, 9, 11, 47, 48, 55, 63):
    ok(floor_label(code, 1) is None, "passenger code %d has no landing" % code, floor_label(code, 1))
landings = [floor_label(c, 2) for c in range(1, 47) if floor_label(c, 2)]
ok(len(landings) == 43, "43 landings: B1 and 1-44 without 7 and 19", len(landings))
ok("7" not in landings and "19" not in landings, "floors 7 and 19 skipped")
nums = [int(x) for x in landings[1:]]
ok(nums == sorted(nums) and len(set(nums)) == len(nums), "floor numbers rise with the code")
# Lift 5 lands at code 9 (the floor-7 level) and never at 4 or 11, so its
# codes up to 11 are the passenger levels; from 12 up it also has floor 19, so
# floor = code - 3. Parked by hand 10 Dec 2026: 7, 19, 18, 20 -> 9, 22, 21, 23.
for lift, code, want in ((5, 1, "B1"), (5, 2, "1"), ("E", 2, "1"), (5, 3, "2"), (5, 4, None),
                         (5, 8, "6"), (5, 9, "7"), (5, 10, "8"), (5, 11, None), (5, 12, "9"),
                         (5, 13, "10"), (5, 21, "18"), (5, 22, "19"), (5, 23, "20"),
                         (5, 35, "32"), (5, 46, "43"), (5, 47, "44"), (5, 0, None),
                         (5, 48, None), (5, 63, None), ("lift 5", 45, "42")):
    ok(floor_label(code, lift) == want, "Lift %s code %d -> %r" % (lift, code, want),
       floor_label(code, lift))
svc = [floor_label(c, 5) for c in range(0, 64) if floor_label(c, 5)]
ok(svc == ["B1"] + [str(f) for f in range(1, 45)],
   "Lift 5 has 45 landings: B1 and every floor 1-44 once, in code order", svc)
ok(not any("~" in x for x in svc), "no Lift 5 floor is approximate any more", svc)
ok([floor_label(c, 5) for c in range(12, 22)] == [floor_label(c, 2) for c in range(12, 22)],
   "Lift 5 codes 12-21 name the same floors as the passenger lifts (9-18)")

# --- read_tail --------------------------------------------------------------
open("tail.txt", "wb").write(b"aaa\nbbb\nccc\n")
ok(ln.read_tail("tail.txt", 4) == (["ccc"], False),
   "a cut exactly at a line start keeps that line", ln.read_tail("tail.txt", 4))
ok(ln.read_tail("tail.txt", 6)[0] == ["ccc"], "a cut inside a line drops it",
   ln.read_tail("tail.txt", 6))
ok(ln.read_tail("tail.txt", 8)[0] == ["bbb", "ccc"], "the line after a newline is whole",
   ln.read_tail("tail.txt", 8))
ok(ln.read_tail("tail.txt", 99) == (["aaa", "bbb", "ccc"], True), "the whole file",
   ln.read_tail("tail.txt", 99))
open("tail.txt", "wb").write(b"aaa\r\nbbb\r\nccc\r\n")
ok(ln.read_tail("tail.txt", 5)[0] == ["ccc"] and ln.read_tail("tail.txt", 6)[0] == ["ccc"],
   "CRLF: a cut on either side of the CR", (ln.read_tail("tail.txt", 5), ln.read_tail("tail.txt", 6)))

# --- synthetic logs ------------------------------------------------------------
POS = {24: 1, 25: 2, 26: 4, 27: 8, 28: 16, 29: 32}


def pins_for(code):
    return [p for p, w in POS.items() if code & w]


def mask(closed):
    m = (1 << 52) - 1
    for p in closed:
        m &= ~(1 << (p - 2))
    return "%013X" % m


class Log:
    """A capture log as log_lift.py --listen writes it.

    The board clock (ms) follows true time; stamps are true time plus `skew`,
    the PC clock's error. A beacon goes in every 30 s wherever the board is
    heard, as the real board sends one, unless a stretch is left quiet().
    """

    def __init__(self, lift, start, skew=0):
        self.lift, self.lines = lift, []
        self.skew = sec(skew)
        self.rate = 1.0                # board ms per real ms (the real boards run ~0.9922)
        # A board that has been running a month, as the real ones have (Lift 1
        # read 30.7 days on 10 Dec): restarts in a case are written out.
        self.boot, self.ms0, self.last = start, 30 * 86400 * 1000, start
        self.lines += ["# lift: %d" % lift, "",
                       "===== capture started %s  lift=%d  port=COM7 =====" % (
                           S(self.pc(start)), lift)]
        self.beacon(start)
        self.mark("listening (one-way)", start)

    def pc(self, at):
        return at + self.skew

    def hms(self, at):
        return self.pc(at).strftime("%H:%M:%S")

    def ms(self, at, extra=0):
        return self.ms0 + int(((at - self.boot).total_seconds() * 1000 + extra) * self.rate)

    def raw(self, at, frac_ms, ms, code, *status):
        """A row stamped at+frac_ms with this board count, as given."""
        closed = sorted(set(pins_for(code)) | set(status))
        self.put(at, "%s.%03d  %10d  %s  %s" % (self.hms(at), frac_ms, ms, mask(closed),
                                                ",".join("D%d" % p for p in closed) or "-"))

    def fill(self, at):
        t = self.last + sec(30)
        while t < at:
            self.lines.append("--- FW IODebug 1.2.2 2026-08-31 LIFT=%d %s ---" % (self.lift, self.hms(t)))
            self.last = t
            t += sec(30)

    def put(self, at, text):
        self.fill(at)
        self.lines.append(text)
        self.last = max(self.last, at)

    def row(self, at, code, *status, extra=0, written=None):
        closed = sorted(set(pins_for(code)) | set(status))
        w = written or at
        self.put(w, "%s.%03d  %10d  %s  %s" % (
            self.hms(w), extra % 1000, self.ms(at, extra), mask(closed),
            ",".join("D%d" % p for p in closed) or "-"))

    def beacon(self, at):
        self.put(at, "--- FW IODebug 1.2.2 2026-08-31 LIFT=%d %s ---" % (self.lift, self.hms(at)))

    def beacons(self, frm, to, every=30):
        t = frm
        while t <= to:
            self.beacon(t)
            t += sec(every)

    def heartbeats(self, frm, to, code, *status, every=60):
        t = frm
        while t <= to:
            self.row(t, code, *status)
            t += sec(every)

    def mark(self, text, at):
        self.put(at, "--- %s %s ---" % (text, self.hms(at)))

    def listening(self, at):
        self.beacon(at)
        self.mark("listening (one-way)", at)

    def _every(self, frm, to, every, text):
        self.fill(frm)
        t = frm
        while t <= to:
            self.lines.append(text(t))
            self.last = t
            t += sec(every)

    def lost(self, frm, to, every=3):
        self._every(frm, to, every, lambda t: "--- link lost %s: ClearCommError failed "
                    "(PermissionError(13, 'Access is denied.', None, 5)) ---" % self.hms(t))

    def search(self, frm, to, every=60):
        self._every(frm, to, every, lambda t: "--- searching for Lift %d: COM7=gone %s ---"
                    % (self.lift, self.hms(t)))

    def quiet(self, until):
        """No line at all until then: a board without power, or a cable out."""
        self.last = until

    def restart(self, at):
        self.mark("board restarted (clock went backwards: %d -> 89)" % self.ms(at), at)
        self.boot, self.ms0 = at, 89

    def wrap(self, at):
        self.mark("board clock wrapped, not a restart (%d -> 100)" % self.ms(at), at)
        self.boot, self.ms0 = at, 100

    def set_clock(self, at, skew):
        """The PC clock is set at `at`: stamps from then on are off by `skew`."""
        self.fill(at)
        self.skew = sec(skew)

    def stopped(self, at):
        self.fill(at)
        self.lines.append("===== capture stopped %s, 61 changes in 59.3 min, 0 rejected ====="
                          % S(self.pc(at)))
        self.last = at

    def trip(self, at, codes, direction, step_s=2):
        """Run through codes (RUNNING + UP/DN), stopping on the last one."""
        d = 19 if direction == "up" else 20
        t = at
        for c in codes:
            self.row(t, c, 16, 17, d)
            t += sec(step_s)
        self.row(t, codes[-1], 17)            # RUNNING opens: stopped
        return t

    def save(self, mtime=None):
        path = "capture_lift_%d.log" % self.lift
        open(path, "w", encoding="utf-8").write("\n".join(self.lines) + "\n")
        t = (mtime or self.pc(self.last)).timestamp()
        os.utime(path, (t, t))


HERE = {"1": {"pid": 11, "port": "COM7"}, "5": {"pid": 15, "port": "COM7"}}


def run(log, now, **kw):
    log.save(kw.pop("mtime", None))
    cs._now = lambda: now
    return ln.status(log.lift, procs=HERE, now=now, **kw)


def main_out(argv, now):
    cs._now = lambda: now
    real_here = ln.HERE
    ln.HERE = os.getcwd()
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = ln.main(argv)
    finally:
        ln.HERE = real_here
    return rc, buf.getvalue()


N = datetime(2026, 12, 10, 10, 46, 0)

# 1. parked after a trip up, with a 2 ms in-between row on the way
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
t0 = N - mins(3)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(t0 + sec(2 * i), c, 16, 17, 19)
L.row(t0 + sec(7), 8, 16, 17, 19)
# The stop itself, with relays not quite together: 2 ms of code 63 with
# RUNNING already open, then the real code. Undebounced, that is a stop at a
# code no landing has.
L.row(t0 + sec(9), 63, 17)
L.row(t0 + sec(9), 8, 17, extra=2)            # stopped at floor 6
L.beacons(t0 + sec(30), N - sec(10))
r = run(L, N)
ok(r["live"] and r["floor"] == "6" and r["code"] == 8 and not r["running"],
   "parked at floor 6 after a trip up", r)
ok(r.get("since") == S(t0 + sec(9)) and not r["since_at_least"], "parked since the stop row",
   r.get("since"))
ok([s["floor"] for s in r["stops"]] == ["6"], "one stop listed, the 2 ms ghost (63) is not a floor",
   r.get("stops"))
ok(r["verdict"] == "CAPTURING" and r["problems"] == [] and "gaps" not in r,
   "healthy: CAPTURING, no problems, nothing unheard", r)

# 2. moving down right now
L = Log(1, N - hrs(1))
L.row(N - mins(20), 37, 17)                    # parked at floor 35
td = N - sec(20)
for i, c in enumerate([36, 35, 34, 33]):
    L.row(td + sec(2 * i), c, 16, 17, 20)
L.beacons(td + sec(15), N - sec(3))
r = run(L, N)
ok(r["running"] and r["direction"] == "down" and r["floor"] == "31",
   "moving down, passing floor 31 (code 33)", r)
ok(r.get("trip_from", {}).get("floor") == "35" and r["since"] == S(td),
   "trip started from floor 35, at its first row", (r.get("trip_from"), r.get("since")))

# 3. parked since before midnight
m = datetime(2026, 12, 10, 0, 20, 0)
L = Log(1, m - hrs(2))
L.row(m - mins(40), 2, 17)
t3 = L.trip(m - mins(31), [3, 5, 6], "up")
L.beacons(t3 + sec(30), m - sec(10))
r = run(L, m)
ok(r.get("since", "") == S(t3) and r.get("since", "").startswith("2026-12-09"),
   "since 23:49 on the 9th, read at 00:20 on the 10th", r.get("since"))
ok(abs(r["for_s"] - (m - t3).total_seconds()) < 1, "for_s spans midnight", r.get("for_s"))
out = ln.render(r, m)
ok("2026-12-09" in out, "the text shows the date when it is not today", out)

# 4. stale capture: LAST KNOWN, as of the last line the board sent
L = Log(1, N - hrs(3))
L.row(N - hrs(2.5), 12, 17)
L.beacons(N - hrs(2.5) + sec(30), N - hrs(2))
r = run(L, N)
ok(not r["live"] and r["verdict"] == "STALE", "stale log: not live, capture STALE", r)
ok(any("not heard for 2h00m" in p for p in r["problems"]), "says how long the board is unheard",
   r["problems"])
ok(r["as_of"] == S(N - hrs(2)) and r["for_s"] == 1800,
   "as of the last beacon; parked 30 min as far as anybody saw", (r["as_of"], r["for_s"]))
out = ln.render(r, N)
ok("LAST KNOWN" in out and "floor 9" in out and "as of 08:46:00, 2h00m ago" in out,
   "text says LAST KNOWN floor 9 as of 2 h ago", out)

# 4b. silent for 25 h: only the file's mtime can tell it from 1 h
L = Log(1, N - hrs(27))
L.row(N - hrs(26), 12, 17)
L.beacons(N - hrs(26) + sec(30), N - hrs(25))
r = run(L, N)
ok(any("not heard for 1d01h" in p for p in r["problems"]), "25 h of silence reads 1d01h, not 1h",
   r["problems"])

# 5. a code no landing has, held 10 minutes
L = Log(1, N - hrs(1))
L.row(N - mins(20), 2, 17)
L.row(N - mins(10), 0, 17)
L.beacons(N - mins(10) + sec(30), N - sec(10))
r = run(L, N)
ok(r["floor"] is None and any("no landing" in p for p in r["problems"]),
   "code 0 parked: flagged as a code no landing has", r["problems"])
ok(r["verdict"] == "DEGRADED" and r["verdict_notes"], "capture_status's DEGRADED note is passed on",
   r["verdict_notes"])
# The car never moved, the code changed under it (the Lift 3 incident of 11 Nov):
# "since" is when code 0 began, not when the car parked at floor 1.
ok(r.get("since") == S(N - mins(10)) and not r["since_at_least"],
   "code 0 'since' is when the code changed, though the car never moved", r.get("since"))

# 6. a session with beacons and no row yet
L = Log(1, N - mins(1))
L.beacons(N - sec(30), N - sec(5))
r = run(L, N)
ok("code" not in r and any("no position received yet" in p for p in r["problems"]),
   "no row yet: says so, invents no floor", r["problems"])

# 7. tail too short: read further back to find when the state began
L = Log(1, N - hrs(10))
L.row(N - hrs(9), 2, 17)
t7 = L.trip(N - hrs(8), [3, 5, 6, 7, 8, 10, 12], "up")
L.beacons(t7 + sec(30), N - sec(10))     # ~960 beacon lines
r = run(L, N, tail_bytes=2048)
ok(r.get("since") == S(t7) and not r.get("since_at_least"),
   "a 2 KB tail grows until it finds the stop 8 h back", (r.get("since"), r.get("since_at_least")))

# 8. parked for the whole session: "at least"
L = Log(1, N - mins(30))
L.row(N - mins(29) - sec(50), 2, 17)
L.beacons(N - mins(29), N - sec(10))
r = run(L, N)
ok(r.get("since_at_least") and "at least" in ln.render(r, N), "parked all session: 'since at least'", r)

# 9. link lost: the lines keep coming, the board is not heard
L = Log(1, N - hrs(1))
L.row(N - mins(20), 2, 17)
L.beacons(N - mins(19.5), N - mins(5))
L.lost(N - mins(5) + sec(3), N - sec(1))
r = run(L, N)
ok(not r["live"] and any("not heard for 5m00s (link lost)" in p for p in r["problems"]),
   "link lost: not live, unheard for 5 min", r["problems"])
ok(r["as_of"] == S(N - mins(5)), "as of the last beacon before the loss, not the last line",
   r["as_of"])

# 10. SAFETY open
L = Log(1, N - hrs(1))
L.row(N - mins(20), 2, 17)
L.row(N - mins(3), 2)
L.beacons(N - mins(2.5), N - sec(10))
r = run(L, N)
ok(not r["safety_closed"] and r["safety_open_since"] == S(N - mins(3))
   and not r["safety_since_at_least"], "SAFETY open since the row", r)

# 11. Lift 5: its own floor names above code 11 (floor 19 is code 22)
L = Log(5, N - hrs(1))
L.row(N - mins(10), 35, 17)
L.beacons(N - mins(9), N - sec(10))
r = run(L, N)
ok(r["floor"] == "32" and r["problems"] == [], "Lift 5 code 35 -> 32, not a problem", r)
L = Log(5, N - hrs(1))
L.row(N - mins(10), 22, 17)
L.beacons(N - mins(9), N - sec(10))
r = run(L, N)
ok(r["floor"] == "19" and r["code"] == 22, "Lift 5 parked at code 22 is floor 19", r)

# 11b. "now" taken before the log got its newest lines (main() takes it once,
# before the slow process check): times must not slide early by the gap.
L = Log(1, N - hrs(1))
L.row(N - mins(10), 2, 17)
ts = L.trip(N - mins(5), [3, 5, 6], "up")
L.beacons(ts + sec(20), N - sec(5))
L.beacon(N + sec(7))                                         # written 7 s after "now"
r = run(L, N)
ok(r.get("since") == S(ts), "lines newer than 'now' do not move 'since' early", (r.get("since"), ts))
ok(r["last_line_age_s"] == 0 and r["live"], "a line newer than 'now' shows as 0 s old, live",
   r["last_line_age_s"])

# 12. main(): --json --quick, from the logs next to it
L = Log(1, N - hrs(1))
L.row(N - mins(5), 2, 17)
L.beacons(N - mins(4), N - sec(10))
L.save()
rc, text = main_out(["--json", "--quick", "1"], N)
doc = json.loads(text)
ok(rc == 0 and doc["lifts"][0]["floor"] == "1" and doc["lifts"][0]["verdict"] is None,
   "main --json --quick: floor 1, no verdict, exit 0", (rc, doc))

# --- what was not heard is not carried through (review of 10 Dec 2026) -------

# 13. 90 min with no line at all, then the board restarts at the same code:
# the car may have gone anywhere and come back, so "since" is not 2 h 50 min.
L = Log(1, N - hrs(3))
L.row(N - hrs(2) - mins(55), 2, 17)
ts = L.trip(N - hrs(2) - mins(50), [3, 5, 6, 7, 8], "up")
L.beacons(ts + sec(30), N - hrs(2))
lb = L.last                                   # the last beacon before the silence
L.quiet(N - mins(30))
L.beacon(N - mins(30))
L.restart(N - mins(30) + sec(1))
L.row(N - mins(30) + sec(1), 8, 17)
L.beacons(N - mins(30) + sec(30), N - sec(10))
r = run(L, N)
ok(r["live"] and r["floor"] == "6" and r["since"] == S(N - mins(30) + sec(1))
   and r["since_at_least"], "silence + restart: parked since at least the first row after", r)
ok([(s["floor"], s["at"], s["by"]) for s in r["stops"]] == [("6", S(ts), False)],
   "the stop before the silence is still listed, exactly", r["stops"])
g = r.get("gaps", [{}])
ok(len(g) == 1 and g[0].get("from") == S(lb) and g[0].get("to") == S(N - mins(30) + sec(1))
   and g[0].get("why") == "silent, board restarted",
   "one unheard stretch, from the last beacon to the restart", g)
out = ln.render(r, N)
ok("parked since at least" in out and "unheard %s -> 10:16:01 (1h30m): silent, board restarted"
   % S(lb)[11:] in out, "text: 'at least' and the unheard stretch", out)
ok(r["problems"] == [] and "clock_jumps" not in r, "a past silence is not a problem now",
   (r["problems"], r.get("clock_jumps")))

# 14. a cable out for 90 min - the board kept counting, 0.78% slow as the real
# ones do - and the car is at a different floor after it, with no RUNNING
# edge seen: when it got there is unknown, and it is no stop the board saw.
L = Log(1, N - hrs(3))
L.rate = 0.9922
L.row(N - hrs(2) - mins(55), 2, 17)
ts = L.trip(N - hrs(2) - mins(50), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(2), 8, 17)
L.quiet(N - mins(30))
L.row(N - mins(30), 12, 17)
L.heartbeats(N - mins(29), N - sec(10), 12, 17)
r = run(L, N)
ok(r["floor"] == "9" and r["since"] == S(N - mins(30)) and r["since_at_least"],
   "new floor after a silence: since at least its first row", r)
ok([s["floor"] for s in r["stops"]] == ["6"] and len(r.get("gaps", [])) == 1
   and r["gaps"][0]["why"] == "silent" and "clock_jumps" not in r,
   "the board's own clock confirms the silence: no clock jump, one stretch unheard",
   (r["stops"], r.get("gaps"), r.get("clock_jumps")))

# 15. link lost for 40 min, then a row at another floor
L = Log(1, N - hrs(2))
L.row(N - hrs(1) - mins(50), 2, 17)
ts = L.trip(N - hrs(1), [3, 5, 6, 7, 8], "up")
L.beacons(ts + sec(30), N - mins(50))
L.lost(N - mins(50) + sec(3), N - mins(10))
L.listening(N - mins(10) + sec(3))
L.row(N - mins(9), 12, 17)
L.beacons(N - mins(9) + sec(30), N - sec(10))
r = run(L, N)
ok(r["live"] and r["floor"] == "9" and r["since"] == S(N - mins(9)) and r["since_at_least"]
   and r.get("gaps", [{}])[0].get("why") == "link lost",
   "after a lost link: since at least the first row, the loss listed", r)

# 16. a trip up, a lost link, and the car going down when heard again: two
# trips, not one 30-minute trip that turned round unseen
L = Log(1, N - hrs(1))
L.row(N - mins(50), 2, 17)
for i, c in enumerate([3, 5, 6, 7, 8]):
    L.row(N - mins(30) + sec(2 * i), c, 16, 17, 19)
L.lost(N - mins(30) + sec(12), N - sec(31))
L.listening(N - sec(30))
for i, c in enumerate([20, 19, 18]):
    L.row(N - sec(20) + sec(2 * i), c, 16, 17, 20)
L.beacon(N - sec(5))
r = run(L, N)
ok(r["running"] and r["direction"] == "down" and r["since_at_least"] and "trip_from" not in r
   and r["since"] == S(N - sec(20)), "moving down after a lost link: no made-up trip start", r)
ok("under way since at least" in ln.render(r, N), "text: under way since at least",
   ln.render(r, N))

# 17. SAFETY open before and after a silence
L = Log(1, N - hrs(4))
L.row(N - hrs(3), 8, 17)
L.row(N - hrs(2.5), 8)
L.beacons(N - hrs(2.5) + sec(30), N - hrs(2))
L.quiet(N - mins(30))
L.row(N - mins(30), 8)
L.beacons(N - mins(29.5), N - sec(10))
r = run(L, N)
ok(r["safety_open_since"] == S(N - mins(30)) and r["safety_since_at_least"]
   and "SAFETY OPEN since at least" in ln.render(r, N),
   "SAFETY open across a silence: since at least the row after it", r)

# 18. LAST KNOWN through 2 h of 'link lost' every 3 s: as of when the board was
# last heard, and parked only as long as anybody saw
L = Log(1, N - hrs(4))
L.row(N - hrs(3), 2, 17)
L.beacons(N - hrs(3) + sec(30), N - hrs(2))
L.lost(N - hrs(2) + sec(3), N - sec(3))
r = run(L, N)
ok(not r["live"] and r["as_of"] == S(N - hrs(2)) and r["as_of_age_s"] == 7200
   and r["for_s"] == 3600, "link lost 2 h: as of 2 h ago, parked 1 h as seen",
   (r["as_of"], r["as_of_age_s"], r["for_s"]))
ok(any("not heard for 2h00m (link lost)" in p for p in r["problems"]),
   "the problem says 2 h, not 3 s", r["problems"])
ok("as of 08:46:00, 2h00m ago" in ln.render(r, N), "text: as of 2 h ago", ln.render(r, N))

# 19. the logger searching for its board, a line a minute
L = Log(1, N - hrs(5))
L.row(N - hrs(4), 2, 17)
L.beacons(N - hrs(4) + sec(30), N - hrs(3))
L.search(N - hrs(3) + sec(30), N - sec(30))
r = run(L, N)
ok(not r["live"] and r["as_of"] == S(N - hrs(3))
   and any("not heard for 3h00m (searching for its port)" in p for p in r["problems"]),
   "searching: LAST KNOWN as of the last line the board sent", (r["as_of"], r["problems"]))

# 20. heard again after a lost link, but no row yet: the floor from before the
# loss is not "now" (the board restates only on a change or its 60 s heartbeat)
L = Log(1, N - hrs(2))
L.row(N - hrs(1), 2, 17)
ts = L.trip(N - mins(50), [3, 5, 6, 7, 8], "up")
L.beacons(ts + sec(30), N - mins(40))
lb = L.last
L.lost(N - mins(40) + sec(3), N - sec(21))
L.listening(N - sec(20))
r = run(L, N)
ok(not r["live"] and r["hearing"] and r["floor"] == "6" and r["as_of"] == S(lb),
   "reconnected, no row yet: LAST KNOWN as of before the loss", r)
ok(any("heard again since 10:45:40" in p and "not restated" in p for p in r["problems"]),
   "says the board is heard again but has not restated", r["problems"])
rc, _ = main_out(["--quick", "1"], N)
ok(rc == 1, "and exits 1", rc)

# --- the PC clock set while the board kept counting --------------------------

# 21. the PC clock 10 min fast, set right 2 min into the session (as Windows
# does from the network after a boot): read as a day going by, every time
# before it moved a whole day early.
T = N - hrs(1) - mins(40)
L = Log(1, T, skew=600)
L.row(T + sec(20), 2, 17)
ts = L.trip(T + sec(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), T + sec(110), 8, 17)
L.set_clock(T + sec(125), 0)
L.heartbeats(T + sec(170), N - sec(15), 8, 17)
r = run(L, N)
ok(r["since"] == S(ts) and not r["since_at_least"] and "gaps" not in r,
   "clock set back 10 min: since is right, same day, nothing unheard", r)
j = r.get("clock_jumps", [{}])
ok(len(j) == 1 and -605 <= j[0].get("set_by_s", 0) <= -595, "the jump is reported: set back 10 min", j)
ok("PC clock set back 10m00s" in ln.render(r, N), "text names the jump", ln.render(r, N))

# 22. the same before the first row - no row on both sides to ask: the session
# header bounds it (a session cannot begin before its own header)
T = N - hrs(2)
L = Log(1, T, skew=600)
L.set_clock(T + sec(10), 0)
L.beacon(T + sec(15))
L.row(T + sec(30), 2, 17)
L.heartbeats(T + sec(90), N - sec(10), 2, 17)
r = run(L, N)
ok(r["since"] == S(T + sec(30)) and r["since_at_least"] and "gaps" not in r,
   "clock set back before any row: no 23 h 50 min unheard stretch", r)
j = r.get("clock_jumps", [{}])
ok(len(j) == 1 and -620 <= j[0].get("set_by_s", 0) <= -560, "and the jump is reported", j)

# 23. the PC clock set forward an hour: not an hour unheard
T = N - hrs(3)
L = Log(1, T)
L.row(T + sec(60), 2, 17)
L.heartbeats(T + sec(120), N - hrs(2), 2, 17)
ts = L.trip(N - hrs(2) + sec(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(90), 8, 17)
hb = L.last                    # the board's 60 s heartbeat goes on, clock or no clock
L.set_clock(hb + sec(20), 3600)
L.heartbeats(hb + sec(60), N - hrs(1) - sec(10), 8, 17)
r = run(L, N)
ok(r["since"] == S(ts + hrs(1)) and not r["since_at_least"] and "gaps" not in r,
   "clock set forward 1 h: since in the clock's new reading, nothing unheard", r)
ok(abs(r["for_s"] - ((N - hrs(1)) - ts).total_seconds()) <= 2, "the duration is the true one",
   r["for_s"])
j = r.get("clock_jumps", [{}])
ok(len(j) == 1 and 3595 <= j[0].get("set_by_s", 0) <= 3605, "set forward 1 h reported", j)

# 24. the logger stalled 10 min and then wrote the buffered rows all at once:
# the stamps jump and catch up again - not the clock being set
T = N - hrs(1)
L = Log(1, T)
L.row(T + sec(60), 2, 17)
ts = L.trip(T + mins(5), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(30), 8, 17)
S0 = L.last                    # the last heartbeat before the stall; the board's go on
L.quiet(S0 + sec(600))
for k in range(1, 11):
    L.row(S0 + sec(60 * k), 8, 17, written=S0 + sec(600))
L.heartbeats(S0 + sec(660), N - sec(10), 8, 17)
r = run(L, N)
ok("clock_jumps" not in r and r["stops"] and r["stops"][-1]["at"] == S(ts),
   "a late burst is not a clock jump: times before it stay put", (r.get("clock_jumps"), r["stops"]))

# 25. SAFETY open since before what was read: "at least", not the first row read
saved = ln.MAX_TAIL_BYTES
ln.MAX_TAIL_BYTES = 8192
L = Log(1, N - hrs(6))
L.row(N - hrs(5) - mins(50), 8, 17)
L.row(N - hrs(5) - mins(40), 8)
L.heartbeats(N - hrs(5) - mins(39), N - sec(10), 8)
r = run(L, N, tail_bytes=4096)
ln.MAX_TAIL_BYTES = saved
ok(r["safety_since_at_least"] and r["since_at_least"]
   and "SAFETY OPEN since at least" in ln.render(r, N),
   "SAFETY open longer than what was read: since at least", r)

# 26. the logger started mid-trip: the trip began before anybody saw it
L = Log(1, N - sec(20))
L.row(N - sec(15), 10, 16, 17, 19)
L.row(N - sec(13), 12, 16, 17, 19)
L.beacon(N - sec(5))
r = run(L, N)
ok(r["running"] and r["since_at_least"] and "trip_from" not in r
   and "under way since at least" in ln.render(r, N), "mid-trip at session start: at least", r)

# 27. a clean stop of the capture: nobody is listening any more
L = Log(1, N - hrs(1))
L.row(N - mins(30), 8, 17)
L.beacons(N - mins(29.5), N - sec(45))
L.stopped(N - sec(39))
r = run(L, N, quick=True)
ok(not r["live"] and any("(capture stopped)" in p for p in r["problems"]),
   "capture stopped: not live, says why", r)
rc, _ = main_out(["--quick", "1"], N)
ok(rc == 1, "and --quick exits 1", rc)

# 28. the newest row is a relay straddle (code 63) written as "now" was taken,
# the settled row not yet there: it is not the position
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
for i, c in enumerate(range(26, 32)):
    L.row(N - sec(20) + sec(2 * i), c, 16, 17, 19)
L.row(N, 63, 16, 17, 19)
r = run(L, N)
ok(r["code"] == 31 and r["running"] and not any("no landing" in p for p in r["problems"]),
   "an unsettled straddle is not shown as the position", (r.get("code"), r["problems"]))

# 29. 250 ms debounce, as every other tool: RUNNING closed 200 ms while parked
# is no trip, and open 200 ms mid-trip is no stop
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
t = L.trip(N - mins(5), [3, 5, 6, 7, 8], "up")
L.row(t, 8, 16, 17, 19, extra=200)
L.row(t, 8, 17, extra=400)
L.beacons(t + sec(30), N - sec(10))
r = run(L, N)
ok([s["floor"] for s in r["stops"]] == ["6"] and r["since"] == S(t),
   "RUNNING closed 200 ms at a stop: one stop, not two", (r["stops"], r["since"]))
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
t0 = N - mins(5)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(t0 + sec(2 * i), c, 16, 17, 19)
L.row(t0 + sec(6), 7, 17, 19, extra=200)
L.row(t0 + sec(6), 7, 16, 17, 19, extra=400)
L.row(t0 + sec(8), 8, 16, 17, 19)
L.row(t0 + sec(10), 10, 16, 17, 19)
L.row(t0 + sec(12), 10, 17)
L.beacons(t0 + sec(40), N - sec(10))
r = run(L, N)
ok([s["floor"] for s in r["stops"]] == ["8"], "RUNNING open 200 ms mid-trip: no stop at floor 5",
   r["stops"])

# 30. UP and DN both closed: the contradiction is shown, not resolved to "up"
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
L.row(N - sec(10), 3, 16, 17, 19, 20)
L.beacon(N - sec(3))
r = run(L, N)
ok(r["direction"] is None and any("contradict" in p for p in r["problems"]),
   "UP and DN together: no direction, a problem", (r["direction"], r["problems"]))

# 31. a lift id that is no lift: said so, and the others still answered
L = Log(1, N - hrs(1))
L.row(N - mins(5), 2, 17)
L.beacons(N - mins(4), N - sec(10))
L.save()
rc, text = main_out(["--json", "--quick", "1", "x"], N)
doc = json.loads(text)
ok(rc == 1 and doc["lifts"][0]["floor"] == "1"
   and any("unknown lift 'x'" in p for p in doc["lifts"][1]["problems"]),
   "unknown lift x: a problem, lift 1 still reported", doc)
rc, text = main_out(["--quick", "x"], N)
ok("Lift x" in text and "unknown lift" in text, "and in text", text)

# 32. a session header and nothing after it yet
open("capture_lift_1.log", "w", encoding="utf-8").write(
    "# lift: 1\n\n===== capture started %s  lift=1  port=COM7 =====\n" % S(N - sec(10)))
os.utime("capture_lift_1.log", ((N - sec(10)).timestamp(),) * 2)
r = ln.status(1, procs=HERE, now=N, quick=True)
ok(any("no line since the session started at %s" % S(N - sec(10)) in p for p in r["problems"]),
   "header only: says when the session started, not '4 MB'", r["problems"])

# 33. Lift 5 at code 9 is floor 7; at code 11 it is at no landing
L = Log(5, N - hrs(1))
L.row(N - mins(10), 9, 17)
L.beacons(N - mins(9), N - sec(10))
r = run(L, N)
ok(r["floor"] == "7" and r["problems"] == [], "Lift 5 code 9 -> floor 7", r)
L = Log(5, N - hrs(1))
L.row(N - mins(10), 11, 17)
L.beacons(N - mins(9), N - sec(10))
r = run(L, N)
ok(r["floor"] is None and any("no landing" in p for p in r["problems"]),
   "Lift 5 parked at code 11: no landing", r["problems"])

# 34. a board restart reads all contacts open for a second or more (power
# coming back): the car at B1 before and after is parked since at least then,
# not since the end of that second
L = Log(5, N - hrs(1))
L.row(N - mins(50), 1, 17)
L.beacons(N - mins(49.5), N - mins(10))
L.restart(N - mins(10) + sec(5))
L.row(N - mins(10) + sec(5), 0)
L.row(N - mins(10) + sec(6), 1, 17, extra=400)
L.beacons(N - mins(10) + sec(30), N - sec(10))
r = run(L, N)
ok(r["floor"] == "B1" and r["since_at_least"], "after a restart's all-open second: at least", r)

# 35. a stop first seen right after a lost link happened then or earlier: "by"
L = Log(1, N - hrs(2))
L.row(N - hrs(1), 2, 17)
for i, c in enumerate([3, 5, 6]):
    L.row(N - mins(30) + sec(2 * i), c, 16, 17, 19)
L.lost(N - mins(30) + sec(5), N - mins(10))
L.listening(N - mins(10) + sec(3))
L.row(N - mins(10) + sec(4), 8, 17)
L.beacons(N - mins(10) + sec(34), N - sec(10))
r = run(L, N)
ok(r["stops"] and r["stops"][-1] == {"at": S(N - mins(10) + sec(4)), "code": 8, "floor": "6",
                                     "by": True}, "a stop seen after a loss is 'by'", r["stops"])
ok("6 by 10:36:04" in ln.render(r, N), "text: 6 by 10:36:04", ln.render(r, N))

# 36. the board's 49.7-day clock wrap is not a restart and nothing went unheard
L = Log(1, N - hrs(2))
L.row(N - hrs(1.5), 2, 17)
ts = L.trip(N - hrs(1), [3, 5, 6], "up")
L.beacons(ts + sec(30), N - mins(30))
L.wrap(N - mins(30) + sec(10))
L.heartbeats(N - mins(30) + sec(20), N - sec(10), 6, 17)
r = run(L, N)
ok(r["since"] == S(ts) and not r["since_at_least"] and "gaps" not in r,
   "board clock wrap: since unchanged, nothing unheard", r)

# 38. the link lost right after a row of a moving car: LAST KNOWN is that row,
# not the one before (no later row will come to settle it)
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
for i, c in enumerate([3, 5, 6, 7, 8]):
    L.row(N - mins(2) + sec(2 * i), c, 16, 17, 19)
L.lost(N - mins(2) + sec(9), N - sec(1))
r = run(L, N)
ok(not r["live"] and r["code"] == 8 and r["running"] and r["as_of"] == S(N - mins(2) + sec(8)),
   "lost right after a row: LAST KNOWN is that row", (r.get("code"), r.get("as_of")))

# 39. a quick board restart, no silence and the same code straight away: the
# board saw nothing while it rebooted, so "since" does not reach back past it
L = Log(1, N - hrs(1))
L.row(N - mins(50), 2, 17)
ts = L.trip(N - mins(40), [3, 5, 6, 7, 8], "up")
L.beacons(ts + sec(30), N - mins(10))
L.restart(N - mins(10) + sec(20))
L.row(N - mins(10) + sec(20), 8, 17)
L.beacons(N - mins(10) + sec(50), N - sec(10))
r = run(L, N)
ok(r["since"] == S(N - mins(10) + sec(20)) and r["since_at_least"]
   and r.get("gaps", [{}])[0].get("why") == "board restarted",
   "a restart alone bounds 'since'", r)

# 40. the PC clock pulled back 10 min during a lost link, the session header
# out of reach: lines a lost link writes every 3 s cannot be a day apart
saved = ln.MAX_TAIL_BYTES
ln.MAX_TAIL_BYTES = 24 << 10
L = Log(1, N - hrs(3), skew=600)
L.row(N - hrs(2) - mins(55), 2, 17)
L.heartbeats(N - hrs(2) - mins(54), N - mins(10), 2, 17)
lb = L.last
L.lost(N - mins(10) + sec(3), N - mins(5))
L.set_clock(N - mins(5) + sec(1), 0)
L.lost(N - mins(5) + sec(3), N - sec(3))
r = run(L, N, tail_bytes=4096)
ln.MAX_TAIL_BYTES = saved
asof = datetime.strptime(r.get("as_of", "2000-01-01 00:00:00"), "%Y-%m-%d %H:%M:%S")
ok(r.get("session_started") is None and abs((asof - lb).total_seconds()) <= 5
   and 590 <= r.get("last_heard_age_s", 0) <= 610,
   "clock pulled back mid-loss: as of 10 min ago, not a day",
   (r.get("session_started"), r.get("as_of"), S(lb), r.get("last_heard_age_s")))

# --- review round 2 (10 Dec 2026) ---------------------------------------------

def got(r):
    return {k: r.get(k) for k in ("code", "floor", "running", "since", "since_at_least",
                                  "trip_from", "stops", "gaps", "clock_jumps", "problems")}


# 41. the first row after a lost link is a 3 ms relay straddle (too short to
# keep): the trip still began before anybody heard it
L = Log(1, N - hrs(1))
L.row(N - mins(30), 8, 17)
L.beacons(N - mins(29.5), N - mins(26))
L.lost(N - mins(26) + sec(3), N - sec(30))
L.listening(N - sec(28))
t = N - sec(25)
L.row(t, 15, 16, 17, 19)
L.row(t, 16, 16, 17, 19, extra=3)
L.row(t + sec(2), 17, 16, 17, 19)
L.row(t + sec(4), 18, 16, 17, 19)
L.beacon(N - sec(10))
r = run(L, N)
ok(r["running"] and r["since_at_least"] and "trip_from" not in r
   and r.get("gaps", [{}])[-1].get("why") == "link lost",
   "straddle first after a loss: trip still 'at least', the loss listed", got(r))

# 42. the heartbeat after a loss, then SAFETY opening 100 ms later: the stop
# happened in the loss ("by"), parked only "at least"
L = Log(1, N - hrs(1))
L.row(N - mins(40), 2, 17)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(N - mins(30) + sec(2 * i), c, 16, 17, 19)
L.lost(N - mins(30) + sec(9), N - mins(10))
L.listening(N - mins(10) + sec(2))
L.row(N - mins(10) + sec(15), 8, 17)
L.row(N - mins(10) + sec(15), 8, extra=100)
L.beacons(N - mins(10) + sec(45), N - sec(10))
r = run(L, N)
ok(not r["running"] and r["since_at_least"] and r["stops"][-1]["by"] and r.get("gaps"),
   "a change 100 ms after the first row: still 'at least' and 'by'", got(r))

# 43. a board restart mid-trip whose boot row changes again 1 ms later
L = Log(1, N - hrs(1))
L.row(N - mins(40), 37, 17)
for i, c in enumerate(range(36, 24, -1)):
    L.row(N - mins(10) + sec(2 * i), c, 16, 17, 20)
L.quiet(N - mins(9))
L.beacon(N - mins(9))
L.restart(N - mins(9) + sec(1))
L.row(N - mins(9) + sec(1), 24, 17, 20)
L.row(N - mins(9) + sec(1), 24, 17, extra=1)
L.beacons(N - mins(8.5), N - sec(10))
r = run(L, N)
ok(r["floor"] == "22" and r["since_at_least"] and r["stops"][-1]["by"]
   and "board restarted" in r.get("gaps", [{}])[-1].get("why", ""),
   "restart with a 1 ms boot row: 'at least', 'by', listed", got(r))

# 44. the first row after a loss is a 2 ms stop straddle (code 63, RUNNING open)
L = Log(1, N - hrs(1))
L.row(N - mins(40), 2, 17)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(N - mins(30) + sec(2 * i), c, 16, 17, 19)
L.lost(N - mins(30) + sec(9), N - mins(10))
L.listening(N - mins(10) + sec(2))
L.row(N - mins(10) + sec(3), 63, 17)
L.row(N - mins(10) + sec(3), 8, 17, extra=2)
L.beacons(N - mins(10) + sec(33), N - sec(10))
r = run(L, N)
ok(r["since_at_least"] and r["stops"][-1]["by"] and r.get("gaps"),
   "a stop straddle first after a loss: 'at least', 'by', listed", got(r))

# 45. the board power-cycled unseen during a silence, young before it, so its
# clock reads higher after (log_lift writes no restart): not a PC clock jump
L = Log(1, N - hrs(3))
L.row(N - hrs(2), 2, 17)
ts = L.trip(N - hrs(1) - mins(50), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(1) - mins(15), 8, 17)
L.restart(N - hrs(1) - mins(15) + sec(10))
L.row(N - hrs(1) - mins(15) + sec(10), 8, 17)
L.heartbeats(N - hrs(1) - mins(14) + sec(10), N - hrs(1) - mins(5), 8, 17)
L.quiet(N - mins(30))
L.boot, L.ms0 = N - mins(50), 89                 # powered on again, unheard
L.row(N - mins(30), 8, 17)
L.heartbeats(N - mins(29), N - sec(10), 8, 17)
r = run(L, N)
ok("clock_jumps" not in r and r["stops"][-1]["at"] == S(ts)
   and any(g["why"] == "silent" for g in r.get("gaps", [])),
   "unseen restart in a silence: no clock jump, times stay put", got(r))

# 46. the PC clock set back 10 min and forward again 40 s later, no row in
# between: both steps undone, nothing unheard
L = Log(1, N - hrs(2))
L.row(N - hrs(1) - mins(50), 2, 17)
ts = L.trip(N - hrs(1) - mins(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(1), 8, 17)
hb = L.last
L.set_clock(hb + sec(5), -600)
L.beacon(hb + sec(15))
L.set_clock(hb + sec(45), 0)
L.heartbeats(hb + sec(60), N - sec(10), 8, 17)
r = run(L, N)
ok(r["since"] == S(ts) and not r["since_at_least"] and "gaps" not in r
   and len(r.get("clock_jumps", [])) == 2, "back and forward between two rows: both undone", got(r))

# 47. the PC clock set forward 100 s while the board is heard throughout
L = Log(1, N - hrs(1))
L.row(N - mins(50), 2, 17)
ts = L.trip(N - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(30), 8, 17)
hb = L.last
L.set_clock(hb + sec(20), 100)
L.heartbeats(hb + sec(60), N - sec(110), 8, 17)
r = run(L, N)
j = r.get("clock_jumps", [{}])
ok(r["since"] == S(ts + sec(100)) and not r["since_at_least"] and "gaps" not in r
   and 95 <= j[0].get("set_by_s", 0) <= 105, "clock forward 100 s: not unheard, since kept", got(r))

# 48. midnight between two search lines 108 s apart is a real 108 s
M = datetime(2026, 12, 10, 0, 30, 0)
L = Log(1, M - hrs(3))
L.row(M - hrs(2), 8, 17)
L.beacons(M - hrs(2) + sec(30), M - hrs(1))
lb = L.last
L.search(M - hrs(1) + sec(20), M - sec(30), every=108)
r = run(L, M)
ok(r["as_of"] == S(lb) and r["since"] == S(M - hrs(2))
   and any("not heard for 1h00m" in p for p in r["problems"]),
   "midnight between search lines: no time slides", got(r))

# 49. the PC clock set back 10 min with one row after it before the board
# loses power, in a session longer than what is read: not a day early
saved = ln.MAX_TAIL_BYTES
ln.MAX_TAIL_BYTES = 32 << 10
T = N - hrs(30)
L = Log(1, T, skew=600)
L.row(T + sec(30), 2, 17)
L.heartbeats(T + sec(90), N - hrs(2), 2, 17)
ts = L.trip(N - hrs(2) + sec(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(1), 8, 17)
hb = L.last
L.set_clock(hb + sec(5), 0)
L.row(hb + sec(60), 8, 17)
L.quiet(hb + sec(60) + mins(20))
L.beacon(hb + sec(60) + mins(20))
L.restart(hb + sec(61) + mins(20))
L.row(hb + sec(61) + mins(20), 8, 17)
L.heartbeats(hb + sec(121) + mins(20), N - sec(10), 8, 17)
r = run(L, N, tail_bytes=4096)
ln.MAX_TAIL_BYTES = saved
ok(r["session_started"] is None and r["stops"] and r["stops"][-1]["at"] == S(ts)
   and all(g["secs"] < 86000 for g in r.get("gaps", [])) and r.get("clock_jumps"),
   "set back, one row, power lost, header out of reach: not a day early", got(r))

# 50. the PC clock set back just before a lost link, rows again after it,
# header out of reach
saved = ln.MAX_TAIL_BYTES
ln.MAX_TAIL_BYTES = 32 << 10
T = N - hrs(30)
L = Log(1, T, skew=600)
L.row(T + sec(30), 2, 17)
L.heartbeats(T + sec(90), N - hrs(2), 2, 17)
ts = L.trip(N - hrs(2) + sec(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(1), 8, 17)
hb = L.last
L.set_clock(hb + sec(29), 0)
L.lost(hb + sec(31), hb + sec(90))
L.listening(hb + sec(93))
L.heartbeats(hb + sec(120), N - sec(10), 8, 17)
r = run(L, N, tail_bytes=4096)
ln.MAX_TAIL_BYTES = saved
ok(r["session_started"] is None and r["stops"] and r["stops"][-1]["at"] == S(ts)
   and all(g["secs"] < 300 for g in r.get("gaps", [])) and r.get("clock_jumps"),
   "set back before a lost link, header out of reach: not a day early", got(r))

# 51. power lost mid-trip: the restart's all-open boot row is no stop at
# "code 0"; the stop is where the car turned out to be, "by" then
L = Log(1, N - hrs(1))
L.row(N - mins(40), 2, 17)
for i, c in enumerate([3, 5, 6]):
    L.row(N - mins(30) + sec(2 * i), c, 16, 17, 19)
L.quiet(N - mins(20))
L.beacon(N - mins(20))
L.restart(N - mins(20) + sec(1))
L.row(N - mins(20) + sec(1), 0)
L.row(N - mins(20) + sec(4), 8, 17)
L.beacons(N - mins(19.5), N - sec(10))
r = run(L, N)
ok([(s["floor"], s["by"]) for s in r["stops"]] == [("1", False), ("6", True)]
   if len(r["stops"]) == 2 else [(s["floor"], s["by"]) for s in r["stops"]][-1:] == [("6", True)],
   "no phantom 'code 0' stop; the resting floor, 'by'", r["stops"])

# 52. a restart after 80 s without power (no 'silent' step): the stretch
# starts at the last line before the boot beacon, not at it
L = Log(1, N - hrs(1))
L.row(N - mins(40), 8, 17)
L.beacons(N - mins(39.5), N - mins(10))
lb = L.last
L.quiet(N - mins(10) + sec(80))
L.beacon(N - mins(10) + sec(80))
L.restart(N - mins(10) + sec(81))
L.row(N - mins(10) + sec(81), 8, 17)
L.beacons(N - mins(10) + sec(111), N - sec(10))
r = run(L, N)
g = r.get("gaps", [{}])
ok(g[-1].get("from") == S(lb) and g[-1].get("secs") == 81,
   "restart stretch includes the time before the boot beacon", g)

# 53. the stretch that makes the oldest listed stop 'by' is listed too
L = Log(1, N - hrs(2))
L.row(N - hrs(1) - mins(30), 2, 17)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(N - hrs(1) + sec(2 * i), c, 16, 17, 19)
L.lost(N - hrs(1) + sec(9), N - mins(50))
L.listening(N - mins(50) + sec(2))
L.row(N - mins(50) + sec(4), 8, 17)
L.trip(N - mins(45), [10, 12], "up")
L.trip(N - mins(40), [10, 8, 7, 6, 5, 3, 2], "down")
L.trip(N - mins(35), [3, 5, 6, 7, 8, 10, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22], "up")
t = L.trip(N - mins(30), [21, 20, 19, 18, 17, 16, 15, 14, 13, 12, 10, 8, 7, 6, 5, 3, 2], "down")
L.beacons(t + sec(30), N - mins(20))
L.lost(N - mins(20) + sec(3), N - mins(10))
L.listening(N - mins(10) + sec(2))
L.row(N - mins(10) + sec(30), 2, 17)
L.beacons(N - mins(9), N - sec(10))
r = run(L, N)
ok(r["stops"][0]["by"] and len(r.get("gaps", [])) == 2,
   "both lost links listed: the one behind the 'by' stop and the newest", got(r))

# 54. a stretch that began before what was read: "before", a lower bound
saved = ln.MAX_TAIL_BYTES
ln.MAX_TAIL_BYTES = 24 << 10
L = Log(1, N - hrs(30))
L.row(N - hrs(29), 8, 17)
L.beacons(N - hrs(29) + sec(30), N - hrs(28))
L.lost(N - hrs(28) + sec(3), N - mins(20), every=30)
L.listening(N - mins(20) + sec(2))
L.row(N - mins(19), 8, 17)
L.beacons(N - mins(18.5), N - sec(10))
r = run(L, N, tail_bytes=4096)
ln.MAX_TAIL_BYTES = saved
ok(r.get("gaps") and r["gaps"][-1]["from_at_least"] and "unheard before" in ln.render(r, N),
   "a stretch older than the read: 'before' and '>='", (r.get("gaps"), ln.render(r, N)))

# 55. a heartbeat written after "now", then the link lost: no negative age
L = Log(1, N - hrs(1))
L.row(N - mins(30), 8, 17)
L.beacons(N - mins(29.5), N - sec(5))
L.row(N + sec(2), 8, 17)
L.lost(N + sec(3), N + sec(6))
r = run(L, N)
ok(not any("for -" in p for p in r["problems"]) and r["as_of"] <= S(N) and r["last_line"] <= S(N),
   "a line after 'now': no negative age, as_of and last_line not after now",
   (r["problems"], r["as_of"], r["last_line"]))

# 56. log_lift's wall-clock restart rule firing on a 2 s stall while the board
# kept counting is no restart and nothing unheard
L = Log(1, N - hrs(1))
L.row(N - mins(40), 2, 17)
ts = L.trip(N - mins(30), [3, 5, 6], "up")
L.heartbeats(ts + sec(60), N - mins(10), 6, 17)
hb = L.last
L.mark("board restarted (board advanced 970ms while 2106ms of real time passed: %d -> %d)"
       % (L.ms(hb), L.ms(hb) + 970), hb + sec(2))
L.heartbeats(hb + sec(60), N - sec(10), 6, 17)
r = run(L, N)
ok(r["since"] == S(ts) and not r["since_at_least"] and "gaps" not in r,
   "a 'restart' the board's own clock contradicts: no stretch", got(r))

# 57. the settle rule in milliseconds: a straddle 220 ms old, stamped in the
# second before "now", is not the position
n57 = N + timedelta(milliseconds=200)
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
for i, c in enumerate(range(26, 32)):
    L.row(N - sec(20) + sec(2 * i), c, 16, 17, 19)
L.row(N - sec(1), 63, 16, 17, 19, extra=980)
r = run(L, n57, mtime=N - timedelta(milliseconds=20))
ok(r["code"] == 31 and not any("no landing" in p for p in r["problems"]),
   "a straddle 220 ms old is not shown", got(r))

# 58. hours of heartbeat rows stamped late in their second, between beacons
# stamped to the second: "since" must not creep (a row at .900 then a beacon
# in the same second is a step back of 0.9 s, which must not be lost)
L = Log(1, N - hrs(4))
L.row(N - hrs(3) - mins(50), 2, 17)
ts = L.trip(N - hrs(3) - mins(40), [3, 5, 6, 7, 8], "up")
t = ts + sec(60)
while t <= N - sec(10):
    L.row(t, 8, 17, extra=900)          # the 60 s heartbeat row at .900 ...
    L.beacon(t)                         # ... and the 30 s beacon due the same moment
    t += sec(60)
r = run(L, N)
ok(r["since"] == S(ts) and r["live"] and abs(r["last_heard_age_s"] - 50) < 0.6,
   "late-in-the-second rows do not make times creep", got(r))

# 59. the PC clock set back and forward again between two rows, then the
# board loses power before a second row could confirm anything: the board's
# count across the step back settles both
L = Log(1, N - hrs(2))
L.row(N - hrs(1) - mins(50), 2, 17)
ts = L.trip(N - hrs(1) - mins(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(1), 8, 17)
hb = L.last
L.set_clock(hb + sec(5), -600)
L.beacon(hb + sec(15))
L.set_clock(hb + sec(45), 0)
L.row(hb + sec(60), 8, 17)
L.quiet(hb + sec(60) + mins(10))
L.beacon(hb + sec(60) + mins(10))
L.restart(hb + sec(61) + mins(10))
L.row(hb + sec(61) + mins(10), 8, 17)
L.heartbeats(hb + sec(121) + mins(10), N - sec(10), 8, 17)
r = run(L, N)
ok(r["stops"][-1]["at"] == S(ts) and len(r.get("clock_jumps", [])) == 2
   and all(g["from"] >= S(hb + sec(60)) for g in r.get("gaps", [])),
   "back and forward, then power lost: both undone without confirming", got(r))

# --- review round 3 (10 Dec 2026) ---------------------------------------------

# 60. the PC clock set back 10 min at 00:05 during a lost link: the time of day
# goes UP (00:05:00 -> 23:55:03), which reads as a day all but minutes
M = datetime(2026, 12, 10, 0, 30, 0)
L = Log(1, M - hrs(3))
L.row(M - hrs(2) - mins(50), 2, 17)
ts = L.trip(M - hrs(2) - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), M - mins(30), 8, 17)
L.lost(L.last + sec(3), M - mins(25))
L.set_clock(M - mins(25) + sec(1), -600)
L.lost(M - mins(25) + sec(3), M - mins(20))
L.listening(M - mins(20) + sec(2))
L.heartbeats(M - mins(20) + sec(30), M - sec(10), 8, 17)
r = run(L, M - mins(10))
ok(r["stops"][-1]["at"] == S(ts - sec(600)) and r.get("clock_jumps")
   and all(g["secs"] < 3600 for g in r.get("gaps", [])),
   "set back across midnight inside a lost link: not a day early, reported", got(r))

# 61. the same set back 1 s after "listening": between two heard lines, so
# only the board's count across the lost link can bound it
L = Log(1, M - hrs(3))
L.row(M - hrs(2) - mins(50), 2, 17)
ts = L.trip(M - hrs(2) - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), M - mins(30), 8, 17)
L.lost(L.last + sec(3), M - mins(25))
L.listening(M - mins(25) + sec(2))
L.set_clock(M - mins(25) + sec(3), -600)
L.heartbeats(M - mins(25) + sec(30), M - sec(10), 8, 17)
r = run(L, M - mins(10))
ok(r["stops"][-1]["at"] == S(ts - sec(600)) and r.get("clock_jumps")
   and all(g["secs"] < 3600 for g in r.get("gaps", [])),
   "set back across midnight after 'listening': bounded by the board's count", got(r))

# 62. a 30 s correction at 00:00:10 inside a lost link (cs.step() would take a
# 30 s step back as 0 - across midnight it reads as a day all but 30 s)
L = Log(1, M - hrs(3))
L.row(M - hrs(2) - mins(50), 2, 17)
ts = L.trip(M - hrs(2) - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), M - mins(31), 8, 17)
L.lost(L.last + sec(3), M - mins(29) - sec(50))
L.set_clock(M - mins(29) - sec(49), -30)
L.lost(M - mins(29) - sec(47), M - mins(25))
L.listening(M - mins(25) + sec(2))
L.heartbeats(M - mins(25) + sec(30), M - sec(10), 8, 17)
r = run(L, M - sec(30))
ok(abs((datetime.strptime(r["stops"][-1]["at"], "%Y-%m-%d %H:%M:%S") - (ts - sec(30)))
       .total_seconds()) <= 3 and all(g["secs"] < 3600 for g in r.get("gaps", [])),
   "a 30 s set back across midnight in a lost link: not a day early", got(r))

# 63. the board power-cycled unseen during a silence, its first row heard one
# heartbeat count after its last one (300000 then 360000): not a clock jump
L = Log(1, N - hrs(1))
L.row(N - mins(50), 2, 17)
ts = L.trip(N - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(31), 8, 17)
L.restart(N - mins(30))
L.row(N - mins(30), 8, 17)
L.heartbeats(N - mins(29), N - mins(25), 8, 17)
L.quiet(N - mins(17))
L.boot, L.ms0 = N - mins(23), 89
L.row(N - mins(17), 8, 17)
L.heartbeats(N - mins(16), N - sec(10), 8, 17)
r = run(L, N)
ok("clock_jumps" not in r and r["stops"][-1]["at"] == S(ts) and r["since_at_least"]
   and any(g["why"] == "silent" for g in r.get("gaps", [])),
   "unseen restart, counts 60 s apart: a silence, not a clock jump", got(r))

# 64. a logger stalled 91 s just after a heartbeat row on a parked lift, the
# board 0.78% slow: the burst catches up, so no clock jump and no time moves
L = Log(1, N - hrs(1))
L.rate = 0.9922
L.row(N - mins(50), 2, 17)
ts = L.trip(N - mins(45), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(30), 8, 17)
S0 = L.last
L.quiet(S0 + sec(91))
L.beacon(S0 + sec(91))
L.row(S0 + sec(60), 8, 17, written=S0 + sec(91))
L.beacon(S0 + sec(91))
L.heartbeats(S0 + sec(120), N - sec(10), 8, 17)
r = run(L, N)
ok("clock_jumps" not in r and r["stops"][-1]["at"] == S(ts),
   "a 91 s stall is not a 3 s clock jump", got(r))

# 65. a clock set forward 1 h with the board 0.78% slow: corrected by the
# shift across the step itself, not the drift over the confirming window
T = N - hrs(3)
L = Log(1, T)
L.rate = 0.9922
L.row(T + sec(60), 2, 17)
L.heartbeats(T + sec(120), N - hrs(2), 2, 17)
ts = L.trip(N - hrs(2) + sec(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(90), 8, 17)
hb = L.last
L.set_clock(hb + sec(20), 3600)
L.heartbeats(hb + sec(60), N - hrs(1) - sec(10), 8, 17)
r = run(L, N)
d65 = (datetime.strptime(r["since"], "%Y-%m-%d %H:%M:%S") - (ts + hrs(1))).total_seconds()
ok(-1 <= d65 <= 1 and 3598 <= r.get("clock_jumps", [{}])[0].get("set_by_s", 0) <= 3602,
   "clock forward with a slow board: within a second", (d65, got(r)))

# 66. near the end of a trip the controller sets UP/DN for the NEXT trip
# while RUNNING is still closed: the direction is the way it came
L = Log(1, N - hrs(1))
L.row(N - mins(30), 12, 17)
t0 = N - sec(40)
for i, c in enumerate([10, 8, 7, 6, 5, 3, 2]):
    L.row(t0 + sec(2 * i), c, 16, 17, 20)
L.row(t0 + sec(13), 2, 16, 17, 19)
L.beacon(N - sec(5))
r = run(L, N)
ok(r["running"] and r["direction"] == "down" and r["floor"] == "1",
   "arriving at floor 1 going down, contacts already set for up: 'down'", got(r))

# 67. before the first code change the contacts are all there is
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
L.row(N - sec(5), 2, 16, 17, 19)
L.beacon(N - sec(2))
r = run(L, N)
ok(r["running"] and r["direction"] == "up", "just started: direction from the contacts", got(r))

# 68. a restart whose boot row is all-open, --stops 0: the restart that makes
# "since" only "at least" is still listed
L = Log(5, N - hrs(1))
L.row(N - mins(50), 1, 17)
L.beacons(N - mins(49.5), N - mins(10))
L.restart(N - mins(10) + sec(5))
L.row(N - mins(10) + sec(5), 0)
L.row(N - mins(10) + sec(6), 1, 17, extra=400)
L.beacons(N - mins(10) + sec(30), N - sec(10))
r = run(L, N, stops=0)
ok(r["since_at_least"] and "board restarted" in r.get("gaps", [{}])[-1].get("why", ""),
   "all-open boot row, --stops 0: the restart is listed", got(r))

# 69. the stretch behind a 'by' stop is kept even when newer stretches fill
# the list
L = Log(1, N - hrs(2))
L.row(N - hrs(1) - mins(30), 2, 17)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(N - hrs(1) + sec(2 * i), c, 16, 17, 19)
L.lost(N - hrs(1) + sec(9), N - mins(50))
L.listening(N - mins(50) + sec(2))
L.row(N - mins(50) + sec(4), 8, 17)
t = N - mins(45)
for k in range(3):
    end = L.trip(t, [10, 12] if k % 2 == 0 else [10, 8], "up" if k % 2 == 0 else "down")
    L.beacons(end + sec(30), end + mins(2))
    L.lost(end + mins(2) + sec(3), end + mins(3))
    L.listening(end + mins(3) + sec(2))
    L.row(end + mins(3) + sec(5), 12 if k % 2 == 0 else 8, 17)
    t = end + mins(5)
L.beacons(t, N - sec(10))
r = run(L, N)
g = r.get("gaps", [])
ok(r["stops"][0]["by"] and g and g[0]["to"] == S(N - mins(50) + sec(2))
   and len(g) == 3 and r.get("gaps_more") == 1
   and "1 other unheard stretch(es) not listed" in ln.render(r, N),
   "the 'by' stop's stretch survives the cap of 3", (r["stops"], g, r.get("gaps_more")))

# 70. one read batch: code 18 (held 872 ms by the board's clock), a 4 ms
# straddle, then code 17 - all stamped .773, read 50 ms later. Only the
# newest state waits to settle; 18 already did, by the board's own count.
L = Log(1, N - hrs(1))
L.row(N - mins(30), 37, 17)
T = N - sec(1)
m = L.ms(T)
L.raw(T - sec(3), 0, m - 3000, 20, 16, 17, 20)
L.raw(T, 773, m - 872, 18, 16, 17, 20)
L.raw(T, 773, m - 4, 19, 16, 17, 20)
L.raw(T, 773, m, 17, 16, 17, 20)
r = run(L, T + timedelta(milliseconds=823), mtime=T + timedelta(milliseconds=773))
ok(r["code"] == 18, "a state the board held 872 ms is not dropped with the newest", got(r))

# 71. a clock set back across midnight between two beacons, no row after it
# yet: only the session header can bound it (time of day goes up there)
M = datetime(2026, 12, 10, 0, 30, 0)
L = Log(1, M - hrs(3))
L.row(M - hrs(2) - mins(50), 2, 17)
ts = L.trip(M - hrs(2) - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), M - mins(25) - sec(30), 8, 17)
hb = L.last
L.set_clock(hb + sec(35), -600)
L.beacon(hb + sec(45))
r = run(L, hb + sec(50) - sec(600))
d71 = (datetime.strptime(r["stops"][-1]["at"], "%Y-%m-%d %H:%M:%S") - (ts - sec(600))).total_seconds()
ok(-20 <= d71 <= 20 and r.get("clock_jumps"), "set back across midnight, no row yet: the header bounds it",
   (d71, got(r)))

# 72. the same inside a lost link that has not come back, the header out of
# reach: two lost-link lines are never half a day apart
saved = ln.MAX_TAIL_BYTES
ln.MAX_TAIL_BYTES = 24 << 10
M = datetime(2026, 12, 10, 0, 0, 0)
L = Log(1, M - hrs(30))
L.row(M - hrs(29), 2, 17)
L.heartbeats(M - hrs(29) + sec(60), M, 2, 17)
lb = L.last
L.lost(lb + sec(3), M + mins(5))
L.set_clock(M + mins(5) + sec(1), -600)
L.lost(M + mins(5) + sec(3), M + mins(8))
r = run(L, M + mins(8) + sec(5) - sec(600), tail_bytes=4096)
ln.MAX_TAIL_BYTES = saved
d72 = (datetime.strptime(r.get("as_of", "2000-01-01 00:00:00"), "%Y-%m-%d %H:%M:%S")
       - (lb - sec(600))).total_seconds()
ok(r.get("session_started") is None and -5 <= d72 <= 5,
   "set back across midnight in an ongoing lost link, header out of reach: as of right", (d72, got(r)))

# --- review round 4 (10 Dec 2026) ---------------------------------------------

def long_silence(now, unseen_count_s, midnight=False):
    """A young board (restarted, seen), then 13 h with no line at all, during
    which it is power-cycled unseen; heard again with this count."""
    L = Log(1, now - hrs(15))
    L.row(now - hrs(14) - mins(50), 2, 17)
    ts = L.trip(now - hrs(14) - mins(40), [3, 5, 6, 7, 8], "up")
    L.heartbeats(ts + sec(60), now - hrs(14), 8, 17)
    L.restart(now - hrs(14) + sec(10))
    L.row(now - hrs(14) + sec(10), 8, 17)
    L.heartbeats(now - hrs(13) - mins(59) + sec(10), now - hrs(13) - mins(55), 8, 17)
    L.quiet(now - mins(55))
    L.boot, L.ms0 = now - mins(55) - sec(unseen_count_s), 89
    L.row(now - mins(55), 8, 17)
    L.heartbeats(now - mins(54), now - sec(10), 8, 17)
    return L, ts


# 73. 13 h with no line (no midnight inside), the board power-cycled unseen an
# hour before it is heard again: a silence, not a PC clock set back 11h55m
D = datetime(2026, 12, 10, 20, 0, 0)
L, ts = long_silence(D, 3600)
r = run(L, D)
ok("clock_jumps" not in r and r["stops"][-1]["at"] == S(ts)
   and any(g["secs"] > 40000 for g in r.get("gaps", [])),
   "13 h silence with an unseen restart: kept as a silence", got(r))

# 74. the same across midnight
D = datetime(2026, 12, 11, 8, 0, 0)
L, ts = long_silence(D, 3600)
r = run(L, D)
ok("clock_jumps" not in r and r["stops"][-1]["at"] == S(ts),
   "13 h silence across midnight with an unseen restart: the stop on its day", got(r))

# 75. the same with the new count one heartbeat above the old (300000 then
# 360000): the board's two counts 60 s apart say nothing across a restart
D = datetime(2026, 12, 10, 20, 0, 0)
L, ts = long_silence(D, 360)
r = run(L, D)
ok("clock_jumps" not in r and r["stops"][-1]["at"] == S(ts),
   "13 h silence, unseen restart, counts 60 s apart: still a silence", got(r))

# 76. after a lost link two rows 210 ms apart, the second still settling: the
# first is the position, current - not LAST KNOWN as of before the loss
L = Log(1, N - hrs(1))
L.row(N - mins(40), 8, 17)
L.heartbeats(N - mins(39), N - mins(25), 8, 17)
L.lost(L.last + sec(3), N - sec(3))
L.listening(N - sec(2))
T = N - sec(1)
m = L.ms(T)
L.raw(T, 760, m + 760, 12, 17)
L.raw(T, 970, m + 970, 12)
r = run(L, T + timedelta(milliseconds=990), mtime=T + timedelta(milliseconds=970))
ok(r["live"] and r["floor"] == "9" and r["since_at_least"],
   "a state kept as settled is current, not dated before the loss", got(r))

# 77. a 100 s logger stall: the car ran 8 -> 12 and stood 60 s meanwhile, all
# written at once with its heartbeat; read 150 ms later. The board held the
# stop 60 s by its own clock, so it is the position at once.
L = Log(1, N - hrs(1))
L.row(N - mins(40), 2, 17)
ts = L.trip(N - mins(30), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - mins(10), 8, 17)
S0 = L.last
W = S0 + sec(110)
L.quiet(W)
m = L.ms(S0)
L.raw(W, 0, m + 40000, 10, 16, 17, 19)
L.raw(W, 0, m + 42000, 12, 16, 17, 19)
L.raw(W, 0, m + 44000, 12, 17)
L.raw(W, 1, m + 104000, 12, 17)
r = run(L, W + timedelta(milliseconds=150), mtime=W + timedelta(milliseconds=1))
ok(r["live"] and r["floor"] == "9" and not r["running"],
   "a burst whose stop the board held 60 s: parked at floor 9 at once", got(r))

# 78. the PC clock set forward 10 min while the logger stalls 70 s, the board
# 0.78% slow: the late row's lateness is not taken for clock
L = Log(1, N - hrs(2))
L.rate = 0.9922
L.row(N - hrs(1) - mins(50), 2, 17)
ts = L.trip(N - hrs(1) - mins(40), [3, 5, 6, 7, 8], "up")
L.heartbeats(ts + sec(60), N - hrs(1), 8, 17)
hb = L.last
L.set_clock(hb + sec(5), 600)
L.quiet(hb + sec(70))
L.beacon(hb + sec(70))
L.row(hb + sec(60), 8, 17, written=hb + sec(70))
L.heartbeats(hb + sec(120), N - sec(610), 8, 17)
r = run(L, N)
d78 = (datetime.strptime(r["since"], "%Y-%m-%d %H:%M:%S") - (ts + sec(600))).total_seconds()
ok(abs(d78) <= 4, "a clock set during a stall: within the board's drift", (d78, got(r)))

# 79. UP and DN shorted together: both closed across every code change is a
# fault, flagged mid-trip; the controller's pre-set at the arrival code is not
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
t0 = N - sec(20)
for i, c in enumerate([3, 5, 6, 7]):
    L.row(t0 + sec(2 * i), c, 16, 17, 19, 20)
L.beacon(N - sec(5))
r = run(L, N)
ok(r["direction"] == "up" and any("contradict" in p for p in r["problems"]),
   "UP+DN short mid-trip: direction from the codes, and flagged", got(r))
L = Log(1, N - hrs(1))
L.row(N - mins(30), 12, 17)
t0 = N - sec(40)
for i, c in enumerate([10, 8, 7, 6, 5, 3, 2]):
    L.row(t0 + sec(2 * i), c, 16, 17, 20)
L.row(t0 + sec(13), 2, 16, 17, 19, 20)
L.row(t0 + sec(13), 2, 16, 17, 19, extra=400)
L.beacon(N - sec(5))
r = run(L, N)
ok(r["direction"] == "down" and not any("contradict" in p for p in r["problems"]),
   "both closed 400 ms at the arrival code (next-trip pre-set): not a fault", got(r))

# 80. an all-open run longer than the first read reaches back past it to the
# restart behind "at least" (--stops 0)
L = Log(5, N - hrs(1))
L.row(N - mins(50), 1, 17)
L.beacons(N - mins(49.5), N - mins(20))
L.restart(N - mins(20) + sec(5))
L.row(N - mins(20) + sec(5), 0)
L.heartbeats(N - mins(19) + sec(5), N - mins(10), 0)
L.row(N - mins(10) + sec(1), 1, 17)
L.beacons(N - mins(9) - sec(30), N - sec(10))
r = run(L, N, stops=0, tail_bytes=1400)
ok(r["since_at_least"] and "board restarted" in r.get("gaps", [{}])[-1].get("why", ""),
   "a long all-open run: read further back, the restart listed", got(r))

# 81. the first line back after a silence is itself a row, still settling
L = Log(1, N - hrs(1))
L.row(N - mins(40), 8, 17)
L.beacons(N - mins(39.5), N - mins(6))
L.quiet(N - sec(1))
L.raw(N - sec(1), 900, L.ms(N - sec(1)) + 900, 12, 17)
r = run(L, N, mtime=N - timedelta(milliseconds=100))
ok(any("still settling" in p for p in r["problems"]),
   "a row closing the stretch, still settling, says so", r["problems"])

# 82. a trip that started after "now" was taken (rows written while this ran):
# as of now the car was still parked
L = Log(1, N - hrs(1))
L.row(N - mins(30), 2, 17)
L.beacons(N - mins(29.5), N - sec(5))
L.row(N + sec(2), 3, 16, 17, 19)
L.row(N + sec(4), 5, 16, 17, 19)
r = run(L, N)
ok(not r["running"] and r["floor"] == "1", "two states written after now: not yet, as of now", got(r))

# 37. --stops is capped
ok(len(ln.status(1, procs=HERE, now=N, quick=True, stops=10 ** 6).get("stops", [])) <= ln.MAX_STOPS,
   "--stops is capped at MAX_STOPS")

print("\n%d failure(s)" % fails)
sys.exit(1 if fails else 0)
