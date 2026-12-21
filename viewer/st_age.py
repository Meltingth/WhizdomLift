"""When did the logger stamp the last valid ST row of each lift? Read-only.

The time reported is the PC time that log_lift.py stamped on the newest data row
that passed its checks (and the checks below). It says when the Gateway logged a
valid ST from that lift; it does not certify where the car physically is.

Reads the capture log only - never a serial port, never the logger's state.

A valid ST row (log_lift.py writes it after its own validation):
    HH:MM:SS.mmm  <board_ms, right-aligned>  <13 hex digits>  <D-pins or ->
  - a complete line (ends in a newline); board_ms fits in uint32; the mask is
    13 hex digits; the pin list is exactly the pins the mask says are closed
  - in the newest session ("===== capture started YYYY-MM-DD HH:MM:SS  lift=<n> ...")
  - preceded in that session by a "--- FW ... LIFT=<n> ... ---" beacon with no
    link lost / rebound / searching / busy / wrong board in between, and not
    followed by a beacon for another lift or a wrong-board marker before the next
    beacon for this lift

Dating (rows carry only HH:MM:SS.mmm):
  - Every stamped line is dated FORWARD from the session header, which carries the
    full date: a time of day more than 12 h earlier than the previous line is the
    next day; one less than 10 min "ahead" across midnight (23:59:58 after 00:00:02)
    is the clock set back a little; any other step back is the PC clock set back
    (same day); any other step forward is time passing.
  - That chain is wrong only if a whole day passed with no line at all, or the
    clock was set back across midnight. Either makes the chain's date for the
    newest line disagree with the file's modification time (the logger is
    line-buffered, so mtime is the time of its last line). The chain is accepted
    only when its newest line agrees with mtime; otherwise the lift is UNKNOWN.
  - mtime is only that check: it never dates a row. A beacon, a marker, a new
    request, the HTTP time or a touched mtime can therefore never make an old row
    new; at worst they make it UNKNOWN.

The newest session header is looked for within READ_BUDGET bytes from the end;
further back, or for another lift, the answer is UNKNOWN. The session is read
once from its header, then only what is appended (verified: the 4 KB before the
old end are unchanged); a shorter, replaced or rewritten file is read again from
scratch. A fresh reader and an incremental one feed the same lines through the
same rules, so they give the same answer.
"""
import hashlib
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

ROW = re.compile(r"^(\d\d):(\d\d):(\d\d)\.(\d{3}) {2,}(\d{1,10}) {2}([0-9A-Fa-f]{13}) {2}(-|D\d+(?:,D\d+)*)$")
HEADER = re.compile(r"^===== capture started (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)  lift=(\S+)  port=.* =====$")
STOPPED = re.compile(r"^===== capture stopped (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
LINK_LOST = re.compile(r"^--- link lost (\d\d:\d\d:\d\d): .* ---$")
MARK = re.compile(r"^--- (.*) (\d\d:\d\d:\d\d) ---$")
BEACON = re.compile(r"^FW \S+.*\bLIFT=(\d+)\b")
BREAKS = ("rebound to ", "searching for Lift", "wrong board on ")
BUSY = " is held by another program"
HEADER_BYTES = b"===== capture started "

UINT32 = 4294967295
DIG_FIRST, NPINS = 2, 52            # mask bit i is pin D(2+i); a clear bit is a closed contact
MIDNIGHT_S = 12 * 3600              # a step back larger than this is the next day
BACK_ACROSS_S = 600                 # a "step forward" of more than 24 h minus this is a small step back across midnight
MTIME_AHEAD_S = 120                 # mtime may trail the newest line (line-buffered) by this much
MTIME_BEHIND_S = 2                  # ... and lead it by rounding only
READ_BUDGET = 64 << 20              # the session header must be within this many bytes of the end
CHUNK = 1 << 20
TAIL = 4096
KEEP = 8                            # newest confirmed rows kept (a few may postdate a sample)
STALE_MS = 90000
UNKNOWN = {"last_valid_st_at": None, "last_valid_st_age_s": None, "st_freshness": "UNKNOWN"}


def closed_pins(mask):
    return [DIG_FIRST + i for i in range(NPINS) if not (mask >> i) & 1]


def row_of(line):
    """(seconds since midnight incl. ms, board_ms) for a well-formed data row, else None."""
    r = ROW.match(line)
    if not r:
        return None
    h, m, s, frac, ms, mask_hex, pins = r.groups()
    h, m, s, frac, ms = int(h), int(m), int(s), int(frac), int(ms)
    if h > 23 or m > 59 or s > 59 or ms > UINT32:
        return None
    want = ",".join("D%d" % p for p in closed_pins(int(mask_hex, 16))) or "-"
    if pins != want:
        return None
    return h * 3600 + m * 60 + s + frac / 1000.0, ms


def classify(line, lift):
    """(kind, seconds since midnight or None, detail) for one complete line after the header.

    kinds: row, beacon_ok, beacon_other, break, lost, mark, stopped, header, none."""
    if line.startswith("====="):
        if HEADER.match(line):
            return "header", None, None
        m = STOPPED.match(line)
        if m:
            return "stopped", None, datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        return "none", None, None
    r = row_of(line)
    if r:
        return "row", r[0], None
    m = LINK_LOST.match(line)
    if m:
        h, mi, s = map(int, m.group(1).split(":"))
        return "lost", h * 3600 + mi * 60 + s, None
    m = MARK.match(line)
    if m:
        h, mi, s = map(int, m.group(2).split(":"))
        if h > 23 or mi > 59 or s > 59:
            return "none", None, None
        tod, body = h * 3600 + mi * 60 + s, m.group(1)
        b = BEACON.match(body)
        if b:
            return ("beacon_ok" if b.group(1) == str(lift) else "beacon_other"), tod, b.group(1)
        if body.startswith(BREAKS) or BUSY in body:
            return "break", tod, body
        return "mark", tod, None
    return "none", None, None


class Session:
    """Forward state of one lift's newest session, fed complete lines in file order."""

    def __init__(self, lift, header_dt):
        self.lift = str(lift)
        self.cur = header_dt            # date-time of the newest stamped line so far
        self.proved = False             # a beacon for this lift since the last break
        self.rows = []                  # local datetimes of proven rows, oldest first
        self.pending_from = None        # index of the first row since the last beacon for this lift
        self.problem = None             # set when nothing more in this session can be trusted

    def feed(self, line):
        kind, tod, detail = classify(line, self.lift)
        if kind == "none":
            return
        if kind == "header":
            self.problem = "a session header inside the session"
            return
        if kind == "stopped":
            if abs((detail - self.cur).total_seconds()) > MTIME_AHEAD_S:
                self.problem = "the session's stop time disagrees with its lines - the dates cannot be proven"
            self.cur = max(self.cur, detail)
            self.proved = False
            return
        day = datetime(self.cur.year, self.cur.month, self.cur.day)
        cand = day + timedelta(seconds=tod)
        delta = (cand - self.cur).total_seconds()
        if delta < -MIDNIGHT_S:
            cand += timedelta(days=1)   # midnight passed
        elif delta > 86400 - BACK_ACROSS_S:
            cand -= timedelta(days=1)   # the clock was set back a little, across midnight
        self.cur = cand                 # any other step back: the clock was set back, same day
        if kind == "row":
            if self.proved:
                self.rows.append(cand)
                if self.pending_from is None:
                    self.pending_from = len(self.rows) - 1
                if self.pending_from > KEEP:            # keep KEEP confirmed rows before the pending ones
                    cut = self.pending_from - KEEP
                    del self.rows[:cut]
                    self.pending_from -= cut
        elif kind == "beacon_ok":
            self.proved = True
            self.pending_from = None                    # every row so far is confirmed after
            if len(self.rows) > KEEP:
                del self.rows[:len(self.rows) - KEEP]
        elif kind == "beacon_other" or (kind == "break" and "wrong board on " in detail):
            if self.pending_from is not None:          # rows since the last beacon for this lift are suspect
                del self.rows[self.pending_from:]
            self.pending_from = None
            self.proved = False
        elif kind in ("break", "lost"):
            self.proved = False


def find_header(path, size, budget=READ_BUDGET):
    """(offset of the newest session header line, its bytes) within budget, else (None, None)."""
    with open(path, "rb") as fh:
        end, carry = size, b""
        floor = max(0, size - budget - 1)               # one byte more: the newline before a header at the edge
        while end > floor:
            start = max(floor, end - CHUNK)
            fh.seek(start)
            buf = fh.read(end - start) + carry
            i = buf.rfind(HEADER_BYTES)
            while i >= 0:
                if (i == 0 and start == 0) or (i > 0 and buf[i - 1:i] == b"\n"):
                    nl = buf.find(b"\n", i)
                    if nl < 0:
                        return None, None              # the header line itself is not complete yet
                    return start + i, buf[i:nl].rstrip(b"\r")
                i = buf.rfind(HEADER_BYTES, 0, i)
            carry = buf[:len(HEADER_BYTES) + 256]       # a header split across chunks is found next time
            end = start
    return None, None


class LogState:
    """One lift's log: how far it has been read, and the session state."""

    def __init__(self, path, lift, tz):
        self.path, self.lift, self.tz = path, str(lift), tz
        self.reset()

    def reset(self):
        self.ino = self.pos = self.tail = self.session = None
        self.problem = "not read yet"

    full_reads = 0                                      # times the session was read from its header

    def _hash_before(self, end):
        with open(self.path, "rb") as fh:
            lo = max(0, end - TAIL)
            fh.seek(lo)
            return hashlib.sha256(fh.read(end - lo)).hexdigest()

    def refresh(self, max_bytes=None):
        """Bring the state up to date with the file, reading at most max_bytes past the
        header in this call. Returns True when every complete line has been read."""
        try:
            st = os.stat(self.path)
        except OSError:
            self.reset()
            self.problem = "no capture log"
            return True
        size = st.st_size
        if self.pos is not None:
            try:
                same = st.st_ino == self.ino and size >= self.pos and self._hash_before(self.pos) == self.tail
            except OSError:
                same = False
            if not same:
                self.reset()                            # replaced, shortened or rewritten: start over
        if self.pos is None:
            self.full_reads += 1
            off, line = find_header(self.path, size, READ_BUDGET)
            self.ino = st.st_ino
            if off is None:
                self.session, self.problem = None, ("no complete session header within the last %d MB of the log"
                                                    % (READ_BUDGET >> 20))
                self.pos, self.tail = size, self._hash_before(size)
                return True
            h = HEADER.match(line.decode("utf-8", "replace"))
            if not h:
                self.session, self.problem = None, "the newest session header cannot be read"
            elif h.group(2) != self.lift:
                self.session, self.problem = None, "the newest session is for lift=%s, not %s" % (h.group(2), self.lift)
            else:
                self.session = Session(self.lift, datetime.strptime(h.group(1), "%Y-%m-%d %H:%M:%S"))
                self.problem = None
            self.pos = off + len(line) + 1
        left = size - self.pos
        if left <= 0:
            self.tail = self._hash_before(self.pos)
            return True
        want = left if max_bytes is None else min(left, max_bytes)
        with open(self.path, "rb") as fh:
            fh.seek(self.pos)
            data = fh.read(want)
        nl = data.rfind(b"\n")
        if nl < 0:
            if want < left:                             # one line longer than a whole step: not a log line
                self.session, self.problem = None, "an over-long line in the log"
                self.pos = size
            self.tail = self._hash_before(self.pos)
            return True
        data = data[:nl + 1]
        for raw in data.split(b"\n")[:-1]:
            line = raw.rstrip(b"\r").decode("utf-8", "replace")
            if line.startswith("===== capture started") and HEADER.match(line):
                self.reset()                            # a newer session began: read it from its header
                return self.refresh(max_bytes)
            if self.session is not None and self.session.problem is None:
                self.session.feed(line)
        self.pos += len(data)
        self.tail = self._hash_before(self.pos)
        return want >= left

    def caught_up(self):
        try:
            return self.pos is not None and os.path.getsize(self.path) - self.pos < (1 << 16)
        except OSError:
            return True

    def answer(self, sample_ms):
        """(fields, why) at the sample instant; why is '' unless UNKNOWN."""
        if self.problem:
            return dict(UNKNOWN), self.problem
        s = self.session
        if s is None:
            return dict(UNKNOWN), "no session"
        if s.problem:
            return dict(UNKNOWN), s.problem
        if not self.caught_up():
            return dict(UNKNOWN), "the log is still being read"
        try:
            mtime = datetime.fromtimestamp(os.stat(self.path).st_mtime_ns / 1e9, self.tz).replace(tzinfo=None)
        except OSError:
            return dict(UNKNOWN), "no capture log"
        gap = (mtime - s.cur).total_seconds()
        if not -MTIME_BEHIND_S <= gap <= MTIME_AHEAD_S:
            return dict(UNKNOWN), ("the file's modification time (%s) disagrees with its newest line as dated from "
                                   "the session start (%s) - a day with no line, a clock set back across midnight "
                                   "or a touched file; the dates cannot be proven" % (
                                       mtime.strftime("%Y-%m-%d %H:%M:%S"), s.cur.strftime("%Y-%m-%d %H:%M:%S")))
        for dt in reversed(s.rows):
            utc_ms = int(round(dt.replace(tzinfo=self.tz).astimezone(timezone.utc).timestamp() * 1000))
            if utc_ms <= sample_ms:
                age_ms = sample_ms - utc_ms                     # whole milliseconds, never rounded first
                return {"last_valid_st_at": iso_utc(utc_ms), "last_valid_st_age_s": age_ms / 1000.0,
                        "st_freshness": "VALID" if age_ms < STALE_MS else "STALE"}, ""
        if s.rows:
            return dict(UNKNOWN), "no proven ST row at or before the sample instant"
        return dict(UNKNOWN), "no proven ST row in the current session"


def parse(path, lift, tz):
    """A fresh, fully read state - what a newly started Viewer sees."""
    st = LogState(path, lift, tz)
    while not st.refresh(8 << 20):
        pass
    return st


def fields(state, sample_ms):
    return state.answer(sample_ms)


def iso_utc(ms):
    return datetime.fromtimestamp(ms // 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % (ms % 1000)


class Tracker:
    """Keeps every lift's LogState up to date and answers from it.

    background=True (the Viewer): a daemon thread reads each log in steps about
    every second, so a request never waits for a large first read - it gets
    UNKNOWN for that lift until the read is done. background=False (tests): each
    answer brings that lift up to date first."""

    def __init__(self, root, lifts=(1, 2, 3, 5), tz=None, background=True, step_bytes=8 << 20, period_s=1.0):
        self.root = root
        self.tz = tz or datetime.now().astimezone().tzinfo
        self.states = {n: LogState(os.path.join(root, "capture_lift_%d.log" % n), n, self.tz) for n in lifts}
        self.lock = threading.Lock()
        self.step, self.period = step_bytes, period_s
        self.background = background
        self._busy = 0                                  # requests in progress: the reader waits for them
        self._busy_lock = threading.Lock()
        if background:
            threading.Thread(target=self._run, name="st_age", daemon=True).start()

    @property
    def full_reads(self):
        return sum(st.full_reads for st in self.states.values())

    def _refresh(self, n):
        with self.lock:
            return self.states[n].refresh(self.step)

    def hold(self):
        """with tracker.hold(): ... - the background reader pauses while a request is built,
        so a large first read never slows an answer (it waits at most one 256 KB step)."""
        tracker = self

        class _Hold:
            def __enter__(self):
                with tracker._busy_lock:
                    tracker._busy += 1

            def __exit__(self, *exc):
                with tracker._busy_lock:
                    tracker._busy -= 1
        return _Hold()

    def _yield(self):
        time.sleep(0.005)
        while self._busy:
            time.sleep(0.01)

    def _run(self):
        while True:
            for n in list(self.states):
                try:
                    self._yield()
                    while not self._refresh(n):
                        self._yield()
                except Exception:
                    pass
            time.sleep(self.period)

    def for_lift(self, n, sample_ms):
        if not self.background:
            while not self._refresh(n):
                pass
        with self.lock:
            try:
                return self.states[n].answer(sample_ms)
            except Exception as e:                      # never break the Viewer over this
                return dict(UNKNOWN), "error: %r" % e
