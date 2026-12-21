"""When did the Gateway last receive a valid ST row from each lift? Read-only.

Reads the capture log only (never a serial port, never the logger's state) and
answers, for one lift, the PC time at which log_lift.py wrote the newest
complete, well-formed data row of the current session that is proven to come
from that lift. The Viewer turns it into last_valid_st_at / _age_s / st_freshness.

What counts as a valid ST row (log_lift.py writes it after its own checks):
    HH:MM:SS.mmm  <board_ms, right-aligned>  <13 hex digits>  <D-pins or ->
  - the line is complete (ends in a newline): a row still being written is not one
  - board_ms is an unsigned 32-bit number, the mask is exactly 13 hex digits,
    and the pin list is exactly the pins the mask says are closed
  - it is in the newest session ("===== capture started ... lift=<n> ...")
  - it is preceded, in that session and with no break in between, by a beacon
    "--- FW ... LIFT=<n> ... ---" (no link lost / rebound / searching / busy /
    wrong board between them), and no beacon for another lift or "wrong board"
    follows it before a beacon for this lift does
Beacons, markers, the header, the logger's own times and the file's mtime are
never taken as an ST receive time; they only date and verify the row.

Dating a row (rows carry only HH:MM:SS.mmm): the file's mtime gives the date of
the last stamped line (the logger is line-buffered, so mtime follows its last
line within seconds), then every stamped line back to the row is dated from the
one after it. A step back of more than 12 h is midnight; any other step back
(the PC clock set back), a gap of more than 12 h between two stamped lines, an
mtime that does not match the last line, or a session header later than its
first line make the date unprovable: the answer is then UNKNOWN, never a guess.
"""
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone

ROW = re.compile(r"^(\d\d):(\d\d):(\d\d)\.(\d{3}) {2,}(\d{1,10}) {2}([0-9A-Fa-f]{13}) {2}(-|D\d+(?:,D\d+)*)$")
HEADER = re.compile(r"^===== capture started (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)  lift=(\S+)  port=.* =====$")
STOPPED = re.compile(r"^===== capture stopped (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
LINK_LOST = re.compile(r"^--- link lost (\d\d:\d\d:\d\d): .* ---$")
MARK = re.compile(r"^--- (.*) (\d\d:\d\d:\d\d) ---$")
BEACON = re.compile(r"^FW \S+.*\bLIFT=(\d+)\b")
BREAKS = ("rebound to ", "searching for Lift", "wrong board on ")   # identity must be re-proven after these
BUSY = " is held by another program"

UINT32 = 4294967295
DIG_FIRST, NPINS = 2, 52            # mask bit i is pin D(2+i); a clear bit is a closed contact
ANCHOR_SLACK_S = 120                # mtime may trail the last line (line-buffered) by seconds
JITTER_S = 1.0                      # markers are stamped to the second, rows to the millisecond
MAX_GAP_S = 12 * 3600               # a longer gap between two stamped lines cannot be dated
READ_STEPS = (64 << 10, 1 << 20, 4 << 20, 16 << 20)
KEEP = 5                            # newest candidate rows kept per parse (a few may postdate the sample)


def closed_pins(mask):
    return [DIG_FIRST + i for i in range(NPINS) if not (mask >> i) & 1]


def row_of(line):
    """(h, m, s, ms, board_ms) for a well-formed data row, else None."""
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
    return h, m, s, frac, ms


def tod_of(line):
    """(seconds since midnight as float, kind) for a line that carries a time of day."""
    r = row_of(line)
    if r:
        return r[0] * 3600 + r[1] * 60 + r[2] + r[3] / 1000.0, "row"
    m = LINK_LOST.match(line)
    if m:
        h, mi, s = map(int, m.group(1).split(":"))
        return h * 3600 + mi * 60 + s, "lost"
    m = MARK.match(line)
    if m:
        h, mi, s = map(int, m.group(2).split(":"))
        if h > 23 or mi > 59 or s > 59:
            return None
        body = m.group(1)
        if BEACON.match(body):
            return h * 3600 + mi * 60 + s, "beacon"
        if body.startswith(BREAKS) or BUSY in body:
            return h * 3600 + mi * 60 + s, "break"
        return h * 3600 + mi * 60 + s, "mark"
    return None


def read_lines(path, nbytes):
    """Complete lines from the last nbytes of the file, and whether that was all of it.

    The first line is dropped when the cut went through it; the last when it has no
    newline yet (a row still being written)."""
    size = os.path.getsize(path)
    start = max(0, size - nbytes)
    with open(path, "rb") as fh:
        fh.seek(max(0, start - 1))
        data = fh.read(size - max(0, start - 1))
    if start:
        cut = data.find(b"\n")
        data = data[cut + 1:] if cut >= 0 else b""
    if not data.endswith(b"\n"):
        nl = data.rfind(b"\n")
        data = data[:nl + 1] if nl >= 0 else b""
    return data.decode("utf-8", errors="replace").splitlines(), start == 0


def parse(path, lift, tz):
    """Candidate rows of the newest session: {"rows": [(utc_ms, ok, why)...newest first], "problem": str|None}.

    ok is False with a reason when the row's identity is not proven. problem is set
    when nothing in the file can be dated or trusted at all."""
    lift = str(lift)
    try:
        st = os.stat(path)
    except OSError:
        return {"rows": [], "problem": "no capture log"}
    mtime = datetime.fromtimestamp(st.st_mtime_ns / 1e9, tz).replace(tzinfo=None)
    for nbytes in READ_STEPS:
        lines, whole = read_lines(path, nbytes)
        out = _scan(lines, whole, lift, mtime, tz)
        if out is not None:
            return out
    return {"rows": [], "problem": "no proof of this lift's identity or session in the last %d MB of the log"
            % (READ_STEPS[-1] >> 20)}


def _scan(lines, whole, lift, mtime, tz):
    """None when the window must grow; else the parse result."""
    # 1. the newest session in the window
    start = None
    for i in range(len(lines) - 1, -1, -1):
        if HEADER.match(lines[i]):
            start = i
            break
    if start is not None:
        h = HEADER.match(lines[start])
        if h.group(2) != lift:
            return {"rows": [], "problem": "the newest session is for lift=%s, not %s" % (h.group(2), lift)}
        header_dt = datetime.strptime(h.group(1), "%Y-%m-%d %H:%M:%S")
        body = lines[start + 1:]
    elif whole:
        return {"rows": [], "problem": "no session header in the log"}
    else:
        header_dt, body = None, lines
    kinds = [tod_of(l) for l in body]                   # (tod, kind) or None, in file order

    # 2. date stamped lines, walking back from the file's mtime, until the date
    #    can no longer be proven (rows older than that point are not candidates)
    dated = {}                                          # body index -> local datetime
    cur, stop = None, None
    for i in range(len(body) - 1, -1, -1):
        m = STOPPED.match(body[i])
        if m:
            d = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            if cur is not None and d > cur + timedelta(seconds=JITTER_S):
                stop = "a dated line is later than the line after it"
                break
            cur = d
            continue
        if kinds[i] is None:
            continue
        tod = kinds[i][0]
        if cur is None:             # the newest stamped line: dated by the file's mtime
            day = datetime(mtime.year, mtime.month, mtime.day)
            cand = day + timedelta(seconds=tod)
            if cand > mtime + timedelta(seconds=JITTER_S + 1):
                cand -= timedelta(days=1)
            if (mtime - cand).total_seconds() > ANCHOR_SLACK_S:
                return {"rows": [], "problem": "the log's last line (%s) does not match the file's modification "
                        "time (%s) - the file was changed by something else" % (cand.strftime("%H:%M:%S"),
                                                                              mtime.strftime("%Y-%m-%d %H:%M:%S"))}
        else:
            day = datetime(cur.year, cur.month, cur.day)
            cand = day + timedelta(seconds=tod)
            ahead = (cand - cur).total_seconds()
            if ahead > MAX_GAP_S:
                cand -= timedelta(days=1)          # midnight between the two lines
            elif ahead > JITTER_S:
                stop = ("the PC clock was set back at %s (a line reads %s before one at %s) - rows before that "
                        "cannot be dated" % (cur.strftime("%H:%M:%S"), cand.strftime("%H:%M:%S"), cur.strftime("%H:%M:%S")))
                break
            if (cur - cand).total_seconds() > MAX_GAP_S:
                stop = "a gap of more than 12 h between two lines - rows before it cannot be dated"
                break
        dated[i] = cand
        cur = cand
    if stop is None and header_dt is not None and dated:
        first = dated[min(dated)]
        if header_dt > first + timedelta(seconds=JITTER_S + 1):
            return {"rows": [], "problem": "the session header is later than its first line - the date cannot be proven"}

    # 3. candidate rows, newest first, each with its identity proof (file order)
    rows = []
    for i in sorted(dated, reverse=True):
        if kinds[i][1] != "row":
            continue
        ok, why = _identity(body, kinds, i, lift)
        if why == "grow":
            if not whole and start is None:
                return None
            ok, why = False, "no beacon for Lift %s before this row in the session" % lift
        utc_ms = int(round(dated[i].replace(tzinfo=tz).astimezone(timezone.utc).timestamp() * 1000))
        rows.append((utc_ms, ok, why))
        if len(rows) >= KEEP:
            break
    if not rows:
        if stop:
            return {"rows": [], "problem": stop}
        if not whole and start is None:
            return None             # the newest row may be further back
        return {"rows": [], "problem": "no valid ST row in the current session"}
    return {"rows": rows, "problem": None}


def _identity(body, kinds, idx, lift):
    """(ok, why) for the row at body[idx]; why == "grow" when the proof lies before the window."""
    # after the row: no beacon for another lift / wrong board before a beacon for this lift
    for i in range(idx + 1, len(body)):
        if kinds[i] is None:
            continue
        kind = kinds[i][1]
        if kind == "beacon":
            got = BEACON.match(MARK.match(body[i]).group(1)).group(1)
            if got == lift:
                break
            return False, "a beacon for Lift %s follows this row" % got
        if kind == "break" and "wrong board on " in body[i]:
            return False, "the logger saw the wrong board after this row"
    # before the row: the nearest beacon must be this lift's, with no break between
    for i in range(idx - 1, -1, -1):
        if kinds[i] is None:
            continue
        kind = kinds[i][1]
        if kind == "beacon":
            got = BEACON.match(MARK.match(body[i]).group(1)).group(1)
            if got == lift:
                return True, ""
            return False, "the nearest beacon before this row is for Lift %s" % got
        if kind in ("break", "lost"):
            return False, "the link was re-established before this row without a beacon for Lift %s" % lift
    return False, "grow"


def latest(rows, sample_ms):
    """The newest candidate not later than the sample: (utc_ms, ok, why) or None."""
    for r in rows:
        if r[0] <= sample_ms:
            return r
    return None


def iso_utc(ms):
    return datetime.fromtimestamp(ms // 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % (ms % 1000)


STALE_MS = 90000


def fields(parsed, sample_ms):
    """(the three fields the Viewer adds for one lift, why UNKNOWN or '').

    The reason is not part of the JSON (only the three agreed fields are added); the
    Viewer prints it to its console and the tests check it."""
    unknown = {"last_valid_st_at": None, "last_valid_st_age_s": None, "st_freshness": "UNKNOWN"}
    if parsed["problem"]:
        return unknown, parsed["problem"]
    r = latest(parsed["rows"], sample_ms)
    if r is None:
        return unknown, "no valid ST row at or before the sample time"
    utc_ms, ok, why = r
    if not ok:
        return unknown, why
    age_ms = sample_ms - utc_ms                 # whole milliseconds; >= 0 by latest()
    return {"last_valid_st_at": iso_utc(utc_ms), "last_valid_st_age_s": age_ms / 1000.0,
            "st_freshness": "VALID" if age_ms < STALE_MS else "STALE"}, ""


TAIL = 4096
ROW_START = re.compile(r"^\d\d:\d\d:\d\d\.\d{3}")


def _appended_is_neutral(text, lift):
    """True when lines appended to a log cannot change its newest valid row or that
    row's identity: no data row, no session line, no beacon for another lift and no
    wrong-board marker (beacons for this lift, link lost, searching ... are fine)."""
    for line in text.splitlines():
        if ROW_START.match(line) or line.startswith("====="):
            return False
        if LINK_LOST.match(line):
            continue
        m = MARK.match(line)
        if m:
            b = BEACON.match(m.group(1))
            if b and b.group(1) != str(lift):
                return False
            if "wrong board on " in m.group(1):
                return False
        elif line.startswith("--- ") or "LIFT=" in line:
            return False                        # a marker we cannot read: do not guess
    return True


class Tracker:
    """Per-lift parse cache, so re-reading the same rows, a new HTTP request or a
    restarted Viewer cannot move a row's time, and the log is not re-read in full
    every two seconds:
      - same size, mtime, file id and last 4 KB: the earlier answer stands
      - the file only grew (the 4 KB before the old end are unchanged, the old end
        was a whole line) and what was appended holds no row, no session line and
        nothing against the lift's identity: the earlier rows stand
      - anything else: parsed again."""

    def __init__(self, root, tz=None):
        self.root, self.tz = root, tz or datetime.now().astimezone().tzinfo
        self._cache = {}
        self.full_parses = 0

    def _parse(self, path, n):
        self.full_parses += 1
        try:
            return parse(path, n, self.tz)
        except Exception as e:                      # never break the Viewer over this
            return {"rows": [], "problem": "error: %r" % e}

    def for_lift(self, n, sample_ms):
        path = os.path.join(self.root, "capture_lift_%d.log" % n)
        hit = self._cache.get(n)
        try:
            st = os.stat(path)
            size = st.st_size
            with open(path, "rb") as fh:
                old = hit["size"] if hit and hit["ino"] == st.st_ino and hit["size"] <= size else None
                lo = max(0, min(size, old if old is not None else size) - TAIL)
                fh.seek(lo)
                data = fh.read(size - lo)
        except OSError:
            self._cache.pop(n, None)
            return fields({"rows": [], "problem": "no capture log"}, sample_ms)
        key = (size, st.st_mtime_ns, st.st_ino)
        if hit and hit["key"] == key and hit["tail"] == hashlib.sha256(data[-TAIL:] if size else b"").hexdigest():
            return fields(hit["parsed"], sample_ms)
        parsed = None
        if (hit and old is not None and old < size and not hit["parsed"]["problem"] and hit["ended_nl"]
                and hashlib.sha256(data[:old - lo]).hexdigest() == hit["tail"]
                and _appended_is_neutral(data[old - lo:].decode("utf-8", "replace"), n)):
            parsed = hit["parsed"]
        if parsed is None:
            parsed = self._parse(path, n)
        self._cache[n] = {"key": key, "size": size, "ino": st.st_ino, "parsed": parsed,
                          "tail": hashlib.sha256(data[-TAIL:] if size else b"").hexdigest(),
                          "ended_nl": data.endswith(b"\n")}
        return fields(parsed, sample_ms)
