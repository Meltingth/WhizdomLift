"""
Long-running capture of the lift's signal lines. Runs until told to stop.

    python log_lift.py COM5 2          capture Lift 2 -> capture_lift_2.log
    python log_lift.py COM3 3          capture Lift 3 -> capture_lift_3.log

Stop it by deleting nothing and creating a file called STOP_CAPTURE next to the
log, or just kill the process - every line is flushed as it arrives, so the log
is complete right up to the moment it dies.

Each state change is written as:

    <wall clock>  <board ms>  <52-bit mask hex>  <pins currently closed>

Recovers on its own if the USB link drops: it reopens the port, re-arms watch
mode and carries on appending, noting the gap in the log.
"""
import os
import random
import re
import sys
import time
import weakref
from datetime import datetime

# pyserial may live in the user profile, which a process started by the
# Scheduled Task cannot read - it dies on "import serial" before writing a
# line. A copy next to this file on D: is reachable from every context:
#     pip install --target vendor pyserial
_vendor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if os.path.isdir(_vendor) and _vendor not in sys.path:
    sys.path.insert(0, _vendor)


def _record_import_failure(err):
    """An import failure kills a hidden logger before record_exit() exists.

    6.19 cause 2 was exactly that - every logger died on "import serial" -
    and the launcher could only guess. Same file and format as record_exit(),
    from the command line alone, since lift_decode may be what failed.
    """
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    # Digits only ("9", "lift 9", "#9"). The A-E aliases live in lift_decode,
    # which may be the import that failed; the launcher always passes digits.
    lift = args[1].upper().replace("LIFT", "").replace("#", "").strip() if len(args) > 1 else ""
    if not lift.isdigit():
        return
    args[1] = lift
    folder = (os.path.dirname(os.path.abspath(args[2])) if len(args) > 2
              else os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(folder, f"capture_lift_{args[1]}.exit"), "w",
                  encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} pid={os.getpid()} "
                     f"crashed at import: {type(err).__name__}: {err}\n")
    except OSError:
        pass


try:
    import serial
    from serial.tools import list_ports
except BaseException as _e:
    _record_import_failure(_e)
    raise

# usage: python log_lift.py PORT [LIFT] [logfile]
#     e.g. python log_lift.py COM5 2            -> capture_lift_2.log
#          python log_lift.py COM7 2 --listen  -> one-way RS485 link
#          (the old letters A-E still work: A=Lift 3, B=Lift 1,
#           C=Lift 2, D=Lift 4, E=Lift 5)
#
# One process per board. Name the LIFT, not the port: boards get swapped
# between sessions and Windows reassigns COM numbers, so a port-named log
# silently appends one lift's data onto another's. The lift name is stamped
# into the file and re-checked on every open, which turns that from a silent
# corruption into a refusal to start.
#
# All loggers share one STOP_CAPTURE file, so creating it stops every capture.
try:
    from lift_decode import lift_id, lift_label     # single source of lift naming
except BaseException as _e:
    _record_import_failure(_e)
    raise

# --listen: never transmit, just record. Required on a one-way RS485 link
# where the transceiver is strapped transmit-only and the board cannot hear us.
LISTEN_ONLY = "--listen" in sys.argv

# --follow: if the port goes away, find this lift again by the identity its
# board announces, whatever COM number Windows has handed it this time. See
# reacquire() for why that is safe and where it deliberately refuses to guess.
FOLLOW = "--follow" in sys.argv
_args = [a for a in sys.argv[1:] if not a.startswith("--")]

PORT = _args[0].upper() if _args else "COM3"
LIFT = lift_id(_args[1]) if len(_args) > 1 else None
BAUD = 115200
DIG_FIRST = 2
_here = os.path.dirname(os.path.abspath(__file__))
if LIFT:
    _default = f"capture_lift_{LIFT}.log"
else:
    _default = f"capture_lift_{PORT}.log"
LOG = _args[2] if len(_args) > 2 else os.path.join(_here, _default)
STOP = os.path.join(os.path.dirname(os.path.abspath(LOG)), "STOP_CAPTURE")
OWNER = f"# lift: {LIFT}" if LIFT else None


def check_owner():
    """Refuse to append one lift's capture onto another lift's log.

    Compare normalised ids rather than raw text. Logs recorded before the
    letters were mapped onto building numbers carry the old spelling -
    capture_lift_1.log is stamped "# lift: B" - and B and 1 are the same lift.
    A literal string compare reads its own history as a different lift and
    refuses to record the one the file belongs to, which would land at the
    worst possible moment: the first capture after a repair.
    """
    if not (LIFT and os.path.exists(LOG)):
        return
    with open(LOG, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("# lift:"):
                stamped = line.strip()[len("# lift:"):].strip()
                if lift_id(stamped) != LIFT:
                    raise SystemExit(
                        f"REFUSING TO START\n"
                        f"  {os.path.basename(LOG)} already belongs to "
                        f"{lift_label(stamped)}, not {lift_label(LIFT)}.\n"
                        f"  Pick a different lift name or move the old file "
                        f"aside.")
                return


def closed_pins(mask):
    """Pins reading LOW - i.e. relay contacts currently closed."""
    return [DIG_FIRST + i for i in range(52) if not (mask >> i) & 1]


BOOT_WAIT = 3.0     # bootloader holds the line for ~2s after the port opens

# AVR millis() is a 32-bit unsigned counter, so it rolls over to 0 after
# 49.7 days. On a permanently installed board that is a routine event, not a
# reboot, and it must not be reported as one.
MILLIS_WRAP = 2 ** 32

# A board that really did restart has just booted, so its uptime is small. The
# sketch emits a baseline at boot and a heartbeat every 60s, so we hear from a
# restarted board well inside this window. Anything older than it is a board
# that has been running for a while, whatever the wall clock suggests.
FRESH_BOOT_MS = 120_000


def _set_mode(ser, cmd, want, opposite, tries=4):
    """Send a toggle command until the board confirms the state we want.

    These are toggles, not absolute settings, so firing once and hoping is not
    good enough: if the board was already in the target state the command flips
    it the wrong way. Read the confirmation line back and toggle again if it
    says the opposite.
    """
    for _ in range(tries):
        ser.reset_input_buffer()
        ser.write(cmd)
        ser.flush()
        end = time.time() + 2.5
        buf = b""
        while time.time() < end:
            buf += ser.read(256)
            if want in buf:
                return True
            if opposite in buf:
                break              # toggled the wrong way - go round again
        time.sleep(0.2)
    return False


class WrongBoard(Exception):
    """The board on this port says it belongs to a different lift."""

    def __init__(self, got):
        super().__init__("board says it is Lift %s" % got)
        self.got = got


IDENT_S = 35.0          # must exceed the board's 30s identity beacon

# How long a port that another program holds is waited out before the first
# arm. On 9 Oct 2026 the launcher started Lift 1 searching ("auto") four
# seconds before Lift 3 on COM21. The search opened COM21 to listen for its
# beacon - up to IDENT_S - and Lift 3 met "Access is denied" three times in six
# seconds, gave up, and lost the port to a probe that let go of it moments
# later. A busy port is not a wrong port: lesson 6.12's fail-fast is for a
# port that does not exist, and that case still fails after three tries.
BUSY_WAIT_S = 120.0

# A starting logger retries the per-lift lock this long before deciding that
# another logger owns the lift.
LOCK_WAIT_S = 5.0


def open_quiet(port, baud=BAUD, timeout=0.5):
    """Open a port with DTR and RTS already low.

    Lesson 6.17 measured a board resetting on the first open *despite*
    dtr=False, because pyserial can only lower those lines after the driver
    has opened the handle and asserted them. Setting them on an unopened
    Serial and letting open() apply them is the one chance to avoid that. On
    the RS485 dongles it is moot - they have no reset line to the Arduino -
    but a search must not be the thing that reboots a board it is only
    looking at.

    UNVERIFIED on a directly-attached Arduino: there is no USB-attached board
    on this machine to test it against, so treat it as a precaution rather
    than a guarantee, and keep --follow for RS485 dongles.
    """
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baud
    ser.timeout = timeout
    ser.dtr = False
    ser.rts = False
    ser.open()
    return ser


def identify(port, secs=IDENT_S):
    """Listen to one port and ask what it is. Transmits nothing.

    Returns (state, lift), state being one of:
      identified  the board announced LIFT=<lift>
      claimed     another capture holds this port - never touched
      gone        the port vanished between listing it and opening it
      quiet       traffic, but no identity within the beacon interval
      silent      not one byte
      half-bound  a CH340 whose driver bound only partly (CLAUDE.md 7.1) -
                  nobody holds it, and only unplugging it cures it
      error       anything else, described in the second value

    Windows opens a COM port exclusively, so a port a logger is recording on
    refuses us with PermissionError while a port that has gone away refuses
    with FileNotFoundError. Those two being distinguishable is what makes a
    search safe to run beside four live captures: it can never read a held
    port's identity, and it can never steal one either.
    """
    try:
        ser = open_quiet(port)
    except (serial.SerialException, OSError) as e:
        txt = str(e)
        if port_busy(e):
            return "claimed", None
        if "None, 31)" in txt:
            return "half-bound", None
        if "FileNotFoundError" in txt or "cannot find" in txt:
            return "gone", None
        return "error", txt[:80]
    try:
        end = time.time() + secs
        buf = b""
        while time.time() < end:
            buf += ser.read(512)
            for line in buf.decode("utf-8", "replace").splitlines():
                if line.startswith("FW "):
                    m = re.search(r"LIFT=(\d+)", line)
                    if m and m.group(1) != "0":
                        return "identified", m.group(1)
        return ("quiet" if buf else "silent"), None
    except (serial.SerialException, OSError) as e:
        # A port that opens but then fails its reads (a device pulled or
        # flapping) is one bad port. Raised from here, it ended the whole
        # search - and with it every logger searching at boot.
        return "error", str(e)[:80]
    finally:
        try:
            ser.close()
        except Exception:
            pass


def candidate_ports():
    return [p.device for p in list_ports.comports()
            if "CH340" in (p.description or "") or "USB" in (p.description or "")]


SEARCH_LOG_EVERY_S = 60.0
# log -> (last summary written, when). Keyed by the log object itself and held
# weakly: keyed by id(log), a new log could inherit a freed one's number and
# have its first search line suppressed.
_search_logged = weakref.WeakKeyDictionary()


def reacquire(lift, log=None, probe=identify):
    """Find the port this lift is on now. Returns a port, or None to retry.

    Why this is not the silent self-repair CLAUDE.md 9.6 warns against: that
    warning is about a logger *guessing* a replacement after finding a foreign
    board, where a deliberate re-plug and a dead dongle look identical. This
    guesses nothing. It attaches only to a port whose board has just announced
    this exact lift id - the same proof listen_check demands before writing a
    first line. The identity is the key; the COM number was only ever a handle.

    Three refusals keep it honest:
      * a port announcing a different lift is passed over, never adopted;
      * a port another logger holds is skipped, so two captures cannot fight;
      * two ports announcing the SAME lift stop the process outright. That is
        two boards flashed with one id - a build mistake - and taking either
        would put one lift's data in another lift's log, the exact corruption
        every identity check here exists to prevent.

    Ports are probed in random order so four loggers searching at once do not
    lock-step onto the same one, and each probe releases immediately, so a
    port that reads "claimed" this pass is simply retried on the next.
    """
    ports = candidate_ports()
    random.shuffle(ports)
    seen, matches = {}, []
    for port in ports:
        state, val = probe(port)
        seen[port] = val if state == "identified" else state
        if state == "identified" and val == lift:
            matches.append(port)

    summary = " ".join("%s=%s" % kv for kv in sorted(seen.items())) or "no ports"
    # One line per pass would be one line every three seconds while every
    # other port is claimed - 28,800 a day for a dongle that stays dead, in a
    # log that is committed. Write when what was seen changes, when the search
    # ends, and otherwise once a minute so the search still reads as alive
    # (capture_status calls a search older than ten minutes STALE).
    last = _search_logged.get(log) if log is not None else None
    now = time.time()
    if log is not None and (matches or last is None or last[0] != summary
                            or now - last[1] >= SEARCH_LOG_EVERY_S):
        log.write("--- searching for Lift %s: %s %s ---%s"
                  % (lift, summary, datetime.now().strftime("%H:%M:%S"),
                     chr(10)))
        _search_logged[log] = (summary, now)

    if len(matches) > 1:
        raise SystemExit(
            "\nSTOPPING - %d ports all claim to be Lift %s: %s\n"
            "  Two boards carry the same -DLIFT_ID. Taking either one would "
            "put this lift's data somewhere it does not belong.\n"
            "  Reflash them with distinct ids, then restart this capture."
            % (len(matches), lift, ", ".join(matches)))
    if matches:
        return matches[0]
    print("\n  Lift %s is not on any port yet (%s)" % (lift, summary))
    return None


def port_busy(err):
    """True when an open failed because another program holds the port.

    Windows refuses an exclusively-held port with ERROR_ACCESS_DENIED (5), a
    vanished one with FileNotFoundError. Matching "PermissionError" alone is
    not enough: Python maps winerror 22 and 31 to PermissionError too, and 31
    is the half-bound CH340 of CLAUDE.md 7.1 - "Cannot configure port ...
    PermissionError(13, 'A device attached to the system is not functioning.',
    None, 31)" - a fault that needs a replug, not a wait. pyserial embeds the
    repr, whose trailing winerror number reads the same in every Windows
    language; the English text is only a fallback.
    """
    txt = str(err)
    return (re.search(r"Error\(13, .*, None, 5\)", txt) is not None
            or "Access is denied" in txt)


def arm_failure_hint(err):
    """Something more useful than a guess, for the faults that have a known cure."""
    if "None, 31)" in str(err):
        return ("  The CH340 came up half-bound (CLAUDE.md 7.1): unplug the "
                "dongle and plug it back in.")
    return ("  Is the IODebug sketch loaded on this board?\n"
            "  Is another program holding the port?")


# ------------------------------------------------------- one logger per lift
# A second logger on a lift used to overwrite the first one's pid file, fail on
# the port the first one holds, and exit - leaving the file naming a dead pid.
# The live capture then looked STOPPED to every tool, and the watchdog started
# another doomed logger every 15 minutes (capture_without_logon.md, P5).
#
# The lock is what settles "is a logger alive for this lift": the OS releases
# it the instant its holder dies, however it dies, so it cannot go stale the
# way a file can. The pid file stays as it was - the watchdog and
# capture_status read it - but only the lock holder ever writes it.
_lock_fd = None
_lock_problem = None      # why this logger runs WITHOUT the lock, if it does
_pidfile_written = None


def take_lift_lock(path, wait=LOCK_WAIT_S):
    """Hold a byte-range lock on `path` for the life of this process.

    Returns True when this process now owns the lift, False when another
    process holds the lock. Non-Windows hosts have no msvcrt and get True:
    nothing here runs on one, and refusing to capture there would be worse.

    A lock file that cannot be opened at all (read-only attribute, an ACL, a
    backup tool holding it) also gets True, with the reason kept in
    _lock_problem for the log: refusing would stop this lift being captured
    on every start until somebody fixed a file, and a capture without the
    duplicate guard is still a capture - the pid-file check below remains.
    """
    global _lock_fd, _lock_problem
    try:
        import msvcrt
    except ImportError:
        return True
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
    except OSError as e:
        _lock_problem = f"cannot open {os.path.basename(path)}: {e}"
        return True
    end = time.time() + wait
    while True:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            _lock_fd = fd          # kept open on purpose: closing it unlocks
            return True
        except OSError:
            if time.time() >= end:
                os.close(fd)
                return False
            time.sleep(0.25)


def live_python_since(pid):
    """Creation time (epoch seconds) of `pid` if it is a live python process.

    None when it is gone, is not python, or cannot be asked. Uses
    PROCESS_QUERY_LIMITED_INFORMATION, which a process may be granted over a
    higher-integrity process of the same user - the case of a logger the
    Scheduled Task started (CLAUDE.md 6.19, cause 3).
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:
            return None                            # 259 = STILL_ACTIVE
        name = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(name))
        if not k32.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(size)):
            return None
        if os.path.basename(name.value).lower() not in ("python.exe", "pythonw.exe"):
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
            return None
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return ticks / 1e7 - 11644473600.0        # FILETIME (1601, 100 ns) -> epoch
    finally:
        k32.CloseHandle(h)


# How much later than the pid file's mtime a process may have been created and
# still count as the file's writer. The writer existed before it wrote, so in a
# steady clock the answer is "not at all" - but the clock is not steady just
# after boot, when Windows corrects it from the network seconds after the
# loggers start, and a backward step there must not make a live logger look
# like a stranger that inherited its number. So the wide allowance applies only
# to pid files written in the first BOOT_CLOCK_WINDOW_S after boot; later ones
# get a few seconds. (Windows does hand a freed pid to a new process within a
# minute - seen twice in testing - so a blanket 300 s would mistake reuse for
# the writer all day long.) start_captures.ps1 and capture_status.py use the
# same three numbers.
PID_REUSE_SLACK_S = 300.0
PID_REUSE_SLACK_LATE_S = 5.0
BOOT_CLOCK_WINDOW_S = 600.0


def boot_time():
    """Epoch seconds of the last boot: monotonic() counts from it on Windows."""
    return time.time() - time.monotonic()


def pid_reuse_slack(written):
    return (PID_REUSE_SLACK_S if written - boot_time() < BOOT_CLOCK_WINDOW_S
            else PID_REUSE_SLACK_LATE_S)


def pidfile_names_live_logger(path):
    """(pid, created, written) if `path` still names the python that wrote it.

    Windows reuses pid numbers, so "a live python.exe has that pid" is not
    enough: the writer existed when the file was written, so a process created
    after the file's mtime (beyond pid_reuse_slack) is somebody else that
    inherited the number, and a file older than the boot names a process of a
    machine that no longer exists. The content is read before the mtime, so a
    file rewritten in between is judged by an mtime at least as new as the pid
    it holds.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            txt = fh.read().strip()
        written = os.path.getmtime(path)
    except OSError:
        return None
    if not txt.isdigit() or int(txt) == os.getpid() or written < boot_time():
        return None
    since = live_python_since(int(txt))
    if since is None or since > written + pid_reuse_slack(written):
        return None
    return int(txt), since, written


def claim_lift(lift, folder):
    """Become the one logger for `lift`, or stop without touching anything.

    Order matters: lock first, then the pid file. A logger that cannot have
    the lift exits having written nothing - not the pid file, not a line of
    the capture log, which the live logger is appending to.
    """
    global _pidfile_written
    pidfile = os.path.join(folder, f"capture_lift_{lift}.pid")
    if not take_lift_lock(os.path.join(folder, f"capture_lift_{lift}.lock")):
        raise SystemExit(
            f"NOT STARTING - another logger already owns Lift {lift} "
            f"(capture_lift_{lift}.lock is held).\n"
            f"  Two loggers on one lift is the corruption CLAUDE.md 6.8 exists "
            f"to prevent; the running one is left alone.")
    # A logger started before this lock existed holds no lock but does leave
    # a pid file. Until every capture has been restarted on this code, that
    # file is the only sign of it.
    other = pidfile_names_live_logger(pidfile)
    if other:
        pid, created, written = other
        when = ("%.0f s before" % (written - created) if created <= written
                else "%.0f s after" % (created - written))
        lock = (f"no logger holds capture_lift_{lift}.lock" if not _lock_problem
                else f"the lock could not be checked ({_lock_problem})")
        raise SystemExit(
            f"NOT STARTING - {os.path.basename(pidfile)} names pid {pid}, a live "
            f"python created {when} the file was written, and {lock}: most "
            f"likely a logger for Lift {lift} from before the per-lift lock.\n"
            f"  If pid {pid} is not a capture, delete the pid file and start "
            f"again.")
    try:
        with open(pidfile, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        _pidfile_written = pidfile
    except OSError:
        pass


def release_pidfile():
    """Remove the pid file on the way out - if it is still ours."""
    path = _pidfile_written
    if not path:
        return
    try:
        with open(path, encoding="utf-8") as fh:
            mine = fh.read().strip() == str(os.getpid())
        if mine:
            os.remove(path)
    except OSError:
        pass


def record_exit(reason):
    """Leave one dated line saying why this process ended.

    A logger is started with its window hidden, so whatever it prints on the
    way out - "NOT STARTING ...", "never managed to arm ...", a traceback - is
    lost, and several of those exits happen before it may write a line to the
    capture log (a refused logger must not: the live one is appending to it).
    The launcher reads this file back, and quotes it only when the pid in it is
    the pid it started; a process killed from outside cannot write it at all,
    which is itself the answer to "exited or killed?".
    """
    if not LIFT:
        return
    path = os.path.join(os.path.dirname(os.path.abspath(LOG)), f"capture_lift_{LIFT}.exit")
    text = " | ".join(l.strip() for l in str(reason).splitlines() if l.strip())
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} pid={os.getpid()} {text}\n")
    except OSError:
        pass


def listen_check(ser, seconds=75.0, want_lift=None):
    """Confirm the board is already reporting, without sending anything.

    Replaces arm() on a one-way link. The point of arm() was never the
    commands themselves but the verification - a capture that silently never
    started is the failure in lesson 6.2. Here the equivalent proof is simply
    that ST lines turn up on their own; the sketch arms itself at boot.

    The wait must exceed the board's heartbeat interval. A parked lift changes
    nothing, so the only traffic is that heartbeat every 60s; a shorter window
    reports a perfectly good link as dead and sends the reader off to check
    A/B polarity for a fault that does not exist. Waiting 75s to fail is slow,
    but a wrong answer costs far more than the wait.
    """
    ser.dtr = False
    ser.rts = False
    time.sleep(0.2)
    ser.reset_input_buffer()
    end = time.time() + seconds
    buf = b""
    seen_st = False
    while time.time() < end:
        buf += ser.read(512)
        text = buf.decode("utf-8", "replace")

        # Settle identity BEFORE a single line is written. The board repeats it
        # every 30s, so waiting for it costs half a minute once; not waiting
        # costs up to half a minute of one lift's data landing in another
        # lift's log, which is the whole failure this check exists to stop.
        for line in text.splitlines():
            if line.startswith("FW ") and want_lift:
                m = re.search(r"LIFT=(\d+)", line)
                if m:
                    got = m.group(1)
                    if got == "0":
                        print("  WARNING: firmware built without -DLIFT_ID; "
                              "it cannot say which lift this is")
                        return True
                    if got != want_lift:
                        # Raised, not exited: without --follow main() turns
                        # this straight back into the same fatal message, and
                        # with it the search decides what to do instead.
                        raise WrongBoard(got)
                    print(f"  board confirms it is Lift {got}")
                    # handed back so main() records it: the session then
                    # carries its proof of identity from its first second,
                    # not from the next beacon up to 30 s later
                    return line.strip()
            if line.startswith("ST "):
                seen_st = True

        # An older board sends no identity at all. Do not lock it out - but do
        # not pretend it was verified either.
        if seen_st and time.time() > end - (seconds - 40):
            print("  note: no lift id from this board (firmware predates "
                  "1.2.0) - cannot confirm which lift it is")
            return True

    raise serial.SerialException(
        f"no ST lines in {seconds:.0f}s - longer than the board's 60s "
        f"heartbeat, so this is a real fault rather than a quiet lift. "
        f"Check the A/B pair is not swapped, that DE and RE are tied high, "
        f"and that the board has power.")


def arm(ser):
    """Put the sketch into watch mode, and verify it actually took.

    Opening the port resets the board, and the bootloader then swallows
    everything for about two seconds before the sketch starts. Commands sent
    inside that window are simply lost, so wait it out first - and confirm,
    because a capture that silently never armed is worse than one that fails
    loudly.
    """
    ser.dtr = False               # do not reset it again from here on
    ser.rts = False
    time.sleep(0.2)
    ser.reset_input_buffer()
    time.sleep(BOOT_WAIT)         # let the bootloader hand over to the sketch

    ok_a = _set_mode(ser, b"a", b"analog reporting OFF", b"analog reporting ON")
    ok_w = _set_mode(ser, b"w", b"watch mode ON", b"watch mode OFF")
    if not ok_w:
        raise serial.SerialException(
            "board never confirmed watch mode - not capturing anything")
    ser.write(b"e")               # baseline state, so the log starts with one
    ser.flush()
    return ok_a, ok_w


def main():
    global PORT                      # --follow may move this capture's port
    check_owner()

    # Become THE logger for this lift before doing anything visible. Leave a
    # PID behind: a capture started by the Scheduled Task reports an EMPTY
    # command line to any query from an ordinary shell, so the watchdog cannot
    # recognise it and would start a second logger on the same lift - the
    # corruption 6.8 exists to prevent. Process EXISTENCE is visible even when
    # the command line is not, so the pid is the identity that survives the
    # privilege boundary. It is written before the search below, so a logger
    # still looking for its board is visible too, and removed on every way out
    # (see release_pidfile) so a dead logger does not leave its pid standing.
    if LIFT:
        claim_lift(LIFT, os.path.dirname(os.path.abspath(LOG)))

    # Every logger shares this file, so starting five at once has five of them
    # racing between the exists() and the remove(). The loser used to die at
    # startup with FileNotFoundError - and a capture that never starts is the
    # failure this whole file is built to avoid. After claim_lift, so a logger
    # refused the lift does not cancel a stop somebody else asked for.
    try:
        os.remove(STOP)
    except FileNotFoundError:
        pass

    # Fail loudly on a port that does not exist. The reconnect loop below is
    # meant for a USB link that drops mid-capture; letting a typo'd port fall
    # into it produces a process that looks alive for hours and records nothing.
    available = [p.device for p in list_ports.comports()]
    search_first = PORT == "AUTO" or (FOLLOW and PORT not in available)
    if search_first:
        # Under --follow the COM number is a handle, not an identity, so a
        # missing one is not a reason to refuse to start: ask the boards who
        # they are instead. This is also what survives a PC reboot, where
        # every number may come back different.
        if not FOLLOW:
            raise SystemExit(
                "port 'auto' only works with --follow, which is the part that "
                "knows how to find a lift by the identity it announces.")
        if not LIFT:
            raise SystemExit("--follow needs a lift number to search for.")
    elif PORT not in available:
        raise SystemExit(
            f"{PORT} is not present.\n"
            f"  ports available now: {', '.join(available) if available else '(none)'}\n"
            f"  check the USB cable, then rerun with the right port,\n"
            f"  or add --follow to let this capture find Lift {LIFT} itself.")

    log = open(LOG, "a", encoding="utf-8", buffering=1)   # line buffered
    if OWNER:
        log.write(f"{OWNER}\n")
    log.write(f"\n===== capture started {datetime.now():%Y-%m-%d %H:%M:%S}"
              f"  lift={LIFT or '?'}  port={PORT} =====\n")
    if _lock_problem:
        log.write(f"--- WARNING running without the per-lift lock ({_lock_problem}) - "
                  f"only the pid-file check guards against a second logger on "
                  f"this lift {datetime.now():%H:%M:%S} ---\n")
    print(f"{lift_label(LIFT) if LIFT else '(unnamed lift)'} on {PORT}")
    print(f"logging to {LOG}")
    print(f"stop by creating {STOP}\n")

    if search_first:
        # The session opens BEFORE the search, and every pass is written into
        # it, exactly as a search after a lost link already is. On 9 Oct Lift
        # 1 searched like this for twelve minutes and left no line anywhere:
        # its log showed the session before the reboot, and nothing could say
        # whether it was looking, wedged or dead. Its pid file exists from the
        # start now too, so a search is "alive, searching" - not STOPPED (which
        # invites a second logger) and not CAPTURING (which it is not yet).
        # A first pass can take ~35 s per free port, so the search announces
        # itself before the pass, not only after it.
        print(f"searching for Lift {LIFT} by identity "
              f"(~{IDENT_S:.0f}s per port, transmitting nothing)")
        log.write(f"--- searching for Lift {LIFT} by identity, transmitting nothing "
                  f"(up to {IDENT_S:.0f}s per free port) {datetime.now():%H:%M:%S} ---\n")
        found = None
        while found is None:
            if os.path.exists(STOP):
                log.write(f"===== capture stopped {datetime.now():%Y-%m-%d %H:%M:%S}, "
                          f"still searching, 0 changes =====" + chr(10))
                log.close()
                raise SystemExit("STOP_CAPTURE exists - not starting.")
            found = reacquire(LIFT, log)
            if found is None:
                time.sleep(3)
        print(f"  Lift {LIFT} is on {found}")
        if found != PORT:
            log.write(f"--- rebound to {found} (was {PORT}) "
                      f"{datetime.now():%H:%M:%S} ---" + chr(10))
        PORT = found

    changes = 0
    started = time.time()
    last_report = time.time()
    last_beat = time.time()
    beats = 0
    buf = b""
    ser = None
    rejects = 0           # malformed lines; must stay 0 on a good link
    last_ms = None        # board clock, to notice restarts
    last_wall = 0.0       # PC clock at that sample, to compare against
    armed_once = False    # has a capture ever actually started on this port?
    first_fails = 0
    busy_since = None     # when the port was first found held, before any arm
    force_scan = False    # a foreign board answered here; do not retry this port
    HEARTBEAT_S = 60      # ask the board to restate itself this often

    while not os.path.exists(STOP):
        opening = False   # True only while open_quiet() itself is running
        try:
            # Windows numbers CH340 ports by which socket they sit in, so a
            # dongle put back in a different socket comes up under a different
            # name. Without this, the loop below retries a number that will
            # never return and records nothing, looking healthy the whole time.
            if ser is None and FOLLOW and (armed_once or force_scan):
                here = [p.device for p in list_ports.comports()]
                if force_scan or PORT not in here:
                    found = reacquire(LIFT, log)
                    if found is None:
                        time.sleep(3)
                        continue
                    if found != PORT:
                        log.write(f"--- rebound to {found} (was {PORT}) "
                                  f"{datetime.now():%H:%M:%S} ---" + chr(10))
                        print(f"\n  Lift {LIFT} moved: {PORT} -> {found}")
                        PORT = found
                    force_scan = False

            if ser is None:
                opening = True
                ser = open_quiet(PORT)
                opening = False
                busy_since = None      # it opened: any busy spell is over, and
                                       # a later one gets the full BUSY_WAIT_S
                if LISTEN_ONLY:
                    confirmed = listen_check(ser, want_lift=LIFT)
                    if isinstance(confirmed, str):
                        log.write(f"--- {confirmed} {datetime.now():%H:%M:%S} ---" + chr(10))
                else:
                    arm(ser)
                armed_once = True
                mode = "listening (one-way)" if LISTEN_ONLY else "armed, watch mode confirmed"
                log.write(f"--- {mode} {datetime.now():%H:%M:%S} ---" + chr(10))
                print("listening - board is reporting on its own"
                      if LISTEN_ONLY else
                      "armed - watch mode confirmed by the board")

            chunk = ser.read(512)
            if chunk:
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8", "replace").strip()

                    # Record which build is talking. On a one-way link this is
                    # the only chance to learn it, and with five lifts upgraded
                    # at different times the log has to answer that on its own.
                    if line.startswith("FW "):
                        log.write(f"--- {line} "
                                  f"{datetime.now():%H:%M:%S} ---" + chr(10))
                        print(f"  board reports: {line}")

                        # The board names the lift it belongs to; check it
                        # against the one we were told to record. Five CH340
                        # dongles carry no serial numbers, so Windows names
                        # their ports by which socket they occupy - swap two
                        # and one lift's data lands in another's log with
                        # nothing to show for it. Labelling the stream is not
                        # enough; the mismatch has to stop the capture.
                        m = re.search(r"LIFT=(\d+)", line)
                        if m and LIFT:
                            got = m.group(1)
                            if got == "0":
                                print("  WARNING: firmware was built without "
                                      "-DLIFT_ID, so it cannot confirm which "
                                      "lift this is")
                            elif got != LIFT:
                                raise WrongBoard(got)
                        elif LIFT:
                            print("  note: firmware predates lift ids, "
                                  "cannot verify which board this is")
                        continue

                    if not line.startswith("ST "):
                        continue
                    parts = line.split()
                    # Validate before trusting. A USB cable either delivers a
                    # byte or does not; RS485 can hand over a corrupted one, and
                    # a mask short by a digit still parses as valid hex while
                    # shifting every bit - silently wrong data rather than an
                    # error. Length and character set are checked, and the
                    # reject rate is reported: on a point-to-point link it
                    # should be exactly zero.
                    if len(parts) != 3 or len(parts[2]) != 13:
                        rejects += 1
                        continue
                    try:
                        mask = int(parts[2], 16)
                    except ValueError:
                        rejects += 1
                        continue
                    ms = parts[1]

                    # Spot a restart - a reflash, a power blip, someone
                    # pressing reset. Worth marking: the analysis tools split
                    # their timeline on that seam, and on the Gateway it tells
                    # an upgrade apart from a failing link.
                    #
                    # Testing only for the clock going backwards is not enough.
                    # Two reboots close together both come back near zero, so
                    # the second one lands on a value no lower than the first:
                    # this log has 18:57:20 and 18:57:24 both at ms 89, four
                    # seconds apart, and the backward test saw nothing. A board
                    # returning on a slightly higher value slips through the
                    # same way.
                    #
                    # Between two ST lines the board's millis() advances by the
                    # real elapsed time, so it should track the PC clock. When
                    # far less board time passed than wall time, the board's
                    # clock was reset. Delivery can bunch lines up, but that
                    # skews the other way - wall time short, board time long -
                    # so the test stays one-sided and will not fire on it.
                    # Two guards on top of the two rules, both for false
                    # positives that only show up on a Gateway running five
                    # loggers for months.
                    #
                    # The wall-clock rule compares board time against real time
                    # measured when a line is PROCESSED, not when it arrived.
                    # If this reader is descheduled for a few seconds while the
                    # board keeps emitting, the first line of the backlog looks
                    # exactly like a reset: little board time, lots of wall
                    # time. Bunching protects the lines inside the burst, not
                    # the one that opens it. A board that truly restarted has a
                    # small uptime though, and a stalled reader cannot make the
                    # board's uptime small - so gate on that.
                    #
                    # And millis() rolls over to 0 every 49.7 days, which the
                    # backwards test reads as a reboot. On an installed board
                    # that is routine. Still marked, because the analysers split
                    # their timeline wherever board time drops, but named for
                    # what it is so nobody goes hunting for a power fault.
                    ms_i = int(ms)
                    wall_now = time.time()
                    restarted = reason = None
                    wrapped = False
                    if last_ms is not None:
                        wall_ms = (wall_now - last_wall) * 1000
                        if ms_i < last_ms:
                            if (last_ms > MILLIS_WRAP - FRESH_BOOT_MS
                                    and ms_i < FRESH_BOOT_MS):
                                wrapped = True
                            else:
                                restarted, reason = True, "clock went backwards"
                        elif (wall_ms > 2000 and ms_i < FRESH_BOOT_MS
                                and (ms_i - last_ms) < wall_ms * 0.5):
                            restarted = True
                            reason = (f"board advanced {ms_i - last_ms}ms "
                                      f"while {wall_ms:.0f}ms of real time passed")
                    if restarted:
                        log.write(f"--- board restarted ({reason}: {last_ms} -> "
                                  f"{ms_i}) {datetime.now():%H:%M:%S} ---" + chr(10))
                        print(chr(10) + "  board restarted at "
                              + datetime.now().strftime("%H:%M:%S")
                              + " - " + reason)
                    elif wrapped:
                        log.write(f"--- board clock wrapped, not a restart "
                                  f"(49.7-day millis() overflow: {last_ms} -> "
                                  f"{ms_i}) {datetime.now():%H:%M:%S} ---"
                                  + chr(10))
                        print(chr(10) + "  board clock wrapped at "
                              + datetime.now().strftime("%H:%M:%S")
                              + " - 49.7-day millis() overflow, not a restart")
                    last_ms, last_wall = ms_i, wall_now
                    pins = closed_pins(mask)
                    stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    log.write(f"{stamp}  {ms:>10}  {parts[2]}  "
                              f"{','.join(f'D{p}' for p in pins) or '-'}\n")
                    changes += 1

            # A heartbeat turns "nothing happened" into positive evidence: the
            # board answers with its current state, so an idle lift still
            # leaves a trail and a dead link becomes obvious immediately.
            if (not LISTEN_ONLY and ser is not None
                    and time.time() - last_beat >= HEARTBEAT_S):
                ser.write(b"e")
                ser.flush()
                beats += 1
                last_beat = time.time()

            if time.time() - last_report >= 15:
                mins = (time.time() - started) / 60
                print(f"\r  {mins:6.1f} min   {changes:6d} lines   "
                      f"{beats} beats   {rejects} rejected   ", end="", flush=True)
                last_report = time.time()

        except WrongBoard as e:
            # Somebody moved the plugs. Which board is on which port changed;
            # which lift this capture belongs to did not.
            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            ser = None
            log.write(f"--- wrong board on {PORT}: it says Lift {e.got}, this "
                      f"capture is Lift {LIFT} {datetime.now():%H:%M:%S} ---"
                      + chr(10))
            if not FOLLOW:
                raise SystemExit(
                    "STOPPING - wrong board on this port." + chr(10) +
                    f"  recording as Lift {LIFT}, but the board on {PORT} "
                    f"says it is Lift {e.got}." + chr(10) +
                    "  Check which dongle is in which USB socket, or rerun "
                    "with --follow to let this capture find its own board.")
            print(f"\n  {PORT} now carries Lift {e.got} - "
                  f"going to look for Lift {LIFT}")
            force_scan = True
            time.sleep(1)

        except (serial.SerialException, OSError, ValueError) as e:
            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            ser = None
            # A port somebody else holds, before this capture has ever armed:
            # most likely an identity search probing it for up to IDENT_S (the
            # 9 Oct Lift 3 failure, see BUSY_WAIT_S). Wait that out rather than
            # spending the three tries on it, at a jittered interval so the
            # retries cannot fall into step with a search that keeps coming
            # back. One line on the way in and one on giving up - not one per
            # retry - and a port held for good still ends in a loud exit.
            # Only a failed OPEN counts: a port that opens and then fails its
            # reads with the same winerror 5 (a device pulled or flapping) is
            # a fault, and goes to the three tries below - counted as busy, it
            # reset the clock on every successful open and never exited.
            if not armed_once and opening and port_busy(e):
                now = time.time()
                if busy_since is None:
                    busy_since = now
                    log.write(f"--- link lost {datetime.now():%H:%M:%S}: {e} ---\n")
                    log.write(f"--- {PORT} is held by another program - waiting up "
                              f"to {BUSY_WAIT_S:.0f}s for it "
                              f"{datetime.now():%H:%M:%S} ---\n")
                elif now - busy_since >= BUSY_WAIT_S:
                    log.write(f"--- link lost {datetime.now():%H:%M:%S}: {e} ---\n")
                    raise SystemExit(
                        f"\n{PORT} stayed held by another program for "
                        f"{now - busy_since:.0f}s: {e}\n"
                        f"  Is another capture recording on it? "
                        f"python capture_status.py says which lift is where.")
                print(f"\n  {PORT} is busy - waiting for it "
                      f"({now - busy_since:.0f}/{BUSY_WAIT_S:.0f}s)")
                time.sleep(random.uniform(1.0, 2.5))
                continue
            log.write(f"--- link lost {datetime.now():%H:%M:%S}: {e} ---\n")
            # Retry forever only once a capture has actually worked - that is
            # the USB-glitch case worth surviving. Failing before the first
            # successful arm means something is wrong with the setup, and
            # retrying silently would just hide it.
            if not armed_once:
                first_fails += 1
                if first_fails >= 3:
                    raise SystemExit(
                        f"\nNever managed to arm {PORT} after 3 tries: {e}\n"
                        + arm_failure_hint(e))
                print(f"\n  cannot arm {PORT} ({e}) - retry {first_fails}/3")
            else:
                print(f"\n  link lost ({e}) - retrying in 3 s")
            time.sleep(3)

    if ser:
        ser.close()
    mins = (time.time() - started) / 60
    log.write(f"===== capture stopped {datetime.now():%Y-%m-%d %H:%M:%S}, "
              f"{changes} changes in {mins:.1f} min, "
              f"{rejects} rejected =====" + chr(10))
    log.close()
    release_pidfile()
    print(f"\n\nstopped: {changes} state changes over {mins:.1f} minutes")
    if rejects:
        pct = 100 * rejects / max(changes + rejects, 1)
        print(f"WARNING: {rejects} malformed lines rejected ({pct:.2f}%) - "
              f"check termination, wiring and baud rate")
    print(f"log: {LOG}")


if __name__ == "__main__":
    try:
        main()
        record_exit("stopped: STOP_CAPTURE")
    except KeyboardInterrupt:
        print("\ninterrupted")
        record_exit("interrupted")
    except SystemExit as e:
        record_exit(e.code if isinstance(e.code, str) else "exit code %s" % e.code)
        raise
    except BaseException as e:
        record_exit("crashed: %s: %s" % (type(e).__name__, e))
        raise
    finally:
        # Every SystemExit above - "never managed to arm", a busy port given
        # up on, a wrong board without --follow - used to skip the pid removal
        # at the end of main() and leave a dead pid standing (P5). A process
        # that is killed outright still cannot run this; its pid then names a
        # dead process, which every reader checks for, and its lock is
        # released by the OS.
        release_pidfile()
