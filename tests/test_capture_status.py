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
