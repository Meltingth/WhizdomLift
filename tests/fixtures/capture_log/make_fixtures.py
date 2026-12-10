#!/usr/bin/env python3
"""Sanitized, deterministic capture-log fixtures in the exact line format that
log_lift.py --listen --follow writes on the Gateway (CRLF line ends included).

NOTHING in these files is recorded data. Every line is generated from the
format: a made-up lift number (9 - no real lift has it), made-up ports
(COM97..COM99), a made-up date (2001-01-01) and made-up board clocks. Only the
SHAPES follow what the firmware, the logger and the lift controllers do - see
README.md - and every timing value here is an illustrative round number, not a
measurement:

  * the board restates its state after 60 s without a change (heartbeat) and
    announces "FW IODebug <ver> <date> LIFT=<n>" every 30 s, both on its own
    clock, which runs 0.78 % slow against the PC clock. Both timers start at
    millis() 0 when it boots and run whether or not anybody listens;
  * a position code changes make-before-break: the contacts the new code adds
    close one by one, then the ones it drops open, so codes that exist for
    2-4 ms appear between two real ones;
  * near the end of a trip the direction contacts are already set for the
    NEXT trip, a few seconds before RUNNING opens; on a parked car that
    contact opens again within seconds when no trip follows;
  * the lines the logger reads in one chunk carry one PC time stamp (its read
    times out after 0.5 s).

    python make_fixtures.py            (re)write the .log files beside this script
    python make_fixtures.py --check    exit 1 if a file on disk differs
    python make_fixtures.py --list     name, size, sha256 and story of each

Standard library only and no import from the rest of the repository, so the
Server side can run it on its own.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from datetime import datetime, timedelta

# --------------------------------------------------------------------- identity
LIFT = 9                     # the TEST board. Real boards are 1, 2, 3, 5 (4 reserved).
OTHER_LIFT = 8               # a second TEST board, for the wrong-board case
PORT, PORT_B, PORT_C = "COM99", "COM98", "COM97"
FW = "FW IODebug 1.2.2 2026-08-31"        # the firmware line as the boards send it
DAY = datetime(2001, 1, 1)                # rows carry no date; headers carry this one

# ------------------------------------------------------------------ board model
RATE_NUM, RATE_DEN = 9922, 10000          # board ms per PC ms (0.78 % slow)
HEARTBEAT_MS = 60_000                     # IODebug.ino HEARTBEAT_MS, board clock
IDENT_MS = 30_000                         # IODebug.ino IDENT_MS, board clock
BOOT_MS = 90                              # power-on to setup()'s identity line and first row
WRAP = 2 ** 32                            # millis() overflows after 49.7 days
FRESH_BOOT_MS = 120_000                   # log_lift.py: "a board that just booted"

# ----------------------------------------------------------------- logger model
EOL = "\r\n"                              # the logger writes in Windows text mode
READ_TIMEOUT_MS = 500                     # open_quiet(timeout=0.5): one read, one chunk
PROBE_LAG_MS = 250                        # a search probe sees a beacon within one read
SEARCH_EVERY_S = 3.1                      # time.sleep(3) between passes, plus listing ports
SEARCH_LOG_EVERY_S = 60                   # log_lift.SEARCH_LOG_EVERY_S
REOPEN_S = 3                              # time.sleep(3) after a lost link
BUSY_RETRY_S = 1.7                        # random.uniform(1.0, 2.5) between tries on a held port
ACCESS_DENIED = "PermissionError(13, 'Access is denied.', None, 5)"

POS = {24: 1, 25: 2, 26: 4, 27: 8, 28: 16, 29: 32}     # VS2..VS7 -> weight
RUNNING, SAFETY, D18, UP, DN = 16, 17, 18, 19, 20


def ms(n):
    return timedelta(milliseconds=n)


def sec(n):
    return timedelta(seconds=n)


def at(h, m, s=0, milli=0, day=0):
    return DAY + timedelta(days=day, hours=h, minutes=m, seconds=s, milliseconds=milli)


def hms(t):
    return t.strftime("%H:%M:%S")


def code_pins(code):
    return frozenset(p for p, w in POS.items() if code & w)


def mask_hex(pins):
    """52 inputs D2..D53, bit (pin - 2); a CLOSED contact reads 0."""
    m = (1 << 52) - 1
    for p in pins:
        m &= ~(1 << (p - 2))
    return "%013X" % m


def row_text(stamp, count, pins):
    """A data row as log_lift.py writes it (log_lift.py:963-965)."""
    closed = sorted(pins)
    return "%s.%03d  %10d  %s  %s" % (hms(stamp), stamp.microsecond // 1000, count,
                                      mask_hex(closed), ",".join("D%d" % p for p in closed) or "-")


class Board:
    """An IODebug board: a millisecond count, the pins, and its two timers
    (IODebug.ino lastBeat and lastIdent), which run whether or not anybody
    is listening."""

    def __init__(self, lift, ref, count_at_ref, pins, last_emit, next_ident):
        self.lift = lift
        self.ref, self.count0 = ref, count_at_ref
        self.pins = frozenset(pins)
        self.last_emit = last_emit        # PC instant of lastBeat: the last ST line, or the boot
        self.next_ident = next_ident      # PC instant the next FW line is due
        self.on = True

    def count(self, t):
        elapsed = (t - self.ref) // ms(1)
        return (self.count0 + elapsed * RATE_NUM // RATE_DEN) % WRAP

    def after(self, t, board_ms):
        """The first PC millisecond at which the count has advanced board_ms since t."""
        g = t + ms((board_ms * RATE_DEN + RATE_NUM - 1) // RATE_NUM)
        while (self.count(g) - self.count(t)) % WRAP < board_ms:
            g += ms(1)
        while (self.count(g - ms(1)) - self.count(t)) % WRAP >= board_ms:
            g -= ms(1)
        return g

    def due(self):
        """(instant, kind) of the next line the board sends unprompted. loop()
        tests the heartbeat before the identity, so the heartbeat wins a tie."""
        beat = self.after(self.last_emit, HEARTBEAT_MS)
        return (beat, "beat") if beat <= self.next_ident else (self.next_ident, "ident")


class Capture:
    """log_lift.py --listen --follow, reduced to what it writes into the log,
    and the boards around it."""

    def __init__(self):
        self.lines, self.times = [], []    # each line, and the PC instant it is in the file
        self.boards = []                   # every board in the story, on the port or not
        self.board = None                  # the board on the port this logger reads
        self.hearing = False               # the logger reads that port and writes what it reads
        self.port = None
        self.chunk = None                  # [stamp, newest member's instant, line indexes]
        self.drop_until = None             # rows read together with listen_check's FW line
        self.last_ms = self.last_wall = None
        self.changes = self.rejected = 0
        self.started = None
        self.search_logged = None          # (summary, instant) of the last search line
        self.corrupt = []                  # (from instant, how) for frames RS485 garbles
        self.reads = []                    # (instant, why): where the test reads mid-story
        self.tail = None                   # (instant, text) of a line still being written

    # -- lines the logger writes itself ---------------------------------------
    def _put(self, t, text):
        self.lines.append(text)
        self.times.append(t)
        self.chunk = None

    def mark(self, t, text):
        self.to(t)
        self._put(t, "--- %s %s ---" % (text, hms(t)))

    def session(self, t, port, search=False):
        """A logger process starts: owner line, blank line, header - and, with
        port "auto", the line that opens its search for the board."""
        self.to(t)
        self.port, self.started = port, t
        self.hearing = False
        self.drop_until = None
        self.last_ms = self.last_wall = None
        self.changes = self.rejected = 0
        self.search_logged = None
        self.corrupt = []
        self._put(t, "# lift: %d" % LIFT)
        self._put(t, "")
        self._put(t, "===== capture started %s  lift=%d  port=%s =====" % (
            t.strftime("%Y-%m-%d %H:%M:%S"), LIFT, port))
        if search:
            self._put(t, "--- searching for Lift %d by identity, transmitting nothing "
                         "(up to 35s per free port) %s ---" % (LIFT, hms(t)))

    def link_lost(self, t, error):
        """A read or an open failed: one line, and the board is not heard."""
        self.to(t)
        self.hearing = False
        self._put(t, "--- link lost %s: %s ---" % (hms(t), error))

    def busy(self, t):
        """Before the first arm the port is refused because another program
        holds it: one line on the way in, then quiet retries (up to 120 s)."""
        self.link_lost(t, "could not open port '%s': %s" % (self.port, ACCESS_DENIED))
        self._put(t, "--- %s is held by another program - waiting up to 120s for it %s ---" % (
            self.port, hms(t)))

    def rebound(self, t, port):
        self.mark(t, "rebound to %s (was %s)" % (port, self.port))
        self.port = port

    def stop(self, t, searching=False):
        """STOP_CAPTURE: the session's last line."""
        self.to(t)
        self.hearing = False
        when = t.strftime("%Y-%m-%d %H:%M:%S")
        if searching:
            self._put(t, "===== capture stopped %s, still searching, 0 changes =====" % when)
        else:
            self._put(t, "===== capture stopped %s, %d changes in %.1f min, %d rejected =====" % (
                when, self.changes, (t - self.started) / sec(60), self.rejected))

    def search(self, t, probes):
        """One pass of log_lift.reacquire() from t. probes: (port, what) in the
        order probed - a state such as "claimed", which a port answers at
        once, or a Board, which answers when it next announces itself (read
        within the 0.5 s timeout). The pass is written when it ends, if it
        found the lift, saw something new, or a minute has gone by.
        Returns (the instant it ended, the port that said LIFT=9 or None)."""
        seen, found = {}, None
        for port, what in probes:
            if isinstance(what, Board):
                self.to(t)
                t = what.next_ident + ms(PROBE_LAG_MS)
                seen[port] = str(what.lift)
                if what.lift == LIFT:
                    found = port
            else:
                seen[port] = what
        self.to(t)
        summary = " ".join("%s=%s" % kv for kv in sorted(seen.items())) or "no ports"
        last = self.search_logged
        if found or last is None or last[0] != summary or t - last[1] >= sec(SEARCH_LOG_EVERY_S):
            self._put(t, "--- searching for Lift %d: %s %s ---" % (LIFT, summary, hms(t)))
            self.search_logged = (summary, t)
        return t, found

    def searching(self, t, probes_at, stop_at=None):
        """Passes from t, one every SEARCH_EVERY_S, until one finds this lift.
        probes_at(t) says what each port is at the start of a pass. With
        stop_at, STOP_CAPTURE (looked for before each pass) ends the search
        at the first pass at or after it. Returns (instant, port or None)."""
        while True:
            if stop_at is not None and t >= stop_at:
                self.stop(t, searching=True)
                return t, None
            t, found = self.search(t, probes_at(t))
            if found:
                return t, found
            t += sec(SEARCH_EVERY_S)

    def read_at(self, t, why):
        """Ask the test to read the log as it stands at t as well."""
        self.reads.append((t, why))

    # -- lines that come from the board ---------------------------------------
    def _stamp(self, t):
        """The PC stamp of a line from the board that the logger handles at t.
        A line less than 0.5 s after the one before joins its read chunk and
        takes the chunk's stamp, plus 1 ms for every three lines already
        written from that chunk. A chunk is in the file once its newest line is."""
        ch = self.chunk
        if ch is None or t - ch[1] >= ms(READ_TIMEOUT_MS):
            self.chunk = ch = [t, t, []]
        elif t > ch[1]:
            ch[1] = t
            for i in ch[2]:
                self.times[i] = t
        return ch[0] + ms(len(ch[2]) // 3)

    def _chunk_put(self, t, text):
        self.lines.append(text)
        self.times.append(t)
        self.chunk[2].append(len(self.lines) - 1)

    def _ident(self, t):
        """The board on the port announces itself while the logger listens."""
        b = self.board
        if not self.hearing:
            return
        self._chunk_put(t, "--- %s LIFT=%d %s ---" % (FW, b.lift, hms(self._stamp(t))))
        if b.lift != LIFT:
            self._chunk_put(t, "--- wrong board on %s: it says Lift %d, this capture is Lift %d %s ---"
                            % (self.port, b.lift, LIFT, hms(self._stamp(t))))
            self.hearing = False
            self.chunk = None

    def _row(self, t):
        """The board on the port sends its state at t."""
        b = self.board
        if not self.hearing or (self.drop_until is not None and t < self.drop_until):
            return
        how = self.corrupt.pop(0)[1] if self.corrupt and self.corrupt[0][0] <= t else None
        if how == "short mask":            # log_lift.py:882 - counted, never written
            self.rejected += 1
            return
        count = b.count(t)
        stamp = self._stamp(t)
        if how == "bad count":             # int() at :930 raises; :1008 drops the link
            digits = "%d" % count
            self._chunk_put(t, "--- link lost %s: invalid literal for int() with base 10: '%s' ---"
                            % (hms(stamp), digits[:5] + "x" + digits[6:]))
            self.hearing = False
            self.chunk = None
            return
        if self.last_ms is not None:      # log_lift.py main(), the restart / wrap test
            wall_ms = (stamp - self.last_wall) / ms(1)
            if count < self.last_ms:
                if self.last_ms > WRAP - FRESH_BOOT_MS and count < FRESH_BOOT_MS:
                    self._chunk_put(t, "--- board clock wrapped, not a restart (49.7-day millis() "
                                       "overflow: %d -> %d) %s ---" % (self.last_ms, count, hms(stamp)))
                else:
                    self._chunk_put(t, "--- board restarted (clock went backwards: %d -> %d) %s ---"
                                    % (self.last_ms, count, hms(stamp)))
            elif (wall_ms > 2000 and count < FRESH_BOOT_MS
                  and (count - self.last_ms) < wall_ms * 0.5):
                self._chunk_put(t, "--- board restarted (board advanced %dms while %.0fms of real "
                                   "time passed: %d -> %d) %s ---" % (
                                       count - self.last_ms, wall_ms, self.last_ms, count, hms(stamp)))
        self.last_ms, self.last_wall = count, stamp
        self._chunk_put(t, row_text(self._stamp(t), count, b.pins))
        self.changes += 1

    def to(self, t):
        """Let every board's timers run up to PC instant t. Only the board on
        the port is written, and only while the logger listens."""
        while True:
            nxt = None
            for b in self.boards:
                if b.on:
                    w, kind = b.due()
                    if w <= t and (nxt is None or w < nxt[0]):
                        nxt = (w, kind, b)
            if nxt is None:
                return
            w, kind, b = nxt
            if kind == "beat":
                b.last_emit = w
                if b is self.board:
                    self._row(w)
            else:
                b.next_ident = b.after(w, IDENT_MS)
                if b is self.board:
                    self._ident(w)

    # -- the boards ------------------------------------------------------------
    def run(self, board):
        """A board that is powered and running, on this port or not."""
        if board not in self.boards:
            self.boards.append(board)
        return board

    def attach(self, board, t=None):
        """From t on, board is the one on this logger's port (cables, dongles)."""
        if t is not None:
            self.to(t)
        self.board = self.run(board)

    def power_off(self, t):
        self.to(t)
        self.board.on = False
        self.board = None

    def power_on(self, t, pins):
        """The board on the port boots at t: millis() starts at 0, and so do
        lastBeat and lastIdent. setup() sends its identity line and directly
        after it its first state, at about millis 89; the first heartbeat
        falls at millis 60000 and the identity at 30000, 60000, ..."""
        self.to(t)
        b = Board(LIFT, t, 0, pins, last_emit=t, next_ident=t)
        b.next_ident = b.after(t, IDENT_MS)
        self.attach(b)
        boot = t + ms(BOOT_MS)
        self.to(boot - ms(1))
        self._ident(boot)
        self._row(boot)                   # lastBeat stays 0

    def listen(self, opened):
        """The port opens at `opened`; listen_check() waits for the board's
        next identity line. The right lift: that line and "listening" are
        written and recording starts. Another lift: "wrong board" and nothing
        else (WrongBoard is raised before main() writes the line). Rows that
        arrive before it, or in the same read, are never written."""
        self.to(opened)
        b = self.board
        t = b.next_ident
        self.to(t - ms(1))
        b.next_ident = b.after(t, IDENT_MS)
        if b.lift != LIFT:
            self._put(t, "--- wrong board on %s: it says Lift %d, this capture is Lift %d %s ---" % (
                self.port, b.lift, LIFT, hms(t)))
            return t
        self._put(t, "--- %s LIFT=%d %s ---" % (FW, b.lift, hms(t)))
        self._put(t, "--- listening (one-way) %s ---" % hms(t))
        self.hearing = True
        self.drop_until = t + ms(READ_TIMEOUT_MS)
        return t

    def set(self, t, pins):
        """A contact changes at t: the board sends its new state at once."""
        b = self.board
        self.to(t - ms(1))
        b.pins = frozenset(pins)
        b.last_emit = t
        self._row(t)

    def pulse(self, t, pin, board_ms):
        """One contact flips at t for board_ms of the board's clock, and back."""
        b = self.board
        before = b.pins
        self.set(t, before ^ {pin})
        self.set(b.after(t, board_ms), before)

    def corrupt_next(self, t, how):
        """The first frame the logger reads at or after t arrives garbled:
        "short mask" (a digit lost) or "bad count" (a letter in the count)."""
        self.corrupt.append((t, how))

    def change_code(self, t, code):
        """Position code -> code the way the relays do it, make before break:
        the contacts the new code adds close one at a time, 2 ms apart, the
        higher pin first; then the ones it drops open - D24, D25, D27, D28
        and D29 together, D26 2 ms after them. Returns the last row's instant."""
        b = self.board
        old, new = b.pins & frozenset(POS), code_pins(code)
        last = t
        for pin in sorted(new - old, reverse=True):
            self.set(t, b.pins | {pin})
            last, t = t, t + ms(2)
        for group in ((old - new) - {26}, (old - new) & {26}):
            if group:
                self.set(t, b.pins - group)
                last, t = t, t + ms(2)
        return last

    def data(self):
        whole = (EOL.join(self.lines) + EOL).encode("ascii")
        return whole + (self.tail[1].encode("ascii") if self.tail else b"")


def parked_board(start, code, count_at_start, beat_in_s, ident_in_s, lift=LIFT, extra=()):
    """A board that has been running for a long time, the car parked at code;
    its next heartbeat is beat_in_s and its next identity ident_in_s away."""
    pins = code_pins(code) | {SAFETY} | frozenset(extra)
    b = Board(lift, start, count_at_start, pins, last_emit=start, next_ident=start + sec(ident_in_s))
    b.last_emit = start + sec(beat_in_s) - (b.after(start, HEARTBEAT_MS) - start)
    return b


# Seconds the car spends on each code after leaving a stop, then cruising.
# Illustrative round numbers, not a measurement.
DWELL = (4.0, 2.3, 2.0, 1.7, 1.5, 1.4, 1.3, 1.3, 1.3)
CRUISE = 1.3


def trip(c, t, codes, direction):
    """RUNNING closes at t, the car parked at codes[0] with this trip's
    direction contact already closed; the car runs through codes. At the last
    code the controller closes the OTHER direction contact 40 ms after it
    arrives (the next trip's direction - for a moment both are closed), opens
    this trip's 200 ms after it, and RUNNING opens 2.65 s after it.
    Returns (the instant this trip's contact opened, the instant RUNNING opened)."""
    this, nxt = (UP, DN) if direction == "up" else (DN, UP)
    run = {RUNNING, SAFETY, this}
    c.set(t, code_pins(codes[0]) | run)                 # RUNNING closes
    for i, code in enumerate(codes[1:]):
        t += sec(DWELL[i] if i < len(DWELL) else CRUISE)
        t = c.change_code(t, code)
    last = code_pins(codes[-1])
    c.set(t + ms(40), last | run | {nxt})               # both direction contacts
    c.set(t + ms(200), last | {RUNNING, SAFETY, nxt})   # this trip's one opens
    c.set(t + ms(2650), last | {SAFETY, nxt})           # RUNNING opens: stopped
    return t + ms(200), t + ms(2650)


# ------------------------------------------------------------------- the stories
def normal_idle():
    """Parked at code 2 for six minutes. A heartbeat row every 60 s of board
    time (60.47 s on the PC clock) and an identity line every 30 s; nothing
    else. One state throughout; the board is heard the whole time."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 2, 1_000_000_000, beat_in_s=45.972, ident_in_s=29))
    c.listen(at(12, 0, 0))
    c.to(at(12, 6, 0))
    return c


def normal_trip():
    """Code 2 up to code 12, a stop of 75 s, then down to code 1. Every code
    change leaves 2-4 ms codes that are not floors. Before each trip its
    direction contact closes 0.92 s ahead of RUNNING; at each arrival the
    other one closes and stays closed until 2.65 s later RUNNING opens; with
    no trip close behind, it opens again a few seconds into the stop. A
    reader must see single steps 2..12 and 12..1, two stops, and take the
    direction from the codes passed, not from the contacts. Read once more
    while arriving at 12: moving up, though the contacts already say DN."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 2, 1_000_000_000, beat_in_s=40, ident_in_s=14))
    c.listen(at(12, 0, 0))
    t = at(12, 1, 10)
    c.set(t, code_pins(2) | {SAFETY, UP})               # direction first
    opened, stop = trip(c, t + ms(920), list(range(2, 13)), "up")
    c.read_at(opened + sec(1), "arriving at code 12: RUNNING still closed, the contacts "
                               "already say DN, the codes passed say up")
    c.set(stop + ms(6400), code_pins(12) | {SAFETY})    # no trip soon: DN opens again
    t = stop + sec(75)                                  # one heartbeat while stopped
    c.set(t - ms(920), code_pins(12) | {SAFETY, DN})    # direction first
    opened, stop = trip(c, t, list(range(12, 0, -1)), "down")
    c.set(stop + ms(3100), code_pins(1) | {SAFETY})     # UP, set for no trip, opens again
    c.to(stop + sec(70))
    return c


def relay_bounce():
    """Parked at code 45. Contact noise: closures of 2 board ms on an
    unconnected input (D18), on a direction contact (UP) and on a position
    contact (D25 - code 47 for 2 ms), then a D25 closure of 200 ms; SAFETY
    opens for 677 ms, later for 241 ms and for 262 ms. The hold is 250 board
    ms per pin: of all these only the 677 ms and 262 ms SAFETY openings are
    states. The 200, 241 and 262 ms levels bracket the hold; they are there to
    pin it, not because such pulses are common."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 45, 2_000_000_000, beat_in_s=20, ident_in_s=10))
    c.listen(at(12, 0, 0))
    base = at(12, 0, 0)
    for s, milli, pin, held in sorted((
            (31, 400, D18, 2), (37, 120, D18, 2), (49, 730, UP, 2), (58, 15, D18, 2),
            (66, 480, 25, 2), (83, 905, D18, 2), (95, 250, D18, 2), (112, 340, 25, 200),
            (179, 300, SAFETY, 677), (210, 640, D18, 2), (224, 610, SAFETY, 241),
            (236, 80, D18, 2), (251, 512, D18, 2), (261, 70, SAFETY, 262))):
        c.pulse(base + sec(s) + ms(milli), pin, held)
    c.to(at(12, 5, 0))
    return c


def board_restart():
    """Parked at code 12; the board loses power at 12:03:10 and boots again
    at 12:08:20 with the car at code 10. The log is silent from its last line
    before the power cut (12:02:43) to the boot; then come the identity
    line, the restart marker and the first row. Four seconds later the
    supply drops once more and the board boots a second time: its first row
    is at count 89 again, so only the wall-clock rule notices ("board
    advanced 0ms while 4000ms of real time passed"). Where the car was during
    the silence is not known - the state after it is "at least since" the
    first row after the last boot, never "since 12:03". Read once more during
    the silence: code 12 is only the last known position."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 12, 1_500_000_000, beat_in_s=25, ident_in_s=12))
    c.listen(at(12, 0, 0))
    c.power_off(at(12, 3, 10))
    c.read_at(at(12, 5, 0), "during the silence: nothing heard since 12:02:43")
    c.power_on(at(12, 8, 20), code_pins(10) | {SAFETY})
    c.power_off(at(12, 8, 23, 900))
    c.power_on(at(12, 8, 24), code_pins(10) | {SAFETY})
    c.to(at(12, 11, 0))
    return c


def link_lost():
    """Two losses of the link while the board keeps running. First the dongle
    is pulled and comes back on another port (--follow: searching, written
    at once, on change and once a minute; rebound when the port's board says
    LIFT=9; identity confirmed; listening). Later the port stays listed but
    cannot be opened for half a minute (a line every 3 s). The car moved
    during the first loss: code 2 before, code 5 after. Nothing may be
    assumed across either. Read once more during each loss."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    b = parked_board(at(12, 0, 0), 2, 1_200_000_000, beat_in_s=33, ident_in_s=7)
    c.attach(b)
    c.listen(at(12, 0, 0))
    c.link_lost(at(12, 2, 0), "GetOverlappedResult failed (%s)" % ACCESS_DENIED)
    c.read_at(at(12, 2, 30), "during the first loss, while the logger searches")
    c.set(at(12, 2, 40), code_pins(5) | {SAFETY})       # the car moved; nobody listened
    back = at(12, 3, 30)                                 # the dongle shows up as COM98
    t, port = c.searching(at(12, 2, 0) + sec(SEARCH_EVERY_S),
                          lambda t: [(PORT_C, "claimed")] + ([(PORT_B, b)] if t >= back else []))
    c.rebound(t, port)
    c.listen(t)
    c.link_lost(at(12, 6, 0), "ClearCommError failed (%s)" % ACCESS_DENIED)
    for k in range(1, 11):
        c.link_lost(at(12, 6, 0) + sec(REOPEN_S * k),
                    "could not open port '%s': %s" % (PORT_B, ACCESS_DENIED))
    c.read_at(at(12, 6, 16), "during the second loss: the port cannot be opened")
    c.listen(at(12, 6, 33))
    c.to(at(12, 9, 0))
    return c


def identity_change():
    """The RS485 cables are swapped behind a live capture: from 12:02:05 the
    port carries TEST board 8, and board 9 sits on a spare dongle that shows
    up as COM98 at 12:02:40. Board 8's count is lower, so the logger first
    writes a restart marker and three rows that are NOT this lift's; at
    12:02:20 board 8 announces itself and the logger stops listening ("wrong
    board"), searches, and rebinds to the port whose board says LIFT=9.
    Board 9 kept running meanwhile: its identity lines keep their 30 s phase.
    Rows between the last LIFT=9 line and the wrong-board marker must not be
    taken as lift 9's. Read once more while board 8's rows are being written."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    own = parked_board(at(12, 0, 0), 2, 1_800_000_000, beat_in_s=50, ident_in_s=21)
    c.attach(own)
    c.listen(at(12, 0, 0))
    other = parked_board(at(12, 2, 5), 30, 700_000_000, beat_in_s=3, ident_in_s=15,
                         lift=OTHER_LIFT)
    c.attach(other, at(12, 2, 5))
    c.pulse(at(12, 2, 12, 250), D18, 2)
    c.read_at(at(12, 2, 16), "board 8's rows are in the log, its identity not yet")
    c.to(at(12, 2, 21))                                 # board 8 names itself at 12:02:20
    spare = at(12, 2, 40)
    t, port = c.searching(at(12, 2, 20) + sec(1),       # time.sleep(1) after a wrong board
                          lambda t: [(PORT_C, "claimed"), (PORT, other)]
                          + ([(PORT_B, own)] if t >= spare else []))
    c.rebound(t, port)
    c.attach(own)
    c.listen(t)
    c.to(at(12, 6, 0))
    return c


def clock_wrap():
    """The board's 32-bit millisecond count overflows at 12:02:31 (it does so
    every 49.7 days). The logger writes "board clock wrapped, not a restart"
    before the first row after it. The car never moved: one state, heard
    throughout, and no restart."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 23, WRAP - 150_000, beat_in_s=20, ident_in_s=9))
    c.listen(at(12, 0, 0))
    c.to(at(12, 6, 0))
    return c


def midnight_rollover():
    """A session that starts at 23:58:30 and runs past midnight, with a trip
    from code 2 to code 10 under way at 00:00:00. Rows carry a time of day and
    no date: the reader has to notice that the clock went from 23:59 to 00:00
    and that this is the next day, not 24 hours earlier."""
    c = Capture()
    c.session(at(23, 58, 30), PORT)
    c.attach(parked_board(at(23, 58, 30), 2, 3_000_000_000, beat_in_s=15, ident_in_s=6))
    c.listen(at(23, 58, 30))
    t = at(23, 59, 50)
    c.set(t, code_pins(2) | {SAFETY, UP})
    opened, stop = trip(c, t + ms(920), list(range(2, 11)), "up")
    c.set(stop + ms(11500), code_pins(10) | {SAFETY})   # DN, set for no trip, opens again
    c.to(stop + sec(150))
    return c


def no_position():
    """All six position contacts open at 12:02:00 (their common wire off, or
    the relay supply gone) and return at 12:05:30, while the status contacts
    keep working - SAFETY opens for 677 ms in between. Position code 0 is not
    a landing: for those 210 s the capture is alive and the position unknown.
    Read once more in the middle of it."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 12, 1_100_000_000, beat_in_s=30, ident_in_s=11))
    c.listen(at(12, 0, 0))
    c.set(at(12, 2, 0), code_pins(8) | {SAFETY})            # D26 opens first
    c.set(at(12, 2, 0, 3), {SAFETY})                        # then D27: code 0
    c.pulse(at(12, 3, 40, 100), SAFETY, 677)
    c.read_at(at(12, 4, 0), "code 0 for two minutes, the board heard throughout")
    c.set(at(12, 5, 30), code_pins(4) | {SAFETY})           # D26 back
    c.set(at(12, 5, 30, 2), code_pins(12) | {SAFETY})       # D27 back: code 12
    c.to(at(12, 8, 0))
    return c


def logger_restart():
    """The logger is stopped at 12:03:00 and a new one starts at 12:03:20 on
    another port; the board runs on. The file gets a stop record, a new
    owner line and header, and the new logger records only after it has seen
    the board's identity. No restart marker: the board never restarted."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    b = parked_board(at(12, 0, 0), 35, 2_500_000_000, beat_in_s=12, ident_in_s=18)
    c.attach(b)
    c.listen(at(12, 0, 0))
    c.pulse(at(12, 1, 30, 500), SAFETY, 677)
    c.stop(at(12, 3, 0))
    c.session(at(12, 3, 20), PORT_B)
    c.listen(at(12, 3, 20))
    c.to(at(12, 7, 0))
    return c


def search_at_start():
    """The watchdog starts the logger with port "auto" while the board's
    dongle is unplugged: the session opens with port=AUTO and "searching for
    Lift 9 by identity", then a search line at once and once a minute; the
    capture is stopped while still searching ("still searching, 0 changes").
    Started again at 12:02:00 with the dongle back in as COM98: the search
    hears LIFT=9 there and rebinds ("was AUTO"), but another logger's search
    is probing COM98 at that moment, so the first open is refused ("held by
    another program"); the logger tries again every 1-2.5 s, opens it once
    the probe lets go, and records after the next identity line. Read once
    more during each search."""
    c = Capture()
    b = c.run(parked_board(at(11, 50, 0), 3, 1_600_000_000, beat_in_s=17, ident_in_s=9))
    c.session(at(12, 0, 0), "AUTO", search=True)
    c.read_at(at(12, 0, 45), "the first session, searching")
    c.searching(at(12, 0, 0, 100), lambda t: [(PORT_C, "claimed")], stop_at=at(12, 1, 30))
    c.session(at(12, 2, 0), "AUTO", search=True)
    t, port = c.searching(at(12, 2, 0, 100), lambda t: [(PORT_C, "claimed"), (PORT_B, b)])
    c.rebound(t, port)
    c.started = t                                       # log_lift: started = after the search
    c.attach(b)
    c.busy(t)
    c.read_at(t + sec(12), "the port is held by another logger's probe")
    free = b.next_ident + ms(PROBE_LAG_MS)              # that probe hears LIFT=9 and lets go
    while t < free:
        t += sec(BUSY_RETRY_S)
    c.listen(t)
    c.to(at(12, 6, 0))
    return c


def malformed_frame():
    """DEFENSIVE INPUT: lines this logger never writes, for a reader to
    survive - a marker of a kind it does not know, a row with a 12-digit
    mask, one whose count is not a number, one with a 14-digit mask, and a
    last line still being written (no line end; it stops inside the pin
    list). The logger rejects a mask that is not 13 digits long before
    writing anything (log_lift.py:882), and a count that is not a number
    makes it drop the link (see corrupt_frame). None of these lines is a
    state; the good rows around them still are."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    b = parked_board(at(12, 0, 0), 6, 1_300_000_000, beat_in_s=10, ident_in_s=7)
    c.attach(b)
    c.listen(at(12, 0, 0))
    c.to(at(12, 1, 20))

    def good(t):                                        # the row the board's state makes at t
        return row_text(t, b.count(t), b.pins)

    c._put(at(12, 1, 21), "--- a marker this reader has never seen %s ---" % hms(at(12, 1, 21)))
    row = good(at(12, 1, 22))
    c._put(at(12, 1, 22), row[:32] + row[33:])          # a mask digit lost
    row = good(at(12, 1, 23))
    c._put(at(12, 1, 23), row[:19] + "x" + row[20:])    # a letter in the count
    row = good(at(12, 1, 24))
    c._put(at(12, 1, 24), row[:39] + "F" + row[39:])    # a 14th mask digit
    c.set(at(12, 3, 5), code_pins(7) | {SAFETY})
    beat = b.after(b.last_emit, HEARTBEAT_MS)           # the next heartbeat, being written
    c.to(beat - ms(1))
    c.tail = (beat, good(beat)[:-2])                    # cut inside the pin list
    return c


def corrupt_frame():
    """What the logger itself writes when RS485 garbles a frame. A heartbeat
    arrives with a mask digit lost: the logger drops it and counts it - no
    line; only the stop record's "1 rejected" (and two minutes between two
    heartbeat rows) shows it. Then SAFETY opens for 677 ms and that frame arrives with a
    letter in its count: int() fails, the logger writes "link lost ...:
    invalid literal for int() ...", closes the port, opens the same port again
    3 s later and records once the next identity line confirms the board.
    SAFETY closed again while the port was shut, so the log shows neither
    edge: across the lost stretch nothing is known. The capture is stopped at
    12:04:30. Read once more while the port is shut."""
    c = Capture()
    c.session(at(12, 0, 0), PORT)
    c.attach(parked_board(at(12, 0, 0), 6, 1_400_000_000, beat_in_s=10, ident_in_s=5))
    c.listen(at(12, 0, 0))
    c.corrupt_next(at(12, 1, 0), "short mask")          # the heartbeat at 12:01:10
    c.corrupt_next(at(12, 2, 20), "bad count")          # the SAFETY frame at 12:02:30
    c.pulse(at(12, 2, 30), SAFETY, 677)
    c.read_at(at(12, 2, 32), "the port is shut after the garbled count")
    c.listen(at(12, 2, 30) + sec(REOPEN_S))
    c.stop(at(12, 4, 30))
    return c


FIXTURES = (normal_idle, normal_trip, relay_bounce, board_restart, link_lost, identity_change,
            clock_wrap, midnight_rollover, no_position, logger_restart, search_at_start,
            malformed_frame, corrupt_frame)


class Fixture:
    """One story: its bytes and what the test needs to read it."""

    def __init__(self, name, c, story):
        self.name, self.story = name, story
        self.data = c.data()
        self.lines = list(zip(c.times, c.lines))         # (instant in the file, text)
        self.tail = c.tail
        self.written = max(c.times + ([c.tail[0]] if c.tail else []))
        self.clocks = [(b.lift, b.ref, b.count0) for b in c.boards]
        self.reads = list(c.reads)


def build():
    """name -> Fixture, in story order."""
    return {f.__name__: Fixture(f.__name__, f(), " ".join(f.__doc__.split())) for f in FIXTURES}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="compare with the files on disk")
    ap.add_argument("--list", action="store_true", help="list the fixtures and exit")
    a = ap.parse_args(argv)
    here = os.path.dirname(os.path.abspath(__file__))
    bad = 0
    for name, fx in build().items():
        path = os.path.join(here, name + ".log")
        digest = hashlib.sha256(fx.data).hexdigest()
        if a.list:
            print("%-18s %6d bytes  %4d lines  ends %s  sha256 %s\n    %s" % (
                name, len(fx.data), fx.data.count(b"\n"), fx.written.strftime("%Y-%m-%d %H:%M:%S"),
                digest, fx.story))
        elif a.check:
            same = os.path.exists(path) and open(path, "rb").read() == fx.data
            bad += not same
            print("%-4s %s" % ("ok" if same else "DIFF", name + ".log"))
        else:
            with open(path, "wb") as fh:
                fh.write(fx.data)
            print("wrote %s (%d bytes, sha256 %s)" % (name + ".log", len(fx.data), digest[:16]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
