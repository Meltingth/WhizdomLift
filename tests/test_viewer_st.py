"""viewer/st_age.py and the Viewer's /api/now - on synthetic logs and a fixed clock only.

No serial port, no real capture log, no network port: every case writes a fake
capture log into a temp folder, sets its mtime the way the line-buffered logger
leaves it, and fixes the sample time. Lift numbers are the real 1, 2, 3, 5 only
because the Viewer's slots are; the data is invented.

    python tests/test_viewer_st.py
"""
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWER = os.path.join(REPO, "viewer")
sys.path[0:0] = [VIEWER, REPO]
import st_age  # noqa: E402

TZ = timezone(timedelta(hours=7))          # the Gateway's zone (Thailand, no DST)
fails = 0


def ok(cond, name, detail=""):
    global fails
    fails += 0 if cond else 1
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name, "" if cond else "   " + str(detail)))


def L(y, mo, d, h, mi, s, ms=0):
    """A local (UTC+7) wall-clock time."""
    return datetime(y, mo, d, h, mi, s, ms * 1000)


def to_ms(local):
    return int(round(local.replace(tzinfo=TZ).astimezone(timezone.utc).timestamp() * 1000))


POS = {24: 1, 25: 2, 26: 4, 27: 8, 28: 16, 29: 32}


def mask_for(closed):
    m = (1 << 52) - 1
    for p in closed:
        m &= ~(1 << (p - 2))
    return "%013X" % m


def row(at, code=2, board_ms=123456, pins=(17,), mask=None, pin_text=None):
    closed = sorted({p for p, w in POS.items() if code & w} | set(pins))
    mk = mask if mask is not None else mask_for(closed)
    pt = pin_text if pin_text is not None else (",".join("D%d" % p for p in closed) or "-")
    return "%s  %10s  %s  %s" % (at.strftime("%H:%M:%S.") + "%03d" % (at.microsecond // 1000), board_ms, mk, pt)


def beacon(at, lift):
    return "--- FW IODebug 1.2.2 2026-08-31 LIFT=%s %s ---" % (lift, at.strftime("%H:%M:%S"))


def mark(text, at):
    return "--- %s %s ---" % (text, at.strftime("%H:%M:%S"))


def header(at, lift):
    return "===== capture started %s  lift=%s  port=COM7 =====" % (at.strftime("%Y-%m-%d %H:%M:%S"), lift)


def write(root, lift, lines, mtime, tail=""):
    path = os.path.join(root, "capture_lift_%d.log" % lift)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# lift: %d\n\n" % lift + "\n".join(lines) + "\n" + tail)
    ts = mtime.replace(tzinfo=TZ).timestamp()
    os.utime(path, (ts, ts))
    return path


def session(lift, start, rows_at, end, beacon_every=30, extra=()):
    """header + confirming beacon + listening, rows at the given times, beacons every 30 s up to end."""
    lines = [header(start, lift), beacon(start, lift), mark("listening (one-way)", start)]
    events = [(t, row(t)) for t in rows_at]
    t = start + timedelta(seconds=beacon_every)
    while t <= end:
        events.append((t, beacon(t, lift)))
        t += timedelta(seconds=beacon_every)
    events += list(extra)
    events.sort(key=lambda e: e[0])
    return lines + [e[1] for e in events]


def probe(root, lift, sample_local, tz=TZ):
    parsed = st_age.parse(os.path.join(root, "capture_lift_%d.log" % lift), lift, tz)
    return st_age.fields(parsed, to_ms(sample_local))


def tmp():
    return tempfile.mkdtemp(prefix="viewer_st_")


# --- the prompt's own example: 16:00:00.500 local = 09:00:00.500Z -----------------
root = tmp()
S0 = L(2026, 12, 21, 16, 0, 0, 500)
start = L(2026, 12, 21, 15, 0, 0)
write(root, 1, session(1, start, [L(2026, 12, 21, 15, 58, 30, 501)], S0), S0)
write(root, 2, session(2, start, [L(2026, 12, 21, 15, 58, 30, 500)], S0), S0)
write(root, 3, [header(start, 3), mark("listening (one-way)", start), row(L(2026, 12, 21, 15, 59, 0))], S0)
write(root, 5, session(5, start, [L(2026, 12, 21, 16, 0, 0, 500)], S0), S0)
f1, _ = probe(root, 1, S0)
f2, _ = probe(root, 2, S0)
f3, why3 = probe(root, 3, S0)
f5, _ = probe(root, 5, S0)
ok(f1 == {"last_valid_st_at": "2026-12-21T08:58:30.501Z", "last_valid_st_age_s": 89.999, "st_freshness": "VALID"},
   "example lift 1: 89.999 s -> VALID", f1)
ok(f2 == {"last_valid_st_at": "2026-12-21T08:58:30.500Z", "last_valid_st_age_s": 90.0, "st_freshness": "STALE"},
   "example lift 2: 90.000 s -> STALE (not rounded first)", f2)
ok(f3 == {"last_valid_st_at": None, "last_valid_st_age_s": None, "st_freshness": "UNKNOWN"} and "no proven ST row" in why3,
   "example lift 3: no beacon for the lift -> UNKNOWN, both null", (f3, why3))
ok(f5 == {"last_valid_st_at": "2026-12-21T09:00:00.500Z", "last_valid_st_age_s": 0.0, "st_freshness": "VALID"},
   "example lift 5: a row at the sample instant -> 0.000 VALID", f5)
ok(st_age.iso_utc(to_ms(S0)) == "2026-12-21T09:00:00.500Z", "iso_utc: UTC, milliseconds, Z")
ok(json.dumps(f3) == '{"last_valid_st_at": null, "last_valid_st_age_s": null, "st_freshness": "UNKNOWN"}',
   "UNKNOWN serialises as JSON null, never 0 or text", json.dumps(f3))

# --- 89.999 -> 90.000 with only beacons after the row ----------------------------
root = tmp()
r_at = L(2026, 12, 21, 10, 0, 0, 0)
end = L(2026, 12, 21, 10, 1, 29, 0)
write(root, 1, session(1, L(2026, 12, 21, 9, 0, 0), [r_at], end), end)
fa, _ = probe(root, 1, r_at + timedelta(milliseconds=89999))
fb, _ = probe(root, 1, r_at + timedelta(milliseconds=90000))
ok(fa["st_freshness"] == "VALID" and fa["last_valid_st_age_s"] == 89.999, "89.999 s with beacons only: VALID", fa)
ok(fb["st_freshness"] == "STALE" and fb["last_valid_st_age_s"] == 90.0 and fb["last_valid_st_at"] == fa["last_valid_st_at"],
   "90.000 s: STALE - three beacons since did not restart the age", fb)

# --- a new ST with the same value counts; re-reading does not -------------------
root = tmp()
rows = [L(2026, 12, 21, 10, 0, 0, 100), L(2026, 12, 21, 10, 1, 0, 100)]   # same code twice (heartbeat)
end = L(2026, 12, 21, 10, 1, 5)
write(root, 2, session(2, L(2026, 12, 21, 9, 0, 0), rows, end), end)
f, _ = probe(root, 2, end)
ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(rows[1])), "a repeated ST with the same value is a new receipt", f)
tr = st_age.Tracker(root, tz=TZ, background=False)
a, _ = tr.for_lift(2, to_ms(end))
b, _ = tr.for_lift(2, to_ms(end))
c, _ = st_age.Tracker(root, tz=TZ, background=False).for_lift(2, to_ms(end))      # a restarted Viewer
ok(a == b == c, "re-reading the same rows / a restarted Viewer gives the same time and age", (a, b, c))
d, _ = tr.for_lift(2, to_ms(end + timedelta(seconds=40)))
ok(d["last_valid_st_at"] == a["last_valid_st_at"] and abs(d["last_valid_st_age_s"] - a["last_valid_st_age_s"] - 40) < 1e-9,
   "a later request only ages the same row", (a, d))

# --- the Tracker re-reads only what was appended, when that is safe --------------------
root = tmp()
st0 = L(2026, 12, 21, 9, 0, 0)
lines = session(1, st0, [L(2026, 12, 21, 9, 0, 10)], L(2026, 12, 21, 9, 0, 30))
path = write(root, 1, lines, L(2026, 12, 21, 9, 0, 31))
tr = st_age.Tracker(root, tz=TZ, background=False)
first, _ = tr.for_lift(1, to_ms(L(2026, 12, 21, 9, 0, 35)))
n0 = tr.full_reads


def append(text, mtime):
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(text + "\n")
    ts = mtime.replace(tzinfo=TZ).timestamp()
    os.utime(path, (ts, ts))


append(beacon(L(2026, 12, 21, 9, 1, 0), 1), L(2026, 12, 21, 9, 1, 1))
append("--- link lost 09:01:03: device reports readiness to read but returned no data ---", L(2026, 12, 21, 9, 1, 4))
f, _ = tr.for_lift(1, to_ms(L(2026, 12, 21, 9, 1, 10)))
ok(tr.full_reads == n0 and f["last_valid_st_at"] == first["last_valid_st_at"],
   "appended beacons / link lost: only the appended lines are read, the earlier row stands", (tr.full_reads, n0, f))
append(beacon(L(2026, 12, 21, 9, 1, 20), 1), L(2026, 12, 21, 9, 1, 20))
append(row(L(2026, 12, 21, 9, 1, 21, 250)), L(2026, 12, 21, 9, 1, 22))
f, _ = tr.for_lift(1, to_ms(L(2026, 12, 21, 9, 1, 30)))
ok(tr.full_reads == n0 and f["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 9, 1, 21, 250))),
   "an appended row (after a beacon for the lift): read incrementally, the new row counts", (tr.full_reads, f))
append(beacon(L(2026, 12, 21, 9, 1, 40), 2), L(2026, 12, 21, 9, 1, 41))
f, why = tr.for_lift(1, to_ms(L(2026, 12, 21, 9, 1, 45)))
ok(tr.full_reads == n0 and f["last_valid_st_at"] == first["last_valid_st_at"] and f["st_freshness"] == "STALE",
   "an appended beacon for another lift: the row since the last beacon for this lift is dropped; the last confirmed row stands", (f, why))
with open(path, "r+b") as fh:                       # same size, same mtime, an old byte changed
    fh.seek(40)
    ch = fh.read(1)
    fh.seek(40)
    fh.write(b"X" if ch != b"X" else b"Y")
ts = L(2026, 12, 21, 9, 1, 41).replace(tzinfo=TZ).timestamp()
os.utime(path, (ts, ts))
tr.for_lift(1, to_ms(L(2026, 12, 21, 9, 1, 50)))
ok(tr.full_reads == n0 + 1, "a log under 4 KB rewritten with the same size and mtime: noticed and read again from the start", tr.full_reads - n0)
with open(path, "r+b") as fh:
    fh.seek(-30, 2)
    fh.write(b"Z")
os.utime(path, (ts, ts))
tr.for_lift(1, to_ms(L(2026, 12, 21, 9, 1, 50)))
ok(tr.full_reads == n0 + 2, "a change within the last 4 KB with the same size and mtime is noticed and read again", tr.full_reads - n0)

# --- malformed and half-written rows ------------------------------------------------
root = tmp()
good = L(2026, 12, 21, 10, 0, 0, 0)
end = L(2026, 12, 21, 10, 0, 50)
bad_at = L(2026, 12, 21, 10, 0, 40, 0)
for name, line in (("mask of 12 digits", row(bad_at, mask="FFFFFFFFFFFF")),
                   ("mask not hex", row(bad_at, mask="FFFFFFFFFFFFG")),
                   ("board_ms over uint32", row(bad_at, board_ms=4294967296)),
                   ("pins that disagree with the mask", row(bad_at, pin_text="D17")),
                   ("a 'ST ' prefix (raw board line)", "ST 123456 " + mask_for([17, 25])),
                   ("a beacon-looking line without ---", "FW IODebug 1.2.2 2026-08-31 LIFT=1"),
                   ("an hour of 24", "24" + row(bad_at)[2:])):
    lines = session(1, L(2026, 12, 21, 9, 0, 0), [good], end, extra=[(bad_at, line)])
    write(root, 1, lines, end)
    f, _ = probe(root, 1, end)
    ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(good)), "ignored: " + name, f)
ok(st_age.row_of(row(good, board_ms=4294967295)) is not None, "board_ms 4294967295 (uint32 max) is valid")
lines = session(1, L(2026, 12, 21, 9, 0, 0), [good], end)
write(root, 1, lines, end, tail=row(L(2026, 12, 21, 10, 0, 50, 900)))       # no newline yet
f, _ = probe(root, 1, end + timedelta(seconds=1))
ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(good)), "a row still being written (no newline) is not counted", f)
open(os.path.join(root, "capture_lift_2.log"), "w").close()
f, why = probe(root, 2, end)
ok(f["st_freshness"] == "UNKNOWN", "an empty log: UNKNOWN", (f, why))
f, why = probe(root, 3, end)
ok(f["st_freshness"] == "UNKNOWN" and "no capture log" in why, "no log file: UNKNOWN", (f, why))

# --- time going back, rows from the future ---------------------------------------
root = tmp()
start = L(2026, 12, 21, 9, 0, 0)
r1 = L(2026, 12, 21, 10, 0, 0)
lines = session(1, start, [r1], L(2026, 12, 21, 10, 0, 20))
lines += [beacon(L(2026, 12, 21, 9, 58, 0), 1)]                    # PC clock set back 2 minutes
write(root, 1, lines, L(2026, 12, 21, 9, 58, 1))
f, why = probe(root, 1, L(2026, 12, 21, 9, 58, 30))
ok(f["st_freshness"] == "UNKNOWN" and "at or before the sample" in why,
   "PC clock set back after the row: the row is later than the new clock's sample -> UNKNOWN, never a negative age", (f, why))
lines.append(row(L(2026, 12, 21, 9, 58, 40)))                       # a row after the step: provable again
write(root, 1, lines, L(2026, 12, 21, 9, 58, 41))
f, _ = probe(root, 1, L(2026, 12, 21, 9, 58, 50))
ok(f["st_freshness"] == "VALID" and f["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 9, 58, 40))),
   "a row after the step is dated again", f)
root = tmp()
rows = [L(2026, 12, 21, 10, 0, 0), L(2026, 12, 21, 10, 0, 30, 250)]
write(root, 1, session(1, start, rows, rows[1]), rows[1])
f, _ = probe(root, 1, L(2026, 12, 21, 10, 0, 30, 0))                # sample taken before the newest row was read
ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(rows[0])) and f["last_valid_st_age_s"] >= 0,
   "a row written after the sample instant is not used (no time from the future)", f)
f, why = probe(root, 1, L(2026, 12, 21, 9, 59, 0))
ok(f["st_freshness"] == "UNKNOWN", "every row after the sample instant: UNKNOWN, no negative age", (f, why))
root = tmp()
write(root, 1, session(1, start, [r1], L(2026, 12, 21, 10, 0, 20)), L(2026, 12, 21, 13, 0, 0))   # touched later
f, why = probe(root, 1, L(2026, 12, 21, 13, 0, 5))
ok(f["st_freshness"] == "UNKNOWN" and "modification time" in why, "file changed by something else (mtime far after the last line): UNKNOWN", (f, why))

# --- across midnight, and long gaps -----------------------------------------------
root = tmp()
r_night = L(2026, 12, 21, 23, 59, 50, 125)
end = L(2026, 12, 22, 0, 0, 40)
write(root, 5, session(5, L(2026, 12, 21, 23, 0, 0), [r_night], end), end)
f, _ = probe(root, 5, L(2026, 12, 22, 0, 0, 41))
ok(f["last_valid_st_at"] == "2026-12-21T16:59:50.125Z" and abs(f["last_valid_st_age_s"] - 50.875) < 1e-9,
   "a row before midnight, beacons after it: dated the day before", f)
root = tmp()
r_m = L(2026, 12, 22, 0, 0, 5)
write(root, 5, session(5, L(2026, 12, 21, 23, 59, 0), [r_m], L(2026, 12, 22, 0, 0, 30)), L(2026, 12, 22, 0, 0, 31))
f, _ = probe(root, 5, L(2026, 12, 22, 0, 0, 40))
ok(f["last_valid_st_at"] == "2026-12-21T17:00:05.000Z", "a session that began before midnight: the row after it is today's", f)
root = tmp()
lines = [header(L(2026, 12, 20, 9, 0, 0), 1), beacon(L(2026, 12, 20, 9, 0, 0), 1), row(L(2026, 12, 20, 9, 0, 5)),
         beacon(L(2026, 12, 21, 8, 0, 0), 1)]                         # 23 h with no line at all
write(root, 1, lines, L(2026, 12, 21, 8, 0, 1))
f, why = probe(root, 1, L(2026, 12, 21, 8, 0, 10))
ok(f["st_freshness"] == "UNKNOWN" and "modification time" in why,
   "23 h with no line (indistinguishable from a 1 h clock step back): UNKNOWN", (f, why))

# --- sessions, restarts and identity ------------------------------------------------
root = tmp()
old = session(3, L(2026, 12, 21, 8, 0, 0), [L(2026, 12, 21, 8, 30, 0)], L(2026, 12, 21, 8, 31, 0))
new_start = L(2026, 12, 21, 9, 0, 0)
write(root, 3, old + ["===== capture stopped 2026-12-21 08:31:05, 1 changes in 31.1 min, 0 rejected =====",
                      header(new_start, 3), mark("searching for Lift 3 by identity, transmitting nothing (up to 35s per free port)", new_start)],
      new_start + timedelta(seconds=1))
f, why = probe(root, 3, new_start + timedelta(seconds=10))
ok(f["st_freshness"] == "UNKNOWN" and "no proven ST row in the current session" in why,
   "a new session with no row yet: rows of the old session do not count", (f, why))
root = tmp()
write(root, 3, [header(L(2026, 12, 21, 9, 0, 0), 2), beacon(L(2026, 12, 21, 9, 0, 0), 3), row(L(2026, 12, 21, 9, 0, 5))],
      L(2026, 12, 21, 9, 0, 6))
f, why = probe(root, 3, L(2026, 12, 21, 9, 0, 10))
ok(f["st_freshness"] == "UNKNOWN" and "lift=2" in why, "a session header for another lift: UNKNOWN", (f, why))
root = tmp()
st0 = L(2026, 12, 21, 9, 0, 0)
lines = session(1, st0, [L(2026, 12, 21, 9, 0, 10)], L(2026, 12, 21, 9, 0, 20))
lines += [mark("board restarted (clock went backwards: 1678023 -> 89)", L(2026, 12, 21, 9, 0, 25)),
          row(L(2026, 12, 21, 9, 0, 26), board_ms=89)]
write(root, 1, lines, L(2026, 12, 21, 9, 0, 27))
f, _ = probe(root, 1, L(2026, 12, 21, 9, 0, 30))
ok(f["st_freshness"] == "VALID" and f["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 9, 0, 26))),
   "a board restart in the session: the row after it still counts", f)
lines = session(1, st0, [L(2026, 12, 21, 9, 0, 10)], L(2026, 12, 21, 9, 0, 20))
lines += ["--- link lost 09:00:22: device reports readiness to read but returned no data ---",
          row(L(2026, 12, 21, 9, 0, 40))]
write(root, 1, lines, L(2026, 12, 21, 9, 0, 41))
f, why = probe(root, 1, L(2026, 12, 21, 9, 0, 45))
ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 9, 0, 10))),
   "a row after a lost link without a new beacon is not taken: the last proven row stays the newest", (f, why))
lines = lines[:-1] + [beacon(L(2026, 12, 21, 9, 0, 38), 1), mark("listening (one-way)", L(2026, 12, 21, 9, 0, 38)),
                      row(L(2026, 12, 21, 9, 0, 40))]
write(root, 1, lines, L(2026, 12, 21, 9, 0, 41))
f, _ = probe(root, 1, L(2026, 12, 21, 9, 0, 45))
ok(f["st_freshness"] == "VALID", "... and VALID once the reconnect is confirmed by a beacon", f)
lines = session(1, st0, [L(2026, 12, 21, 9, 0, 10)], L(2026, 12, 21, 9, 0, 20))
lines += [mark("rebound to COM9 (was COM7)", L(2026, 12, 21, 9, 0, 21)), row(L(2026, 12, 21, 9, 0, 22))]
write(root, 1, lines, L(2026, 12, 21, 9, 0, 23))
f, why = probe(root, 1, L(2026, 12, 21, 9, 0, 25))
ok(f["last_valid_st_at"] == st_age.iso_utc(to_ms(L(2026, 12, 21, 9, 0, 10))),
   "a row after a rebind without a beacon is not taken", (f, why))
lines = session(1, st0, [L(2026, 12, 21, 9, 0, 10)], L(2026, 12, 21, 9, 0, 20))
lines += [beacon(L(2026, 12, 21, 9, 0, 25), 2),
          mark("wrong board on COM7: it says Lift 2, this capture is Lift 1", L(2026, 12, 21, 9, 0, 25))]
write(root, 1, lines, L(2026, 12, 21, 9, 0, 26))
f, why = probe(root, 1, L(2026, 12, 21, 9, 0, 30))
ok(f["st_freshness"] == "UNKNOWN", "another lift's beacon after the row: that row is dropped -> UNKNOWN", (f, why))

lines = [header(st0, 1), beacon(st0, 1), mark("listening (one-way)", st0), beacon(L(2026, 12, 21, 9, 0, 30), 3),
         row(L(2026, 12, 21, 9, 0, 31))]
write(root, 1, lines, L(2026, 12, 21, 9, 0, 32))
f, why = probe(root, 1, L(2026, 12, 21, 9, 0, 40))
ok(f["st_freshness"] == "UNKNOWN", "the nearest beacon before the row is another lift's: UNKNOWN", (f, why))

# --- lifts are separate ----------------------------------------------------------------
root = tmp()
end = L(2026, 12, 21, 10, 0, 0)
write(root, 1, session(1, L(2026, 12, 21, 9, 0, 0), [L(2026, 12, 21, 9, 59, 50)], end), end)
write(root, 2, session(2, L(2026, 12, 21, 9, 0, 0), [L(2026, 12, 21, 9, 50, 0)], end), end)
write(root, 5, [header(L(2026, 12, 21, 9, 0, 0), 5), "garbage"], end)
tr = st_age.Tracker(root, tz=TZ, background=False)
got = {n: tr.for_lift(n, to_ms(end))[0]["st_freshness"] for n in (1, 2, 3, 5)}
ok(got == {1: "VALID", 2: "STALE", 3: "UNKNOWN", 5: "UNKNOWN"}, "each lift is judged on its own log only", got)
lines = session(2, L(2026, 12, 21, 9, 0, 0), [L(2026, 12, 21, 9, 59, 55)], end)
write(root, 2, lines, end)
got2 = {n: tr.for_lift(n, to_ms(end))[0]["st_freshness"] for n in (1, 2, 3, 5)}
ok(got2 == {1: "VALID", 2: "VALID", 3: "UNKNOWN", 5: "UNKNOWN"}, "a change to one log moves only that lift", got2)

# --- the Viewer: /api/now as before plus the new fields ------------------------------
root = tmp()
end = L(2026, 12, 21, 16, 0, 0, 0)
for n, at in ((1, L(2026, 12, 21, 15, 58, 30, 501)), (2, L(2026, 12, 21, 15, 58, 30, 500)), (5, L(2026, 12, 21, 16, 0, 0, 0))):
    write(root, n, session(n, L(2026, 12, 21, 15, 0, 0), [at], end), end)
write(root, 3, [header(L(2026, 12, 21, 15, 0, 0), 3), row(L(2026, 12, 21, 15, 59, 0))], end)
os.environ["LIFT_VIEW_ROOT"] = root
os.environ["LIFT_VIEW_CODE"] = REPO
here = os.getcwd()
lv = importlib.import_module("lift_view")
lv._st = st_age.Tracker(root, lifts=lv.LIFTS, tz=TZ, background=False)
lv.clock_ms = lambda: to_ms(L(2026, 12, 21, 16, 0, 0, 500))
snap = lv.snapshot()
ok(snap["now"] == "2026-12-21 16:00:00" and snap["st_sampled_at"] == "2026-12-21T09:00:00.500Z",
   "now (local, to the second) and st_sampled_at (UTC) are the same instant", (snap["now"], snap["st_sampled_at"]))
ok(list(snap)[:2] == ["now", "st_sampled_at"] and {"took_s", "read", "lifts"} <= set(snap),
   "top level keeps now, took_s, read, lifts", list(snap))
ok([type(x["lift"]) for x in snap["lifts"]] == [int] * 4 and [x["lift"] for x in snap["lifts"]] == [1, 2, 3, 5],
   "lift is a JSON number, slots 1, 2, 3, 5 in that order (no 4)", [repr(x["lift"]) for x in snap["lifts"]])
raw_body = json.dumps(snap).encode("utf-8")
ok(b'"lift": 1,' in raw_body and b'"lift": "' not in raw_body, "in the raw JSON bytes too: \"lift\": 1, never a string")
by = {x["lift"]: x for x in snap["lifts"]}
ok([by[k]["st_freshness"] for k in (1, 2, 3, 5)] == ["VALID", "STALE", "UNKNOWN", "VALID"],
   "per lift: 89.999 VALID, 90.000 STALE, unproven UNKNOWN, fresh VALID",
   [(k, by[k]["last_valid_st_age_s"], by[k]["st_freshness"]) for k in (1, 2, 3, 5)])
ok(by[1]["last_valid_st_age_s"] == 89.999 and by[2]["last_valid_st_age_s"] == 90.0 and by[5]["last_valid_st_age_s"] == 0.5,
   "ages are whole milliseconds of the one sample instant", [by[k]["last_valid_st_age_s"] for k in (1, 2, 5)])
ok(by[3]["last_valid_st_at"] is None and by[3]["last_valid_st_age_s"] is None, "UNKNOWN: both null")
ok(all({"last_valid_st_at", "last_valid_st_age_s", "st_freshness"} <= set(x) for x in snap["lifts"]),
   "every lift carries the three new fields")
ok(not any("st_unknown_reason" in x for x in snap["lifts"]), "no other new field in the JSON")


def from_iso(s):
    return int(round(datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp() * 1000))


ticks = iter(range(to_ms(L(2026, 12, 21, 16, 0, 0, 500)), 10 ** 15, 7))    # a clock that moves on every read
lv.clock_ms = lambda: next(ticks)
lv._per_lift.clear()
snap2 = lv.snapshot()
ok(all(x["last_valid_st_age_s"] is None or
       from_iso(snap2["st_sampled_at"]) - from_iso(x["last_valid_st_at"]) == round(x["last_valid_st_age_s"] * 1000)
       for x in snap2["lifts"]),
   "every age is st_sampled_at minus last_valid_st_at: the clock is read once per report",
   [(snap2["st_sampled_at"], x["last_valid_st_at"], x["last_valid_st_age_s"]) for x in snap2["lifts"]])
lv.clock_ms = lambda: to_ms(L(2026, 12, 21, 16, 0, 0, 500))
# the cached body is returned whole
lv._cache["t"] = None
body1 = lv.current()
lv.clock_ms = lambda: to_ms(L(2026, 12, 21, 16, 0, 1, 700))
body2 = lv.current()
ok(body1 == body2, "within EVERY_S the cached body is served unchanged (same st_sampled_at and ages)")
lv._cache["t"] = None
body3 = json.loads(lv.current())
ok(body3["st_sampled_at"] == "2026-12-21T09:00:01.700Z" and body3["now"] == "2026-12-21 16:00:01",
   "after the cache expires: a new instant for the whole report", (body3["now"], body3["st_sampled_at"]))
b3 = {x["lift"]: x for x in body3["lifts"]}
ok(b3[1]["st_freshness"] == "STALE" and b3[1]["last_valid_st_at"] == by[1]["last_valid_st_at"],
   "the same row 1.2 s later: STALE, same receive time")


class FakeSock:
    def __init__(self, req):
        self.rfile, self.out = io.BytesIO(req), io.BytesIO()

    def makefile(self, mode, *a, **k):
        return self.rfile if "r" in mode else self.out

    def sendall(self, b):
        self.out.write(b)


fs = FakeSock(b"GET /api/now HTTP/1.1\r\nHost: x\r\n\r\n")
lv.Handler(fs, ("127.0.0.1", 0), None)
raw = fs.out.getvalue()
head, _, payload = raw.partition(b"\r\n\r\n")
ok(head.startswith(b"HTTP/1.0 200") and b"application/json" in head and json.loads(payload)["lifts"],
   "GET /api/now through the real handler (no socket): 200, JSON", head[:60])

# the response the old Viewer gave is still there, value for value
base_src = None
try:
    base_src = subprocess.run(["git", "-C", REPO, "show", "b7c9b01:viewer/lift_view.py"], capture_output=True,
                              encoding="utf-8", check=True).stdout
except Exception as e:
    print("baseline not readable from git: %r" % e)
ok(bool(base_src), "the baseline Viewer (b7c9b01) is available for the old/new comparison - a skipped comparison is a failure")
if base_src:
    base_src = base_src.replace('ROOT = "D:/WhizdomLift"', 'ROOT = %r' % root)
    base_src = base_src.replace('sys.path.insert(0, ROOT)', 'sys.path.insert(0, %r)' % REPO)
    base = {"__name__": "lift_view_baseline", "__file__": os.path.join(VIEWER, "lift_view.py")}
    exec(compile(base_src, "lift_view_baseline", "exec"), base)

    class FixedDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 21, 16, 0, 0, 500000)

    base["datetime"] = FixedDT
    unfiltered = base["snapshot"]()
    lv._per_lift.clear()
    lv.clock_ms = lambda: to_ms(L(2026, 12, 21, 16, 0, 0, 500))
    new = lv.snapshot()
    # Lift 3 has no identity beacon. Check the unsafe legacy difference
    # explicitly, then require full compatibility with that one row removed.
    before = unfiltered["lifts"][2]
    after = new["lifts"][2]
    ok(before["lift"] == after["lift"] == 3 and before.get("code") is not None
       and not after.get("live") and not after.get("stops") and after.get("code") is None
       and after.get("direction") is None and after.get("floor") is None,
       "a row without identity no longer supplies the legacy position")
    write(root, 3, [header(L(2026, 12, 21, 15, 0, 0), 3)], end)
    base["_per_lift"].clear()
    old = base["snapshot"]()
    new_keys = {"last_valid_st_at", "last_valid_st_age_s", "st_freshness"}
    same_top = {k: old[k] for k in old if k != "took_s"} == {k: new[k] for k in old if k not in ("took_s", "lifts")} | {"lifts": [
        {k: v for k, v in x.items() if k not in new_keys} for x in new["lifts"]]}
    ok(same_top, "old fields: baseline values for the same proven inputs and clock",
       [k for k in old if k not in ("took_s", "lifts") and old[k] != new.get(k)])
    ok(set(new) - set(old) == {"st_sampled_at"} and all(set(n_) - set(o_) == new_keys for o_, n_ in zip(old["lifts"], new["lifts"])),
       "only st_sampled_at and the three per-lift fields are added")
os.chdir(here)

# board.html is untouched, and only reads fields that are still there
board = open(os.path.join(VIEWER, "board.html"), encoding="utf-8").read()
import hashlib  # noqa: E402
REAL_BOARD = "e723d61cc95136b9b7e9df14cd13f453bbe1768c7071163ea6371d6cd3381abd"   # bytes served by the live Viewer (CRLF)
ok(hashlib.sha256(open(os.path.join(VIEWER, "board.html"), "rb").read()).hexdigest() == REAL_BOARD,
   "board.html on disk is byte-for-byte the page the running Viewer serves")
try:
    blob = subprocess.run(["git", "-C", REPO, "show", "HEAD:viewer/board.html"], capture_output=True, check=True).stdout
    ok(hashlib.sha256(blob).hexdigest() == REAL_BOARD, "board.html as stored in Git (HEAD blob) has the same bytes - a fresh checkout matches",
       hashlib.sha256(blob).hexdigest())
except Exception as e:
    ok(False, "board.html blob readable from Git", e)
ok(not any(k in board for k in ("last_valid_st", "st_freshness", "st_sampled_at")) and "/api/now" in board, "the page ignores the new fields; the HUD reads them from the same endpoint")

print()
print("%s, %d failure(s)" % ("PASS" if not fails else "FAIL", fails))
sys.exit(1 if fails else 0)
