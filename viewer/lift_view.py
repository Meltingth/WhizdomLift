"""Live lift board: a small local page over lift_now.status(). Read-only.

    python lift_view.py            # then open http://127.0.0.1:8765

Serves only 127.0.0.1. Reads the capture logs the way lift_now does (no serial
port, no process table) and recomputes at most every EVERY_S seconds, and only
while somebody is looking (each page poll asks for it).

GET /api/now also says when each lift last sent a valid ST row (st_age.py):
st_sampled_at (UTC, the instant of "now"), and per lift last_valid_st_at,
last_valid_st_age_s and st_freshness (VALID < 90 s <= STALE, UNKNOWN when the
time cannot be proven). Everything else is unchanged.

The ST time is the PC time log_lift.py stamped on the newest data row that passed
its checks; it says when a valid ST was logged, not where the car physically is.
Cache ages run on the monotonic clock, and a system clock change drops both cache
layers.

LIFT_VIEW_ROOT points it at another folder of capture logs (the tests use it).
"""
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


def clock_jumped():
    """True when the system clock was set since the last check (wall time moved
    differently from monotonic time). Cached values made before that cannot be
    trusted against the new clock, so both cache layers are dropped."""
    w, m = wall(), mono()
    last_w, last_m = _clock["wall"], _clock["mono"]
    _clock["wall"], _clock["mono"] = w, m
    if last_w is None:
        return False
    return abs((w - last_w) - (m - last_m)) > JUMP_S


REFRESH_S = 10.0                                  # recompute a quiet lift at least this often
AGES = ("for_s", "last_heard_age_s", "as_of_age_s", "last_line_age_s")
_per_lift = {}                                    # n -> (log size, computed at, result)


def one(n, now):
    """status() for one lift, recomputed only when its log grew or REFRESH_S passed.

    In between, the age fields are advanced by the time since it was computed,
    so a parked lift's "for" keeps counting without re-reading the log."""
    try:
        size = os.path.getsize("capture_lift_%d.log" % n)
    except OSError:
        size = -1
    t = mono()                                    # cache age on the monotonic clock
    hit = _per_lift.get(n)
    if hit and hit[0] == size and t - hit[1] < REFRESH_S:
        r = dict(hit[2])
        for k in AGES:
            if r.get(k) is not None:
                r[k] = round(r[k] + (t - hit[1]), 1)
        return r, False
    try:
        r = ln.status(n, quick=True, now=now, tail_bytes=1 << 20, stops=6)
    except Exception as e:                         # show it, keep serving
        r = {"lift": n, "live": False, "problems": ["error: %r" % e]}
    r["top"] = top_code(n)
    r["ticks"] = TICKS[n]
    code = r.get("code")
    if code and not r.get("floor") and 1 < code < r["top"]:
        # a pass-through level (codes 4, 9, 11 on lifts 1-3): name the floors either side
        lo, hi = floor_label(code - 1, n), floor_label(code + 1, n)
        if lo and hi:
            r["floor"] = "%s–%s" % (lo.split("/")[-1], hi.lstrip("~").split("/")[0])
    _per_lift[n] = (size, t, r)
    return r, True


_st = st_age.Tracker(ROOT, lifts=LIFTS, step_bytes=256 << 10)
_st_why = {}


def clock_ms():
    return int(wall() * 1000)


def snapshot():
    # One instant for the whole report: "now" (local, to the second) and
    # st_sampled_at (UTC, to the millisecond) are the same moment, and every
    # lift's ST age is measured against it.
    sample_ms = clock_ms()
    now = datetime.fromtimestamp(sample_ms // 1000).replace(microsecond=sample_ms % 1000 * 1000)
    t0 = mono()
    lifts, read = [], 0
    for n in LIFTS:
        r, fresh = one(n, now)
        read += fresh
        r = dict(r)
        st, why = _st.for_lift(n, sample_ms)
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


def current():
    with _lock:
        if clock_jumped():
            _cache["t"] = None
            _per_lift.clear()
        if _cache["t"] is None or mono() - _cache["t"] >= EVERY_S:
            with _st.hold():                      # the ST reader pauses while the report is built
                _cache["body"] = json.dumps(snapshot()).encode("utf-8")
            _cache["t"] = mono()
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
            self._send(current(), "application/json; charset=utf-8")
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
