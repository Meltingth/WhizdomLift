"""capture_status.py verdicts, including the ones --follow introduces."""
import tempfile
import os
import sys

# repo root, not this file's directory
sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime, timedelta

import capture_status as cs

os.chdir(tempfile.mkdtemp())


def write(lift, *, start="2026-09-12 10:00:00", port="COM7", beacon=1,
          last_age=5, stopped=False, restarts=0, linklost=0,
          rebind_to=None, wrong_board=None, searching=False, busy=False,
          listening_after=False):
    def t(age):
        return (datetime.now() - timedelta(seconds=age)).strftime("%H:%M:%S")
    L = ["# lift: %d" % lift, "",
         "===== capture started %s  lift=%d  port=%s =====" % (start, lift, port),
         "--- listening (one-way) 10:00:05 ---"]
    if beacon is not None:
        L.append("--- FW IODebug 1.2.2 2026-08-31 LIFT=%d 10:00:35 ---" % beacon)
    for i in range(restarts):
        L.append("--- board restarted (clock went backwards: 999 -> 89) 10:0%d:00 ---" % i)
    for i in range(linklost):
        L.append("--- link lost 10:0%d:10: GetOverlappedResult failed ---" % i)
    L.append("%s.001    123456  FFFFFFF7F7FFF  D17,D25" % t(last_age + 1))
    if wrong_board:
        L.append("--- wrong board on %s: it says Lift %s, this capture is "
                 "Lift %d %s ---" % (port, wrong_board, lift, t(last_age)))
    if searching:
        L.append("--- searching for Lift %d: COM7=claimed COM9=silent %s ---"
                 % (lift, t(last_age)))
    if busy:
        L.append("--- %s is held by another program - waiting up to 120s for it %s ---"
                 % (port, t(last_age)))
    if listening_after:
        L.append("--- listening (one-way) %s ---" % t(last_age))
    if rebind_to:
        L.append("--- rebound to %s (was %s) %s ---" % (rebind_to, port, t(last_age)))
        L.append("--- FW IODebug 1.2.2 2026-08-31 LIFT=%d %s ---" % (lift, t(last_age)))
        L.append("%s.001    123999  FFFFFFF7F7FFF  D17,D25" % t(last_age))
    if stopped:
        L.append("===== capture stopped 2026-09-12 11:00:00, 1 changes in "
                 "60.0 min, 0 rejected =====")
    open("capture_lift_%d.log" % lift, "w", encoding="utf-8").write("\n".join(L) + "\n")


HERE = {"1": {"pid": 11, "port": "COM7"}}
MOVED = {"1": {"pid": 11, "port": "COM9"}}

CASES = [
    ("healthy",                       dict(), HERE, "CAPTURING"),
    # a log nobody has written for minutes, and no process: really stopped
    ("no process, stale log",         dict(last_age=600), {}, "STOPPED"),
    # a log written seconds ago with no visible process and no pid file is
    # a task-started capture hiding its command line - unproven, not stopped
    ("no process, fresh log",         dict(), {}, "CAPTURING?"),
    ("stale, alive",                  dict(last_age=600), HERE, "STALE"),
    ("foreign board id in beacon",    dict(beacon=9), HERE, "DEGRADED"),
    ("no beacon at all",              dict(beacon=None), HERE, "DEGRADED"),
    ("port disagrees with header",    dict(), MOVED, "DEGRADED"),
    ("stopped yet alive",             dict(stopped=True), HERE, "DEGRADED"),
    ("restarts recorded",             dict(restarts=2, linklost=1), HERE, "CAPTURING"),
    # --- what --follow adds ---------------------------------------------
    ("followed its board to COM9",    dict(rebind_to="COM9"), MOVED, "CAPTURING"),
    ("followed, but process on the old port",
                                      dict(rebind_to="COM9"), HERE, "DEGRADED"),
    ("mid-search, quiet for minutes", dict(searching=True, last_age=400),
                                      HERE, "SEARCHING"),
    # a fresh search line is still not a recording capture
    ("mid-search, line seconds ago",  dict(searching=True), HERE, "SEARCHING"),
    ("search line, then silence",     dict(searching=True, last_age=900),
                                      HERE, "STALE"),
    # waiting out a port another program holds, before the first arm
    ("waiting for a busy port",       dict(busy=True, last_age=100), HERE, "WAITING"),
    ("busy marker, then silence",     dict(busy=True, last_age=400), HERE, "STALE"),
    # the wait ended: the port opened and the board answered
    ("waited, then listening",        dict(busy=True, listening_after=True), HERE, "CAPTURING"),
    ("searched, then listening",      dict(searching=True, listening_after=True), HERE, "CAPTURING"),
    ("saw a foreign board, then followed",
                                      dict(wrong_board="2", rebind_to="COM9"),
                                      MOVED, "CAPTURING"),
]

fails = 0
for name, kw, procs, want in CASES:
    write(1, **kw)
    got, notes = cs.check(1, procs)
    ok = got == want
    fails += 0 if ok else 1
    print("%-4s %-38s want %-10s got %-10s" % ("ok" if ok else "FAIL", name,
                                               want, got))
    if not ok:
        for n in notes:
            print("        " + n)

# the rebind must be visible in the report, not just silently accepted
write(1, rebind_to="COM9", wrong_board="2")
_, notes = cs.check(1, MOVED)
joined = " | ".join(notes)
for must in ("followed its board 1 time", "rebound to COM9", "foreign board"):
    ok = must in joined
    fails += 0 if ok else 1
    print("%-4s report mentions %r" % ("ok" if ok else "FAIL", must))

# --- a logger the Scheduled Task started: command line hidden, pid file live --
# This branch used to answer CAPTURING on the pid alone, before looking at the
# log at all.
real_pid_alive = cs.pid_alive
cs.pid_alive = lambda lift: 4242
for name, kw, want in [
    ("hidden process, healthy log",       dict(), "CAPTURING"),
    ("hidden process, silent for 10 min", dict(last_age=600), "STALE"),
    ("hidden process, still searching",   dict(searching=True), "SEARCHING"),
    ("hidden process, no beacon",         dict(beacon=None), "DEGRADED"),
    ("hidden process, waiting for its port", dict(busy=True), "WAITING"),
]:
    write(1, **kw)
    got, notes = cs.check(1, {})
    ok = got == want
    fails += 0 if ok else 1
    print("%-4s %-38s want %-10s got %-10s" % ("ok" if ok else "FAIL", name,
                                               want, got))
    if not ok:
        for n in notes:
            print("        " + n)
cs.pid_alive = real_pid_alive

# a held lock with no usable pid file is still a live logger (the launcher
# reads it the same way) - not STOPPED, not "restart it"
real_lock = cs.lift_lock_held
cs.pid_alive = lambda lift: None
cs.lift_lock_held = lambda lift: True
write(1)
got, notes = cs.check(1, {})
ok = got == "CAPTURING" and any("lock is held" in n for n in notes)
fails += 0 if ok else 1
print("%-4s %-38s want %-10s got %-10s" % ("ok" if ok else "FAIL",
      "lock held, pid file missing", "CAPTURING", got))
cs.pid_alive, cs.lift_lock_held = real_pid_alive, real_lock

# --- age from the file's mtime, and position code 0 --------------------------
# These run at a fixed "now", with the log's mtime set to its last line as the
# line-buffered logger leaves it. The old secs_ago() folded every gap over 12 h
# into a negative one, so a logger silent 12-24 h - or no logger at all - read
# as fresh; and a car whose six position contacts all read open (code 0, no
# landing has it) was CAPTURING for 23 h on Lift 3, 11-12 Nov 2026.
real_now = cs._now


def mask(*closed):
    m = (1 << 52) - 1
    for p in closed:
        m &= ~(1 << (p - 2))          # bit 0 is D2, active low
    return "%013X" % m


def row(at, *closed, ms=123456):
    return "%s.001  %10d  %s  %s" % (at.strftime("%H:%M:%S"), ms, mask(*closed),
                                     ",".join("D%d" % p for p in closed) or "-")


def beacons(frm, to):
    out, t = [], frm
    while t <= to:
        out.append("--- FW IODebug 1.2.2 2026-08-31 LIFT=1 %s ---" % t.strftime("%H:%M:%S"))
        t += timedelta(seconds=30)
    return out


def case(name, now, start, body, last, procs, want, must=(), mustnot=()):
    global fails
    L = ["# lift: 1", "",
         "===== capture started %s  lift=1  port=COM7 =====" % start.strftime("%Y-%m-%d %H:%M:%S"),
         "--- listening (one-way) %s ---" % start.strftime("%H:%M:%S"),
         "--- FW IODebug 1.2.2 2026-08-31 LIFT=1 %s ---" % start.strftime("%H:%M:%S")] + body
    open("capture_lift_1.log", "w", encoding="utf-8").write("\n".join(L) + "\n")
    os.utime("capture_lift_1.log", (last.timestamp(), last.timestamp()))
    cs._now = lambda: now
    got, notes = cs.check(1, procs)
    joined = " | ".join(notes)
    missing = [m for m in must if m not in joined] + \
        ["NOT " + m for m in mustnot if m in joined]
    ok = got == want and not missing
    fails += 0 if ok else 1
    print("%-4s %-38s want %-10s got %-10s%s" % ("ok" if ok else "FAIL", name, want, got,
          "  missing %r" % missing if missing else ""))
    if not ok:
        for n in notes:
            print("        " + n)


N = datetime(2026, 12, 10, 10, 46, 0)
F1 = (17, 25)                          # SAFETY closed, code 2 = floor 1
H, M, S = (lambda n: timedelta(hours=n)), (lambda n: timedelta(minutes=n)), \
    (lambda n: timedelta(seconds=n))

m0 = datetime(2026, 12, 10, 0, 0, 20)
case("fresh line, just after midnight", m0, m0 - H(1), [row(m0 - S(30), *F1)],
     m0 - S(30), HERE, "CAPTURING")
for hours, want in ((0.5, "1800s"), (13, "13.0 h"), (20, "20.0 h"), (25, "25.0 h")):
    last = N - H(hours)
    case("silent %s h, process alive" % hours, N, last - H(1), [row(last, *F1)], last,
         HERE, "STALE", ("%s ago" % want,))
case("clock stepped back 2 min", N, N - H(1), [row(N + M(2), *F1)], N + M(2), HERE,
     "CAPTURING")
cs.pid_alive = lambda lift: 4242
case("hidden process, silent 20 h", N, N - H(21), [row(N - H(20), *F1)], N - H(20),
     {}, "STALE", ("20.0 h ago",))
cs.pid_alive = lambda lift: None
case("no process, silent 20 h", N, N - H(21), [row(N - H(20), *F1)], N - H(20),
     {}, "STOPPED")
cs.pid_alive = real_pid_alive

# code 0
case("code 0 for 10 min", N, N - H(1),
     [row(N - M(20), *F1), row(N - M(10), 17)] + beacons(N - M(10) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("position code 0 for 600s", "closed now: D17"))
case("code 0 for 30 s", N, N - H(1),
     [row(N - M(20), *F1), row(N - S(30), 17)] + beacons(N - S(20), N - S(10)),
     N - S(10), HERE, "CAPTURING")
case("code 0 for 2 ms between floors", N, N - H(1),
     [row(N - M(5), 17, 24), row(N - M(5), 17), row(N - M(5), *F1)]
     + beacons(N - M(5) + S(30), N - S(10)), N - S(10), HERE, "CAPTURING")
case("code 0, then a floor again", N, N - H(1),
     [row(N - M(20), 17)] + beacons(N - M(20) + S(30), N - M(5))
     + [row(N - M(5), 17, 24, 25)] + beacons(N - M(5) + S(30), N - S(10)),
     N - S(10), HERE, "CAPTURING")
m30 = datetime(2026, 12, 10, 0, 30, 0)
case("code 0 since 23:00, across midnight", m30, m30 - H(3),
     [row(m30 - M(100), *F1), row(m30 - M(90), 17)]
     + beacons(m30 - M(90) + S(30), m30 - S(30)),
     m30 - S(30), HERE, "DEGRADED", ("position code 0 for 1.5 h", "since 2026-12-09 23:00:00"))
n12 = datetime(2026, 11, 12, 10, 46, 0)
case("Lift 3, 11-12 Nov: code 0 for 23 h", n12, datetime(2026, 11, 11, 8, 0, 0),
     [row(datetime(2026, 11, 11, 11, 40), 17, 25, 26, 27, 29),
      row(datetime(2026, 11, 11, 11, 46), 17)]
     + beacons(datetime(2026, 11, 11, 11, 46, 30), n12 - S(30)),
     n12 - S(30), HERE, "DEGRADED", ("position code 0 for 23.0 h", "since 2026-11-11 11:46:00"))
case("every contact open for 12 min", N, N - H(1),
     [row(N - M(30), *F1), row(N - M(12))] + beacons(N - M(12) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("closed now: none",))
# Only what was heard counts as code 0: the last state before a silence is not
# "held" through it (CLAUDE.md 6.15 item 2) - review round 1 caught 20.2 h here.
case("code 0 and then silent 20 h", N, N - H(21),
     [row(N - H(20) - M(10), 17)] + beacons(N - H(20) - M(10) + S(30), N - H(20)),
     N - H(20), HERE, "STALE", ("position code 0 for at least 600s",
                                "nothing heard from the board for the last 20.0 h",
                                "closed at the last row", "20.0 h ago"))
cs.pid_alive = lambda lift: None
case("no process, log ended 3 days ago at code 0", N, N - H(80),
     [row(N - H(74) - M(2), 17)] + beacons(N - H(74) - M(2) + S(30), N - H(74))
     + ["===== capture stopped 2026-12-07 08:46:00, 1 changes in 360.0 min, 0 rejected ====="],
     N - H(74), {}, "STOPPED", ("position code 0 for at least 120s",))
cs.pid_alive = real_pid_alive

# Mains pickup on an open position wire (CLAUDE.md 6.9): a 2 ms non-zero row
# every 50 s used to restart the count, so a 2-hour outage read CAPTURING.
t0 = N - H(2)
blips = [row(t0 - M(5), *F1, ms=1000), row(t0, 17, ms=301000)]
t = t0 + S(50)
while t < N - S(20):
    k = int((t - t0).total_seconds() * 1000) + 301000
    blips += [row(t, 17, 27, ms=k), row(t, 17, ms=k + 2)]
    blips += beacons(t + S(20), t + S(20))
    t += S(50)
case("code 0 for 2 h, with 2 ms induction blips", N, N - H(3), blips, t - S(30),
     HERE, "DEGRADED", ("position code 0 for 2.0 h", "since 2026-12-10 08:46:00",
                        "closed now: D17"))
case("two-wire blip, 3 ms", N, N - H(1),
     [row(N - M(20), *F1, ms=1), row(N - M(10), 17, ms=1000)]
     + beacons(N - M(10) + S(30), N - M(5))
     + [row(N - M(5), 17, 27, ms=301000), row(N - M(5), 17, 26, 27, ms=301001),
        row(N - M(5), 17, ms=301003)] + beacons(N - M(5) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("position code 0 for 600s",))
case("code 0, then a real floor held 300 ms", N, N - H(1),
     [row(N - M(10), 17, ms=1000)] + beacons(N - M(10) + S(30), N - M(5))
     + [row(N - M(5), 17, 25, ms=301000), row(N - M(5), 17, 24, 25, ms=301300)]
     + beacons(N - M(5) + S(30), N - S(10)),
     N - S(10), HERE, "CAPTURING")

# a lost link and a search are not observed code 0
case("code 0, then link lost and 40 min searching", N, N - H(1),
     [row(N - M(45), 17)] + beacons(N - M(45) + S(30), N - M(40))
     + ["--- link lost %s: GetOverlappedResult failed ---"
        % (N - M(40) + S(10)).strftime("%H:%M:%S")]
     + ["--- searching for Lift 1: COM7=silent %s ---" % (N - M(40) + S(20) + M(k)).strftime("%H:%M:%S")
        for k in range(40)],
     N - M(40) + S(20) + M(39), HERE, "SEARCHING",
     ("position code 0 for at least 310s", "the board is not being heard (search)",
      "time with nothing heard"))
case("already code 0 when the session began", N, N - M(5),
     [row(N - M(5) + S(2), 17)] + beacons(N - M(5) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("position code 0 for at least 298s",
                                    "since before", "first row already had no landing"))

# the PC clock jumping inside a code-0 run must not add a day
case("clock steps back 10 min inside a code-0 run", N, N - H(1),
     [row(N - M(30), 17)] + beacons(N - M(30) + S(30), N - M(15))
     + beacons(N - M(25), N - S(10)), N - S(10), HERE, "DEGRADED",
     ("position code 0 for at least 2400s", "2026-12-10 10:16:00"))
case("clock jumps forward 1 h inside a code-0 run", N, N - H(2),
     [row(N - M(90), 17)] + beacons(N - M(90) + S(30), N - M(80))
     + beacons(N - M(20), N - S(10)), N - S(10), HERE, "DEGRADED",
     ("position code 0 for at least 1800s",))

# A logger whose link is lost writes "link lost HH:MM:SS: ..." every 3 s; that
# keeps the mtime fresh, and its last real line, exactly a day and 30 s old,
# then read as 30 s old.
lost_at = N - H(24) - S(30)
case("link lost for a day and 30 s", N, lost_at - H(1),
     [row(lost_at - M(5), *F1)] + beacons(lost_at - M(5) + S(30), lost_at)
     + ["--- link lost %s: ClearCommError failed ---" % (lost_at + M(k) + S(3)).strftime("%H:%M:%S")
        for k in range(24 * 60)] +
     ["--- link lost %s: ClearCommError failed ---" % (N - S(5)).strftime("%H:%M:%S")],
     N - S(5), HERE, "STALE", ("its link is lost", "24.0 h"))
case("newest line stamped in the future", N, N - H(1), [row(N + M(10), *F1)],
     N + M(10), HERE, "CAPTURING", ("stamped 600s in the future",))

# --- codes 48-63: no landing either (the top is 47, Lift 5) ---------------
# Relays pass through them between floors (31 -> 32 can show 63) for 1-3 ms;
# across every log since August they appear ~60,000 times, never for a second.
ALL6 = (24, 25, 26, 27, 28, 29)
case("code 63 (all six closed) for 10 min", N, N - H(1),
     [row(N - M(20), *F1), row(N - M(10), 17, *ALL6)] + beacons(N - M(10) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("position code 63 for 600s", "all six position contacts"))
case("code 55 (VS6 + VS7 closed) for 10 min", N, N - H(1),
     [row(N - M(20), *F1), row(N - M(10), 17, 24, 25, 26, 28, 29)]
     + beacons(N - M(10) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("position code 55 for 600s", "VS6 and VS7"))
case("63 for 2 ms between 31 and 32", N, N - H(1),
     [row(N - M(5), 17, 24, 25, 26, 27, 28, ms=1000), row(N - M(5), 17, *ALL6, ms=1002),
      row(N - M(5), 17, 29, ms=1003)] + beacons(N - M(5) + S(30), N - S(10)),
     N - S(10), HERE, "CAPTURING")
case("code 47, Lift 5's top landing, for 10 min", N, N - H(1),
     [row(N - M(10), 17, 24, 25, 26, 27, 29)] + beacons(N - M(10) + S(30), N - S(10)),
     N - S(10), HERE, "CAPTURING", (), ("!! position code",))
case("code 0 for 5 min, then 63 for 5 min", N, N - H(1),
     [row(N - M(20), *F1), row(N - M(10), 17, ms=1000)] + beacons(N - M(10) + S(30), N - M(5))
     + [row(N - M(5), 17, *ALL6, ms=301000)] + beacons(N - M(5) + S(30), N - S(10)),
     N - S(10), HERE, "DEGRADED", ("position code 63 for 600s",))
blips63 = [row(t0 - M(5), *F1, ms=1000), row(t0, 17, *ALL6, ms=301000)]
t = t0 + S(50)
while t < N - S(20):
    k = int((t - t0).total_seconds() * 1000) + 301000
    blips63 += [row(t, 17, 29, ms=k), row(t, 17, *ALL6, ms=k + 2)]
    blips63 += beacons(t + S(20), t + S(20))
    t += S(50)
case("code 63 for 2 h, with 2 ms dips to 32", N, N - H(3), blips63, t - S(30),
     HERE, "DEGRADED", ("position code 63 for 2.0 h", "since 2026-12-10 08:46:00"))

# --- review round 2 ---
# The "since" date is what somebody uses to ask who was at the cabinet (9.7).
# Dated from heard time alone it came out a day late - in the future - once
# 23 h or more went unheard.
def lost_lines(frm, to, every=60):
    out, t = [], frm
    while t <= to:
        out.append("--- link lost %s: ClearCommError failed ---" % t.strftime("%H:%M:%S"))
        t += timedelta(seconds=every)
    return out


n10 = datetime(2026, 12, 10, 12, 0, 0)
z9 = datetime(2026, 12, 9, 12, 28, 0)
case("code 0, then link lost 23.5 h", n10, z9 - H(1),
     [row(z9 - M(10), *F1), row(z9, 17)] + beacons(z9 + S(30), z9 + M(2))
     + lost_lines(z9 + M(2) + S(3), n10 - S(1)), n10 - S(1) - S(57), HERE, "STALE",
     ("position code 0 for at least 123s", "since 2026-12-09 12:28:00", "its link is lost"))
z7 = datetime(2026, 12, 7, 11, 58, 0)
case("code 0, then link lost 3 days", n10, z7 - H(1),
     [row(z7 - M(10), *F1), row(z7, 17)] + beacons(z7 + S(30), z7 + M(2))
     + lost_lines(z7 + M(2) + S(3), n10 - M(1)), n10 - M(1), HERE, "STALE",
     ("since 2026-12-07 11:58:00", "72.0 h"))
nb = datetime(2026, 12, 10, 11, 50, 10)
zb = datetime(2026, 12, 9, 12, 0, 0)
case("code 0, board silent 23.5 h, back at code 0", nb, zb - H(1),
     [row(zb - M(30), *F1), row(zb, 17)] + beacons(zb + S(30), zb + M(2))
     + ["--- board restarted (clock went backwards: 7200000 -> 89) 11:32:00 ---",
        row(datetime(2026, 12, 10, 11, 32, 1), 17, ms=1089)]
     + beacons(datetime(2026, 12, 10, 11, 32, 30), nb - S(10)), nb - S(10), HERE,
     "DEGRADED", ("since 2026-12-09 12:00:00", "time with nothing heard"))
# a PC clock pulled back 10 min during a 33 s link loss is not a day
nc = datetime(2026, 12, 10, 9, 50, 34)
case("clock pulled back during a link loss", nc, nc - H(1),
     [row(datetime(2026, 12, 10, 9, 55), *F1)]
     + beacons(datetime(2026, 12, 10, 9, 55, 30), datetime(2026, 12, 10, 10, 0))
     + lost_lines(datetime(2026, 12, 10, 10, 0, 3), datetime(2026, 12, 10, 10, 0, 6), 3)
     + lost_lines(datetime(2026, 12, 10, 9, 50, 9), datetime(2026, 12, 10, 9, 50, 33), 3),
     nc - S(1), HERE, "CAPTURING", ("last line 10:00:00 (31s ago)",), ("h ago",))
# "rebound to" is written before the new port is checked; a check that fails
# 75 s later heard nothing, so code 0 heard for 53 s stays under the minute
case("rebound whose check failed is not hearing the board", N, N - H(1),
     [row(N - M(20), *F1), row(N - S(300), 17),
      "--- FW IODebug 1.2.2 2026-08-31 LIFT=1 %s ---" % (N - S(280)).strftime("%H:%M:%S"),
      "--- FW IODebug 1.2.2 2026-08-31 LIFT=1 %s ---" % (N - S(250)).strftime("%H:%M:%S"),
      "--- link lost %s: ClearCommError failed ---" % (N - S(247)).strftime("%H:%M:%S"),
      "--- searching for Lift 1: COM9=1 %s ---" % (N - S(240)).strftime("%H:%M:%S"),
      "--- rebound to COM9 (was COM7) %s ---" % (N - S(230)).strftime("%H:%M:%S"),
      "--- link lost %s: no ST lines in 75s ---" % (N - S(155)).strftime("%H:%M:%S"),
      "--- searching for Lift 1: COM9=silent %s ---" % (N - S(20)).strftime("%H:%M:%S")],
     N - S(20), {"1": {"pid": 11, "port": "COM9"}}, "SEARCHING", (), ("!! position code 0",))

# without an mtime the stamp alone still cannot be from the future
cs._now = lambda: N
for back, want in ((13 * 3600, 13 * 3600), (20 * 3600, 20 * 3600), (90, 90)):
    got = cs.secs_ago((N - timedelta(seconds=back)).strftime("%H:%M:%S"))
    ok = got == want
    fails += 0 if ok else 1
    print("%-4s %-52s want %-6s got %s" % ("ok" if ok else "FAIL",
          "secs_ago, no mtime, line %d s old" % back, want, got))
# a stamp 5 s in the future across midnight is 5 s early, not a day old
got = cs.secs_ago("00:00:03", None, datetime(2026, 12, 10, 23, 59, 58))
fails += 0 if got == -5 else 1
print("%-4s %-52s want %-6s got %s" % ("ok" if got == -5 else "FAIL",
      "secs_ago, stamp 5 s ahead across midnight", -5, got))
cs._now = real_now

# --- pid_alive: a reused pid is not the logger that wrote the file -----------
# Real process, real pid file. The writer of a pid file existed when it wrote
# it, so a process created after the file's mtime has only inherited the
# number - start_captures.ps1 applies the same rule.
import subprocess
import time
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
try:
    time.sleep(0.5)
    with open("capture_lift_1.pid", "w", encoding="utf-8") as fh:
        fh.write(str(sleeper.pid))
    # The slack depends on how soon after boot the file was written: 300 s in
    # the first BOOT_CLOCK_WINDOW_S (clock corrections), 5 s after. Both
    # regimes are forced here, so the result does not depend on the uptime.
    real_window = cs.BOOT_CLOCK_WINDOW_S
    for name, window, back, want in [
        ("pid file written after the process started", 0, 0, sleeper.pid),
        ("near boot: process 200 s newer - clock slack", 10 ** 9, 200, sleeper.pid),
        ("near boot: process 900 s newer - reused pid", 10 ** 9, 900, None),
        ("later: process 30 s newer - reused pid", 0, 30, None),
    ]:
        cs.BOOT_CLOCK_WINDOW_S = window
        t = time.time() - back
        os.utime("capture_lift_1.pid", (t, t))
        got = cs.pid_alive(1)
        ok = got == want
        fails += 0 if ok else 1
        print("%-4s %-52s want %-6s got %s" % ("ok" if ok else "FAIL", name, want, got))
    cs.BOOT_CLOCK_WINDOW_S = real_window
    t = time.time() - 900
    os.utime("capture_lift_1.pid", (t, t))
    # A held lock settles it, whatever the times say: a logger is alive.
    holder = subprocess.Popen([sys.executable, "-c",
        "import msvcrt, os, sys, time; fd = os.open('capture_lift_1.lock', os.O_RDWR | os.O_CREAT); "
        "msvcrt.locking(fd, msvcrt.LK_NBLCK, 1); print('held', flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE, text=True)
    try:
        holder.stdout.readline()
        got = cs.pid_alive(1)
        ok = got == sleeper.pid
        fails += 0 if ok else 1
        print("%-4s %-52s want %-6s got %s" % ("ok" if ok else "FAIL",
              "lock held: alive even with a 900 s-old pid file", sleeper.pid, got))
    finally:
        holder.kill()
        holder.wait()
    got = cs.lift_lock_held(1)
    fails += 0 if got is False else 1
    print("%-4s %-52s want %-6s got %s" % ("ok" if got is False else "FAIL",
          "lock released by its dead holder", False, got))
finally:
    sleeper.kill()
    sleeper.wait()
    os.remove("capture_lift_1.pid")
    try:
        os.remove("capture_lift_1.lock")
    except OSError:
        pass

print("\n%d failure(s)" % fails)
sys.exit(1 if fails else 0)
