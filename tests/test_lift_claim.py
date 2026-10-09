"""One logger per lift, a pid file that dies with its logger, and a busy port
waited out - run as real log_lift.py processes against FAKE serial ports.

Opens no serial port. log_lift.py puts <its own folder>/vendor first on
sys.path, so a copy of it in a temporary folder whose vendor/ holds the fake
package below imports the fake and nothing else; every child prints
serial.__file__ into its log folder before a scenario is trusted.

    python tests/test_lift_claim.py

The bugs these pin (docs/ops/2026-10-09_capture_without_logon.md):
  P5  a second logger overwrote the live one's pid, failed on the held port and
      exited, leaving the pid of a dead process - the live capture then read
      as STOPPED and the watchdog started another doomed logger every run;
  P6  9 Oct 2026: an "auto" logger's identity search held COM21 while the
      Lift 3 logger tried it three times in six seconds, gave up and was gone.
Each scenario says what the pre-fix code did, so a failure points at which
of the two came back.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp(prefix="lift_claim_")

FAKE_SERIAL = r'''
"""Fake pyserial for tests: ports from ../../fake_ports.json, exclusive per port
across processes like a real Windows COM port."""
import json, msvcrt, os, time
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.exists(os.path.join(_ROOT, "IMPORT_FAILS")):
    raise ImportError("fake serial told to fail its import")

def _config():
    with open(os.path.join(_ROOT, "fake_ports.json"), encoding="utf-8") as fh:
        return json.load(fh)

class SerialException(IOError):
    pass

class Serial:
    def __init__(self, port=None, baudrate=9600, timeout=None, **kw):
        self.port, self.baudrate, self.timeout = port, baudrate, timeout
        self.dtr = self.rts = True
        self._fd = None
        if port is not None:
            self.open()

    def open(self):
        cfg = _config().get(self.port)
        if cfg is None or time.time() < cfg.get("present_from", 0):
            raise SerialException("could not open port '%s': FileNotFoundError(2, "
                                  "'The system cannot find the file specified.', None, 2)" % self.port)
        if cfg.get("fault") == "half-bound":
            raise SerialException("Cannot configure port, something went wrong. Original message: "
                                  "PermissionError(13, 'A device attached to the system is not "
                                  "functioning.', None, 31)")
        os.makedirs(os.path.join(_ROOT, "ports"), exist_ok=True)
        fd = os.open(os.path.join(_ROOT, "ports", self.port + ".lock"), os.O_RDWR | os.O_CREAT)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(fd)
            raise SerialException("could not open port '%s': PermissionError(13, "
                                  "'Access is denied.', None, 5)" % self.port)
        self._fd, self._cfg, self._t0 = fd, cfg, time.time()
        self._next_beacon = self._t0 + cfg.get("beacon_after", 1.0)
        self._next_st, self._ms = self._t0 + 0.5, 1000

    def close(self):
        if self._fd is not None:
            os.close(self._fd)          # closing the handle releases the lock
            self._fd = None

    def read(self, n=1):
        if self._fd is None:
            raise SerialException("port not open")
        end = time.time() + (self.timeout or 0.5)
        out = b""
        while time.time() < end and not out:
            now = time.time()
            if self._cfg.get("fault") == "read-denied":
                raise SerialException("ClearCommError failed (PermissionError(13, "
                                      "'Access is denied.', None, 5))")
            if now >= self._next_beacon:
                out += b"FW IODebug 1.2.2 2026-08-31 LIFT=%s\r\n" % self._cfg["lift"].encode()
                self._next_beacon += 30
            if now >= self._next_st and self._cfg.get("st", True):
                self._ms += 1000
                out += b"ST %d FFFFFFF7F7FFF\r\n" % self._ms
                self._next_st += 1.0
            if not out:
                time.sleep(0.05)
        return out

    def write(self, data):
        return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        pass
'''

FAKE_LIST_PORTS = r'''
import time
from serial import _config

class _Port:
    def __init__(self, dev):
        self.device = dev
        self.description = "USB-SERIAL CH340 (%s)" % dev

def comports():
    return [_Port(p) for p, c in sorted(_config().items()) if time.time() >= c.get("present_from", 0)]
'''

HOLD = r'''
import sys, time, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import serial
s = serial.Serial(sys.argv[1], 115200, timeout=0.5)
print("holding", sys.argv[1], flush=True)
time.sleep(float(sys.argv[2]))
s.close()
'''


def setup():
    os.makedirs(os.path.join(WORK, "vendor", "serial", "tools"))
    with open(os.path.join(WORK, "vendor", "serial", "__init__.py"), "w") as fh:
        fh.write(FAKE_SERIAL)
    with open(os.path.join(WORK, "vendor", "serial", "tools", "__init__.py"), "w") as fh:
        fh.write("")
    with open(os.path.join(WORK, "vendor", "serial", "tools", "list_ports.py"), "w") as fh:
        fh.write(FAKE_LIST_PORTS)
    with open(os.path.join(WORK, "hold.py"), "w") as fh:
        fh.write(HOLD)
    for f in ("log_lift.py", "lift_decode.py"):
        shutil.copy(os.path.join(REPO, f), WORK)
        os.chmod(os.path.join(WORK, f), 0o666)   # a release copy is read-only
    # The 120 s busy budget is the production value; the logic under test is
    # the same at 15 s - still longer than the 8 s hold in S2, which the
    # pre-fix three tries (~6 s) could not outlast - and the suite stays short.
    src = open(os.path.join(WORK, "log_lift.py"), encoding="utf-8").read()
    assert "BUSY_WAIT_S = 120.0" in src, "BUSY_WAIT_S changed - update this test"
    open(os.path.join(WORK, "log_lift.py"), "w", encoding="utf-8").write(
        src.replace("BUSY_WAIT_S = 120.0", "BUSY_WAIT_S = 15.0"))


def ports(cfg):
    with open(os.path.join(WORK, "fake_ports.json"), "w") as fh:
        json.dump(cfg, fh)


ENV = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
ENV["PYTHONNOUSERSITE"] = "1"


def logger(*args):
    return subprocess.Popen([sys.executable, os.path.join(WORK, "log_lift.py")] + list(args),
                            cwd=WORK, env=ENV, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True)


def hold(port, secs):
    return subprocess.Popen([sys.executable, os.path.join(WORK, "hold.py"), port, str(secs)],
                            cwd=WORK, env=ENV, stdout=subprocess.PIPE, text=True)


def read(name):
    try:
        with open(os.path.join(WORK, name), encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def wait_for(cond, secs):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


def stop_all(procs):
    open(os.path.join(WORK, "STOP_CAPTURE"), "w").close()
    for p in procs:
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    os.remove(os.path.join(WORK, "STOP_CAPTURE"))


def fresh(lift):
    for f in ("capture_lift_%s.log" % lift, "capture_lift_%s.pid" % lift,
              "capture_lift_%s.exit" % lift):
        try:
            os.remove(os.path.join(WORK, f))
        except OSError:
            pass


fails = 0


def check(name, ok, detail=""):
    global fails
    fails += 0 if ok else 1
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, "" if ok else "\n        " + detail))


setup()
probe = subprocess.run([sys.executable, "-c",
                        "import sys,os; sys.argv=['x','COM0','9',os.path.join(%r,'p.log')]; "
                        "sys.path.insert(0,%r); import log_lift, serial; print(serial.__file__)"
                        % (WORK, WORK)], cwd=WORK, env=ENV, capture_output=True, text=True)
fake_used = os.path.realpath(probe.stdout.strip()).startswith(
    os.path.realpath(os.path.join(WORK, "vendor")))
check("the logger imports the FAKE serial package", fake_used, probe.stdout + probe.stderr)
if not fake_used:
    sys.exit("refusing to run: a logger here might open a real port")

# --- S1 (P5): a second logger on a captured lift ------------------------------
# Pre-fix: B overwrote A's pid, failed on the held port 3x, exited - the pid
# file then named a dead process while A kept recording.
ports({"COM91": {"lift": "9", "beacon_after": 0.5}})
fresh(9)
a = logger("COM91", "9", "--listen")
armed = wait_for(lambda: "listening (one-way)" in (read("capture_lift_9.log") or ""), 20)
check("S1 logger A arms", armed, read("capture_lift_9.log") or "")
b = logger("COM91", "9", "--listen")
try:
    b.wait(15)
    b_err = b.stderr.read()
except subprocess.TimeoutExpired:
    b.kill()
    b_err = "(B still running after 15 s)"
check("S1 duplicate B refuses to start", "NOT STARTING" in b_err, b_err)
check("S1 B's exit record carries its own pid and reason",
      ("pid=%d NOT STARTING" % b.pid) in (read("capture_lift_9.exit") or ""),
      repr(read("capture_lift_9.exit")))
check("S1 the pid file still names A", (read("capture_lift_9.pid") or "").strip() == str(a.pid),
      "pid file says %r, A is %d" % (read("capture_lift_9.pid"), a.pid))
check("S1 A is still running", a.poll() is None)
log_text = read("capture_lift_9.log") or ""
check("S1 B wrote nothing to the log", log_text.count("capture started") == 1, log_text[-500:])
stop_all([a])
check("S1 STOP_CAPTURE: A exits and removes its pid file", read("capture_lift_9.pid") is None)

# --- S2 (P6): the port is held for a while, as a search holds it ---------------
# Pre-fix: three PermissionErrors in ~6 s, then exit - the 9 Oct Lift 3 failure.
fresh(9)
h = hold("COM91", 8)
h.stdout.readline()
c = logger("COM91", "9", "--listen")
armed = wait_for(lambda: "listening (one-way)" in (read("capture_lift_9.log") or ""), 30)
log_text = read("capture_lift_9.log") or ""
check("S2 logger waits out an 8 s hold and arms", armed and c.poll() is None, log_text[-600:])
check("S2 the wait is recorded once, not per retry",
      log_text.count("is held by another program") == 1 and log_text.count("link lost") == 1,
      log_text[-600:])
h.wait()
stop_all([c])

# --- S3 (P5): a port held for good still ends in a loud exit - and no dead pid -
# Pre-fix: exited after 3 tries leaving the pid file naming the dead process.
fresh(9)
h = hold("COM91", 40)
h.stdout.readline()
d = logger("COM91", "9", "--listen")
try:
    d.wait(30)
    d_err = d.stderr.read()
except subprocess.TimeoutExpired:
    d.kill()
    d_err = "(still running after 30 s)"
check("S3 gives up after the busy budget", "stayed held by another program" in d_err, d_err)
check("S3 ...and records why, under its own pid",
      ("pid=%d" % d.pid) in (read("capture_lift_9.exit") or "")
      and "stayed held" in (read("capture_lift_9.exit") or ""), repr(read("capture_lift_9.exit")))
check("S3 ...and leaves no pid file behind", read("capture_lift_9.pid") is None,
      "pid file: %r" % read("capture_lift_9.pid"))
h.kill()
h.wait()

# --- S4: a logger from before the lock (pid file, no lock) is not overridden ---
fresh(9)
legacy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
time.sleep(0.5)
open(os.path.join(WORK, "capture_lift_9.pid"), "w").write(str(legacy.pid))
e = logger("COM91", "9", "--listen")
try:
    e.wait(15)
    e_err = e.stderr.read()
except subprocess.TimeoutExpired:
    e.kill()
    e_err = "(still running)"
check("S4 refuses while a pre-lock logger's pid is live", "from before the per-lift lock" in e_err, e_err)
check("S4 ...and leaves that pid file alone",
      (read("capture_lift_9.pid") or "").strip() == str(legacy.pid))

# --- S5: the same pid file, but the number was reused by a LATER process -------
t = time.time() - 900      # beyond PID_REUSE_SLACK_S (300 s) of clock slack
os.utime(os.path.join(WORK, "capture_lift_9.pid"), (t, t))
f = logger("COM91", "9", "--listen")
armed = wait_for(lambda: "listening (one-way)" in (read("capture_lift_9.log") or ""), 20)
check("S5 a reused pid does not block a start", armed and f.poll() is None,
      (f.stderr.read() if f.poll() is not None else "") + (read("capture_lift_9.log") or "")[-400:])
check("S5 ...and the pid file now names the new logger",
      (read("capture_lift_9.pid") or "").strip() == str(f.pid))
legacy.kill()
legacy.wait()

# --- S6: killed outright - the OS releases the lock, a new logger can start ----
f.kill()
f.wait()
g = logger("COM91", "9", "--listen")
armed = wait_for(lambda: (read("capture_lift_9.pid") or "").strip() == str(g.pid)
                 and (read("capture_lift_9.log") or "").count("listening (one-way)") >= 2, 25)
check("S6 after a hard kill the next logger takes the lift", armed and g.poll() is None,
      (g.stderr.read() if g.poll() is not None else "") + "pid file %r" % read("capture_lift_9.pid"))
stop_all([g])

# --- S7: three loggers started together - exactly one survives ----------------
fresh(9)
trio = [logger("COM91", "9", "--listen") for _ in range(3)]
time.sleep(12)
alive = [p for p in trio if p.poll() is None]
check("S7 exactly one of three simultaneous starts survives", len(alive) == 1,
      "alive: %d" % len(alive))
if alive:
    check("S7 ...and the pid file names the survivor",
          (read("capture_lift_9.pid") or "").strip() == str(alive[0].pid))
check("S7 the refused ones wrote no session", (read("capture_lift_9.log") or "").count("capture started") == 1,
      (read("capture_lift_9.log") or "")[-400:])
stop_all(trio)

# --- S8: "auto" - the search is a session in the log from its first pass -------
# Pre-fix: no pid file and no log line until the board was found (Lift 1 on
# 9 Oct: twelve silent minutes).
fresh(8)
ports({"COM91": {"lift": "9", "beacon_after": 0.5},
       "COM81": {"lift": "8", "beacon_after": 1.0, "present_from": time.time() + 8}})
k = logger("auto", "8", "--listen", "--follow")
early = wait_for(lambda: (read("capture_lift_8.pid") or "").strip() == str(k.pid)
                 and "searching for Lift 8" in (read("capture_lift_8.log") or ""), 8)
check("S8 pid file and search lines exist while still searching", early,
      "pid %r\n%s" % (read("capture_lift_8.pid"), (read("capture_lift_8.log") or "")[-400:]))
armed = wait_for(lambda: "listening (one-way)" in (read("capture_lift_8.log") or ""), 30)
log_text = read("capture_lift_8.log") or ""
check("S8 finds COM81 when it appears and records the move",
      armed and "port=AUTO" in log_text and "rebound to COM81 (was AUTO)" in log_text, log_text[-600:])
stop_all([k])

# --- S9: STOP_CAPTURE while still searching closes the session -------------------
fresh(8)
ports({"COM91": {"lift": "9", "beacon_after": 0.5}})
m = logger("auto", "8", "--listen", "--follow")
wait_for(lambda: "searching for Lift 8" in (read("capture_lift_8.log") or ""), 15)
stop_all([m])
log_text = read("capture_lift_8.log") or ""
check("S9 stop during the search ends the session and removes the pid",
      "still searching" in log_text and read("capture_lift_8.pid") is None, log_text[-400:])

# --- S10: a half-bound CH340 is a fault, not a busy port --------------------
# winerror 31 is a PermissionError too; waiting 120 s for it, and blaming
# "another program", would send the reader after a duplicate capture.
fresh(9)
ports({"COM91": {"lift": "9", "fault": "half-bound"}})
n = logger("COM91", "9", "--listen")
try:
    n.wait(25)
    n_err = n.stderr.read()
except subprocess.TimeoutExpired:
    n.kill()
    n_err = "(still running after 25 s - treated as busy?)"
check("S10 half-bound dongle fails after 3 tries with the replug advice",
      "Never managed to arm" in n_err and "half-bound" in n_err
      and "held by another program" not in (read("capture_lift_9.log") or ""), n_err)

# --- S11: a lock file that cannot be opened does not stop the capture --------
fresh(9)
ports({"COM91": {"lift": "9", "beacon_after": 0.5}})
lockf = os.path.join(WORK, "capture_lift_9.lock")
open(lockf, "a").close()
os.chmod(lockf, 0o444)
q = logger("COM91", "9", "--listen")
armed = wait_for(lambda: "listening (one-way)" in (read("capture_lift_9.log") or ""), 20)
log_text = read("capture_lift_9.log") or ""
check("S11 read-only lock file: still captures, and says it runs unguarded",
      armed and q.poll() is None and "running without the per-lift lock" in log_text,
      (q.stderr.read() if q.poll() is not None else "") + log_text[-500:])
stop_all([q])
os.chmod(lockf, 0o666)
check("S11 ...STOP leaves the record 'stopped: STOP_CAPTURE'",
      ("pid=%d stopped: STOP_CAPTURE" % q.pid) in (read("capture_lift_9.exit") or ""),
      repr(read("capture_lift_9.exit")))

# --- S12: the port opens, then every read is refused (winerror 5) -----------
# Not a busy port: nobody else holds it. Counted as busy it reset the busy
# clock at every successful open and never exited.
fresh(9)
ports({"COM91": {"lift": "9", "fault": "read-denied"}})
r = logger("COM91", "9", "--listen")
try:
    r.wait(30)
    r_err = r.stderr.read()
except subprocess.TimeoutExpired:
    r.kill()
    r_err = "(still running after 30 s - looping as 'busy'?)"
check("S12 reads refused after a good open: three tries, then a loud exit",
      "Never managed to arm" in r_err
      and "held by another program" not in (read("capture_lift_9.log") or ""), r_err)

# --- S14: a port whose reads fail does not end an "auto" search --------------
# (it used to raise out of identify() and kill every searching logger)
fresh(8)
ports({"COM93": {"lift": "9", "fault": "read-denied"},
       "COM81": {"lift": "8", "beacon_after": 1.0, "present_from": time.time() + 6}})
w = logger("auto", "8", "--listen", "--follow")
armed = wait_for(lambda: "listening (one-way)" in (read("capture_lift_8.log") or ""), 40)
log_text = read("capture_lift_8.log") or ""
check("S14 a read-failing port is passed over and the search finds its board",
      armed and w.poll() is None and "COM93=error" in log_text and "rebound to COM81" in log_text,
      (w.stderr.read() if w.poll() is not None else "") + log_text[-600:])
stop_all([w])

# --- S13: a logger that dies importing its modules still says why -----------
fresh(9)
open(os.path.join(WORK, "IMPORT_FAILS"), "w").close()
u = logger("COM91", "9", "--listen")
u.wait(20)
os.remove(os.path.join(WORK, "IMPORT_FAILS"))
check("S13 an import failure leaves an exit record under its pid",
      ("pid=%d crashed at import: ImportError" % u.pid) in (read("capture_lift_9.exit") or ""),
      repr(read("capture_lift_9.exit")))

shutil.rmtree(WORK, ignore_errors=True)
print("\n%d failure(s)" % fails)
sys.exit(1 if fails else 0)
