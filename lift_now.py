"""Where is each lift right now? Floor, moving or parked, and since when.

    python lift_now.py              # lifts 1, 2, 3, 5
    python lift_now.py 1 3          # just those two
    python lift_now.py --stops 10   # recent stops to list (default 5, at most 50)
    python lift_now.py --json       # machine-readable, one object per lift
    python lift_now.py --quick      # skip the process-table check (faster)

exit 0 = every lift asked about is being heard, at a code some landing has
exit 1 = something needs a look: the capture is stale, stopped or searching,
         the board is not heard or has not restated its position since it was
         heard again, there is no position yet, the direction contacts
         contradict each other, or the code is one no landing has

Read-only, like capture_status.py: it reads the capture logs and never opens a
serial port (the loggers hold them - CLAUDE.md 6.12). Runs from any directory.

How it gets there, and why:
- Raw rows are debounced pin by pin, 250 ms like every other tool here
  (lift_decode.debounce_pins; CLAUDE.md 6.11, 9.6 rule 4): relays switching
  between floors leave 1-3 ms rows with codes no floor has. A state that began
  less than that before now (or after now: written while this ran) is not
  settled yet, so the one before it is shown. A logger that stalls between a
  1-3 ms row and the row after it can still show that row until it catches up
  - seconds, seen only while the machine was overloaded.
- Lines carry a time and no date (6.18). The newest line is dated by the log
  file's modification time, as capture_status does, and every older line by
  walking back from it, so "since" stays right across midnight. Where the PC
  clock was set while the board kept counting - a step between two stamps the
  board's own clock did not see - that step takes the board's count instead.
- A position is known only while the board is heard. Through a silence, a
  lost link, a search for the port or a board restart, what the car did is
  unknown, so no "since", trip or SAFETY time is carried across one (6.15
  item 2, 6.22): they read "at least" from the first row after it, a stop
  first seen after it reads "by", and the stretch is listed as unheard. Each
  heard stretch is debounced on its own, so nothing straddles one.
- The position is current only while the board is heard and has sent a row
  since it was last unheard. Otherwise it is LAST KNOWN, as of the last moment
  the board confirmed it.
- Whether the capture is healthy is capture_status.check()'s own answer, not a
  second opinion computed differently here (6.15).
- Floor names come from lift_decode.floor_label(). Lift 5's are approximate
  from code 12 to 46 until its extra level is located (CLAUDE.md 3.4).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from itertools import accumulate

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import capture_status as cs                                   # noqa: E402
from lift_decode import (DIG_FIRST, POSITION_BITS, active,     # noqa: E402
                         debounce_pins, floor_label, lift_id)

RUNNING, SAFETY, UP, DN = 16, 17, 19, 20
# Only D16..D29 matter here (status 16-20, position 24-29); debouncing just
# those is about four times cheaper than all 52 pins.
FIRST_PIN, NPINS = 16, 14
PIN_BITS = (1 << NPINS) - 1
HOLD_MS = cs.DEBOUNCE_MS
PASS_THROUGH = (4, 9, 11)        # codes a moving car passes and never stops at
# Read this much of the log's end first, and up to MAX_TAIL_BYTES when it does
# not reach back far enough. 16 MB is about a week on the busiest lift; a state
# older than that reads "at least". (64 MB took 37 s and 1.4 GB per lift.)
TAIL_BYTES = 4 << 20
MAX_TAIL_BYTES = 16 << 20
MAX_STOPS = 50
# The board's millisecond count runs 0.78% slow (9.6 rule 3), so it never
# dates anything here; it only says whether a step between two stamps really
# took that long. The board sends its state on every change and at least every
# HEARTBEAT_S - measured: 6.5 million consecutive rows of one board run, Aug to
# Dec 2026, never more than 60.0 s apart - so within one boot, rows no further
# apart than ROW_EVERY_MAX_S mean nothing was missed between them, and a longer
# step of the stamps there is the PC clock being set, not a silence. Across a
# restart the logger did not see the two counts mean nothing; a board no older
# than the step may have restarted inside it. A burst of rows the logger read
# late looks like a set clock at first but catches up: a set clock's shift
# still holds, to within a quarter plus BOARD_SLACK of the span, CONFIRM_S of
# board time later.
HEARTBEAT_S = 60
ROW_EVERY_MAX_S = HEARTBEAT_S + 5
BOARD_SLACK = 0.02
CONFIRM_S = 300
HALF_DAY = 43200
GAPS_SHOWN = 3
CLOCK = re.compile(r"\d\d:\d\d:\d\d")
STOPPED = re.compile(r"^===== capture stopped \d{4}-\d\d-\d\d (\d\d:\d\d:\d\d)")
# log_lift's wall-clock restart rule: "board advanced Xms while Yms of real
# time passed: LAST -> NEW".
STALL = re.compile(r"while (\d+)ms of real time passed: (\d+) -> (\d+)\)")
# What a stamped line says about the board: True = heard from it, False = not
# heard (the reason in WHY), None = nothing either way. A restart marker is
# heard, and also closes a stretch the board was off.
HEARS = {"data": True, "beacon": True, "listening": True, "restart": True,
         "wrap": True, "stall": True, "link lost": False, "search": False,
         "busy": False, "wrong board": False, "rebound": False, "stopped": False,
         "marker": None}
WHY = {"link lost": "link lost", "search": "searching for its port",
       "busy": "port held by another program", "wrong board": "wrong board on the port",
       "rebound": "searching for its port", "stopped": "capture stopped"}
HEALTHY = {"CAPTURING"}


def code_of(snap):
    return sum(1 << idx for pin, idx in POSITION_BITS.items() if pin in snap)


def no_position(code):
    """Codes that say nothing about where the car is: every position contact
    open (0), or VS6 and VS7 closed together (48-63). Power off, a wire off or
    a board just booting (6.21) - never a landing."""
    return code == 0 or code >= 48


def read_tail(path, nbytes):
    """The last nbytes of the file as whole lines, and whether that was all of it."""
    size = os.path.getsize(path)
    start = max(0, size - nbytes)
    with open(path, "rb") as fh:
        fh.seek(max(0, start - 1))
        data = fh.read()
    if start:
        # Drop the line the cut went through. It is whole, and kept, only when
        # the byte before the cut ends a line (find() is then 0).
        cut = data.find(b"\n")
        data = data[cut + 1:] if cut >= 0 else b""
    return data.decode("utf-8", errors="replace").splitlines(), start == 0


def classify(body):
    """The kind of a '--- ... HH:MM:SS ---' marker, from what log_lift.py writes."""
    if body.startswith("searching for Lift"):
        return "search"
    if "is held by another program - waiting" in body:
        return "busy"
    if body.startswith("wrong board on "):
        return "wrong board"
    if body.startswith("rebound to "):
        return "rebound"
    if body.startswith("board restarted"):
        # The wall-clock rule also fires when the logger stalls a moment. A
        # board whose uptime after it is longer than the time that passed did
        # not restart in between (Lift 3, 13 Nov: "board advanced 970ms while
        # 2106ms ...: 41304 -> 42274").
        s = STALL.search(body)
        if s and int(s.group(3)) > int(s.group(1)) + 1000:
            return "stall"
        return "restart"
    if body.startswith("board clock wrapped"):
        return "wrap"
    if body.startswith(("listening", "armed")):
        return "listening"
    if body.startswith("FW "):
        return "beacon"
    return "marker"


def parse(lines):
    """The newest session in these lines: (header, kinds, tods, fracs, rows, newest).

    kinds, tods and fracs hold one entry per stamped line: its kind, its whole
    seconds since midnight, and the milliseconds a data row also carries (0
    for markers, stamped to the second). rows hold one per data row: (its line
    number there, board_ms, closed pins). header is the session's start
    ("YYYY-mm-dd HH:MM:SS") when it is among the lines, else None; newest is
    the newest stamp, as text.
    """
    starts = [i for i, l in enumerate(lines) if l.startswith("===== capture started")]
    header = None
    if starts:
        h = cs.HEAD.match(lines[starts[-1]])
        header = h.group(1) if h else lines[starts[-1]][22:41]
        lines = lines[starts[-1] + 1:]
    kinds, tods, fracs, rows, sets, newest = [], [], [], [], {}, None
    for l in lines:
        d = cs.DATA.match(l)
        if d:
            clock, kind, frac = d.group(1), "data", int(l[9:12]) / 1000.0
            mask = int(d.group(3), 16)
            key = (mask >> (FIRST_PIN - DIG_FIRST)) & PIN_BITS
            closed = sets.get(key)
            if closed is None:     # a few hundred distinct sets: share them
                closed = sets[key] = frozenset(
                    p for p in range(FIRST_PIN, FIRST_PIN + NPINS) if active(mask, p))
            rows.append((len(kinds), int(d.group(2)), closed))
        else:
            frac = 0.0
            s = STOPPED.match(l)
            if s:
                clock, kind = s.group(1), "stopped"
            else:
                m = cs.MARK.match(l)
                if not m:
                    continue
                body = m.group(1)
                lost = cs.LINK_LOST.match(body)
                if lost:
                    clock, kind = lost.group(1), "link lost"
                else:
                    words = body.split()
                    if not words or not CLOCK.fullmatch(words[-1]):
                        continue
                    clock, kind = words[-1], classify(body)
        kinds.append(kind)
        tods.append(cs.tod(clock))
        fracs.append(frac)
        newest = clock
    return header, kinds, tods, fracs, rows, newest


def steps(kinds, tods, rows):
    """Seconds from each stamped line to the next (the first is 0).

    Returns (st, jumps, real): jumps are [(line, seconds the PC clock was set
    by)] that were undone; real is the long steps the board confirmed as
    silences.
    """
    st = [0.0] + [cs.step(tods[i - 1], tods[i]) for i in range(1, len(tods))]
    jumps, real = trust_board(kinds, tods, rows, st)
    # What the board's count could not settle (no rows on both sides yet):
    # lines written while the board is not heard (a lost link every 3 s, a
    # search pass every minute or two) are never ten minutes apart, so a
    # wrapped step longer than that between two of them is the PC clock
    # pulled back, not a day going by (capture_status reads lost-link lines
    # so); shorter ones can be midnight between two search lines. Nor half a
    # day apart either way: a clock set back across midnight reads as a step
    # forward of nearly a day. Such a step becomes 0, as cs.step() treats a
    # small one.
    for i in range(1, len(st)):
        if (HEARS[kinds[i - 1]] is False and HEARS[kinds[i]] is False
                and (tods[i] < tods[i - 1] and st[i] > cs.SEARCH_STALE_SECS
                     or st[i] > HALF_DAY)):
            jumps.append((i, set_by(st[i], 0.0)))
            st[i] = 0.0
    return st, jumps, real


def set_by(before, after):
    """How far the PC clock was set, from a step's length before and after the fix."""
    return ((before - after + HALF_DAY) % 86400) - HALF_DAY


def trust_board(kinds, tods, rows, st):
    """Undo steps of the stamps that the board's own clock says did not happen.

    Both kinds are judged by the rows on either side of the step:
    - A step cs.step() read as over half a day going by - a step back, or a
      clock set back across midnight, which reads as a day all but minutes.
      Unless the board restarted in between, its count across the whole
      stretch - lost link or not - bounds that: a board that counted minutes
      was not away for a day. A late burst cannot make that, so it needs no
      confirming.
    - A step forward longer than a live board is ever silent, between two rows
      of one unbroken run the board sent no more than ROW_EVERY_MAX_S apart: no
      row is missing, so it is no silence. It is the PC clock set forward - or
      rows the logger read late, which catch up and are left alone.
    Rows further apart than that mean rows were lost, and a board no older
    than the step may have restarted inside it unseen (log_lift marks a
    restart only when board time goes back, or the board is under 2 min old):
    either way the step stays a silence. Changes st in place.
    """
    jumps, real = [], set()
    if len(rows) < 2:
        return jumps, real
    lines = [r[0] for r in rows]
    restarts = [i for i, k in enumerate(kinds) if k == "restart"]
    breaks = [i for i, k in enumerate(kinds) if k == "restart" or HEARS[k] is False]

    def between(marks, a, b):          # any of these lines between rows a and b
        j = bisect_left(marks, lines[a] + 1)
        return j < len(marks) and marks[j] < lines[b]

    def bracket(i):                    # the rows on either side of line i's step
        q = bisect_left(lines, i)
        return (q - 1, q) if 0 < q < len(rows) else (None, None)

    def fix(p, q, amount):             # take amount off the long steps p..q
        for x in sorted((x for x in range(lines[p] + 1, lines[q] + 1)
                         if st[x] > cs.STALE_SECS), key=lambda x: -st[x]):
            if amount <= 0:
                break
            before = st[x]
            st[x] = max(st[x] - amount, 0.0)
            amount -= before - st[x]
            jumps.append((x, set_by(before, st[x])))

    for i in range(1, len(st)):        # 1. steps read as a day going by
        if not st[i] > HALF_DAY:
            continue
        p, q = bracket(i)
        if p is None or between(restarts, p, q) or rows[q][1] <= rows[p][1]:
            continue
        span = sum(st[lines[p] + 1:lines[q] + 1])
        # Taken as the silence it looks like, a restart the logger could not
        # see may hide in it - unless the board is older than that silence.
        # Only then does its count say how long it really was.
        if rows[q][1] / 1000.0 <= span + ROW_EVERY_MAX_S:
            continue
        excess = span - (rows[q][1] - rows[p][1]) / 1000.0
        if excess > HALF_DAY:
            fix(p, q, excess)

    off = list(accumulate(st))         # 2. long steps forward

    def skew(x):
        return off[lines[x]] - rows[x][1] / 1000.0

    big = [i for i in range(1, len(st)) if st[i] > cs.STALE_SECS]
    seen = set()
    for i in big:
        p, q = bracket(i)
        if (p is None or p in seen or between(breaks, p, q)
                or rows[q][1] <= rows[p][1]):
            continue
        seen.add(p)
        gap = [x for x in range(lines[p] + 1, lines[q] + 1) if st[x] > cs.STALE_SECS]
        if (rows[q][1] - rows[p][1] > ROW_EVERY_MAX_S * 1000       # rows lost
                or rows[q][1] / 1000.0 <= off[lines[q]] - off[lines[p]] + ROW_EVERY_MAX_S):
            real.update(gap)                    # or a restart may hide in it
            continue
        # Confirm over CONFIRM_S of board time, not past the next long step.
        nb = bisect_right(big, lines[q])
        limit = big[nb] if nb < len(big) else len(kinds)
        q2, r = None, q
        while (r + 1 < len(rows) and lines[r + 1] < limit
               and not between(breaks, r, r + 1) and rows[r + 1][1] > rows[r][1]):
            r += 1
            if rows[r][1] - rows[q][1] >= CONFIRM_S * 1000:
                q2 = r
                break
        if q2 is None and rows[r][1] - rows[q][1] >= HEARTBEAT_S * 1000:
            q2 = r
        if q2 is None:
            continue                            # too little after it to tell
        # j1 is the shift across the step itself, j2 the same shift CONFIRM_S
        # later: a set clock keeps it, a late burst loses it. Each overstates
        # it a little - j1 by how late row q was written, j2 by the board's
        # slowness over the longer span - so the smaller is taken.
        j1, j2 = skew(q) - skew(p), skew(q2) - skew(p)
        if abs(j1 - j2) <= 0.25 * j1 + BOARD_SLACK * (rows[q2][1] - rows[p][1]) / 1000.0:
            fix(p, q, min(j1, j2))
        else:
            real.update(gap)
    return jumps, real


def unwrap_before_header(header, tods, st, real, jumps, now, tail_age):
    """A session cannot begin before its own header. If the steps add up to
    half a day more than the time since then, a PC clock set back by more than
    CLOCK_STEP_BACK_S was read as a day going by where no row on both sides
    could vouch for it: that step becomes 0, as cs.step() treats a small one."""
    try:
        began = datetime.strptime(header, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return
    span = (now - began).total_seconds() - tail_age    # header -> newest line
    total = sum(st)
    while total - span > HALF_DAY:
        wraps = [i for i in range(1, len(st)) if i not in real
                 and (tods[i] < tods[i - 1] and st[i] > cs.STALE_SECS or st[i] > HALF_DAY)]
        if not wraps:
            return
        i = max(wraps, key=lambda x: st[x])
        jumps.append((i, set_by(st[i], 0.0)))
        total -= st[i]
        st[i] = 0.0


def gaps_of(kinds, st):
    """Stretches the board was not heard, each [a, b, whys]: a is the last line
    it was heard on before (None if not yet), b the first line after.

    Returns (closed, still_open, newest heard line). A stretch the board was
    heard again after, but sent no row, runs on into the next one: its
    position was never restated in between.
    """
    closed, cur, heard, before, restated = [], None, None, None, False
    for i, kind in enumerate(kinds):
        h = HEARS[kind]
        whys = []
        if i and st[i] > cs.STALE_SECS:   # a live board sends a beacon every 30 s
            whys.append("silent")
        if h is False:
            whys.append(WHY[kind])
        elif kind == "restart":
            whys.append("board restarted")
        if whys:
            if cur is None:
                if closed and not restated:
                    cur = closed.pop()
                else:
                    # A restarting board announces itself just before its first
                    # row: the stretch began before that beacon, not at it.
                    boot = kind == "restart" and heard == i - 1 and kinds[heard] == "beacon"
                    cur = [before if boot else heard, None, []]
            cur[2].extend(whys)
        if h and cur is not None:
            cur[1] = i
            closed.append(cur)
            cur, restated = None, False
        if h:
            before, heard = heard, i
            restated = restated or kind == "data"
    return closed, cur, heard


def stamp(t):
    return t.strftime("%Y-%m-%d %H:%M:%S")


def size_text(nbytes):
    return "%d MB" % (nbytes >> 20) if nbytes >= 1 << 20 else "%d KB" % max(nbytes >> 10, 1)


def analyse(lines, lift, now, written, nstops, nbytes):
    """What these log lines say about where the car is.

    Returns (fields, more): more is True when the answer reaches back to the
    start of what was read, so reading further back could change it.
    """
    header, kinds, tods, fracs, rows, newest = parse(lines)
    out = {"session_started": header, "problems": []}
    if newest is None:
        out["problems"].append(
            "no line since the session started at %s" % header if header else
            "nothing stamped in the log's last %s" % size_text(nbytes))
        return out, header is None
    st, jumps, real = steps(kinds, tods, rows)
    # Signed on purpose: "now" is taken once, before the slow capture check, so
    # the log can hold lines written after it. Clamped to 0, it moved every
    # time on the page that many seconds early (seen live: a stop at 05:05:09
    # shown as 05:05:08). Only the ages shown are clamped.
    # The steps run on whole seconds: a row's milliseconds against a marker
    # stamped to the second would make a step back of a fraction, which
    # cs.step() takes as 0, and over a day the fractions add up to minutes.
    # A row's own milliseconds are added only where that row is dated.
    tail_age = cs.secs_ago(newest, written, now) + now.microsecond / 1e6
    if header:
        unwrap_before_header(header, tods, st, real, jumps, now, tail_age)
    off = list(accumulate(st))
    total = off[-1]

    def at(line):
        return now - timedelta(seconds=tail_age + (total - off[line]) - fracs[line])

    closed, still, heard = gaps_of(kinds, st)
    out["last_line"] = stamp(min(at(len(kinds) - 1), now))
    out["last_line_age_s"] = round(max(tail_age - fracs[-1], 0.0), 1)
    heard_age = None
    if heard is not None:
        heard_age = (now - at(heard)).total_seconds()
        out["last_heard"] = stamp(min(at(heard), now))
        out["last_heard_age_s"] = round(max(heard_age, 0.0), 1)
        if still is None and heard_age > cs.STALE_SECS:
            still = [heard, None, ["silent"]]       # quiet since its last line
    out["hearing"] = still is None and heard is not None
    if still is not None:
        why = ", ".join(dict.fromkeys(still[2]))
        out["problems"].append("board not heard for %s (%s)" % (dur(max(heard_age, 0.0)), why)
                               if heard is not None else
                               "board not heard yet in this session (%s)" % why)
    if jumps:
        out["clock_jumps"] = [{"at": stamp(at(i)), "set_by_s": round(s)}
                              for i, s in sorted(jumps)[-GAPS_SHOWN:]]
    if not rows:
        out["problems"].append("no position received yet in this session"
                               if header else "no position row in what was read")
        return out, header is None

    row_lines = [r[0] for r in rows]
    # Each closed stretch with the first row after it.
    marks = [(bisect_left(row_lines, g[1]), g) for g in closed]
    # Debounce each heard stretch of rows on its own, as debounce_pins does
    # across a board restart. A state must not begin before an unheard stretch
    # and carry on after it - and the first one after it must not be dated
    # from a later row because a relay straddle, too short to keep, opened it.
    bounds = sorted({0, len(rows)} | {r for r, g in marks if 0 < r < len(rows)})
    states = []
    for a, b in zip(bounds, bounds[1:]):
        states += debounce_pins([(x, rows[x][1], rows[x][2]) for x in range(a, b)],
                                hold_ms=HOLD_MS, first_pin=FIRST_PIN, npins=NPINS)
    after = [g for g in closed if g[0] is not None and g[0] >= row_lines[-1]]
    if still is None and not after:
        # Heard right up to now: a state that began less than HOLD_MS ago (or
        # after "now", written while this ran) is not settled - the snapshot
        # may have caught relays mid-switch, the settled row not yet written.
        # Once the board is not heard there is no later row to wait for, and
        # the last one it sent stands.
        cut = now - timedelta(milliseconds=HOLD_MS)
        by_now = len(rows) - 1
        while by_now >= 0 and at(row_lines[by_now]) > now:
            by_now -= 1
        while states and states[-1][0] > by_now:
            states.pop()                        # not yet, as of now
        # Only the newest may be mid-switch: debounce_pins judged the older
        # ones on the board's own clock - and the newest too, once rows of
        # it written since show the board held it HOLD_MS.
        if (states and at(row_lines[states[-1][0]]) > cut
                and rows[by_now][1] - rows[states[-1][0]][1] < HOLD_MS):
            states.pop()
    if not states:
        out["problems"].append("position not settled yet in this session")
        return out, False

    # The state shown is current unless the board went unheard after it began
    # (states never span an unheard stretch).
    line = row_lines[states[-1][0]]
    later = [g for g in closed if g[0] is not None and g[0] >= line]
    if still is not None:
        later.append(still)
    live = not later
    known = min(now if live else at(later[0][0]), now)
    if later and still is None:
        g = closed[-1]
        out["problems"].append(
            "board heard again since %s after %s unheard (%s), %s" % (
                stamp(at(g[1]))[11:], dur((at(g[1]) - at(g[0])).total_seconds())
                if g[0] is not None else "a stretch", ", ".join(dict.fromkeys(g[2])),
                "its first position is still settling" if row_lines[-1] >= g[1] else
                "but has not restated its position yet"))

    snap = states[-1][2]
    code = code_of(snap)
    running = RUNNING in snap
    # The first row of the heard stretch the newest state is in.
    seg_first = max([r for r, g in marks if r <= states[-1][0]], default=0)

    def crossed(lo, hi):
        """The unheard stretches whose first row after them is in (lo, hi]."""
        return [g for r, g in marks if lo < r <= hi]

    def walk(same, where=True):
        """Back from the newest state while same(), within its heard stretch.
        Returns (k, the row it began, whether that is only "at least", and
        the row before which a stretch that explains it would end)."""
        k = len(states) - 1
        while k > 0 and states[k - 1][0] >= seg_first and same(states[k - 1][2]):
            k -= 1
        # Before it, where the car was may not be known at all: every position
        # contact open - power coming back after a board restart reads like
        # that for a second or more. Look past those for the cause.
        x = k
        if where and not no_position(code):
            while (x > 0 and states[x - 1][0] >= seg_first
                   and no_position(code_of(states[x - 1][2]))):
                x -= 1
        least = k == 0 or states[k - 1][0] < seg_first or x < k
        return k, states[k][0], least, (states[x - 1][0] if x else -1)

    if running:
        k, since_row, least, lo = walk(lambda s: RUNNING in s)
    else:
        k, since_row, least, lo = walk(lambda s: RUNNING not in s and code_of(s) == code)
    since = at(row_lines[since_row])
    direction = None
    if running:
        # Which way it is going comes from the codes it passed this trip: near
        # the end of a trip the controller already sets UP/DN for the next one
        # (about 3 s before RUNNING opens, on ~40% of trips - review round 3).
        # The contacts tell only before the first code change.
        run = [states[x][2] for x in range(k, len(states))]
        codes = [code_of(s) for s in run]
        passed = [c for c in codes if c != code and not no_position(c)]
        both = [UP in s and DN in s for s in run]
        # Both contacts closed while the code changed is a fault (a short, a
        # test clip): the controller's pre-set for the next trip comes at the
        # arrival code, after the last change, and lasts under a second.
        if (both[-1] and not passed) or any(
                both[x] and both[x - 1] and codes[x] != codes[x - 1]
                for x in range(1, len(run))):
            out["problems"].append("UP and DN both closed: the direction contacts "
                                   "contradict each other")
        if passed and not no_position(code):
            direction = "up" if code > passed[-1] else "down"
        elif not both[-1]:
            direction = "up" if UP in snap else "down" if DN in snap else None
    out.update({
        "code": code,
        "floor": floor_label(code, lift),
        "running": running,
        "direction": direction,
        "since": stamp(since),
        "since_at_least": least,
        "as_of": stamp(known),
        "as_of_age_s": round(max((now - known).total_seconds(), 0.0), 1),
        "for_s": round(max((known - since).total_seconds(), 0.0), 1),
        "live": live,
        "safety_closed": SAFETY in snap,
    })
    explain = crossed(lo, since_row) if least else []
    if running and not least:
        c0 = code_of(states[k - 1][2])
        out["trip_from"] = {"code": c0, "floor": floor_label(c0, lift)}
    shown_rows = [since_row]
    safety_open = SAFETY not in snap
    j, s_lo = None, 0
    if safety_open:
        j, s_row, s_least, s_lo = walk(lambda s: SAFETY not in s, where=False)
        out["safety_open_since"] = stamp(at(row_lines[s_row]))
        out["safety_since_at_least"] = s_least
        shown_rows.append(s_row)
        if s_least:
            explain += crossed(s_lo, s_row)
    stops = []
    for k2 in range(1, len(states)):
        if RUNNING in states[k2 - 1][2] and RUNNING not in states[k2][2]:
            m, by = k2, False
            if no_position(code_of(states[k2][2])):
                # Every contact open is power going, not a stop. Where the car
                # is comes with the next state that has a position - if it is
                # still standing then.
                m = next((x for x in range(k2 + 1, len(states))
                          if RUNNING in states[x][2]
                          or not no_position(code_of(states[x][2]))), None)
                if m is None or RUNNING in states[m][2]:
                    continue
                by = True
            # first seen after an unheard stretch: it happened then or earlier
            stretch = crossed(states[k2 - 1][0], states[m][0])
            stops.append((m, by or bool(stretch), stretch))
    out["stops"] = []
    for m, by, stretch in (stops[-nstops:] if nstops > 0 else []):
        c = code_of(states[m][2])
        out["stops"].append({"at": stamp(at(row_lines[states[m][0]])), "code": c,
                             "floor": floor_label(c, lift), "by": by})
        shown_rows.append(states[m][0])
        explain += stretch
    # The unheard stretches behind what is shown: those that make a time "at
    # least" or a stop "by", and any after the oldest row shown.
    oldest = min(shown_rows)
    why_shown = [any(g is e for e in explain) for r, g in marks]
    rest = [i for i, (r, g) in enumerate(marks) if r > oldest and not why_shown[i]]
    keep = [i for i in range(len(marks)) if why_shown[i]]     # always listed
    room = max(GAPS_SHOWN - len(keep), 0)                     # then the newest others
    keep = sorted(keep + (rest[max(len(rest) - room, 0):] if room else []))
    shown = [marks[i][1] for i in keep]
    if shown:
        out["gaps"] = []
        for g in shown:
            a = g[0] if g[0] is not None else 0
            out["gaps"].append({
                "from": stamp(at(a)), "to": stamp(at(g[1])),
                "secs": round((at(g[1]) - at(a)).total_seconds()),
                # began before anything heard in what was read: then or earlier
                "from_at_least": g[0] is None and header is None,
                "why": ", ".join(dict.fromkeys(g[2]))})
        if len(rest) + sum(why_shown) > len(shown):
            out["gaps_more"] = len(rest) + sum(why_shown) - len(shown)
    if out["floor"] is None and not (running and code in PASS_THROUGH):
        out["problems"].append("position code %d is one no landing has" % code)
    # Reading further back helps only while the start of what was read is all
    # that bounds an answer (no session start, no unheard stretch first).
    more = header is None and (lo < 0 or (safety_open and s_lo < 0)
                               or len(stops) < nstops)
    return out, more


def status(lift, procs=None, quick=False, now=None, tail_bytes=TAIL_BYTES, stops=5):
    """Everything known about one lift's position, as a plain dict.

    Paths are relative to the working directory, as in capture_status.
    """
    out = {"lift": str(lift), "verdict": None, "verdict_notes": [], "live": False,
           "problems": []}
    try:
        n = int(lift_id(str(lift)))
    except ValueError:
        out["problems"].append("unknown lift %r" % str(lift))
        return out
    out["lift"] = n
    path = "capture_lift_%d.log" % n
    now = now or cs._now()
    if not os.path.exists(path):
        out["verdict"] = "NO LOG"
        out["problems"].append("no %s" % path)
        return out

    if not quick:
        verdict, notes = cs.check(n, procs if procs is not None else {})
        out["verdict"] = verdict
        out["verdict_notes"] = [x for x in notes if x.startswith("!!")]
        if verdict not in HEALTHY:
            out["problems"].append("capture %s" % verdict)

    written = cs.written_ago(path, now)
    stops = max(0, min(stops, MAX_STOPS))
    nbytes = tail_bytes
    while True:
        lines, whole = read_tail(path, nbytes)
        pos, more = analyse(lines, n, now, written, stops, nbytes)
        if whole or not more or nbytes >= MAX_TAIL_BYTES:
            break
        nbytes = min(nbytes * 4, MAX_TAIL_BYTES)
    out["problems"] += pos.pop("problems")
    out.update(pos)
    return out


def dur(s):
    s = int(round(s))
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm%02ds" % (s // 60, s % 60)
    if s < 86400:
        return "%dh%02dm" % (s // 3600, s % 3600 // 60)
    return "%dd%02dh" % (s // 86400, s % 86400 // 3600)


def when(stamp_, now):
    """HH:MM:SS today, the full date otherwise (the log itself has none)."""
    return stamp_[11:] if stamp_[:10] == now.strftime("%Y-%m-%d") else stamp_


def render(r, now):
    head = "Lift %s" % r["lift"]
    lines = []
    if "code" not in r:
        lines.append("%-7s no position:  %s" % (head, "; ".join(r["problems"]) or "-"))
    else:
        where = "floor %-4s (code %d)" % (r["floor"] or "-", r["code"])
        least = r["since_at_least"]
        if r["running"]:
            what = "moving %s" % (r["direction"] or "(direction not shown)")
            if least:
                what += ", under way since at least %s" % when(r["since"], now)
            else:
                if r.get("trip_from"):
                    what += " from floor %s" % (r["trip_from"]["floor"] or "-")
                what += ", trip started %s" % when(r["since"], now)
        else:
            what = "parked since %s%s" % ("at least " if least else "", when(r["since"], now))
            if r["live"]:
                what += " (%s%s)" % (">= " if least else "", dur(r["for_s"]))
        if r["live"]:
            lines.append("%-7s %s   %s" % (head, where, what))
        else:
            lines.append("%-7s LAST KNOWN %s   %s - as of %s, %s ago" % (
                head, where, what, when(r["as_of"], now), dur(r["as_of_age_s"])))
        extra = []
        if r["verdict"]:
            extra.append("capture %s" % r["verdict"])
        if r.get("last_heard_age_s") is not None:
            extra.append("heard %s ago" % dur(r["last_heard_age_s"]))
        extra.append("safety closed" if r["safety_closed"] else "SAFETY OPEN since %s%s" % (
            "at least " if r.get("safety_since_at_least") else "",
            when(r["safety_open_since"], now)))
        lines.append("        " + " | ".join(extra))
        if r["stops"]:
            lines.append("        stops: " + " -> ".join(
                "%s %s%s" % (s["floor"] or "code %d" % s["code"], "by " if s["by"] else "",
                             when(s["at"], now))
                for s in r["stops"]))
        for g in r.get("gaps", []):
            lines.append("        unheard %s%s -> %s (%s%s): %s" % (
                "before " if g["from_at_least"] else "", when(g["from"], now),
                when(g["to"], now), ">= " if g["from_at_least"] else "", dur(g["secs"]),
                g["why"]))
        if r.get("gaps_more"):
            lines.append("        ... and %d other unheard stretch(es) not listed" % r["gaps_more"])
        for j in r.get("clock_jumps", []):
            lines.append("        PC clock set %s %s at %s: the board's own count is "
                         "used across it" % ("back" if j["set_by_s"] < 0 else "forward",
                                            dur(abs(j["set_by_s"])), when(j["at"], now)))
        for p in r["problems"]:
            if not p.startswith("capture "):
                lines.append("        !! " + p)
    for v in r["verdict_notes"]:
        lines.append("        " + v)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("lifts", nargs="*", help="lift numbers (default 1 2 3 5)")
    ap.add_argument("--stops", type=int, default=5,
                    help="recent stops to list (default 5, at most %d)" % MAX_STOPS)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--quick", action="store_true",
                    help="skip the process-table check (no capture verdict)")
    a = ap.parse_args(argv)
    os.chdir(HERE)                            # the logs sit next to this file
    lifts = a.lifts or [str(x) for x in cs.DEFAULT_LIFTS]
    procs = None if a.quick else cs.running()
    now = cs._now()
    results = [status(x, procs=procs, quick=a.quick, now=now, stops=a.stops)
               for x in lifts]
    if a.json:
        print(json.dumps({"now": stamp(now), "lifts": results}, indent=1))
    else:
        print("lift_now  %s%s\n" % (stamp(now),
                                    "  (quick: no capture verdict)" if a.quick else ""))
        for r in results:
            print(render(r, now))
            print()
    return 1 if any(r["problems"] for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
