"""Are the captures still running, and is each one healthy?

Answers the one question you have when you are away from the cabinet:
*is the data still being collected right now?* -- without touching a single
serial port. The loggers hold their ports exclusively (CLAUDE.md 6.12), so
this tool reads only the process table and the log files they write.

    python capture_status.py              # lifts 1, 2, 3, 5
    python capture_status.py 1 3          # just those two
    python capture_status.py --quiet      # one line per lift

exit 0 = every expected lift is capturing and clean
exit 1 = something needs a human

Why it prints the awkward numbers next to the reassuring ones: every bug in
this project announced itself as a self-contradicting report (CLAUDE.md 6.15).
A logger that is "running" while its log has not grown for an hour is exactly
that shape, so both facts share a line.

A capture can be alive and still record nothing useful. From 11 Nov 2026 11:46
to 12 Nov 11:06 all six of Lift 3's position contacts read open (code 0, which
no landing has) while its status contacts kept working - 23 hours of this tool
saying CAPTURING. A position code no landing has - 0, or 48-63 - held for a
minute now reads DEGRADED.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lift_decode import lift_id           # A-E and 1-5 name the same lifts
from lift_decode import POSITION_BITS, DIG_FIRST, ACTIVE_LOW, decode_floor

DEFAULT_LIFTS = [1, 2, 3, 5]

# A live logger writes the board's identity beacon every 30 s even when the
# car never moves, so silence longer than this is the logger's silence, not
# the lift's (CLAUDE.md 6.3 -- an empty log is not evidence either way).
STALE_SECS = 90

# Log lines carry HH:MM:SS and no date (CLAUDE.md 6.18), so a line's age is
# known only modulo a day from its stamp. The log file's modification time has
# a date, and moves with every line because the logger writes line-buffered, so
# it says how many whole days to add. MTIME_SLACK_S covers the stamp being cut
# to the second; CLOCK_STEP_BACK_S lets the PC clock be corrected backwards a
# little between two lines without that reading as a whole day going by.
MTIME_SLACK_S = 60
CLOCK_STEP_BACK_S = 300

# Position codes no landing has. 0: none of the six position contacts (D24-D29)
# is closed - the table starts at 1 = B1 (CLAUDE.md 3.4, 6.6). 48-63: VS6 and
# VS7 closed together - the top landing is 47 (Lift 5; 46 on Lifts 1-3). Relays
# pass through both kinds between floors (31 -> 32 can show 63) and hold them
# for 1-3 ms (6.13): across every log since August, codes 48-63 appear ~60,000
# times and never for as long as a second. Held for a minute it is the position
# wiring, the cabinet's relay supply, or somebody working on the cabinet (9.7).
NO_LANDING_SECS = 60
TOP_CODE = 47
# ...and a code with a landing, inside such a run, ends it only when it holds
# this long: the project's per-pin debounce (6.11), against mains pickup on an
# open wire (6.9). Measured in board ms, between consecutive rows.
DEBOUNCE_MS = 250
POS_MASK = sum(1 << (pin - DIG_FIRST) for pin in POSITION_BITS)
POS_ALL_OPEN = POS_MASK if ACTIVE_LOW else 0
# code >= 48 <=> the bits weighing 16 and 32 (VS6, VS7) are both closed
HIGH_MASK = sum(1 << (pin - DIG_FIRST) for pin, idx in POSITION_BITS.items()
                if idx in (4, 5))
HIGH_CLOSED = 0 if ACTIVE_LOW else HIGH_MASK

# One search pass writes one line, and holds each free port up to ~35 s while
# it listens for a beacon: five free ports is under three minutes a pass.
SEARCH_STALE_SECS = 600

# How much later than its pid file a process may have been created and still be
# the file's writer. The clock is corrected from the network seconds after boot
# - when loggers start - so a pid file written in the first ten minutes after
# boot gets 300 s; a later one 5 s, because Windows hands a freed pid to a new
# process within a minute. Same three numbers as log_lift.py and
# start_captures.ps1.
PID_REUSE_SLACK_S = 300
PID_REUSE_SLACK_LATE_S = 5
BOOT_CLOCK_WINDOW_S = 600

# A logger waiting out a busy port before its first arm (log_lift.BUSY_WAIT_S
# is 120 s) writes one marker on the way in; past this it is no longer waiting.
BUSY_STALE_SECS = 300

DATA = re.compile(r"^(\d\d:\d\d:\d\d)\.\d\d\d\s+(\d+)\s+([0-9A-Fa-f]{13})")
HEAD = re.compile(r"^===== capture started (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)"
                  r"\s+lift=(\S+)\s+port=(\S+)")
MARK = re.compile(r"^--- (.*) ---$")
# "link lost HH:MM:SS: <error>" - the one marker whose stamp is not last
LINK_LOST = re.compile(r"link lost (\d\d:\d\d:\d\d):")
BEACON = re.compile(r"FW IODebug (\S+) (\S+) LIFT=(\d+)")
# The first argument is usually a COM number but may be the literal "auto"
# (--follow resolves it by identity), and the lift may be given as a letter.
# Matching only COM\d+ here made a demonstrably running capture report as
# STOPPED - the report contradicting the log it was reading from.
PROC = re.compile(r"log_lift\.py\s+(\S+)\s+(\S+)", re.I)


def running():
    """lift id -> {pid, port} for every live log_lift.py, asked of the OS."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*log_lift*' } | "
          "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  cannot read the process table ({e}) -- every lift will read "
              f"as STOPPED below, which may be wrong", file=sys.stderr)
        return {}
    found = {}
    for line in out.splitlines():
        pid, _, cmd = line.partition("\t")
        m = PROC.search(cmd)
        if m and pid.strip().isdigit():
            port = m.group(1).upper()
            found[lift_id(m.group(2))] = {
                "pid": int(pid),
                # None means "started with auto" - the command line does not
                # say which port it landed on; the log does.
                "port": port if re.fullmatch(r"COM\d+", port) else None}
    return found


def _now():
    """The current time - in one place, so the tests can move it."""
    return datetime.now()


def tod(clock):
    """'HH:MM:SS' -> seconds since midnight, or None."""
    try:
        h, m, sec = (int(x) for x in clock.split(":"))
    except (AttributeError, ValueError):
        return None
    return h * 3600 + m * 60 + sec


def step(earlier, later):
    """Seconds from one stamped line to the next one in the same log.

    Lines are written in order, so a stamp lower than the one before it means
    midnight passed - unless it is lower by only a few minutes, which is the PC
    clock being corrected, not a day going by. A silence of a whole day between
    two lines is invisible here (the next stamp reads like the same day); the
    final silence, up to now, is measured against the file's mtime instead.
    """
    d = later - earlier
    if d < 0:
        d = 0 if d > -CLOCK_STEP_BACK_S else d + 86400
    return d


def ago(secs):
    return "%.0fs" % secs if secs < 3600 else "%.1f h" % (secs / 3600.0)


def read_session(path):
    """Facts about the newest capture session in this log file."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as fh:
        return parse_session(fh.read().splitlines())


def parse_session(lines):
    """Facts about the newest capture session in these log lines."""
    starts = [i for i, l in enumerate(lines)
              if l.startswith("===== capture started")]
    if not starts:
        return None
    i = starts[-1]
    head = HEAD.match(lines[i])
    s = {"start": head.group(1) if head else lines[i][22:41],
         "lift": head.group(2) if head else "?",
         "port": head.group(3).upper() if head else "?",
         "rows": 0, "last_clock": None, "last_ms": None,
         "restarts": [], "link_lost": [], "stopped": False,
         "fw": None, "beacon_lifts": set(),
         # --follow can legitimately move a capture to another COM number.
         # Without reading these back, this tool would call a logger that
         # correctly followed its board DEGRADED for being on the "wrong" port.
         "rebinds": [], "wrong_board": [], "last_search": None, "last_busy": None,
         "last_marker": None,
         # last_clock is the newest sign of life. A logger whose link is lost
         # writes "link lost HH:MM:SS: <error>" every 3 s: not life, but it
         # keeps the file's mtime fresh, so its stamp (tail_clock) is what the
         # mtime is compared with, and since_life carries the age back from it
         # to the last sign of life.
         "tail_clock": None, "since_life": 0,
         # Whether the board was being heard at the end: data and beacons yes;
         # a lost link, a search, a busy port or a foreign board no.
         "observing": False,
         # The position of the newest data row, and the current run of codes
         # no landing has (0, 48-63 - "bad" below): bad_secs is the time the
         # board was heard to sit at such a code, from
         # the run's first row (bad_since) to the newest stamped line - gaps
         # of silence not counted, and bad_gap says one was skipped. bad_span
         # is every step over the same lines, heard or not, to date the first
         # row. Rows are written only on a change (plus a 60 s heartbeat), so a
         # car stuck at a bad code leaves few rows and many beacons, and the
         # beacons' stamps carry the clock across midnight.
         "code": None, "closed": None, "bad_since": None, "bad_secs": None,
         "bad_span": 0, "bad_gap": False, "bad_from_start": False}
    prev = None                   # stamp of the last line, while a run is open
    observing = False
    pending = None                # board ms of a good row inside a bad run
    rows, last_ms, last_mask, last_row = 0, None, None, None

    def clocked(clock, observes, life):
        nonlocal prev, observing
        if s["bad_secs"] is not None:
            t = tod(clock)
            d = step(prev, t)
            s["bad_span"] += d           # heard or not: what dates the run
            # Only an interval the board was heard through counts as bad:
            # a silence longer than a live board allows, or a stretch spent
            # searching, is not something anybody saw.
            if observing and d <= STALE_SECS:
                s["bad_secs"] += d
            elif d:
                s["bad_gap"] = True
            prev = t
        if observes is not None:
            observing = observes
        if life:
            s["last_clock"] = s["tail_clock"] = clock
            s["since_life"] = 0
        else:
            if s["tail_clock"] is not None:
                # A lost link writes a line every 3 s, so a wrapped step longer
                # than a live board's silence is the PC clock pulled back, not
                # a day going by (review round 2: it read 23.8 h for 33 s).
                a, b = tod(s["tail_clock"]), tod(clock)
                d = step(a, b)
                s["since_life"] += 0 if b < a and d > STALE_SECS else d
            s["tail_clock"] = clock

    for l in lines[i + 1:]:
        d = DATA.match(l)
        if d:
            ms, mask = int(d.group(2)), int(d.group(3), 16)
            bad = ((mask & POS_MASK) == POS_ALL_OPEN
                   or (mask & HIGH_MASK) == HIGH_CLOSED)
            if pending is not None:
                # A code with a landing inside a bad run ends it only if it held
                # for DEBOUNCE_MS (CLAUDE.md 6.11, 9.6 rule 4): an open
                # position wire picks up mains for 2-18 ms (6.9), and one such
                # row used to restart the count every time.
                if 0 <= ms - pending < DEBOUNCE_MS:
                    if bad:
                        pending = None          # a blip: the run goes on
                else:
                    pending = None
                    s["bad_since"] = s["bad_secs"] = None
            clock = d.group(1)
            if s["bad_secs"] is not None or s["since_life"]:
                clocked(clock, True, True)
            else:                         # the common case, a million times a month
                observing = True
                s["last_clock"] = s["tail_clock"] = clock
            if bad and s["bad_secs"] is None:
                s["bad_since"], s["bad_secs"], s["bad_gap"] = clock, 0, False
                s["bad_span"] = 0
                s["bad_from_start"] = rows == 0
                prev = tod(clock)
            elif not bad and s["bad_secs"] is not None and pending is None:
                pending = ms
            rows += 1
            last_ms, last_mask, last_row = ms, mask, l
            s["last_marker"] = "data"
            continue
        if l.startswith("===== capture stopped"):
            s["stopped"] = True
            observing = False
            continue
        m = MARK.match(l)
        if not m:
            continue
        body = m.group(1)
        if body.startswith("link lost"):
            s["link_lost"].append(body)
            s["last_marker"] = "link lost"
            lost = LINK_LOST.match(body)
            if lost:
                clocked(lost.group(1), False, False)
            else:
                observing = False
            continue
        b = BEACON.search(body)
        if b:
            s["fw"] = b.group(1) + " " + b.group(2)
            s["beacon_lifts"].add(int(b.group(3)))
            s["last_marker"], observes = "beacon", True
        elif body.startswith("board restarted") or body.startswith("board clock wrapped"):
            if body.startswith("board restarted"):
                s["restarts"].append(body)
            s["last_marker"], observes = "restart", True
        elif body.startswith("rebound to "):
            # Written before the new port is opened and checked; the board
            # counts as heard again from the confirmed beacon or "listening",
            # not from here (the check can still fail after 75 s).
            s["rebinds"].append(body)
            s["last_marker"], observes = "rebound", None
            moved = re.match(r"rebound to (COM\d+)", body)
            if moved:
                s["port"] = moved.group(1)   # where it is now, not where it began
        elif body.startswith("wrong board on "):
            s["wrong_board"].append(body)
            s["last_marker"], observes = "wrong board", False
        elif body.startswith("searching for Lift"):
            s["last_search"] = body
            s["last_marker"], observes = "search", False
        elif "is held by another program - waiting" in body:
            s["last_busy"] = body
            s["last_marker"], observes = "busy", False
        elif body.startswith("listening") or body.startswith("armed"):
            # the port is open and the board answered: whatever it was
            # waiting for or searching for is over
            s["last_marker"], observes = "listening", True
        else:
            observes = None
        # Every other marker the logger writes ends in a wall-clock stamp, and
        # counts as a sign of life -- a capture that is out searching for its
        # board writes no data lines for minutes, and reading only data lines
        # would call that frozen.
        tail = body.split()[-1] if body.split() else ""
        if re.fullmatch(r"\d\d:\d\d:\d\d", tail):
            clocked(tail, observes, True)
        elif observes is not None:
            observing = observes
    if pending is not None:
        # The newest row is a real position, however briefly seen so far.
        s["bad_since"] = s["bad_secs"] = None
    if last_mask is not None:
        s["code"] = decode_floor(last_mask, POSITION_BITS)
        s["closed"] = last_row[DATA.match(last_row).end():].strip() or "-"
    s["rows"], s["last_ms"], s["observing"] = rows, last_ms, observing
    return s


def written_ago(path, now=None):
    """Seconds since the file was last written, or None if it cannot be read."""
    try:
        return (now or _now()).timestamp() - os.path.getmtime(path)
    except OSError:
        return None


def secs_ago(clock, written=None, now=None):
    """Seconds since a line stamped HH:MM:SS was written.

    The stamp has no date (CLAUDE.md 6.18), so on its own it gives the age
    modulo a day. This used to fold every gap over 12 h into a negative one,
    as if the clock had just crossed midnight - so a logger silent for 12-24 h
    (a board in a cabinet whose power went off overnight) read as fresh and
    was reported CAPTURING. A line cannot be from the future, and it is at
    least as old as the file's last write (`written`, from the mtime, which has
    a date): the smallest age that agrees with both is the answer. Negative
    only when the PC clock was moved back after the line was written.
    """
    t = tod(clock)
    if t is None:
        return None
    now = now or _now()
    age = (now.hour * 3600 + now.minute * 60 + now.second) - t
    floor = -CLOCK_STEP_BACK_S if written is None else written - MTIME_SLACK_S
    return float(floor + (age - floor) % 86400)


def pid_alive(lift):
    """The pid the logger left behind, if that process still exists.

    Reading a process's command line needs rights this shell may not have over
    a process the Scheduled Task started; asking whether a pid exists does not.
    """
    path = "capture_lift_%d.pid" % lift
    try:
        with open(path, encoding="utf-8") as fh:
            pid = fh.read().strip()
        # read after the content: a file rewritten in between is judged by a
        # time at least as new as the pid it holds
        written = os.path.getmtime(path)
    except OSError:
        return None
    if not pid.isdigit():
        return None
    # A logger holding its lift's lock (log_lift.py, since 9 Oct 2026) is
    # alive, and it wrote this pid file right after taking the lock.
    if lift_lock_held(lift):
        return int(pid)
    # Windows reuses pid numbers, so a pid file left behind by a reboot can
    # name an unrelated python.exe. time.monotonic() counts from boot on
    # Windows, so this is the boot instant without asking WMI for it.
    boot = time.time() - time.monotonic()
    if written < boot:
        return None
    # Name and creation time together. Numbers are reused while the machine
    # runs as well: a logger killed outright leaves its pid file, and a python
    # started later can inherit the number. The writer existed when it wrote
    # the file, so a process created well after that write is somebody else -
    # the same rule and slack as start_captures.ps1, so the two never disagree.
    ps = ("$p = Get-CimInstance Win32_Process -Filter 'ProcessId=%s' "
          "-ErrorAction SilentlyContinue; if ($p) { $c = ''; "
          "if ($p.CreationDate) { $c = [DateTimeOffset]::new($p.CreationDate)"
          ".ToUnixTimeSeconds() }; $p.Name + '|' + $c }" % pid)
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    name, _, created = out.strip().partition("|")
    if name.lower() != "python.exe":
        return None
    slack = (PID_REUSE_SLACK_S if written - boot < BOOT_CLOCK_WINDOW_S
             else PID_REUSE_SLACK_LATE_S)
    if created.isdigit() and int(created) > written + slack:
        return None
    return int(pid)


def lift_lock_held(lift):
    """True if a logger holds capture_lift_<n>.lock - i.e. one is alive.

    False also when nobody holds it, which does NOT mean no logger: one from
    before the lock holds none. Takes the lock for an instant when it is free;
    a starting logger retries for five seconds, so the two cannot trip each
    other.
    """
    try:
        import msvcrt
    except ImportError:
        return False
    try:
        fd = os.open("capture_lift_%d.lock" % lift, os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return False
    finally:
        os.close(fd)


def check(lift, procs):
    path = "capture_lift_%d.log" % lift
    proc = procs.get(lift_id(str(lift)))
    # Taken before the log is read: a month-long session takes seconds to
    # parse, and that used to be added to every age. A line written during the
    # read can only make the newest stamp a little newer than this.
    now = _now()
    s = read_session(path)
    if s is None:
        return "NO LOG", ["%s has no capture session in it" % path]

    bad = False
    tail_age = secs_ago(s["tail_clock"], written_ago(path, now), now)
    future = tail_age is not None and tail_age < -MTIME_SLACK_S
    raw_tail = tail_age
    if tail_age is not None:
        tail_age = max(tail_age, 0.0)
    # The newest sign of life: the newest line's age, plus any run of
    # "link lost" lines written since the last real one.
    age = None if s["last_clock"] is None or tail_age is None \
        else tail_age + s["since_life"]
    age_txt = "never" if age is None else ago(age) + " ago"
    span = ""
    started = None
    try:
        started = datetime.strptime(s["start"], "%Y-%m-%d %H:%M:%S")
        span = " (%.1f d)" % ((now - started).total_seconds() / 86400)
    except ValueError:
        pass

    notes = [
        "session %s%s   port %s   rows %s   last line %s (%s)"
        % (s["start"], span, s["port"], format(s["rows"], ","),
           s["last_clock"] or "-", age_txt),
        "firmware %s   board clock %.1f h   restarts %d   link lost %d   "
        "position code %s"
        % (s["fw"] or "no beacon seen", (s["last_ms"] or 0) / 3600000.0,
           len(s["restarts"]), len(s["link_lost"]),
           "-" if s["code"] is None else s["code"]),
    ]

    if future:
        notes.append("the newest line is stamped %s in the future: the PC clock "
                     "was moved back after it was written" % ago(-raw_tail))

    if s["bad_secs"] is not None and tail_age is not None:
        # Live: the board is being heard right now, so the run reaches to now.
        # Otherwise only what was heard counts - the last state before a
        # silence is not "held" through it (CLAUDE.md 6.15 item 2).
        live = (age is not None and age <= STALE_SECS and s["observing"]
                and not s["stopped"])
        held = s["bad_secs"] + (tail_age if live else 0)
        if held >= NO_LANDING_SECS:
            # A live, beaconing logger with correct identity - every check
            # below passes - while the one thing it is for, the floor, is gone.
            why = []
            if not live:
                why.append("nothing heard from the board for the last %s"
                           % ago(age if age is not None else tail_age)
                           if age is None or age > STALE_SECS else
                           "the board is not being heard (%s)"
                           % ("session stopped" if s["stopped"] else s["last_marker"]))
            if s["bad_gap"]:
                why.append("time with nothing heard from the board is not counted")
            if s["bad_from_start"]:
                why.append("the session's first row already had no landing, so it "
                           "may have begun earlier")
            # The run's first row has a time and no date. Walking every stamp
            # since it (bad_span) gives its date - unless the PC clock was
            # stepped back inside the run, which reads as a day going by. So
            # the walk only chooses among the dates the row can have: not
            # before the session began, and at least the heard code-0 time
            # before the newest line (give or take an hour of clock step).
            # Review rounds 1 and 2 each broke one of these used alone.
            tail_at = now - timedelta(seconds=tail_age)
            est = tail_at - timedelta(seconds=s["bad_span"])
            t0 = tod(s["bad_since"])
            day = est.replace(hour=t0 // 3600, minute=t0 // 60 % 60,
                              second=t0 % 60, microsecond=0)
            cands = [day + timedelta(days=k) for k in (-1, 0, 1)]
            hi = tail_at - timedelta(seconds=s["bad_secs"]) + timedelta(hours=1)
            fits = [c for c in cands if c <= hi and
                    (started is None or c >= started - timedelta(seconds=2))]
            since = min(fits or cands, key=lambda c: abs(c - est))
            if s["code"] == 0:
                meaning = (
                    "none of the six position contacts (D24-D29) is closed. No "
                    "landing has code 0 (B1 is 1): the position wiring or the "
                    "cabinet's relay supply is off, the car is at B1 with a dead "
                    "VS2 wire, or somebody is working on the cabinet (CLAUDE.md 9.7)")
            else:
                meaning = (
                    "%s. No landing has a code above %d (Lift 5's top; Lifts 1-3 "
                    "stop at 46): a position wire is shorted to the common or to "
                    "another wire, or somebody is working on the cabinet "
                    "(CLAUDE.md 9.7)"
                    % ("all six position contacts (D24-D29) are closed"
                       if s["code"] == 63 else
                       "VS6 and VS7 (D28, D29) are closed together", TOP_CODE))
            notes.append(
                "!! position code %d for %s%s, since %s%s%s: %s. Contacts closed "
                "%s: %s"
                % (s["code"], "at least " if why else "", ago(held),
                   "before " if s["bad_from_start"] else "",
                   since.strftime("%Y-%m-%d %H:%M:%S"),
                   " (" + "; ".join(why) + ")" if why else "", meaning,
                   "now" if live else "at the last row",
                   "none" if s["closed"] in (None, "-") else s["closed"]))
            bad = True

    wrong = s["beacon_lifts"] - {lift}
    if wrong:
        notes.append("!! the board on this port announced LIFT=%s -- this log "
                     "may hold another lift's data" % sorted(wrong))
        bad = True
    if not s["beacon_lifts"]:
        notes.append("!! no LIFT= beacon in this session -- identity unverified")
        bad = True
    if s["restarts"]:
        notes.append("last restart: " + s["restarts"][-1])
    if s["link_lost"]:
        notes.append("last link loss: " + s["link_lost"][-1])
    if s["rebinds"]:
        notes.append("followed its board %d time(s), last: %s"
                     % (len(s["rebinds"]), s["rebinds"][-1]))
    if s["wrong_board"]:
        notes.append("saw a foreign board: " + s["wrong_board"][-1])

    if proc is None:
        # A logger started by the Scheduled Task reports an empty CommandLine
        # to a query from an ordinary shell, so it is invisible to running()
        # even while it writes. Its pid file still names a process that exists,
        # and process existence crosses that privilege boundary where the
        # command line does not.
        alive_pid = pid_alive(lift)
        # A held lock is a live logger even when its pid file is missing or
        # empty - the launcher reads it the same way.
        held = alive_pid is None and lift_lock_held(lift)
        if alive_pid or held:
            # A live pid proves a process, not a capture. This used to return
            # CAPTURING right here, skipping every check below - so a logger
            # silent for an hour, or (now that the pid file is written before
            # the search) one still looking for its board, read as healthy.
            # It is judged by its log like any visible logger.
            proc = {"pid": alive_pid, "port": None, "hidden": True}
            notes.append(
                "process not visible from this shell (a capture started by the "
                "scheduled task hides its command line), but capture_lift_%d.pid "
                "names pid %d and that process is alive" % (lift, alive_pid)
                if alive_pid else
                "process not visible from this shell and capture_lift_%d.pid is "
                "missing or empty, but capture_lift_%d.lock is held: a logger "
                "owns this lift" % (lift, lift))
        else:
            # Last resort. A logger from before pid files existed leaves
            # neither a readable command line nor a pid file, but a log line
            # one second old is not the log of a stopped capture. Saying
            # STOPPED next to "last line 0s ago" is the contradiction this file
            # is built to avoid.
            if age is not None and age <= STALE_SECS:
                return "CAPTURING?", notes + [
                    "no visible process and no live pid file, but the log was written "
                    "%s ago - something is capturing this lift and this tool "
                    "cannot say what. Restart it to get a pid file." % ago(age)]
            return "STOPPED", notes + ["no log_lift.py process is running for this lift"]
    notes.insert(0, "pid %s  %s" % (proc["pid"] or "?", proc["port"] or (
        "port not visible" if proc.get("hidden") else "auto")))
    if proc["port"] is not None and proc["port"] != s["port"]:
        notes.append("!! process is on %s but the session header says %s -- the "
                     "log was reopened elsewhere" % (proc["port"], s["port"]))
        bad = True
    if s["stopped"]:
        notes.append("!! the newest session in the log is marked stopped, yet a "
                     "process is running -- it is writing somewhere else")
        bad = True
    if s["last_marker"] == "search" and (age is None or age <= SEARCH_STALE_SECS):
        # --follow holds each port for ~35s while it listens for an identity,
        # so a capture mid-search is working, not wedged - but it is not
        # recording either, however recent its last search line is. A logger
        # started with "auto" writes one of these per pass from the moment
        # its session opens. A pass that has not ended in SEARCH_STALE_SECS
        # is no longer a pass, and falls through to STALE.
        return "SEARCHING", notes + ["looking for its board by identity: "
                                     + (s["last_search"] or "")]
    if s["last_marker"] == "busy" and (age is None or age <= BUSY_STALE_SECS):
        # Waiting for a port another program holds - typically a search
        # probing it at boot. Not recording, not wedged either.
        return "WAITING", notes + ["its port is held by another program; it "
                                   "waits up to 120 s, then gives up: "
                                   + (s["last_busy"] or "")]
    if age is not None and age > STALE_SECS:
        if s["last_marker"] == "link lost":
            return "STALE", notes + ["process alive but its link is lost: nothing "
                                     "heard from the board for %s (it retries "
                                     "every 3 s)" % ago(age)]
        return "STALE", notes + ["process alive but nothing written for %s "
                                 "(a live board beacons every 30s)" % ago(age)]
    return ("DEGRADED" if bad else "CAPTURING"), notes


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    quiet = "--quiet" in sys.argv or "-q" in sys.argv
    lifts = [int(a) for a in args] if args else DEFAULT_LIFTS

    if os.path.exists("STOP_CAPTURE"):
        print("STOP_CAPTURE exists -- every logger will exit at its next read\n")

    procs = running()
    worst = 0
    for lift in lifts:
        verdict, notes = check(lift, procs)
        ok = verdict == "CAPTURING"   # "CAPTURING?" is deliberately not ok
        worst = max(worst, 0 if ok else 1)
        print("%slift %d  %s" % ("ok " if ok else "!! ", lift, verdict))
        if not quiet:
            for n in notes:
                print("      " + n)
            print()

    extra = sorted(set(procs) - {str(l) for l in lifts})
    if extra:
        print("note: also running, not asked about: "
              + ", ".join("lift %s on %s" % (e, procs[e]["port"]) for e in extra))

    print("ALL CAPTURING" if worst == 0 else "NEEDS ATTENTION")
    return worst


if __name__ == "__main__":
    sys.exit(main())
