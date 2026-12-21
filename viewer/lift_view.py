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
    s = os.fstat(fh.fileno())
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


def read_window(n, size):
    idle = _history_idle if size > TAIL_BYTES else None
    if idle is not None:
        idle.wait()
    with open("capture_lift_%d.log" % n, "rb") as fh:
        key, info = revision(fh, n)
        return st_age.position_lines(fh, key[2], n, size, info, idle)


def _yield_history(frame, event, arg):
    # Returning None limits this to function entry, never per-line tracing.
    # Only pause in the lock-free parser. Library calls such as strptime
    # can hold a lock that the foreground reader also needs.
    if not _history_idle.is_set() and (frame.f_globals is vars(ln) or frame.f_globals is vars(ln.cs)):
        _history_idle.wait()


def position(n, now, *, history=False):
    """The same validation and debounce for recent positions and older stops."""
    path = "capture_lift_%d.log" % n
    written = ln.cs.written_ago(path, now)
    size = 1 << 20 if history else TAIL_BYTES
    while True:
        lines, whole = read_window(n, size)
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
                sys.settrace(None)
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
    return {"lift": n, "verdict": None, "verdict_notes": [], "live": False, **pos}, more and not whole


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


def one(n, now, rev, t):
    deep = _history.get(n, rev)
    entry = _per_lift.get(n)
    if deep and (not entry or entry[0] != rev or entry[1] <= deep[1]):
        entry = deep
    r = aged(entry, rev, t, now)
    fresh = r is None
    if fresh:
        try:
            if rev is None:
                r = {"lift": n, "verdict": "NO LOG", "verdict_notes": [], "live": False,
                     "problems": ["no capture_lift_%d.log" % n]}
            else:
                r, more = position(n, now)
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
    return r, fresh


_st = st_age.Tracker(ROOT, lifts=LIFTS, step_bytes=256 << 10)
_st_why = {}


def clock_ms():
    return int(wall() * 1000)


def snapshot(sample_ms=None):
    # One instant for the whole report: "now" (local, to the second) and
    # st_sampled_at (UTC, to the millisecond) are the same moment, and every
    # lift's ST age is measured against it.
    if sample_ms is None:
        sample_ms = clock_ms()
    now = datetime.fromtimestamp(sample_ms // 1000).replace(microsecond=sample_ms % 1000 * 1000)
    t0 = mono()
    lifts, read = [], 0
    for n in LIFTS:
        rev = version(n)
        r, fresh = one(n, now, rev, t0)
        read += fresh
        st, why = _st.for_lift(n, sample_ms)
        if rev is None or rev != version(n):
            _per_lift.pop(n, None)
            if rev is not None:
                r = {"lift": n, "verdict": None, "verdict_notes": [], "live": False,
                     "top": top_code(n), "ticks": TICKS[n], "problems": ["log changed during read"]}
            st, why = st_age.UNKNOWN, "log absent or changed while building the report"
        r.update(st)
        if _st_why.get(n) != why:                  # say why a lift is UNKNOWN, once per change
            _st_why[n] = why
            if why:
                try:                               # a hidden window may have no usable console
                    print("Lift %d ST time unknown: %s" % (n, why), flush=True)
                except (OSError, ValueError, AttributeError):
                    pass
        lifts.append(r)
    return {"now": ln.stamp(now), "st_sampled_at": st_age.iso_utc(sample_ms),
            "took_s": round(mono() - t0, 2), "read": read, "lifts": lifts}


def current(*, publish=False):
    """A direct read can inspect recorded data. HTTP always starts publishing
    under the lock and can never reuse a pre-publication diagnostic response."""
    with _lock, _st.hold():
        _history_idle.clear()
        try:
            return _report(publish)
        finally:
            _history_idle.set()


def _report(publish):
    if _st.begin_reporting(publish):
        _cache["t"] = None
    started, sample = mono(), clock_ms()
    if clock_jumped(sample / 1000, started):
        _cache["t"] = None
        _per_lift.clear()
        _history.clear()
    versions = tuple(version(n) for n in LIFTS)
    if (_cache["t"] is not None and started - _cache["t"] < EVERY_S
            and versions == _cache["versions"]
            and (sample == _cache["sample"] or not _cache["settling"])):
        # Recheck the original sample in case the background reader has
        # learned something that invalidates the published evidence.
        if all(_st.for_lift(n, _cache["sample"])[0] == fields
               for n, fields in _cache["proof"].items()):
            return _cache["body"]
        _per_lift.clear()
        _history.clear()
    report = snapshot(sample)
    proof = {r["lift"]: {k: r[k] for k in st_age.UNKNOWN}
             for r in report["lifts"] if r["st_freshness"] != "UNKNOWN"}
    settling = any(entry[2].get("_settling") for entry in _per_lift.values())
    _cache.update(t=started, versions=versions, sample=sample, proof=proof, settling=settling,
                  body=json.dumps(report).encode("utf-8"))
    return _cache["body"]


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/now"):
            self._send(current(publish=True), "application/json; charset=utf-8")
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
