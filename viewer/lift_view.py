"""Live lift board: a small local page over lift_now.status(). Read-only.

    python lift_view.py            # then open http://127.0.0.1:8765

Serves only 127.0.0.1. Reads the capture logs the way lift_now does (no serial
port, no process table). Polls reuse the whole report for up to EVERY_S seconds
while its inputs are unchanged. A single worker fills
in history beyond the most recent 256 KiB without delaying the current position.

GET /api/now also says when each lift last sent a valid ST row (st_age.py):
st_sampled_at (UTC, the instant of "now"), and per lift last_valid_st_at,
last_valid_st_age_s and st_freshness (VALID < 90 s <= STALE, UNKNOWN when the
time cannot be proven). Ambiguous lift IDs or markers attached to unfinished
rows invalidate identity for both motion and ST. A torn session header
requires a new intact session. After a restart VALID requires a new receipt, even
when the last line in the log is a recent ST. Direct retrospective reads
before serving can date that terminal ST but cannot certify continuity.

The ST time is the PC time log_lift.py stamped on the newest data row that passed
its checks; it says when a valid ST was logged, not where the car physically is.
Cache ages run on the monotonic clock, and a system clock change drops both cache
layers.

LIFT_VIEW_ROOT points it at another folder of capture logs (the tests use it).
"""
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.environ.get("LIFT_VIEW_ROOT", "D:/WhizdomLift")
CODE = os.environ.get("LIFT_VIEW_CODE", ROOT)     # where lift_now / lift_decode live (as before: ROOT)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CODE)                          # the same import order as before this change
os.chdir(ROOT)                                    # lift_now reads relative paths
import lift_now as ln                             # noqa: E402
from lift_decode import SERVICE_LIFTS, TOP_CODE, floor_label   # noqa: E402


def _load_st_age():
    # st_age.py is loaded from this file's own folder by path, so adding it changes
    # nothing in sys.path: lift_now / lift_decode resolve exactly as before.
    import importlib.util
    spec = importlib.util.spec_from_file_location("st_age", os.path.join(HERE, "st_age.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


st_age = _load_st_age()

HOST, PORT = "127.0.0.1", 8765
LIFTS = [1, 2, 3, 5]
EVERY_S = 2.0


def top_code(n):
    return TOP_CODE["service"] if n in SERVICE_LIFTS else TOP_CODE["passenger"]


def ticks(n):
    """(code, label) for B1, 1 and every fifth floor, as this lift names them."""
    out, seen = [], set()
    for code in range(1, top_code(n) + 1):
        lab = floor_label(code, n)
        if not lab:
            continue
        for x in re.findall(r"B1|\d+", lab):
            if (x in ("B1", "1", "44") or int(x) % 5 == 0) and x not in seen:
                seen.add(x)
                out.append((code, ("~" if lab.startswith("~") else "") + x))
                break
    return out


TICKS = {n: ticks(n) for n in LIFTS}
_lock = threading.Lock()
_cache = {"t": None, "body": b"{}"}               # t: monotonic time the body was built


def mono():
    return time.monotonic()


def wall():
    return time.time()


JUMP_S = 2.0                                      # wall clock moving this much more/less than the monotonic one
_clock = {"wall": None, "mono": None}


def clock_jumped(w, m):
    """True when the system clock was set since the last check (wall time moved
    differently from monotonic time). Cached values made before that cannot be
    trusted against the new clock, so both cache layers are dropped."""
    last_w, last_m = _clock["wall"], _clock["mono"]
    _clock["wall"], _clock["mono"] = w, m
    if last_w is None:
        return False
    drift = (w - last_w) - (m - last_m)
    if w < last_w or drift < -JUMP_S:
        _st.clock_rollback()
        return True
    return drift > JUMP_S


REFRESH_S = 10.0                                  # recompute a quiet lift at least this often
TAIL_BYTES = 256 << 10
_per_lift = {}


_headers = {}
_history_idle = threading.Event()
_history_idle.set()


def revision(fh, n):
    """Include the embedded session header in *all* caches, even during
    startup when there is no published ST time to recheck. As in LogState,
    trust appends only after rechecking the last cursor and header bytes.
    """
    return _source(fh, n)[0]


def _source(fh, n):
    """For small logs decode the very bytes that produced this revision."""
    s = os.fstat(fh.fileno())
    size = s.st_size
    if size <= TAIL_BYTES:
        # When the entire log fits in the foreground window, cover the
        # middle too. A head/tail digest is not evidence of a pure append.
        data = fh.read(size)
        if len(data) != size:
            raise OSError("short revision")
        key = (s.st_dev, s.st_ino, size, s.st_mtime_ns, hashlib.sha256(data).digest())
        reader = io.BytesIO(data)
        return (key, st_age._scan_header(reader, size, st_age.READ_BUDGET)), reader
    return _large_revision(fh, n, s), fh


def _large_revision(fh, n, s):
    size = s.st_size
    # An append after fstat belongs to the next revision. Never include
    # those bytes in this key or in the tail used to check a split header.
    head = fh.read(min(size, 4096))
    last = max(len(head), size - 4096)
    fh.seek(last)
    key = (s.st_dev, s.st_ino, size, s.st_mtime_ns, hashlib.sha256(head + fh.read(size - last)).digest())
    prior = _headers.get(n)
    if prior:
        old, (off, raw), tail = prior
        # Only carry a *verified* header across appends. An earlier scan
        # may have caught a rewrite before the new header was available.
        if off is None and old == key:
            return key, (None, None)
        if off is not None and old[:2] == key[:2] and old[2] <= size <= off + st_age.READ_BUDGET:
            fh.seek(off - 1 if off else off)
            check = b"\n" + raw if off else raw
            if fh.read(len(check)) == check:
                if old == key:
                    return key, (off, raw)
                if 0 < size - old[2] <= st_age.SYNC_BYTES:
                    fh.seek(old[2] - len(tail))
                    count = size - old[2] + len(tail)
                    end = fh.read(count)
                    # Include the unfinished line. A header can be split
                    # across writes, even without a leading LF.
                    if (len(end) == count and end.startswith(tail)
                            and st_age.HEADER_BYTES not in end[tail.rfind(b"\n") + 1:]):
                        _headers[n] = (key, (off, raw), end[-st_age.TAIL:])
                        return key, (off, raw)
    info = st_age._scan_header(fh, size, st_age.READ_BUDGET)
    count = min(size, st_age.TAIL)
    fh.seek(size - count)
    tail = fh.read(count)
    if len(tail) == count:
        _headers[n] = (key, info, tail)
    return key, info


def version(n):
    try:
        with open("capture_lift_%d.log" % n, "rb") as fh:
            return revision(fh, n)
    except OSError:
        return None


class _RevisionChanged(Exception):
    pass


class _FrozenTail(io.BytesIO):
    """A single report's motion input, addressed with the original file offsets."""

    def __init__(self, n, rev, now):
        path = "capture_lift_%d.log" % n
        self.written = ln.cs.written_ago(path, now)
        key, (off, header) = rev
        size = key[2]
        # Include the alignment byte used to discard a cut first line.
        self.base = max(off + len(header), size - TAIL_BYTES - 1)
        with open(path, "rb") as fh:
            source, reader = _source(fh, n)
            if source != rev or reader is not fh or not 0 <= self.base <= size:
                raise _RevisionChanged
            fh.seek(self.base)
            data = fh.read(size - self.base)
            end = os.fstat(fh.fileno())
            if (len(data) != size - self.base
                    or (end.st_dev, end.st_ino, end.st_size, end.st_mtime_ns) != key[:4]):
                raise _RevisionChanged
        super().__init__(data)
        self.n, self.rev = n, rev

    def seek(self, offset, whence=os.SEEK_SET):
        if whence != os.SEEK_SET or not self.base <= offset <= self.rev[0][2]:
            raise _RevisionChanged
        return self.base + super().seek(offset - self.base)

    def decode(self, n, size):
        with self:
            if n != self.n or size != TAIL_BYTES:
                raise _RevisionChanged
            key, info = self.rev
            lines, whole = st_age.position_lines(self, key[2], n, size, info)
            return lines, whole, self.rev


class _AppendWindow:
    """Single-use input owned by one _build. Never stored in a cache."""

    __slots__ = ("n", "rev", "checkpoint", "proof", "raw", "lines", "used")

    def __init__(self, n, rev, checkpoint, proof, raw):
        self.n, self.rev, self.checkpoint = n, rev, checkpoint
        self.proof, self.raw = proof, raw
        self.lines, self.used = None, False

    def _check(self, n, rev):
        if self.used or n != self.n or rev != self.rev:
            raise _RevisionChanged
        _, _, session, epoch, start, barrier = self.checkpoint
        with _st.lock:
            state = _st.states[n]
            if (state.session is not session or session.identity_epoch != epoch
                    or state.start != start or state.barrier != barrier
                    or state.identity != rev[0][:2] or state.header_at != rev[1][0]
                    or state.partial != b""):
                raise _RevisionChanged

    def prepare(self, n, rev, checkpoint):
        # Only the clock-independent part of read_window moves here, after
        # this car's cutoff. No new file access and no motion or ST decision.
        self._check(n, rev)
        if (checkpoint is not self.checkpoint or self.lines is not None
                or type(self.raw) is not bytes or len(self.raw) != rev[0][2]
                or len(self.raw) > TAIL_BYTES):
            raise _RevisionChanged
        with io.BytesIO(self.raw) as reader:
            lines, whole = st_age.position_lines(reader, len(self.raw), n, TAIL_BYTES, rev[1], None)
        if whole is not True or not lines:
            raise _RevisionChanged
        self.lines = lines

    def take(self, n, size, source, reader):
        # _source must still open and identify the live file after sampling.
        # Compare the complete bytes as well as the revision and header.
        self._check(n, source)
        if (size != TAIL_BYTES or self.lines is None or type(reader) is not io.BytesIO
                or reader.getvalue() != self.raw):
            raise _RevisionChanged
        lines = self.lines
        self.raw = self.lines = None
        self.used = True
        return lines, True


def read_window(n, size, prepared=None):
    idle = _history_idle if size > TAIL_BYTES else None
    if idle is not None:
        idle.wait()
    with open("capture_lift_%d.log" % n, "rb") as fh:
        (key, info), reader = _source(fh, n)
        if prepared is None:
            lines, whole = st_age.position_lines(reader, key[2], n, size, info, idle)
        else:
            lines, whole = prepared.take(n, size, (key, info), reader)
        return lines, whole, (key, info)


# Only the single history worker publishes this immutable stack. These
# routines operate on in-memory parser data with no lock held across lines.
# Match the original code objects, not names supplied by other modules.
_history_loops = ()
_parse_code = ln.parse.__code__
_loop_codes = {id(fn.__code__): fn.__code__ for fn in
               (ln.parse, ln.steps, ln.trust_board, ln.gaps_of, ln.analyse, ln.debounce_pins)}


def _loop_code(code):
    return _loop_codes.get(id(code)) is code


def _pause_history():
    # Even while parked, tracing can instrument foreground work on CPython
    # 3.12. Suspend only the history worker's own hook.
    if sys.gettrace() is _yield_history:
        sys.settrace(None)
        try:
            _history_idle.wait()
        finally:
            if sys.gettrace() is None:
                sys.settrace(_yield_history)


def _loop_event(frame, event, arg):
    global _history_loops
    if event == "return":
        _history_loops = tuple(pair for pair in _history_loops if pair[1] is not frame)
        return None
    if event == "line":
        frame.f_trace_lines = False
        if not _history_idle.is_set():
            _pause_history()
    return _loop_event


def _yield_history(frame, event, arg):
    # Function entry alone can miss an entire HTTP request during the
    # decoder's long loops. Arm one line event only when a request arrives.
    # Never suspend a library frame that may own a lock such as strptime's.
    global _history_loops
    # parse calls short helpers for each row. Its own armed line
    # event covers the loop. Skip audited code lookups in the many tiny
    # nested calls for a row while no foreground reader is present.
    if _history_loops and _history_loops[-1][2] is _parse_code and _history_idle.is_set():
        return None
    code = frame.f_code
    if (_loop_code(code) and threading.current_thread() is _history.worker
            and sys.gettrace() is _yield_history):
        frame.f_trace_lines = False
        frame.f_trace = _loop_event
        _history_loops += ((_history.worker, frame, code),)
        if not _history_idle.is_set():
            _pause_history()
        return _loop_event
    if not _history_idle.is_set() and (frame.f_globals is vars(ln) or frame.f_globals is vars(ln.cs)):
        _pause_history()


def position(n, now, *, history=False, prepared=None):
    """The same validation and debounce for recent positions and older stops."""
    global _history_loops
    path = "capture_lift_%d.log" % n
    frozen = isinstance(prepared, _FrozenTail)
    written = prepared.written if frozen else ln.cs.written_ago(path, now)
    size = 1 << 20 if history else TAIL_BYTES
    while True:
        if frozen:
            lines, whole, source = prepared.decode(n, size)
        elif prepared is None:
            lines, whole, source = read_window(n, size)
        else:
            lines, whole, source = read_window(n, size, prepared)
        # Keep yielding after identity validation, while lift_now decodes
        # the same large window. It has no idle callback. Only the history
        # thread cooperates here, outside locks, without replacing a debugger.
        cooperate = history and sys.gettrace() is None
        if cooperate:
            sys.settrace(_yield_history)
        try:
            pos, more = ln.analyse(lines, n, now, written, 6, size)
        finally:
            if cooperate:
                if sys.gettrace() is _yield_history:
                    sys.settrace(None)
                if threading.current_thread() is _history.worker:
                    _history_loops = ()
        if not history or whole or not more or size >= ln.MAX_TAIL_BYTES:
            break
        size = min(size * 4, ln.MAX_TAIL_BYTES)
    # last_line_age_s may describe a whole-second beacon AFTER a fractional
    # ST. Only reuse a motion result once the row itself has settled.
    last = next((line for line in reversed(lines) if line[:1].isdigit()), None)
    if last:
        age = ln.cs.secs_ago(last[:8], written, now)
        age_ms = round(age * 1000) + now.microsecond // 1000 - int(last[9:12])
        pos["_settling"] = age_ms < ln.HOLD_MS
    return {"lift": n, "verdict": None, "verdict_notes": [], "live": False,
            "_revision": source, **pos}, more and not whole


def aged(entry, rev, t, now, *, rechecked=False):
    """Advance only a verified, unchanged log. Re-read at time-dependent edges."""
    if not entry or entry[0] != rev:
        return None
    elapsed = t - entry[1]
    r = dict(entry[2])
    if elapsed < 0 or (elapsed >= REFRESH_S and not rechecked) or r.get("_settling"):
        return None                         # a new position may be settling
    if r.get("hearing") and r["last_heard_age_s"] + elapsed >= ln.cs.STALE_SECS:
        return None                         # closed stretch may now be silent
    if r.get("live"):
        r["as_of"] = ln.stamp(now)
    for key in ("last_line_age_s", "last_heard_age_s", "for_s" if r.get("live") else "as_of_age_s"):
        if r.get(key) is not None:
            r[key] = round(r[key] + elapsed, 1)
    return r


class History:
    """One slow scan at a time. Coalesce requests by lift and drop obsolete work."""

    def __init__(self):
        self.condition = threading.Condition()
        self.pending = {}
        self.active = None
        self.ready = {}
        self.epoch = 0
        self.worker = None

    def clear(self):
        with self.condition:
            self.epoch += 1
            self.pending.clear()
            self.ready.clear()

    def request(self, n, rev, t, now):
        with self.condition:
            key = (self.epoch, n, rev)
            if self.active != key:
                self.pending[n] = (key, t, now)
                if self.worker is None:
                    self.worker = threading.Thread(target=self.run, daemon=True, name="viewer-history")
                    self.worker.start()
                self.condition.notify()

    def get(self, n, rev):
        with self.condition:
            result = self.ready.get(n)
            if result and result[0] == rev:
                return result
            self.ready.pop(n, None)

    def run(self):
        # Let all four ST readers catch up before competing for CPU on history.
        _st.initial_scan.wait()
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.pending)
                n = next(iter(self.pending))
                self.active, t, now = self.pending.pop(n)
                epoch, _, rev = self.active
            result = None
            try:
                if version(n) == rev:
                    # The parser holds the GIL for many small operations. Yield
                    # often enough for the HTTP thread to resume after file I/O.
                    # This affects only the isolated Viewer interpreter.
                    interval = sys.getswitchinterval()
                    try:
                        sys.setswitchinterval(min(interval, 0.0005))
                        deep, _ = position(n, now, history=True)
                    finally:
                        sys.setswitchinterval(interval)
                    if version(n) == rev:
                        result = (rev, t, deep)
            except Exception:
                # A failed backfill cannot replace the verified recent position.
                # A subsequent refresh will retry with the latest log.
                pass
            with self.condition:
                if result and epoch == self.epoch:
                    self.ready[n] = result
                self.active = None


_history = History()


def one(n, now, rev, t, prepared=None, *, collect=None):
    deep = _history.get(n, rev)
    entry = _per_lift.get(n)
    if deep and (not entry or entry[0] != rev or entry[1] <= deep[1]):
        entry = deep
    r = aged(entry, rev, t, now) if prepared is None else None
    fresh = r is None
    if fresh:
        try:
            if rev is None:
                r = {"lift": n, "verdict": "NO LOG", "verdict_notes": [], "live": False,
                     "problems": ["no capture_lift_%d.log" % n]}
            elif collect is not None:
                collect[n] = _FrozenTail(n, rev, now)
                return {}, True, rev
            else:
                if prepared is None:
                    r, more = position(n, now)
                else:
                    r, more = position(n, now, prepared=prepared)
                if more:
                    # Keep proven stops on a quiet refresh only if both the file
                    # and current state still agree with the deep read.
                    full = aged(deep, rev, t, now, rechecked=True)
                    keys = ("last_line", "last_heard", "hearing", "live", "code", "running", "safety_closed")
                    if full and all(full.get(k) == r.get(k) for k in keys):
                        r = full
                    else:
                        _history.request(n, rev, t, now)
            _per_lift[n] = (rev, t, r)
        except _RevisionChanged:
            r = {"lift": n, "live": False, "problems": ["log changed during read"]}
        except Exception as e:                    # show it, keep serving
            r = {"lift": n, "live": False, "problems": ["error: %r" % e]}
    r = dict(r)
    r.pop("_settling", None)
    r["top"] = top_code(n)
    r["ticks"] = TICKS[n]
    code = r.get("code")
    if code and not r.get("floor") and 1 < code < r["top"]:
        # a pass-through level (codes 4, 9, 11 on lifts 1-3): name the floors either side
        lo, hi = floor_label(code - 1, n), floor_label(code + 1, n)
        if lo and hi:
            r["floor"] = "%s–%s" % (lo.split("/")[-1], hi.lstrip("~").split("/")[0])
    source = r.pop("_revision", None)
    return r, fresh, source


_st = st_age.Tracker(ROOT, lifts=LIFTS, step_bytes=256 << 10)
_st_why = {}


def clock_ms():
    return int(wall() * 1000)


def _checkpoints(versions):
    """Anchor the incremental reader *before* any cache recheck advances it."""
    checkpoints = {}
    with _st.lock:
        for n, rev in zip(LIFTS, versions):
            state = _st.states[n]
            s = state.session
            if (rev and rev[0][2] <= TAIL_BYTES and rev[1][0] is not None
                    and s and s.proved and not s.problem and not state.problem
                    and state.partial == b"" and state.identity == rev[0][:2]
                    and state.header_at == rev[1][0] and state.pos <= rev[0][2]):
                checkpoints[n] = (state.pos, s.cur, s, s.identity_epoch, state.start, state.barrier)
    return checkpoints


def _healthy_source(position):
    return (position.get("live") is True and position.get("hearing") is True
            and not position.get("problems"))


def _matches_stale(n, row, sample, fields):
    tz = _st.states[n].tz
    at = round(row[0].replace(tzinfo=tz).timestamp() * 1000)
    return (sample - at >= st_age.STALE_MS and fields["st_freshness"] == "STALE"
            and fields["last_valid_st_at"] == st_age.iso_utc(at)
            and fields["last_valid_st_age_s"] == (sample - at) / 1000)


_STARTUP = "waiting for a new proven ST since opening this log"


def _startup_only(n, row, start, sample, fields, why):
    """The position is audible, but its last ST predates this Viewer."""
    if (why != _STARTUP or not start or row[2] >= start[2]
            or any(k not in fields or fields[k] != value for k, value in st_age.UNKNOWN.items())):
        return False
    at = round(row[0].replace(tzinfo=_st.states[n].tz).timestamp() * 1000)
    return 0 <= sample - at < st_age.STALE_MS


def _startup_contact(n, row, start, sample, fields, why, origin):
    """A served startup UNKNOWN can attest contact, never a new ST."""
    if _startup_only(n, row, start, sample, fields, why):
        return True
    # The same pre-open row may cross the age boundary between the
    # previous response and either of this request's two observations.
    # Require the exact STALE result internally, including its time and
    # reason. The caller still checks receipt life on both clocks.
    if (origin is None or not start or row[2] >= start[2] or why != ""
            or set(fields) != set(st_age.UNKNOWN)
            or not _matches_stale(n, row, sample, fields)):
        return False
    at = round(row[0].replace(tzinfo=_st.states[n].tz).timestamp() * 1000)
    return (0 <= origin[1] - at < st_age.STALE_MS
            and 0 <= sample - origin[1] < EVERY_S * 1000)


def _beacon_receipts(versions, report, sample, reasons):
    """Prepare witnesses for the response. Only a completed HTTP write arms them."""
    rows = [r for r in report["lifts"] if _healthy_source(r) and
            (r["st_freshness"] == "STALE" or reasons[r["lift"]] == _STARTUP)]
    if not rows:
        return {}
    checkpoints = _checkpoints(versions)
    receipts = {}
    with _st.lock:
        for r in rows:
            n = r["lift"]
            rev = versions[LIFTS.index(n)]
            cp = checkpoints.get(n)
            if not cp or cp[0] != rev[0][2] or rev[0][3] // 1000000 > sample:
                continue
            _, cur, s, epoch, start, barrier = cp
            if (not start or barrier != () or epoch or s.rolled_back or not s.rows
                    or s.pending_from is not None or s.rows[-1][1] != epoch):
                continue
            end = round(cur.replace(tzinfo=_st.states[n].tz).timestamp() * 1000)
            row, why = s.rows[-1], reasons[n]
            if (row[0] <= cur and end <= sample and
                    ((not why and _matches_stale(n, row, sample, r))
                     or _startup_only(n, row, start, sample, r, why))):
                receipts[n] = rev, cp, row, r["st_freshness"]
    return receipts


def _same_stale(n, old, data, cur, newest, row, startup_end=None):
    """Independently date the unchanged row from the already hashed bytes.

    The only new record allowed here is a single complete beacon of the
    same board. Reject a gap, identity conflict or unrecognised record in
    this session. Do not infer an ST from the marker or from a cached age.
    """
    end = old[0][2]
    if newest <= cur or b"\n" in data[end:-1]:
        return None
    marker = data[end:-1].removesuffix(b"\r").decode("ascii")
    if not marker.isprintable() or st_age.classify(marker, str(n))[0] != "beacon_ok":
        return None
    off, raw = old[1]
    if startup_end is not None and not (
            off + len(raw) <= startup_end <= end and data[startup_end-1] == 10
            and row[2] < startup_end):
        return None
    header = st_age.HEADER.fullmatch(raw[:-1].removesuffix(b"\r").decode("ascii"))
    if not header or header.group(2) != str(n):
        return None
    replay = st_age.Session(n, datetime.strptime(header.group(1), "%Y-%m-%d %H:%M:%S"))
    board = marker.rsplit(" ", 2)[0]  # everything before the clock and closing dashes
    reader = io.BytesIO(data)
    reader.seek(off + len(raw))
    while reader.tell() < end:
        pos = reader.tell()
        line = reader.readline()[:-1].removesuffix(b"\r").decode("ascii")
        kind = st_age.classify(line, str(n))[0]
        if (kind not in ("row", "beacon_ok") or not line.isprintable()
                or (kind == "beacon_ok" and line.rsplit(" ", 2)[0] != board)
                or (kind == "row" and not replay.proved)):
            return None
        replay.feed(line, offset=pos)
    if (reader.tell() != end or replay.rolled_back or replay.cur != cur
            or not replay.rows or replay.rows[-1] != row or replay.pending_from is not None):
        return None
    return row[0], row[2], newest


def _append_proof(n, old, new, checkpoint, receipt=None, *, late=False):
    """Accept only a complete, bounded continuation of the same session.

    Recheck every byte up to the old EOF, then date the unseen suffix
    independently from the original cursor. A lone beacon can preserve
    a served STALE or startup UNKNOWN only. Never retry a second change.
    """
    if not checkpoint or not new or new[1] != old[1]:
        return None
    pos, cur, *_ = checkpoint
    a, b = old[0], new[0]
    if (not a[1] or a[:2] != b[:2] or not a[2] < b[2] <= TAIL_BYTES
            or b[2] - pos > st_age.SYNC_BYTES or b[3] < a[3]):
        return None
    # A partial or third version seen by the tracker is still a failed
    # observation even if a later write has already completed the line.
    with _st.lock:
        state = _st.states[n]
        if (state.partial != b"" or state.pos not in (a[2], b[2])
                or state.session is not checkpoint[2]):
            return None
        cursor, tail = state.pos, state.tail
    try:
        with open("capture_lift_%d.log" % n, "rb") as fh:
            stat = os.fstat(fh.fileno())
            if stat.st_nlink != 1 or st_age._version(stat) != b[:4]:
                return None
            data = fh.read(b[2])
            if (len(data) != b[2] or not data.endswith(b"\n") or data[a[2] - 1] != 10
                    or data[cursor - len(tail):cursor] != tail
                    or hashlib.sha256(data[:a[2]]).digest() != a[4]
                    or hashlib.sha256(data).digest() != b[4]
                    or st_age._version(os.fstat(fh.fileno())) != b[:4]):
                return None
        shadow = st_age.Session(n, cur)
        shadow.proved = True
        if late:
            # A newly observed beacon must retain the last board label
            # in this session. Compare within the verified prefix only.
            off, header = old[1]
            marker = data.rfind(b"\n--- FW ", off + len(header) - 1, a[2])
            if marker < 0:
                return None
            stop = data.index(b"\n", marker + 1, a[2])
            prior = data[marker+1:stop].removesuffix(b"\r").decode("ascii")
            if not prior.isprintable() or st_age.classify(prior, str(n))[0] != "beacon_ok":
                return None
            board = prior.rsplit(" ", 2)[0]
        for raw in data[pos:-1].split(b"\n"):
            line = raw.removesuffix(b"\r").decode("ascii")
            kind = st_age.classify(line, str(n))[0]
            if (kind not in ("beacon_ok", "row") or
                    (late and kind == "beacon_ok" and line.rsplit(" ", 2)[0] != board)):
                return None
            shadow.feed(line, offset=pos)
            pos += len(raw) + 1
        if (receipt and not shadow.rolled_back and not shadow.rows
                and checkpoint[0] == a[2]):
            row, kind = receipt
            boundary = checkpoint[4][2] if kind == "UNKNOWN" else None
            proof = _same_stale(n, old, data, cur, shadow.cur, row, boundary)
            if proof is None:
                return None
        else:
            if shadow.rolled_back or not shadow.rows or shadow.rows[-1][2] < a[2]:
                return None
            last, _, offset = shadow.rows[-1]
            proof = last, offset, shadow.cur
        return _AppendWindow(n, new, checkpoint, proof, data)
    except (OSError, ValueError, OverflowError):
        return None


def _confirmed(n, checkpoint, proof, rev, sample, fields, why, receipt, origin=None):
    """Do not let a future or unproved new ST fall back to an older row."""
    _, _, session, epoch, start, barrier = checkpoint
    last, offset, newest = proof
    with _st.lock:
        state = _st.states[n]
        if (state.session is not session or session.identity_epoch != epoch
                or state.start != start or state.barrier != barrier
                or state.pos != rev[0][2] or state.partial != b"" or session.cur != newest
                or not session.rows or session.rows[-1] != (last, epoch, offset)):
            return False
        at = round(last.replace(tzinfo=state.tz).timestamp() * 1000)
        end = round(newest.replace(tzinfo=state.tz).timestamp() * 1000)
        if offset < checkpoint[0]:
            # One beacon after exactly the prior cursor. The receipt must
            # be for this row. Only a startup witness can cross the boundary.
            if (receipt not in ((session.rows[-1], "UNKNOWN"), (session.rows[-1], "STALE"))
                    or _st.mode != "publish" or not session.proved or session.rolled_back
                    or session.problem or state.problem or session.pending_from is not None
                    or state.last_complete_at != checkpoint[0] or rev[0][3] // 1000000 > sample):
                return False
            if receipt[1] == "UNKNOWN":
                return (at <= end <= sample and not barrier and not epoch
                        and _startup_contact(n, receipt[0], start, sample, fields, why, origin))
            if receipt[1] != "STALE" or fields["st_freshness"] != "STALE":
                return False
        if why or fields["st_freshness"] == "UNKNOWN":
            return False
        age = sample - at
        return (at <= end <= sample and fields["last_valid_st_at"] == st_age.iso_utc(at)
                and fields["last_valid_st_age_s"] == age / 1000
                and fields["st_freshness"] == ("VALID" if age < st_age.STALE_MS else "STALE"))


def _local_time(ms):
    return datetime.fromtimestamp(ms // 1000).replace(microsecond=ms % 1000 * 1000)


def _can_resample(why):
    # These are the normal states before a newly proven receipt. A failed
    # read, bad date or unrecognised error cannot be cured by reading again.
    return why in ("", "the log changed or is still being read",
                   _STARTUP,
                   "no proven ST row at or before the sample instant",
                   "no proven ST row in the current session")


def _future_receipt(n, sample):
    # A write can fall between sampling the clock and opening the first
    # handle. Historical queries may look back. Publication cannot reuse
    # an older VALID row to conceal an ST later than its own sample.
    with _st.lock:
        state = _st.states[n]
        s = state.session
        if _st.mode != "publish" or not s or not s.rows:
            return False
        return round(s.rows[-1][0].replace(tzinfo=state.tz).timestamp() * 1000) > sample


def _prove_change(n, old, new, cp, receipt, first, sample, *, late=False, origin=None):
    """Check a car's first change against its original, pre-cache cursor."""
    position, fields, why = first
    if not cp or not _can_resample(why):
        return None
    if receipt:
        row, kind = receipt
        if not (_healthy_source(position) and
                ((kind == "STALE" and not why and _matches_stale(n, row, sample, fields))
                 or (kind == "UNKNOWN" and _startup_contact(n, row, cp[4], sample, fields, why, origin)))):
            receipt = None
    return _append_proof(n, old, new, cp, receipt, late=late)


def _recent_receipt(origin, tick, sample):
    return (origin is not None and 0 <= tick - origin[0] < EVERY_S
            and 0 <= sample - origin[1] < EVERY_S * 1000)


def _large_inputs(versions):
    return all(v and v[0][2] > TAIL_BYTES and v[1][0] is not None for v in versions)


def _build(sample_ms, t0, versions, checkpoints, resample, cache_seen=None, blocked=(),
           receipts=None, origin=None, sampled_at=None):
    # All cars share one timestamp. There is at most one replacement sample
    # per GET, with no sleep, no second HTTP request and no use of a failed
    # snapshot to answer or populate the response cache.
    now = _local_time(sample_ms)
    receipts = receipts or {}
    results, proofs, failed, reads, sources = {}, {}, set(blocked), set(), {}
    # With large files the append proof is unavailable. Close the input
    # snapshot for all cars before doing expensive, purely in-memory work.
    # A change during collection still invalidates the affected car.
    freeze = resample and _st.mode == "publish" and _large_inputs(versions)
    sample_tick = t0 if sampled_at is None else sampled_at
    pending = {}
    for n, rev in zip(LIFTS, versions):
        if freeze:
            r, fresh, sources[n] = one(n, now, rev, sample_tick, collect=pending)
        else:
            r, fresh, sources[n] = one(n, now, rev, t0)
        if fresh:
            reads.add(n)
        fields, why = _st.for_lift(n, sample_ms)
        results[n] = r, fields, why
    observed = [version(n) for n in LIFTS]
    for n, old, new in zip(LIFTS, versions, observed):
        if (n in failed or (old and sources[n] not in (old, new))
                or (cache_seen and cache_seen[n] not in (old, new))):
            failed.add(n)
        elif freeze and old != new:
            failed.add(n)
        elif old != new:
            _per_lift.pop(n, None)
            proof = _prove_change(n, old, new, checkpoints.get(n), receipts.get(n),
                                  results[n], sample_ms, origin=origin)
            if proof is None:
                failed.add(n)
            else:
                proofs[n] = proof
    if pending:
        for n, rev in zip(LIFTS, versions):
            if n not in pending:
                continue
            with pending.pop(n) as window:
                if n in failed:
                    continue
                r, fresh, sources[n] = one(n, now, rev, sample_tick, window)
                results[n] = r, *results[n][1:]
                if not fresh or sources[n] != rev or not window.closed:
                    failed.add(n)
        end_m, end_ms = mono(), clock_ms()
        if clock_jumped(end_ms / 1000, end_m) or end_m < sample_tick or end_ms < sample_ms:
            failed.update(LIFTS)
    if proofs:
        _history.clear()
        # Finish collecting the inputs before taking the one common clock.
        # A car's last admission point is its own version() below. An append
        # after that check is never taken into this report, even if the writer
        # finishes before we have checked another car.
        for i, n in enumerate(LIFTS):
            if n in failed:
                continue
            rev = observed[i]
            current_rev = version(n)
            if rev and not _can_resample(results[n][2]):
                failed.add(n)
                continue
            if current_rev != rev:
                # Only a first change against the original complete cursor.
                cp = checkpoints.get(n)
                if (n in proofs or not rev or not current_rev or versions[i] != rev
                        or sources[n] != rev or (cache_seen and cache_seen[n] != rev)
                        or not cp or cp[0] != rev[0][2]):
                    failed.add(n)
                    continue
                proof = _prove_change(n, rev, current_rev, cp, receipts.get(n),
                                      results[n], sample_ms, late=True, origin=origin)
                if proof is None:
                    failed.add(n)
                    continue
                _per_lift.pop(n, None)
                proofs[n] = proof
                observed[i] = current_rev
            if n in proofs:
                try:
                    proofs[n].prepare(n, observed[i], checkpoints[n])
                except Exception:
                    # Unusable input cannot fall back to another conversion.
                    failed.add(n)

        t1, sample = (mono(), clock_ms()) if resample else (t0, sample_ms)
        if resample and (clock_jumped(sample / 1000, t1) or t1 < t0 or sample < sample_ms):
            failed.update(LIFTS)
        sample_ms, now = sample, _local_time(sample)
        if not _recent_receipt(origin, t1, sample):
            receipts = {}
        using_receipt = set()
        for n, rev in zip(LIFTS, observed):
            if n in failed:
                continue
            # A later closing clock cannot make a future revision eligible.
            if n in proofs and rev[0][3] // 1000000 > sample:
                failed.add(n)
                continue
            window = proofs.get(n)
            if window is None:
                r, fresh, sources[n] = one(n, now, rev, t1)
            else:
                r, fresh, sources[n] = one(n, now, rev, t1, window)
            if fresh:
                reads.add(n)
            fields, why = _st.for_lift(n, sample)
            if sources[n] != rev:
                failed.add(n)
            elif n in proofs:
                cp, proof = checkpoints[n], window.proof
                if proof[1] < cp[0]:
                    using_receipt.add(n)
                receipt = receipts.get(n)
                if (not fresh or not window.used or window.checkpoint is not cp
                        or (proof[1] < cp[0] and not _healthy_source(r))
                        or not _confirmed(n, cp, proof, rev, sample, fields, why, receipt, origin)):
                    failed.add(n)
                elif (proof[1] < cp[0] and receipt[1] == "UNKNOWN"
                      and fields["st_freshness"] == "STALE"):
                    # Keep only the freshly measured position and contact.
                    # A raced report is never cached or armed as a receipt.
                    fields, why = dict(st_age.UNKNOWN), "startup beacon without a new ST"
                    _per_lift.pop(n, None)
            results[n] = r, fields, why
        for n, rev in zip(LIFTS, observed):
            if version(n) != rev:
                failed.add(n)
        if resample:
            end_m, end_ms = mono(), clock_ms()
            if clock_jumped(end_ms / 1000, end_m) or end_m < t1 or end_ms < sample:
                failed.update(LIFTS)
            elif using_receipt and not _recent_receipt(origin, end_m, end_ms):
                failed.update(using_receipt)
    future = {n for n in LIFTS if n not in failed and _future_receipt(n, sample_ms)}
    if failed or future:
        _history.clear()
    lifts = []
    for n, rev in zip(LIFTS, versions):
        r, st, why = results[n]
        if n in failed or n in future or rev is None:
            _per_lift.pop(n, None)
            if n in failed or n in future:
                # An unproved change may invalidate the tracker's earlier
                # identity outside its 4 KiB cursor check. Never carry it
                # into the next GET. Keep both restart and rollback fences.
                if n in failed and rev and rev[0][2] <= TAIL_BYTES:
                    with _st.lock:
                        _st.states[n].reset()
                problems = r.get("problems") if rev and sources[n] is None else None
                if n in future:
                    problems = ["ST later than sample"]
                r = {"lift": n, "verdict": None, "verdict_notes": [], "live": False,
                     "top": top_code(n), "ticks": TICKS[n],
                     "problems": problems or ["log changed during read"]}
            st, why = st_age.UNKNOWN, ("ST later than sample" if n in future else
                                       "log absent or changed while building the report")
        r.update(st)
        if _st_why.get(n) != why:                  # say why a lift is UNKNOWN, once per change
            _st_why[n] = why
            if why:
                try:                               # a hidden window may have no usable console
                    print("Lift %d ST time unknown: %s" % (n, why), flush=True)
                except (OSError, ValueError, AttributeError):
                    pass
        lifts.append(r)
    report = {"now": ln.stamp(now), "st_sampled_at": st_age.iso_utc(sample_ms),
              "took_s": round(mono() - t0, 2), "read": len(reads), "lifts": lifts}
    return report, not proofs and not failed and not future, {n: results[n][2] for n in LIFTS}


def snapshot(sample_ms=None):
    sample = clock_ms() if sample_ms is None else sample_ms
    started = mono()
    versions = tuple(version(n) for n in LIFTS)
    return _build(sample, started, versions, _checkpoints(versions), sample_ms is None)[0]


def current(*, publish=False):
    """A direct read can inspect recorded data. HTTP always starts publishing
    under the lock and can never reuse a pre-publication diagnostic response."""
    with _lock, _st.hold():
        _history_idle.clear()
        try:
            for owner, frame, code in _history_loops:
                if (owner is _history.worker and owner.is_alive()
                        and frame.f_trace is _loop_event and frame.f_code is code and _loop_code(code)):
                    frame.f_trace_lines = True
            return _report(publish)
        finally:
            _history_idle.set()


def _cache_matches(versions, checkpoints, seen, blocked):
    for n, fields in _cache["proof"].items():
        checked, why = _st.for_lift(n, _cache["sample"])
        if not _can_resample(why):
            blocked.add(n)
            return False
        # A recheck can itself see an unfinished append. Do not let a
        # subsequent LF erase that observation during this request.
        with _st.lock:
            if _st.states[n].partial != b"":
                checkpoints.pop(n, None)
        if why or checked != fields:
            _cache.get("receipts", {}).pop(n, None)
            return False
    seen.update((n, version(n)) for n in LIFTS)
    return versions == tuple(seen[n] for n in LIFTS)


def _report(publish):
    if _st.begin_reporting(publish):
        _cache["t"] = None
    started, sample = mono(), clock_ms()
    if clock_jumped(sample / 1000, started):
        _cache["t"] = None
        _per_lift.clear()
        _history.clear()
    versions = tuple(version(n) for n in LIFTS)
    checkpoints = _checkpoints(versions)
    seen, blocked = {}, set()
    recent = _cache["t"] is not None and 0 <= started - _cache["t"] < EVERY_S
    if (recent
            and versions == _cache["versions"]
            and (sample == _cache["sample"] or not _cache["settling"])):
        # Recheck the original sample in case the background reader has
        # learned something that invalidates the published evidence.
        if _cache_matches(versions, checkpoints, seen, blocked):
            return _cache["body"]
        _per_lift.clear()
        _history.clear()
    # A row may be complete before the first file opens but later than
    # the cache check. Sample all large logs together after discovery.
    # _build still rejects a different revision or a row beyond this clock.
    sample_tick = started
    if publish and not blocked and _large_inputs(versions):
        at, checked = mono(), clock_ms()
        if clock_jumped(checked / 1000, at) or at < started or checked < sample:
            blocked.update(LIFTS)
        else:
            sample_tick, sample = at, checked
    # The cache provides evidence of what we sent, never the response
    # to a changed revision. Match only this car's previous complete EOF,
    # session object, identity epoch, time cursor and restart fences.
    receipts = {}
    origin = (_cache["t"], _cache["sample"]) if recent else None
    if publish and _cache.get("sent") and _recent_receipt(origin, started, sample):
        for n, (rev, cp, row, kind) in _cache["receipts"].items():
            if rev == versions[LIFTS.index(n)] and cp == checkpoints.get(n):
                receipts[n] = row, kind
    _cache["t"] = None
    report, cacheable, reasons = _build(sample, started, versions, checkpoints, True,
                                        seen, blocked, receipts, origin, sampled_at=sample_tick)
    if not cacheable:
        return json.dumps(report).encode("utf-8")
    proof = {r["lift"]: {k: r[k] for k in st_age.UNKNOWN}
             for r in report["lifts"] if r["st_freshness"] != "UNKNOWN"}
    settling = any(entry[2].get("_settling") for entry in _per_lift.values())
    receipts = _beacon_receipts(versions, report, sample, reasons) if publish else {}
    _cache.update(t=started, versions=versions, sample=sample, proof=proof, settling=settling,
                  receipts=receipts, sent=False,
                  body=json.dumps(report).encode("utf-8"))
    return _cache["body"]


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        return self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/now"):
            body = current(publish=True)
            written = self._send(body, "application/json; charset=utf-8")
            # No lock across the write. A superseded, short or failed send
            # cannot authorize a subsequent beacon-only proof.
            if written == len(body) and _cache.get("receipts") and _lock.acquire(blocking=False):
                try:
                    if _cache["t"] is not None and _cache["body"] is body:
                        _cache["sent"] = True
                finally:
                    _lock.release()
        elif self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "board.html"), "rb") as fh:
                self._send(fh.read(), "text/html; charset=utf-8")
        else:
            self.send_error(404)

    def log_message(self, *args):                  # keep the console quiet
        pass


if __name__ == "__main__":
    print("lift board on http://%s:%d" % (HOST, PORT), flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
