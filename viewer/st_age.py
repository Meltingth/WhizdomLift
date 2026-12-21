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
  - preceded in that session by a "--- FW ... LIFT=<n> HH:MM:SS ---" beacon
    with exactly one complete, terminal LIFT field. A marker glued to another
    line cannot prove identity. A torn session start requires a new header.
  - no link loss, rebound, search, busy or wrong board since that beacon
  - no conflicting identity before the next beacon for this lift

Dating (rows carry only HH:MM:SS.mmm):
  - Every stamped line is dated FORWARD from the session header, which carries the
    full date: a time of day more than 12 h earlier than the previous line is the
    next day; one less than 10 min "ahead" across midnight (23:59:58 after 00:00:02)
    is the clock set back a little; any other step back is the PC clock set back
    (same day); any other step forward is time passing.
  - Every visible clock rollback discards earlier ST evidence. A quiet log can
    miss a rollback, so the Viewer also records file offsets when its own wall
    clock goes back. Only subsequent ST rows can restore freshness.
  - The HTTP publisher takes a file boundary before the worker starts. It
    can show STALE history, but VALID requires a complete ST starting at or
    beyond that boundary. A restart loses any memory of silent clock changes.
  - The inferred date may be wrong after a long silence. The chain is accepted
    only when its newest line agrees with mtime; otherwise the lift is UNKNOWN.
  - mtime is only that check: it never dates a row. A beacon, a marker, a new
    request, the HTTP time or a touched mtime can therefore never make an old row
    new; at worst they make it UNKNOWN.

The newest session header is looked for within READ_BUDGET bytes from the end;
further back, or for another lift, the answer is UNKNOWN. The session is read
once from its header, then only what is appended. Verify file identity, the
session header and the 4 KiB before the cursor on every continuation. This
assumes an append-only logger and cannot detect arbitrary edits in the middle.
"""
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

ROW = re.compile(r"^(\d\d):(\d\d):(\d\d)\.(\d{3}) {2,}(\d{1,10}) {2}([0-9A-Fa-f]{13}) {2}(-|D\d+(?:,D\d+)*)$")
HEADER = re.compile(r"^===== capture started (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)  lift=(\S+)  port=.* =====$")
STOPPED = re.compile(r"^===== capture stopped (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
LINK_LOST = re.compile(r"^--- link lost (\d\d:\d\d:\d\d): .* ---$")
MARK = re.compile(r"^--- (.*) (\d\d:\d\d:\d\d) ---$")
BEACON = re.compile(r"FW \S+(?:[ \t]+\S+)*[ \t]+LIFT=([0-9]+)")
BREAKS = ("rebound to ", "searching for Lift", "wrong board on ")
BUSY = " is held by another program"
HEADER_BYTES = b"===== capture started"  # same boundary as lift_now.parse, even for damaged headers

UINT32 = 4294967295
DIG_FIRST, NPINS = 2, 52            # mask bit i is pin D(2+i); a clear bit is a closed contact
MIDNIGHT_S = 12 * 3600              # a step back larger than this is the next day
BACK_ACROSS_S = 600                 # a "step forward" of more than 24 h minus this is a small step back across midnight
MTIME_AHEAD_S = 120                 # mtime may trail the newest line (line-buffered) by this much
MTIME_BEHIND_S = 2                  # ... and lead it by rounding only
READ_BUDGET = 64 << 20              # the session header must be within this many bytes of the end
CHUNK = 1 << 20
TAIL = 4096
SYNC_BYTES = 16 << 10               # maximum new bytes to parse on the HTTP path
KEEP = 8                            # newest confirmed rows kept (a few may postdate a sample)
STALE_MS = 90000
UNKNOWN = {"last_valid_st_at": None, "last_valid_st_age_s": None, "st_freshness": "UNKNOWN"}


def closed_pins(mask):
    return [DIG_FIRST + i for i in range(NPINS) if not (mask >> i) & 1]


@lru_cache(maxsize=1024)
def pin_text(mask_hex):
    return ",".join("D%d" % p for p in closed_pins(int(mask_hex, 16))) or "-"


def row_of(line):
    """(seconds since midnight incl. ms, board_ms) for a well-formed data row, else None."""
    r = ROW.match(line)
    if not r:
        return None
    h, m, s, frac, ms, mask_hex, pins = r.groups()
    h, m, s, frac, ms = int(h), int(m), int(s), int(frac), int(ms)
    if h > 23 or m > 59 or s > 59 or ms > UINT32:
        return None
    if pins != pin_text(mask_hex):
        return None
    return h * 3600 + m * 60 + s + frac / 1000.0, ms


def classify(line, lift):
    """(kind, seconds since midnight or None, detail) for one complete line after the header.

    kinds: row, beacon_ok, beacon_other, break, lost, mark, stopped, header, torn, none."""
    r = row_of(line)
    if r:
        return "row", r[0], None
    # A missing LF can glue an identity change to a row or marker. Never
    # interpret the suffix as an independent beacon or use its timestamp.
    if line.find("--- ", 1) >= 0 or line.find("===== capture", 1) >= 0:
        return "torn", None, None
    if line.startswith("====="):
        if HEADER.match(line):
            return "header", None, None
        m = STOPPED.match(line)
        if m:
            return "stopped", None, datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        return "none", None, None
    m = LINK_LOST.match(line)
    if m:
        h, mi, s = map(int, m.group(1).split(":"))
        return "lost", h * 3600 + mi * 60 + s, None
    m = MARK.match(line)
    if m:
        h, mi, s = map(int, m.group(2).split(":"))
        if h > 23 or mi > 59 or s > 59:
            return ("torn" if line.startswith("--- FW ") else "none"), None, None
        tod, body = h * 3600 + mi * 60 + s, m.group(1)
        if body.startswith("FW "):
            b = BEACON.fullmatch(body)
            if not b or body.count("LIFT=") != 1:
                return "beacon_other", tod, None
            return ("beacon_ok" if b.group(1) == str(lift) else "beacon_other"), tod, b.group(1)
        if body.startswith(BREAKS) or BUSY in body:
            return "break", tod, body
        return "mark", tod, None
    if line.startswith("--- FW "):
        return "torn", None, None
    return "none", None, None


def partial_marker(raw):
    """A plain unfinished ST is harmless until LF. A joined marker is not."""
    return raw.find(b"---", 1) >= 0 or raw.find(b"=====", 1) >= 0


def conflict(kind, detail):
    return kind == "beacon_other" or (kind == "break" and detail.startswith("wrong board on "))


def position_lines(fh, size, lift, limit, header_info, idle=None):
    """Give the motion decoder complete, identified rows from just this session.

    A cut window starts unproved. A beacon IN that window can prove subsequent
    rows, but cannot vouch for the session header or any preceding data. Keep
    the header out of a cut window so analyse() still asks for deeper history.
    """
    off, raw = header_info
    if raw is None:
        return [], True
    header = raw.rstrip(b"\r\n").decode("utf-8", "replace")
    h = HEADER.fullmatch(header)
    if not h or h.group(2) != str(lift):
        return [], True
    datetime.strptime(h.group(1), "%Y-%m-%d %H:%M:%S")
    whole = size - off <= limit
    lines = [header] if whole else []
    start = off + len(raw) if whole else max(off + len(raw), size - limit - 1)
    fh.seek(start)
    data = fh.read(size - start)
    if not whole and start > off + len(raw):
        data = data.partition(b"\n")[2]
    records = data.split(b"\n")
    if partial_marker(records.pop()):
        return [], True
    proved = False
    pending = []
    for i, b in enumerate(records):
        if idle is not None and i % 512 == 0:
            idle.wait()
        line = b.rstrip(b"\r").decode("utf-8", "replace")
        kind, _, detail = classify(line, lift)
        if kind == "torn":
            # No reliable time for a gap. Do not join motion across the tear
            # or give lift_now the data prefix of a corrupt line.
            lines = [header] if whole else []
            pending.clear()
            proved = False
            continue
        if kind == "row":
            if not proved:
                continue
            pending.append(len(lines))
        elif kind == "beacon_ok":
            proved = True
            pending.clear()
        elif conflict(kind, detail):
            # Revoke the same unconfirmed rows that Session.feed retracts.
            for index in pending:
                lines[index] = ""
            pending.clear()
            proved = False
            if kind == "beacon_other":
                line = "--- wrong board on log " + line[-12:]
        elif kind in ("lost", "break", "stopped"):
            proved = False
        elif kind != "mark":
            continue
        lines.append(line)
    return lines, whole


class Session:
    """Forward state of one lift's newest session, fed complete lines in file order."""

    def __init__(self, lift, header_dt):
        self.lift = str(lift)
        self.cur = header_dt            # date-time of the newest stamped line so far
        self.proved = False             # a beacon for this lift since the last break
        self.identity_epoch = 0         # advances at each conflicting board identity
        self.rows = []                  # (local datetime, identity epoch, byte offset), oldest first
        self.pending_from = None        # index of the first row since the last beacon for this lift
        self.problem = None             # set when nothing more in this session can be trusted
        self.rolled_back = False

    def rollback(self):
        self.rows.clear()
        self.pending_from = None
        self.rolled_back = True

    def lose_identity(self):
        if self.pending_from is not None:
            del self.rows[self.pending_from:]
        # An older confirmed row may document STALE history, but only a
        # new proven ST can establish VALID after a conflict.
        self.identity_epoch += 1
        self.pending_from = None
        self.proved = False

    def feed(self, line, allow_row=True, offset=0):
        kind, tod, detail = classify(line, self.lift)
        if kind == "none":
            return
        if kind == "torn":
            self.lose_identity()
            return
        if kind == "header":
            self.problem = "a session header inside the session"
            return
        if kind == "stopped":
            if abs((detail - self.cur).total_seconds()) > MTIME_AHEAD_S:
                self.problem = "the session's stop time disagrees with its lines - the dates cannot be proven"
            if detail < self.cur.replace(microsecond=0):
                self.rollback()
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
        if cand < self.cur:
            # Markers omit milliseconds. A marker in the same second as a
            # preceding ST is consistent with normal forward progress.
            if kind != "row" and -1 < delta < 0:
                cand = self.cur
            else:
                self.rollback()
        self.cur = cand
        if kind == "row":
            if self.proved and allow_row:
                self.rows.append((cand, self.identity_epoch, offset))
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
        elif conflict(kind, detail):
            self.lose_identity()
        elif kind in ("break", "lost"):
            self.proved = False


def find_header(path, size, budget=READ_BUDGET):
    """(offset of the newest session header line, its bytes) within budget, else (None, None)."""
    with open(path, "rb") as fh:
        off, raw = _scan_header(fh, size, budget)
        return off, raw.rstrip(b"\r\n") if raw else None


def _scan_header(fh, size, budget):
    """Read backwards on the same open file used to consume the session."""
    end, carry = size, b""
    floor = max(0, size - budget - 1)       # one extra byte only to check the preceding newline
    while end > floor:
        start = max(floor, end - CHUNK)
        fh.seek(start)
        buf = fh.read(end - start) + carry
        i = buf.rfind(HEADER_BYTES)
        if i >= 0 and start + i >= size - budget and (i > 0 or start == 0):
            # If i == 0 in a later chunk, defer to the overlap for the
            # preceding byte. Never skip a torn header for an older session.
            if i and buf[i - 1:i] != b"\n":
                return None, None
            nl = buf.find(b"\n", i)
            if nl < 0 or nl - i >= TAIL:
                return None, None
            return start + i, buf[i:nl + 1]
        carry = buf[:TAIL]                  # a header split across chunks is found next time
        end = start
    return None, None


def _version(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


class LogState:
    """One lift's log: how far it has been read, and the session state."""

    def __init__(self, path, lift, tz):
        self.path, self.lift, self.tz = path, str(lift), tz
        self.barrier = ()                   # (device, inode, size) at the last observed wall clock rollback
        self.start = ()                     # no startup restriction for historical parsing
        self.full_reads = 0
        self.reset()

    def watch_start(self):
        """Remember the original EOF even when the first scan happens much later."""
        try:
            with open(self.path, "rb") as fh:
                self._boundary(fh, os.fstat(fh.fileno()))
        except OSError:
            self.start = None               # fence the first observable file

    def _boundary(self, fh, st):
        self.start = _version(st)[:3]
        fh.seek(max(0, st.st_size - TAIL))
        self.before_start = fh.read(min(st.st_size, TAIL))

    def _same_start(self, fh, st):
        if not self.start or self.start[:2] != (st.st_dev, st.st_ino) or st.st_size < self.start[2]:
            return False
        fh.seek(self.start[2] - len(self.before_start))
        return fh.read(len(self.before_start)) == self.before_start

    def reset(self):
        self.identity = self.pos = self.session = self.last_complete_at = None
        self.header_at = self.partial = None
        self.problem = "not read yet"

    def clock_rollback(self):
        # Preserve this boundary through a full re-read, including when the
        # worker hasn't reached the old end or is partway through an ST line.
        if self.session:
            self.session.rollback()
        try:
            self.barrier = _version(os.stat(self.path))[:3]
        except OSError:
            self.barrier = None             # use the next observable end

    def _continued(self, fh, st):
        if self.identity != (st.st_dev, st.st_ino) or st.st_size < self.pos:
            return False
        if self.header_at is not None and st.st_size - self.header_at > READ_BUDGET:
            return False
        fh.seek(self.header_at - 1 if self.header_at else 0)
        if fh.read(len(self.header)) != self.header:
            return False
        fh.seek(self.pos - len(self.tail))
        return fh.read(len(self.tail)) == self.tail

    def _await_header(self, fh, size):
        # The old session may have grown beyond the read budget. Watch for
        # the next header without searching 64 MiB on every append. Leave
        # any unfinished line at the cursor so a split header can recover.
        self.problem = "no complete session header within the last %d MiB of the log" % (READ_BUDGET >> 20)
        fh.seek(0)
        self.header = fh.read(min(size, TAIL))
        start = max(0, size - TAIL)
        fh.seek(start)
        tail = fh.read(size - start)
        end = tail.rfind(b"\n") + 1
        if start and not end:               # not a header: single line longer than TAIL
            end = len(tail)
        self.pos, self.tail = start + end, tail[:end]

    def _start(self, off, raw):
        if len(raw) > TAIL:
            raise ValueError("overlong header")
        self.header_at, self.header = off, b"\n" + raw if off else raw
        h = HEADER.match(raw.rstrip(b"\r\n").decode("utf-8", "replace"))
        if not h:
            self.session, self.problem = None, "the newest session header cannot be read"
        elif h.group(2) != self.lift:
            self.session, self.problem = None, "the newest session is for lift=%s, not %s" % (h.group(2), self.lift)
        else:
            self.session = Session(self.lift, datetime.strptime(h.group(1), "%Y-%m-%d %H:%M:%S"))
            self.problem = None

    def refresh(self, max_bytes=None, *, foreground=False):
        """Read complete lines from one file handle. Foreground work is bounded
        even if a rotation or rewrite would require finding the header again."""
        try:
            with open(self.path, "rb") as fh:
                return self._read(fh, os.fstat(fh.fileno()), max_bytes, foreground)
        except (OSError, ValueError, OverflowError) as exc:
            self.reset()
            if self.start != ():
                self.start = None
            self.problem = "no capture log" if isinstance(exc, OSError) else "invalid timestamp in log"
            return True

    def _read(self, fh, st, max_bytes, foreground):
        size = st.st_size
        # A replacement may be a copy of the old log. A truncation moves
        # the end behind the old boundary. Require a subsequent ST in both.
        if self.barrier is None or (self.barrier and
                                    (self.barrier[:2] != (st.st_dev, st.st_ino) or size < self.barrier[2])):
            self.barrier = _version(st)[:3]
        replaced = self.pos is not None and not self._continued(fh, st)
        if self.start != () and (replaced or not self._same_start(fh, st)):
            self._boundary(fh, st)
            replaced = True
        if replaced:
            self.reset()
            if self.barrier != ():
                self.barrier = _version(st)[:3]
        if foreground and size - (self.pos or 0) > SYNC_BYTES:
            return False                    # leave larger reads entirely to the worker
        if self.pos is None:
            self.full_reads += 1
            off, raw = _scan_header(fh, size, READ_BUDGET)
            self.identity = st.st_dev, st.st_ino
            if off is None:
                self._await_header(fh, size)
                return True
            self._start(off, raw)
            self.pos, self.tail = off + len(raw), raw
        left = size - self.pos
        want = left if max_bytes is None else min(left, max_bytes)
        fh.seek(self.pos)
        data = fh.read(want)
        if len(data) != want:
            raise OSError("short read")
        end = data.rfind(b"\n") + 1
        if not end and want < left:
            self.reset()
            self.problem = "an over-long line in the log"
            return True
        self.partial = data[end:] if want == left else None
        data = data[:end]
        cutoff = self.barrier[2] if self.barrier[:2] == self.identity else 0
        for raw in data.split(b"\n")[:-1]:
            self.last_complete_at = self.pos
            if raw.find(HEADER_BYTES, 1) >= 0:
                self.session, self.problem = None, "torn session header, waiting for a complete new session"
            elif raw.startswith(HEADER_BYTES):
                self._start(self.pos, raw + b"\n")
            elif self.session is not None and self.session.problem is None:
                self.session.feed(raw.rstrip(b"\r").decode("utf-8", "replace"), self.pos >= cutoff, self.pos)
            self.pos += len(raw) + 1
        # Save the actual bytes parsed, not a second read which could be newer.
        self.tail = (self.tail + data[-TAIL:])[-TAIL:]
        return want == left

    def _current_stat(self):
        # A partial ST cannot count, but it need not hide the last complete
        # row. A partial session/identity marker is ambiguous until complete.
        if self.partial is None:
            return None
        if self.partial and (not self.partial[:1].isdigit() or partial_marker(self.partial)):
            return None
        with open(self.path, "rb") as fh:
            st = os.fstat(fh.fileno())
            if st.st_size != self.pos + len(self.partial) or not self._continued(fh, st):
                return None
            if fh.read(len(self.partial)) != self.partial:
                return None
            return st if _version(os.stat(self.path)) == _version(st) else None

    def caught_up(self):
        try:
            return self._current_stat() is not None
        except OSError:
            return False

    def answer(self, sample_ms, *, mode="history"):
        """(fields, why) at the sample instant; why is '' unless UNKNOWN."""
        if self.problem:
            return dict(UNKNOWN), self.problem
        s = self.session
        if s is None:
            return dict(UNKNOWN), "no session"
        if s.problem:
            return dict(UNKNOWN), s.problem
        try:
            st = self._current_stat()
            if st is None:
                return dict(UNKNOWN), "the log changed or is still being read"
            mtime = datetime.fromtimestamp(st.st_mtime_ns / 1e9, self.tz).replace(tzinfo=None)
        except OSError:
            return dict(UNKNOWN), "no capture log"
        gap = (mtime - s.cur).total_seconds()
        if not -MTIME_BEHIND_S <= gap <= MTIME_AHEAD_S:
            return dict(UNKNOWN), ("the file's modification time (%s) disagrees with its newest line as dated from "
                                   "the session start (%s) - a day with no line, a clock set back across midnight "
                                   "or a touched file; the dates cannot be proven" % (
                                       mtime.strftime("%Y-%m-%d %H:%M:%S"), s.cur.strftime("%Y-%m-%d %H:%M:%S")))
        for dt, epoch, offset in reversed(s.rows):
            utc_ms = int(round(dt.replace(tzinfo=self.tz).astimezone(timezone.utc).timestamp() * 1000))
            if utc_ms <= sample_ms:
                age_ms = sample_ms - utc_ms                     # whole milliseconds, never rounded first
                if mode != "history" and self.start and offset < self.start[2] and age_ms < STALE_MS:
                    # Only an ST that actually ends the file can be dated
                    # as fresh in a retrospective read. A later marker, even
                    # in the same second, cannot refresh an earlier row.
                    # HTTP requires an observed append in every case.
                    if mode == "publish" or self.partial or offset != self.last_complete_at:
                        return dict(UNKNOWN), "waiting for a new proven ST since opening this log"
                if epoch != s.identity_epoch and age_ms < STALE_MS:
                    return dict(UNKNOWN), "no proven ST since the conflicting board identity"
                return {"last_valid_st_at": iso_utc(utc_ms), "last_valid_st_age_s": age_ms / 1000.0,
                        "st_freshness": "VALID" if age_ms < STALE_MS else "STALE"}, ""
        if s.rolled_back and not s.rows:
            return dict(UNKNOWN), "no proven ST row at or before the sample instant since clock rollback"
        if s.rows:
            return dict(UNKNOWN), "no proven ST row at or before the sample instant"
        return dict(UNKNOWN), "no proven ST row in the current session"


def parse(path, lift, tz):
    """A fresh historical read, without the HTTP startup restriction."""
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
        self.mode = "history"
        for state in self.states.values():
            state.watch_start()
        self.lock = threading.Lock()
        self.step, self.period = step_bytes, period_s
        self.background = background
        self.initial_scan = threading.Event()
        self._busy = 0                                  # requests in progress: the reader waits for them
        self._busy_lock = threading.Lock()
        if background:
            threading.Thread(target=self._run, name="st_age", daemon=True).start()
        else:
            self.initial_scan.set()

    @property
    def full_reads(self):
        return sum(st.full_reads for st in self.states.values())

    def _refresh(self, n):
        with self.lock:
            return self.states[n].refresh(self.step)

    def begin_reporting(self, publish):
        """Keep raw historical queries separate from Viewer reports. Once
        serving HTTP, never fall back to diagnostic reads in this Tracker."""
        with self.lock:
            if self.mode == "publish":
                return False
            prior = self.mode
            self.mode = "publish" if publish else "diagnostic"
            return self.mode != prior

    def clock_rollback(self):
        """Reject pre-rollback ST rows even if the logs have been quiet."""
        with self.lock:
            for state in self.states.values():
                state.clock_rollback()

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
            self.initial_scan.set()
            time.sleep(self.period)

    def for_lift(self, n, sample_ms):
        if not self.background:
            while not self._refresh(n):
                pass
        with self.lock:
            try:
                state = self.states[n]
                if self.background and not state.refresh(foreground=True):
                    return dict(UNKNOWN), "the log is still being read"
                return state.answer(sample_ms, mode=self.mode)
            except Exception as e:                      # never break the Viewer over this
                return dict(UNKNOWN), "error: %r" % e
