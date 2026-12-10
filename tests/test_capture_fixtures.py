"""The sanitized capture-log fixtures in tests/fixtures/capture_log.

Checks that every fixture
  * is still byte for byte what its generator makes (make_fixtures.py), that
    the generator is deterministic (a second run in its own process) and that
    the folder holds nothing else;
  * carries no real identity: only TEST lifts 8/9, ports COM97-COM99, the
    dates 2001-01-01/02, plain ASCII - and no address, path, user, host,
    device id, key or e-mail anywhere in the folder or in the handoff document
    that ships with it; the generator imports only the standard library and
    writes only from main(); every row lies on a board clock it declares;
  * consists of the line kinds log_lift.py writes - checked against the
    format strings in log_lift.py itself - in the order it writes them, with
    every row re-rendered from its fields the way log_lift.py renders it, and
    every stop record agreeing with its session (the deliberately malformed
    lines of malformed_frame are recognised by shape);
  * is read by today's decoder (lift_now.py, lift_decode.debounce_pins) the way
    expected/<name>.json records - at the end and at each earlier read instant
    the story names - and, independently of those files, the way the story of
    each fixture says it must be read.
Known limits of today's decoder are reported as "info" lines: they do not fail
the run, and they say "fixed" on the day the decoder stops having them.

    python tests/test_capture_fixtures.py                    run the checks
    python tests/test_capture_fixtures.py --write-expected   after a deliberate change

Works in a temporary directory, removed at the end. Opens no serial port and
never touches a real capture log. FIXTURE_DENYLIST=<file> adds an untracked
local word list (one word per line) to the identity scan.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from bisect import bisect_left
from datetime import datetime, timedelta
from itertools import accumulate

sys.dont_write_bytecode = True           # nothing may appear in the fixture folder
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "fixtures", "capture_log")
EXPECTED = os.path.join(FIX, "expected")
GENERATOR = os.path.join(FIX, "make_fixtures.py")
HANDOFF = os.path.join(ROOT, "docs", "handoff", "2026-12-11_gateway_baseline_handoff.md")
sys.path.insert(0, ROOT)

import capture_status as cs      # noqa: E402
import lift_now as ln            # noqa: E402
from lift_decode import debounce_pins  # noqa: E402

spec = importlib.util.spec_from_file_location("make_fixtures", GENERATOR)
mk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mk)

TEST_LIFT = 9
EOL = "\r\n"
READ_DELAY = timedelta(seconds=2)        # every fixture is read this long after its last write
fails = 0


def ok(cond, name, detail=""):
    global fails
    fails += 0 if cond else 1
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name, "" if cond else "   " + str(detail)[:600]))


def info(fixed, limit, fixed_text, detail=""):
    """A known limit of today's decoder: reported, never a failure."""
    print("info %s%s" % ("fixed: " + fixed_text if fixed else "KNOWN LIMIT - " + limit,
                         "" if fixed or not detail else "   " + str(detail)[:300]))


# --------------------------------------------------------------- line grammar
# One pattern per kind of line log_lift.py writes (README.md cites the line of
# log_lift.py that writes each; section 3b checks the lines against them).
T = r"\d\d:\d\d:\d\d"
KINDS = {
    "owner": re.compile(r"^# lift: \d+$"),
    "blank": re.compile(r"^$"),
    "started": re.compile(r"^===== capture started \d{4}-\d\d-\d\d %s  lift=\d+  port=(?:COM\d+|AUTO) "
                          r"=====$" % T),
    "stopped": re.compile(r"^===== capture stopped \d{4}-\d\d-\d\d %s, \d+ changes in \d+\.\d min, "
                          r"\d+ rejected =====$" % T),
    "stopped searching": re.compile(r"^===== capture stopped \d{4}-\d\d-\d\d %s, still searching, "
                                    r"0 changes =====$" % T),
    "row": re.compile(r"^%s\.\d{3}  [ \d]{10}  [0-9A-F]{13}  (?:-|D\d+(?:,D\d+)*)$" % T),
    "identity": re.compile(r"^--- FW IODebug \S+ \S+ LIFT=\d+ %s ---$" % T),
    "listening": re.compile(r"^--- listening \(one-way\) %s ---$" % T),
    "link lost": re.compile(r"^--- link lost %s: .+ ---$" % T),
    "searching": re.compile(r"^--- searching for Lift \d+: .+ %s ---$" % T),
    "search start": re.compile(r"^--- searching for Lift \d+ by identity, transmitting nothing "
                               r"\(up to \d+s per free port\) %s ---$" % T),
    "rebound": re.compile(r"^--- rebound to COM\d+ \(was (?:COM\d+|AUTO)\) %s ---$" % T),
    "held": re.compile(r"^--- COM\d+ is held by another program - waiting up to \d+s for it %s ---$" % T),
    "wrong board": re.compile(r"^--- wrong board on COM\d+: it says Lift \d+, this capture is "
                              r"Lift \d+ %s ---$" % T),
    "restarted": re.compile(r"^--- board restarted \((?:clock went backwards|board advanced \d+ms "
                            r"while \d+ms of real time passed): \d+ -> \d+\) %s ---$" % T),
    "wrapped": re.compile(r"^--- board clock wrapped, not a restart \(49\.7-day millis\(\) "
                          r"overflow: \d+ -> \d+\) %s ---$" % T),
}
# The free text a line may carry is whitelisted too: the error of a lost link
# is one of the strings pyserial or int() makes, a search names states or lifts.
DENIED = re.escape("PermissionError(13, 'Access is denied.', None, 5)")
LINK_ERRORS = [re.compile(p) for p in (
    r"^GetOverlappedResult failed \(%s\)$" % DENIED,
    r"^ClearCommError failed \(%s\)$" % DENIED,
    r"^could not open port 'COM\d+': %s$" % DENIED,
    r"^invalid literal for int\(\) with base 10: '\d*[^\d\s']\d*'$")]
SEARCH_TOKEN = re.compile(r"^COM\d+=(?:claimed|gone|quiet|silent|half-bound|error|\d+)$")
# malformed_frame's lines that are malformed on purpose, by shape. No other
# fixture may contain a line that is not one of the kinds above.
MALFORMED = {
    "a marker of an unknown kind": re.compile(r"^--- a marker this reader has never seen %s ---$" % T),
    "a 12-digit mask": re.compile(r"^%s\.\d{3}  [ \d]{10}  [0-9A-F]{12}  D[\d,D]+$" % T),
    "a count that is not a number": re.compile(r"^%s\.\d{3}  [ \d]*\d*[a-z]\d*  [0-9A-F]{13}  D[\d,D]+$" % T),
    "a 14-digit mask": re.compile(r"^%s\.\d{3}  [ \d]{10}  [0-9A-F]{14}  D[\d,D]+$" % T),
}
TORN = re.compile(r"^%s\.\d{3}  [ \d]{10}  [0-9A-F]{13}  D[\d,D]*$" % T)  # cut inside the pin list
ROW_FIELDS = re.compile(r"^(\d\d:\d\d:\d\d\.\d{3}) +(\d+) +([0-9A-F]+) +(.*)$")


def kind_of(line):
    if line is None:
        return None
    for name, pat in KINDS.items():
        if pat.match(line):
            return name
    return None


def stamp_of(line):
    """HH:MM:SS of a stamped line (a row's whole seconds), else None."""
    if kind_of(line) == "row":
        return line[:8]
    if line.startswith("--- link lost "):
        return line[14:22]
    m = re.search(r"(\d\d:\d\d:\d\d) ---$", line) or re.match(r"^===== capture \w+ \S+ (\d\d:\d\d:\d\d)", line)
    return m.group(1) if m else None


def closed_pins(mask):
    """log_lift.closed_pins, rewritten here: pins D2..D53 that read LOW."""
    return [2 + i for i in range(52) if not (mask >> i) & 1]


def render_row(stamp, count, mask):
    """A row from its fields, the way log_lift.py:963-965 writes it."""
    pins = closed_pins(int(mask, 16))
    return "%s  %10s  %s  %s" % (stamp, str(int(count)), mask, ",".join("D%d" % p for p in pins) or "-")


def row_fields(line):
    m = ROW_FIELDS.match(line)
    return (m.group(1), int(m.group(2)), int(m.group(3), 16)) if m else None


def sessions(lines):
    """[(first line, last line + 1)] of each session (from its owner line)."""
    starts = [i for i, l in enumerate(lines) if kind_of(l) == "owner"] or [0]
    return list(zip(starts, starts[1:] + [len(lines)]))


def dated(lines):
    """(datetime or None, line) for each line: the date from the session's
    header, a day added where the time of day goes back by more than 12 h."""
    out, day, prev = [], None, None
    for l in lines:
        h = re.match(r"^===== capture (?:started|stopped) (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", l)
        if h:
            prev = datetime.strptime(h.group(1), "%Y-%m-%d %H:%M:%S")
            day = prev.date()
            out.append((prev, l))
            continue
        s = stamp_of(l)
        if s is None or day is None:
            out.append((None, l))
            continue
        t = datetime.strptime("%s %s" % (day, s), "%Y-%m-%d %H:%M:%S")
        if kind_of(l) == "row":
            t += timedelta(milliseconds=int(l[9:12]))
        if prev is not None and t < prev - timedelta(hours=12):
            t += timedelta(days=1)
            day = t.date()
        prev = t
        out.append((t, l))
    return out


def order_problems(lines):
    """Where these lines break the order log_lift.py writes lines in."""
    probs = []
    lift, port, listening, last_count = None, None, False, None
    for i, l in enumerate(lines):
        k = kind_of(l)
        prev = lines[i - 1] if i else None
        nxt = lines[i + 1] if i + 1 < len(lines) else None

        def bad(why):
            probs.append("line %d %r: %s" % (i + 1, l[:72], why))

        if k == "owner":
            lift, listening, last_count = l[8:], False, None
            if nxt != "" or kind_of(lines[i + 2] if i + 2 < len(lines) else None) != "started":
                bad("an owner line is followed by a blank line and the session header")
        elif k == "blank" and kind_of(prev) != "owner":
            bad("a blank line comes only between the owner line and the header")
        elif k == "started":
            port = re.search(r"port=(\S+)", l).group(1)
        elif k == "search start":
            if kind_of(prev) != "started" or port != "AUTO" or stamp_of(prev) != stamp_of(l):
                bad("a search by identity opens a session started with port=AUTO")
        elif k == "listening":
            m = re.search(r"LIFT=(\d+)", prev or "")
            if (kind_of(prev) != "identity" or m.group(1) != lift or stamp_of(prev) != stamp_of(l)
                    or listening):
                bad("'listening' comes directly after the identity line that confirmed the lift, "
                    "same stamp")
            listening = True
        elif k == "identity":
            got = re.search(r"LIFT=(\d+)", l).group(1)
            if not listening and kind_of(nxt) != "listening":
                bad("an identity line while not listening comes only right before 'listening'")
            elif listening and got != lift and (kind_of(nxt) != "wrong board"
                                                or "Lift %s," % got not in nxt
                                                or stamp_of(nxt) != stamp_of(l)):
                bad("a foreign identity line is followed by 'wrong board', same stamp")
        elif k == "row":
            if not listening:
                bad("a row while the logger is not listening")
            last_count = row_fields(l)[1]
        elif k in ("restarted", "wrapped"):
            a, b = (int(x) for x in re.search(r": (\d+) -> (\d+)\)", l).groups())
            if not listening:
                bad("a restart marker while the logger is not listening")
            if kind_of(nxt) != "row" or row_fields(nxt)[1] != b or last_count != a:
                bad("A is the count of the row before, B the count of the row right after")
            adv = re.search(r"board advanced (\d+)ms while (\d+)ms", l)
            if k == "wrapped" and not (a > 2 ** 32 - 120000 and b < 120000):
                bad("a wrap goes from the top of 2**32 to a count under 120000")
            elif adv and not (int(adv.group(1)) == b - a and b < 120000
                              and int(adv.group(2)) > 2000 and b - a < int(adv.group(2)) * 0.5):
                bad("the wall-clock rule: N = B - A, B under 120000, N under half of M > 2000 ms")
            elif k == "restarted" and not adv and not b < a:
                bad("the clock went backwards: B < A")
        elif k == "wrong board":
            m = re.search(r"on (COM\d+): it says Lift (\d+), this capture is Lift (\d+)", l)
            if m.group(1) != port or m.group(3) != lift:
                bad("names this session's port and lift")
            if listening and (kind_of(prev) != "identity" or "LIFT=%s " % m.group(2) not in prev
                              or stamp_of(prev) != stamp_of(l)):
                bad("while listening, 'wrong board' follows the foreign identity line")
            listening = False
        elif k == "link lost":
            listening = False
        elif k == "held":
            if (kind_of(prev) != "link lost" or "could not open port '%s'" % port not in prev
                    or stamp_of(prev) != stamp_of(l) or not l.startswith("--- %s " % port)):
                bad("'held by another program' follows the failed open of this port, same stamp")
        elif k == "searching":
            if listening:
                bad("a search runs only while the logger is not listening")
        elif k == "rebound":
            target, was = re.search(r"rebound to (COM\d+) \(was (\S+)\)", l).groups()
            if (kind_of(prev) != "searching" or "%s=%s" % (target, lift) not in prev.split()
                    or stamp_of(prev) != stamp_of(l) or was != port):
                bad("'rebound' follows the search line that heard this lift on that port, same "
                    "stamp, and names the port it leaves")
            port = target
        elif k in ("stopped", "stopped searching"):
            listening = False
            if nxt is not None and kind_of(nxt) != "owner":
                bad("a stop record is the last line of its session")
    return probs


def stop_problems(lines):
    """Where a stop record disagrees with the session it ends: N is every row
    the session wrote, M the minutes since the header - or, for a session
    that began with a search, since the search ended (log_lift sets
    `started` there)."""
    probs = []
    for a, b in sessions(lines):
        sess = dated(lines[a:b])
        rows = sum(kind_of(l) == "row" for _, l in sess)
        began = [t for t, l in sess if kind_of(l) == "started"][0]
        if any(kind_of(l) == "search start" for _, l in sess):
            began = ([t for t, l in sess if kind_of(l) == "rebound"] or [began])[0]
        for t, l in sess:
            if kind_of(l) == "stopped searching" and (
                    rows or any(kind_of(x) == "listening" for _, x in sess)):
                probs.append("%r: 'still searching' ends a session that never listened" % l)
            m = re.match(r"^===== capture stopped \S+ \S+, (\d+) changes in (\d+\.\d) min, \d+ "
                         r"rejected =====$", l)
            if m:
                mins = (t - began).total_seconds() / 60
                if int(m.group(1)) != rows or abs(float(m.group(2)) - mins) > 0.05:
                    probs.append("%r: the session wrote %d rows in %.2f min" % (l, rows, mins))
    return probs


# ------------------------------------------------- log_lift.py's own formats
def _pieces(n):
    """The literal text (str) and the placeholders (None) a log.write()
    argument is built from."""
    if isinstance(n, ast.JoinedStr):
        return [v.value if isinstance(v, ast.Constant) else None for v in n.values]
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return [n.value]
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        return _pieces(n.left) + _pieces(n.right)
    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "chr"
            and len(n.args) == 1 and isinstance(n.args[0], ast.Constant)):
        return [chr(n.args[0].value)]
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod) and isinstance(n.left, ast.Constant):
        args = n.right.elts if isinstance(n.right, ast.Tuple) else [n.right]
        out = []
        for i, piece in enumerate(n.left.value.split("%s")):
            if i:
                arg = args[i - 1] if i - 1 < len(args) else None
                out += _pieces(arg) if isinstance(arg, ast.Call) and getattr(arg.func, "id", "") == "chr" \
                    else [None]
            out.append(piece)
        return out
    return [None]


def _regexes(n):
    """One regex per line the argument writes ("\\n" splits lines)."""
    lines, cur = [], []
    for p in _pieces(n):
        if p is None:
            cur.append(None)
            continue
        for j, seg in enumerate(p.split("\n")):
            if j:
                lines.append(cur)
                cur = []
            if seg:
                cur.append(seg)
    if cur:
        lines.append(cur)
    return [re.compile("^" + "".join("(.*?)" if x is None else re.escape(x) for x in ln) + "$")
            for ln in lines]


def logger_formats():
    """{line number: (source text, [regex per line written])} for every
    log.write() in log_lift.py, and for the OWNER line's definition."""
    src = open(os.path.join(ROOT, "log_lift.py"), encoding="utf-8").read()
    out = {}
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "write" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "log" and node.args):
            out[node.lineno] = (ast.get_source_segment(src, node), _regexes(node.args[0]))
        elif isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "OWNER" for t in node.targets):
            v = node.value.body if isinstance(node.value, ast.IfExp) else node.value
            out[node.lineno] = (ast.get_source_segment(src, node), _regexes(v))
    return out


# Which statement of log_lift.py writes each kind (README.md cites the same lines).
KIND_SOURCES = {
    "owner": (107,), "blank": (740,), "started": (740,), "search start": (762,),
    "stopped searching": (767,), "rebound": (776, 811), "identity": (826, 847), "listening": (831,),
    "row": (964,), "restarted": (948,), "wrapped": (954,), "wrong board": (993,),
    "link lost": (1030, 1035, 1045), "held": (1031,), "searching": (334,), "stopped": (1064,)}
OUTSIDE = {743: "WARNING running without the per-lift lock", 739: "{OWNER}"}


# ------------------------------------------------------------ nothing real
HARD = [
    ("an IPv4 address", re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")),
    ("a drive-letter path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")),
    ("a user folder", re.compile(r"(?i)\bUsers[\\/]")),
    ("a DOMAIN\\user name", re.compile(r"(?<![\\\w])[A-Za-z][\w-]{1,14}\\[A-Za-z][\w.$-]*")),
    ("a MAC address", re.compile(r"(?i)(?<![\w:-])[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}(?![\w:-])")),
    ("an IPv6 address", re.compile(r"(?i)(?<![\w:])(?:(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}"
                                   r"|(?:[0-9a-f]{1,4}:){1,7}:(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?)"
                                   r"(?![\w:])")),
    ("a tailnet name", re.compile(r"(?i)\.ts\.net\b")),
    ("a default Windows host name", re.compile(r"(?i)\b(?:DESKTOP|LAPTOP)-[A-Z0-9]{5,}\b")),
    ("a USB device id", re.compile(r"(?i)\b[VP]ID_[0-9a-f]{4}\b")),
    ("a process id", re.compile(r"(?i)\bpid=\d+")),
    ("an SSH key fingerprint", re.compile(r"SHA256:[A-Za-z0-9+/]{20,}")),
    ("an e-mail address", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
]
# (A date written as eight bare digits cannot be told from a board count, so
# that spelling is not looked for.)
OTHER_DATES = re.compile(r"(?i)\b(?:\d{4}/\d\d?/\d\d?|\d\d?/\d\d?/\d{4}|\d{4}\.\d\d\.\d\d|\d\d? (?:Jan|Feb|"
                         r"Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4})\b")
IDENTITY = re.compile(r"FW IODebug (\S+) (\S+) LIFT=(\d+)")


def hard_problems(text, local_words):
    found = []
    for i, line in enumerate(text.split("\n"), 1):
        for what, pat in HARD:
            m = pat.search(line)
            if m:
                found.append("line %d: %s %r" % (i, what, m.group(0)))
        low = line.lower()
        found += ["line %d: a word of the local deny-list" % i for w in local_words if w in low]
    return found


def data_problems(text, json_file):
    """Lifts, ports and dates in a log or an expected JSON file."""
    probs = []
    lifts = set()
    for pat in (r"LIFT=(\d+)", r"\blift=(\S+?)(?=\s|$)", r"(?m)^# lift: (\S+)", r"\bLift (\d+)",
                r"(?i)\bCOM\d+=(\d+)"):
        lifts |= set(re.findall(pat, text))
    if not lifts <= {"8", "9"}:
        probs.append("lifts %s - only TEST lifts 8 and 9" % sorted(lifts))
    ports = {p.upper() for p in re.findall(r"(?i)\bcom\d+\b", text)}
    if not ports <= {"COM97", "COM98", "COM99"}:
        probs.append("ports %s - only COM97-COM99" % sorted(ports))
    for line in text.split("\n"):
        fw = IDENTITY.search(line)
        if fw and (fw.group(1), fw.group(2)) != ("1.2.2", "2026-08-31"):
            probs.append("%r: the firmware line is FW IODebug 1.2.2 2026-08-31" % line[:70])
        rest = IDENTITY.sub("", line) if fw and kind_of(line.rstrip("\r")) == "identity" else line
        dates = set(re.findall(r"\d{4}-\d\d-\d\d", rest))
        if not dates <= ({"2001-01-01", "2001-01-02"} if json_file else {"2001-01-01"}):
            probs.append("%r: dates %s" % (line[:70], sorted(dates)))
        if OTHER_DATES.search(rest):
            probs.append("%r: a date in another spelling" % line[:70])
    return probs


def generator_problems():
    """The generator may import only the standard library modules it needs and
    open files only from main() - so no fixture line can come from a file."""
    tree = ast.parse(open(GENERATOR, encoding="utf-8").read())
    probs, opened = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            probs += ["imports %s" % a.name for a in node.names
                      if a.name.split(".")[0] not in ("argparse", "hashlib", "os", "sys", "datetime")]
        elif isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] not in (
                "__future__", "argparse", "hashlib", "os", "sys", "datetime")):
            probs.append("imports from %s%s" % ("." * node.level, node.module))
        elif isinstance(node, ast.Name) and node.id in ("__import__", "exec", "eval", "compile",
                                                         "importlib", "subprocess"):
            probs.append("uses %s at line %d" % (node.id, node.lineno))

    def visit(node, func):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == "open":
                opened.append((func, child.lineno))
            visit(child, child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func)

    visit(tree, "<module>")
    probs += ["open() in %s at line %d" % fl for fl in opened if fl[0] != "main"]
    return probs


def clock_problems(fx, lines):
    """Every well-formed row must lie on a board clock the generator declares:
    count = count at ref + (instant - ref) * 9922 / 10000, mod 2**32, for an
    instant at most 1.5 s after the row's stamp (rows read in one chunk carry
    the stamp of its first line)."""
    probs = []
    for t, l in dated(lines):
        if kind_of(l) != "row":
            continue
        count = row_fields(l)[1]
        fit = False
        for lift, ref, count0 in fx.clocks:
            if t < ref - timedelta(seconds=1):
                continue
            expect = (count0 + ((t - ref) // timedelta(milliseconds=1)) * 9922 // 10000) % 2 ** 32
            d = (count - expect) % 2 ** 32
            d = d - 2 ** 32 if d >= 2 ** 31 else d
            fit = fit or -3 <= d <= 1500
        if not fit:
            probs.append(l)
    return probs


UNHEARD = ("link lost", "held", "searching", "search start", "rebound", "wrong board", "stopped",
           "stopped searching", "owner")


def cadence_problems(lines):
    """The board's two timers, as IODebug.ino runs them, and the logger's
    stamps. A row that repeats the row before it is a heartbeat: 60000 board
    ms after the last row the board sent - after millis() 0 when that row was
    a boot's first - or a multiple of it when the logger rejected one. One
    board's identity lines keep a 30 s phase (30.236 s on the PC clock) until
    it restarts. Consecutive rows are stamped within 3 ms (one read) or at
    least 0.5 s apart, and rows less than ~0.5 s apart share a read."""
    def boots(line):                          # a restart marker for a board that just booted
        m = kind_of(line) == "restarted" and re.search(r"-> (\d+)\)", line)
        return bool(m) and int(m.group(1)) < 120000

    probs = []
    prev, beat0, last_ident, last_row = None, None, {}, None
    rows = dated(lines)
    for i, (t, l) in enumerate(rows):
        k = kind_of(l)
        if k in UNHEARD or k is None:
            prev = last_row = None            # the board may have sent rows nobody wrote
        if k == "row":                        # one read, one stamp: <= 3 ms apart, or >= 0.5 s
            count = row_fields(l)[1]
            if last_row is not None:
                d_stamp = (t - last_row[0]).total_seconds() * 1000
                if 3 < d_stamp < 500 or (count - last_row[1] <= 490 and d_stamp > 3):
                    probs.append("%s: stamped %.0f ms after the row before, %d board ms after it" % (
                        l[:12], d_stamp, count - last_row[1]))
            last_row = (t, count)
        if k in ("restarted", "wrapped"):     # the row after it is compared with nothing
            prev, beat0 = None, (0 if boots(l) else None)
            last_row = None
            continue
        if k == "identity":
            lift = re.search(r"LIFT=(\d+)", l).group(1)
            # setup() announces itself directly before a boot's first row: a new phase
            if lift in last_ident and not (i + 1 < len(rows) and boots(rows[i + 1][1])):
                gap = (t - last_ident[lift]).total_seconds()
                n = max(1, round(gap / 30.236))
                if abs(gap - n * 30.236) > 1.5:
                    probs.append("%s: an identity line of LIFT=%s %.0f s after its last one" % (
                        stamp_of(l), lift, gap))
            last_ident[lift] = t
        if k != "row":
            continue
        count, mask = row_fields(l)[1:]
        if prev is not None and prev[1] == mask:
            base = beat0 if beat0 is not None else prev[0]
            n = max(1, round((count - base) / 60000))
            if not 0 <= count - base - n * 60000 <= 3:
                probs.append("%s: repeats the row before, %d board ms after %s" % (
                    l[:12], count - base, "the boot" if beat0 is not None else "it"))
        beat0 = beat0 if prev is None else None    # lastBeat = 0 until the boot's first change
        prev = (count, mask)
    return probs


def preset_problems(lines):
    """The controller shape the README promises: a direction contact still
    closed when RUNNING opens opens again within 20 s, unless RUNNING closes
    again within 34 s (board ms)."""
    probs = []
    for a, b in sessions(lines):
        rows = [row_fields(l) for l in lines[a:b] if kind_of(l) == "row"]
        for i in range(1, len(rows)):
            was, now_ = closed_pins(rows[i - 1][2]), closed_pins(rows[i][2])
            if 16 not in was or 16 in now_:
                continue
            held = {19, 20} & set(now_)
            if not held:
                continue
            for j in range(i + 1, len(rows)):
                pins, dt = set(closed_pins(rows[j][2])), rows[j][1] - rows[i][1]
                if not held & pins:
                    if dt > 20000:
                        probs.append("%s: the pre-set contact opens %.1f s after the stop" % (
                            rows[i][0], dt / 1000))
                    break
                if 16 in pins:
                    if dt > 34000:
                        probs.append("%s: held %.1f s into the next trip's start" % (rows[i][0], dt / 1000))
                    break
            else:
                probs.append("%s: the pre-set contact never opens" % rows[i][0])
    return probs


# ----------------------------------------------------------- reference decoder
def write_log(data, written):
    path = "capture_lift_%d.log" % TEST_LIFT
    with open(path, "wb") as fh:
        fh.write(data)
    stamp = written.timestamp()
    os.utime(path, (stamp, stamp))
    return path


def status_fields(r):
    """What lift_now.status() shows, floor names left out."""
    out = {k: r.get(k) for k in (
        "session_started", "hearing", "live", "code", "running", "direction", "since",
        "since_at_least", "safety_closed", "safety_open_since", "last_heard", "as_of",
        "problems") if k in r}
    out["stops"] = [{"code": s["code"], "at": s["at"], "by": s["by"]} for s in r.get("stops", [])]
    out["unheard_behind_what_is_shown"] = [
        {"from": g["from"], "to": g["to"], "secs": g["secs"], "why": g["why"],
         "from_at_least": g["from_at_least"]} for g in r.get("gaps", [])]
    if r.get("trip_from"):
        out["trip_from_code"] = r["trip_from"]["code"]
    return out


def read_status(data, written, now):
    write_log(data, written)
    cs._now = lambda: now
    return status_fields(ln.status(TEST_LIFT, procs={}, quick=True, now=now, stops=50))


def decode(fx, data=None):
    """What today's tools make of the fixture, as plain JSON-able data. The
    states and unheard stretches are lift_now's own functions run in
    lift_now.analyse()'s order; the status is lift_now.status() itself."""
    data = fx.data if data is None else data
    now = fx.written + READ_DELAY
    path = write_log(data, fx.written)
    cs._now = lambda: now

    lines, _ = ln.read_tail(path, 1 << 20)
    header, kinds, tods, fracs, rows, newest = ln.parse(lines)
    st, jumps, real = ln.steps(kinds, tods, rows)
    # Date every stamped line the way lift_now.analyse() does: back from the
    # file's last write, along the steps between consecutive stamps.
    tail_age = cs.secs_ago(newest, cs.written_ago(path, now), now) + now.microsecond / 1e6
    if header:
        ln.unwrap_before_header(header, tods, st, real, jumps, now, tail_age)
    off = list(accumulate(st))

    def when(i, digits=0):
        t = now - timedelta(seconds=tail_age + (off[-1] - off[i]) - fracs[i])
        return t.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] if digits else ln.stamp(t)

    closed, still, heard = ln.gaps_of(kinds, st)
    row_lines = [r[0] for r in rows]
    bounds = sorted({0, len(rows)} | {bisect_left(row_lines, g[1]) for g in closed
                                      if 0 < bisect_left(row_lines, g[1]) < len(rows)})
    states = []
    for a, b in zip(bounds, bounds[1:]):
        states += debounce_pins([(x, rows[x][1], rows[x][2]) for x in range(a, b)],
                                hold_ms=ln.HOLD_MS, first_pin=ln.FIRST_PIN, npins=ln.NPINS)
    session = lines[max(i for i, l in enumerate(lines) if l.startswith("===== capture started")) + 1:]
    row_texts = [l for l in session if cs.DATA.match(l)]      # rows[i] came from row_texts[i]
    out_states = []
    for row, _ms, pins in states:
        out_states.append({
            "from": when(row_lines[row], 3), "from_row_stamp": row_texts[row][:12],
            "board_ms": rows[row][1], "code": ln.code_of(pins),
            "running": ln.RUNNING in pins, "safety_closed": ln.SAFETY in pins,
            "up": ln.UP in pins, "dn": ln.DN in pins,
            "closed_pins": ["D%d" % p for p in sorted(pins)]})
    final = status_fields(ln.status(TEST_LIFT, procs={}, quick=True, now=now, stops=50))
    unheard = [{"from": when(g[0]) if g[0] is not None else None, "to": when(g[1]),
                "why": ", ".join(dict.fromkeys(g[2]))} for g in closed]
    if still is not None:
        unheard.append({"from": when(still[0]) if still[0] is not None else None, "to": None,
                        "why": ", ".join(dict.fromkeys(still[2]))})
    earlier = []
    for t, why in fx.reads:
        kept = []
        for written, text in fx.lines:         # the file as it stood at t
            if written > t:
                break
            kept.append((written, text))
        earlier.append({
            "read_as_of": ln.stamp(t), "why": why, "lines_in_file": len(kept),
            "status": read_status((EOL.join(x[1] for x in kept) + EOL).encode("ascii"), kept[-1][0], t)})
    return {
        "fixture": fx.name + ".log",
        "sha256": hashlib.sha256(data).hexdigest(),
        "read_as_of": ln.stamp(now),
        "data_rows_in_newest_session": len(rows),
        "states_after_250ms_per_pin_debounce": out_states,
        "unheard_stretches": unheard,
        "status_at_read_time": final,
        "status_at_earlier_read_times": earlier,
    }


def codes(exp):
    """The codes the car was seen at, consecutive repeats folded."""
    out = []
    for s in exp["states_after_250ms_per_pin_debounce"]:
        if not out or out[-1] != s["code"]:
            out.append(s["code"])
    return out


def main(argv):
    write = "--write-expected" in argv
    built = mk.build()
    names = list(built)
    texts = {n: fx.data.decode("ascii", "replace") for n, fx in built.items()}
    whole = {n: texts[n].split(EOL) for n in names}
    for n in names:
        whole[n].pop()                                    # after the last line end
    home = os.getcwd()
    tmp = tempfile.TemporaryDirectory()
    os.chdir(tmp.name)
    try:
        return run(built, names, texts, whole, write)
    finally:
        os.chdir(home)
        tmp.cleanup()


def run(built, names, texts, whole, write):
    # -- 1. the files are what the generator makes -------------------------------
    for name, fx in built.items():
        path = os.path.join(FIX, name + ".log")
        same = os.path.exists(path) and open(path, "rb").read() == fx.data
        ok(same, "%s.log is byte for byte the generator's output" % name)
    env = dict(os.environ, PYTHONHASHSEED="4242", PYTHONDONTWRITEBYTECODE="1")
    out = subprocess.run([sys.executable, GENERATOR, "--list"], capture_output=True, text=True,
                         env=env, timeout=600)
    sums = dict(re.findall(r"^(\w+) +\d+ bytes .* sha256 ([0-9a-f]{64})$", out.stdout, re.M))
    ok(out.returncode == 0 and sums == {n: hashlib.sha256(fx.data).hexdigest() for n, fx in built.items()},
       "the generator is deterministic: a run in its own process, another hash seed, makes the same bytes",
       out.stderr or sums)
    ok(all(a[0] <= b[0] for fx in built.values() for a, b in zip(fx.lines, fx.lines[1:])),
       "every fixture's lines are in the file in time order (the earlier reads cut it there)")

    # -- 2. nothing real in them ---------------------------------------------------
    ok(not generator_problems(), "make_fixtures.py imports only argparse, hashlib, os, sys, datetime "
       "and calls open() only in main()", generator_problems())
    ok((mk.RATE_NUM, mk.RATE_DEN) == (9922, 10000), "the declared board clock runs 0.78 % slow")
    for name, fx in built.items():
        try:
            fx.data.decode("ascii")
            ascii_ok = True
        except UnicodeDecodeError as e:
            ascii_ok = str(e)
        ok(ascii_ok is True, "%s: plain ASCII" % name, ascii_ok)
        ok(not data_problems(texts[name], False), "%s: only TEST lifts 8/9, ports COM97-COM99, the "
           "made-up date - the firmware's own date only inside its identity line" % name,
           data_problems(texts[name], False))
        ok(len(fx.data) < 16384, "%s: small (%d bytes)" % (name, len(fx.data)))
        ok(texts[name].count("\r\n") == texts[name].count("\n"), "%s: CRLF line ends, as the logger "
           "writes" % name)
        ok(not clock_problems(fx, whole[name]), "%s: every row lies on a board clock the generator "
           "declares - none is pasted in" % name, clock_problems(fx, whole[name])[:3])

    # -- 3. only line kinds the logger writes, in its order -------------------------
    seen = set()
    for name in names:
        lines, tail = whole[name], built[name].tail
        bad = [l for l in lines if kind_of(l) is None]
        seen |= {kind_of(l) for l in lines} - {None}
        if name == "malformed_frame":
            shapes = sorted(w for l in bad for w, p in MALFORMED.items() if p.match(l))
            ok(shapes == sorted(MALFORMED) and len(bad) == len(MALFORMED),
               "malformed_frame: its other lines are one each of %s" % ", ".join(sorted(MALFORMED)),
               bad)
            ok(tail is not None and TORN.match(tail[1]) and not KINDS["row"].match(tail[1])
               and texts[name].endswith(tail[1]) and not texts[name].endswith("\n"),
               "malformed_frame: ends in a row still being written - no line end, cut inside the "
               "pin list", tail)
        else:
            ok(not bad, "%s: every line is a kind log_lift.py writes" % name, bad[:3])
            ok(texts[name].endswith(EOL), "%s: ends with a line end" % name)
        good = [l for l in lines if kind_of(l)]
        rerender = [l for l in good if kind_of(l) == "row"
                    and render_row(*ROW_FIELDS.match(l).groups()[:3]) != l]
        ok(not rerender, "%s: every row is what log_lift.py renders from its stamp, count and mask "
           "(width-10 count, the closed pins listed)" % name, rerender[:2])
        ok(not order_problems(good), "%s: lines come in the order log_lift.py writes them" % name,
           order_problems(good)[:3])
        ok(not stop_problems(good), "%s: every stop record counts its session's rows and minutes"
           % name, stop_problems(good))
        errs = [l for l in good if kind_of(l) == "link lost"
                and not any(p.match(l[24:-4]) for p in LINK_ERRORS)]
        toks = [l for l in good if kind_of(l) == "searching"
                and not all(SEARCH_TOKEN.match(x) for x in l.split(": ", 1)[1][:-13].split())]
        ok(not errs and not toks, "%s: the free text is a known pyserial / int() error or a search "
           "summary of states and lifts" % name, errs[:2] + toks[:2])
        ok(not preset_problems(good), "%s: a direction contact set at a stop opens again within 20 s "
           "unless the next trip starts within 34 s" % name, preset_problems(good))
        ok(not cadence_problems(whole[name]), "%s: a repeated row is a heartbeat, 60000 board ms on "
           "(from millis 0 after a boot), and identity lines keep their 30 s phase" % name,
           cadence_problems(whole[name])[:3])
    ok(seen == set(KINDS), "together the fixtures show every line kind", set(KINDS) - seen)
    c = mk.Capture()                      # a path no fixture takes: a foreign board at open time
    c.session(mk.at(12, 0, 0), mk.PORT)
    c.attach(mk.parked_board(mk.at(12, 0, 0), 30, 700_000_000, beat_in_s=3, ident_in_s=15,
                             lift=mk.OTHER_LIFT))
    c.listen(mk.at(12, 0, 0))
    c.to(mk.at(12, 2, 0))
    ok(c.lines[-1].startswith("--- wrong board on COM99: it says Lift 8, this capture is Lift 9 ")
       and not any("LIFT=8" in l or kind_of(l) == "row" for l in c.lines) and not c.hearing,
       "the generator's listen() refuses a foreign board as listen_check() does: 'wrong board' "
       "without the identity line, and nothing recorded", c.lines[3:])

    # -- 3b. ... and those kinds are the format strings in log_lift.py ---------------
    fmts = logger_formats()
    cited = sorted({n for ns in KIND_SOURCES.values() for n in ns} | set(OUTSIDE))
    gone = [n for n in cited if n not in fmts]
    ok(not gone, "log_lift.py still writes a line at each statement cited (else renumber README and "
       "KIND_SOURCES)", gone)
    ok(all(OUTSIDE[n] in fmts[n][0] for n in OUTSIDE if n in fmts),
       "log_lift.py:743 still writes the lock warning the README lists as outside the fixtures")
    misfit, used = [], set()
    for name in names:
        for l in whole[name]:
            k = kind_of(l)
            if k is None:
                continue
            hit = [n for n in KIND_SOURCES[k] if n in fmts and any(p.match(l) for p in fmts[n][1])]
            used |= set(hit)
            if not hit:
                misfit.append((name, k, l))
    ok(not misfit, "every fixture line matches the log_lift.py format string that writes its kind",
       misfit[:3])
    ok(used == {n for ns in KIND_SOURCES.values() for n in ns},
       "every cited format string has a fixture line", {n for ns in KIND_SOURCES.values() for n in ns} - used)
    readme = open(os.path.join(FIX, "README.md"), encoding="utf-8").read()
    uncited = [n for n in cited if not re.search(r":%d(?!\d)" % n, readme)]
    ok(not uncited, "README: cites every one of those lines", uncited)
    ok(all("`%s`" % n in readme for n in names) and "%s small files" % {13: "Thirteen"}.get(len(names), "?")
       in readme, "README: names every fixture, and how many there are", names)

    # -- 4. today's decoder, against the recorded expectation ------------------------
    exp = {}
    for name, fx in built.items():
        exp[name] = decode(fx)
        path = os.path.join(EXPECTED, name + ".json")
        if write:
            os.makedirs(EXPECTED, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(exp[name], fh, indent=1)
                fh.write("\n")
            print("wrote expected/%s.json" % name)
        want = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else None
        ok(want == exp[name], "%s: today's decoder still reads it as expected/%s.json says" % (name, name),
           "differs - if the decoder changed on purpose, rerun with --write-expected and review the diff")

    stories(built, whole, exp)

    # -- 7. the folder holds nothing else, and nothing real ----------------------------
    want_files = {"README.md", "make_fixtures.py", ".gitattributes"} | {n + ".log" for n in names} \
        | {"expected/%s.json" % n for n in names}
    have = set()
    for root, dirs, files in os.walk(FIX):
        dirs[:] = [d for d in dirs if d != "__pycache__"]          # ignored by git, made by Python
        have |= {os.path.relpath(os.path.join(root, f), FIX).replace(os.sep, "/") for f in files}
    ok(have == want_files, "the folder holds README.md, make_fixtures.py, .gitattributes, one .log and "
       "one expected/<name>.json per story - nothing else (git ignores __pycache__)",
       {"stray": sorted(have - want_files), "missing": sorted(want_files - have)})
    local = []
    if os.environ.get("FIXTURE_DENYLIST"):
        try:
            local = [w.strip().lower() for w in open(os.environ["FIXTURE_DENYLIST"], encoding="utf-8")
                     if w.strip()]
        except OSError as e:
            ok(False, "FIXTURE_DENYLIST names a readable file", e)
    for rel in sorted(have):
        raw = open(os.path.join(FIX, rel), "rb").read()
        prose = rel.endswith(".md")                  # README may use typographic characters
        try:
            text = raw.decode("utf-8" if prose else "ascii")
            ascii_ok = True
        except UnicodeDecodeError as e:
            text, ascii_ok = raw.decode("ascii", "replace"), str(e)
        ok(ascii_ok is True, "%s: %s" % (rel, "UTF-8" if prose else "plain ASCII"), ascii_ok)
        ok(not hard_problems(text, local), "%s: no address, path, user, host, device id, key or "
           "e-mail" % rel, hard_problems(text, local)[:3])
        if rel.startswith("expected/"):
            ok(not data_problems(text, True), "%s: only TEST lifts, made-up ports and dates" % rel,
               data_problems(text, True))
            ok(len(raw) < 16384, "%s: small (%d bytes)" % (rel, len(raw)))
    if os.path.exists(HANDOFF):
        text = open(HANDOFF, encoding="utf-8").read()
        ok(not hard_problems(text, local), "docs/handoff/%s (read only): no address, path, user, "
           "host, device id, key or e-mail" % os.path.basename(HANDOFF), hard_problems(text, local)[:5])

    print("\n%d failure(s)" % fails)
    return 1 if fails else 0


def stories(built, whole, exp):
    """-- 5 and 6. the stories, independent of the recorded files ----------------"""
    def states(n):
        return exp[n]["states_after_250ms_per_pin_debounce"]

    def final(n):
        return exp[n]["status_at_read_time"]

    def early(n, i=0):
        return exp[n]["status_at_earlier_read_times"][i]["status"]

    def rows_of(n):                      # (dated instant, count, closed pins) of every row
        return [(t, row_fields(l)[1], set(closed_pins(row_fields(l)[2])))
                for t, l in dated(whole[n]) if kind_of(l) == "row"]

    def first_row_after(n, kind):        # the stamp of the first row after the last line of a kind
        lines = whole[n]
        at = max(i for i, l in enumerate(lines) if kind_of(l) == kind)
        r = [l for l in lines[at:] if kind_of(l) == "row"][0]
        return "2001-01-01 " + r[:8]

    e = "normal_idle"
    ok(len(states(e)) == 1 and states(e)[0]["code"] == 2 and not states(e)[0]["running"]
       and states(e)[0]["safety_closed"], "idle: one state, code 2, stopped, SAFETY closed", states(e))
    ok(final(e)["hearing"] and final(e)["live"] and not exp[e]["unheard_stretches"]
       and not final(e)["problems"], "idle: heard throughout, no problem", final(e))
    ok(final(e)["since"] == first_row_after(e, "listening") and final(e)["since_at_least"],
       "idle: parked 'at least since' the first row - it was already there when the session began",
       final(e))

    e = "normal_trip"
    ok(codes(exp[e]) == list(range(2, 13)) + list(range(11, 0, -1)),
       "trip: single steps 2..12 then 12..1, no straddle code survives", codes(exp[e]))
    ok([s["code"] for s in final(e)["stops"]] == [12, 1], "trip: two stops, at 12 and at 1", final(e)["stops"])
    ok(final(e)["code"] == 1 and not final(e)["running"], "trip: ends parked at code 1", final(e))
    first_stop = next(i for i in range(1, len(states(e)))
                      if states(e)[i - 1]["running"] and not states(e)[i]["running"])
    seq = [(s["up"], s["dn"]) for s in states(e)[:first_stop] if s["running"]]
    folded = [x for i, x in enumerate(seq) if not i or seq[i - 1] != x]
    ok(folded == [(True, False), (True, True), (False, True)],
       "trip: on the way up to the first stop the contacts go UP only -> UP+DN -> DN only (the "
       "controller pre-sets the next trip's direction before RUNNING opens)", seq)
    mid = early(e)
    ok(mid["running"] and mid["direction"] == "up" and mid["code"] == 12 and mid["hearing"],
       "trip: read while arriving at 12 with only DN closed, the direction is up - it comes from "
       "the codes passed, not from the contacts", mid)
    lift_dn = [s for s in states(e)[:first_stop] if s["running"]][-1]
    ok(lift_dn["dn"] and not lift_dn["up"], "trip: ... and at that moment the contacts do say DN only",
       lift_dn)

    e = "relay_bounce"
    rows = rows_of(e)
    openings = []                         # (board ms SAFETY opened, held ms) from the raw rows
    closures = []                         # (board ms D25 closed, held ms)
    for (t0, c0, p0), (t1, c1, p1) in zip(rows, rows[1:]):
        if 17 in p0 and 17 not in p1:
            openings.append([c1, None])
        if 17 not in p0 and 17 in p1 and openings:
            openings[-1][1] = c1 - openings[-1][0]
        if 25 not in p0 and 25 in p1:
            closures.append([c1, None])
        if 25 in p0 and 25 not in p1 and closures:
            closures[-1][1] = c1 - closures[-1][0]
    held = sorted(h for _, h in openings)
    ok(any(230 <= h < 250 for h in held) and any(250 <= h < 270 for h in held)
       and any(190 <= h < 250 for _, h in closures),
       "bounce: the raw rows hold a SAFETY opening just under 250 board ms, one just over, and a "
       "position closure of about 200 ms - the levels that pin the hold", (held, closures))
    want = [c for c, h in openings if h >= 250]
    got = [s["board_ms"] for s in states(e) if not s["safety_closed"]]
    ok(got == want and len(want) == 2, "bounce: exactly the SAFETY openings held 250 board ms or "
       "longer are states (the 677 and 262 ms ones), the 241 ms one is not", (got, openings))
    ok(set(codes(exp[e])) == {45}, "bounce: neither the 2 ms nor the 200 ms D25 closure (code 47) is "
       "a position", codes(exp[e]))
    ok(not any("D18" in s["closed_pins"] or s["up"] for s in states(e)),
       "bounce: 2 ms closures of D18 and UP leave no state")

    e = "board_restart"
    ok(final(e)["code"] == 10 and final(e)["since_at_least"]
       and final(e)["since"] == first_row_after(e, "restarted"),
       "restart: at code 10 'at least since' the first row after the last boot, not since before "
       "the silence", final(e))
    u = exp[e]["unheard_stretches"]
    silent_from = [t for t, l in dated(whole[e]) if l.startswith("--- FW")
                   and t < datetime(2001, 1, 1, 12, 3, 10)][-1]
    boots = [t for t, l in dated(whole[e]) if kind_of(l) == "restarted"]
    ok(len(u) == 2 and u[0]["from"] == str(silent_from) and u[0]["to"] == str(boots[0])
       and "silent" in u[0]["why"] and "board restarted" in u[0]["why"]
       and u[1]["to"] == str(boots[1]) and u[1]["why"] == "board restarted",
       "restart: two unheard stretches - the power cut, from the last line before it to the boot, "
       "and the second boot", u)
    ok(sum("clock went backwards" in l for l in whole[e]) == 1
       and sum("board advanced 0ms while 4000ms" in l for l in whole[e]) == 1,
       "restart: the first boot is seen by the clock going backwards, the second only by the "
       "wall-clock rule (same count 89 four seconds later)")
    ok(codes(exp[e]) == [12, 10], "restart: code 12 before, code 10 after", codes(exp[e]))
    mid = early(e)
    ok(not mid["hearing"] and not mid["live"] and mid["code"] == 12
       and any("not heard" in p for p in mid["problems"]),
       "restart: read during the silence, code 12 is LAST KNOWN and the board is not heard", mid)

    e = "link_lost"
    ok(codes(exp[e]) == [2, 5], "link lost: code 2 before, code 5 after", codes(exp[e]))
    u = exp[e]["unheard_stretches"]
    ok(len(u) == 2 and all("link lost" in g["why"] for g in u) and "searching" in u[0]["why"],
       "link lost: two unheard stretches, the first also a search for the port", u)
    ok(final(e)["hearing"] and final(e)["code"] == 5 and final(e)["since_at_least"]
       and final(e)["since"] == first_row_after(e, "listening"),
       "link lost: heard again at the end; code 5 only 'at least since' the last reconnect", final(e))
    for i, code in ((0, 2), (1, 5)):
        mid = early(e, i)
        ok(not mid["hearing"] and not mid["live"] and mid["code"] == code
           and any("not heard" in p and "link lost" in p for p in mid["problems"]),
           "link lost: read during loss %d, code %d is LAST KNOWN, the board not heard" % (i + 1, code), mid)

    e = "clock_wrap"
    ok(codes(exp[e]) == [23] and not exp[e]["unheard_stretches"]
       and final(e)["since"] == first_row_after(e, "listening"),
       "wrap: one position, no unheard stretch, parked since before the wrap - not a restart",
       (states(e), final(e)))
    ok(len(states(e)) == 2 and states(e)[1]["board_ms"] < 120000,
       "wrap: debounce_pins starts a new entry where the board count drops (same pins) - "
       "a reader folds it", states(e))

    e = "midnight_rollover"
    ok(final(e)["session_started"] == "2001-01-01 23:58:30" and final(e)["since"].startswith("2001-01-02 00:00:"),
       "midnight: the stop is dated the next day", final(e))
    ok(final(e)["stops"] and final(e)["stops"][-1]["at"].startswith("2001-01-02 00:00:")
       and codes(exp[e]) == list(range(2, 11)), "midnight: one trip 2..10 across 00:00", final(e)["stops"])
    before = [s for s in states(e) if s["from"].startswith("2001-01-01 23:59:")]
    after = [s for s in states(e) if s["from"].startswith("2001-01-02 00:0")]
    ok(before and after and len(before) + len(after) == len(states(e)) - 1,
       "midnight: states are dated on both sides of 00:00 (the first is the session's first row)",
       [s["from"] for s in states(e)])

    e = "no_position"
    ok(codes(exp[e]) == [12, 0, 12], "no position: code 0 between, the 2-3 ms codes 8 and 4 dropped",
       codes(exp[e]))
    zero = [s for s in states(e) if s["code"] == 0]
    ok([s["safety_closed"] for s in zero] == [True, False, True],
       "no position: SAFETY still reports while the position is gone", zero)
    mid = early(e)
    ok(mid["hearing"] and mid["code"] == 0 and any("code 0" in p for p in mid["problems"]),
       "no position: read in the middle, the board is heard and code 0 is reported as no landing", mid)

    e = "logger_restart"
    ok(final(e)["session_started"] == "2001-01-01 12:03:20" and set(codes(exp[e])) == {35}
       and not exp[e]["unheard_stretches"], "logger restart: the newest session, same position, no restart",
       final(e))

    e = "search_at_start"
    ok(final(e)["session_started"] == "2001-01-01 12:02:00" and final(e)["hearing"]
       and final(e)["code"] == 3 and final(e)["since_at_least"]
       and final(e)["since"] == first_row_after(e, "listening"),
       "search at start: the newest session, its board heard once found, code 3 'at least since' "
       "its first row", final(e))
    u = exp[e]["unheard_stretches"]
    ok(len(u) == 1 and u[0]["from"] is None and "searching for its port" in u[0]["why"]
       and "port held by another program" in u[0]["why"],
       "search at start: one unheard stretch from the start of the session - searching, then the "
       "port held by another program", u)
    ok(sum(kind_of(l) == "stopped searching" for l in whole[e]) == 1,
       "search at start: the first session ends 'still searching, 0 changes'")
    for i in (0, 1):
        mid = early(e, i)
        ok(not mid["hearing"] and "code" not in mid
           and any("not heard yet" in p for p in mid["problems"]),
           "search at start: read during search %d, no position and the board not heard yet" % (i + 1), mid)

    e = "malformed_frame"
    whole_rows = sum(kind_of(l) == "row" for l in whole[e])
    ok(codes(exp[e]) == [6, 7], "malformed: the good rows are read - code 6, then 7", codes(exp[e]))
    lines = whole[e]

    def rows_without(drop):
        kept = [l for l in lines if l not in drop]
        data = (EOL.join(kept) + EOL).encode("ascii") + built[e].tail[1].encode("ascii")
        return decode(built[e], data)["data_rows_in_newest_session"]

    bad12 = [l for l in lines if MALFORMED["a 12-digit mask"].match(l)]
    badnum = [l for l in lines if MALFORMED["a count that is not a number"].match(l)]
    bad14 = [l for l in lines if MALFORMED["a 14-digit mask"].match(l)]
    n_all = exp[e]["data_rows_in_newest_session"]
    ok(rows_without(bad12 + badnum) == n_all, "malformed: the 12-digit mask and the count that is not "
       "a number are not read as rows")
    info(n_all - rows_without(bad14) == 0,
         "today's decoder reads the 14-digit mask by its first 13 digits (no end anchor in "
         "capture_status.DATA); a reader must reject it", "the 14-digit mask is not read as a row")
    torn_rows = n_all - whole_rows - (n_all - rows_without(bad14))
    info(torn_rows == 0,
         "today's decoder also reads the last line, which has no line end yet (it holds a whole "
         "mask); a reader must stop at the last line end", "the unterminated last line is not read",
         "%d rows read, %d complete well-formed rows in the file" % (n_all, whole_rows))

    e = "corrupt_frame"
    stop = [l for l in whole[e] if kind_of(l) == "stopped"]
    ok(len(stop) == 1 and stop[0].endswith(", 1 rejected ====="),
       "corrupt frame: the stop record counts the frame that lost a mask digit - the log has no line "
       "for it", stop)
    lost = [l for l in whole[e] if kind_of(l) == "link lost"]
    ok(len(lost) == 1 and "invalid literal for int() with base 10" in lost[0]
       and not any(kind_of(l) in ("searching", "rebound") for l in whole[e]),
       "corrupt frame: the garbled count becomes one 'link lost' with int()'s error, and the same "
       "port is opened again (no search)", lost)
    u = exp[e]["unheard_stretches"]
    ok(len(u) == 2 and u[0]["why"] == "link lost" and u[1]["to"] is None and "capture stopped" in u[1]["why"],
       "corrupt frame: unheard from the last line before the garbled frame to the identity line, and "
       "again since the stop", u)
    ok(all(s["safety_closed"] for s in states(e)),
       "corrupt frame: SAFETY reads closed in every state - its opening was lost with the frame, so "
       "a reader must not claim it stayed closed across the unheard stretch", states(e))
    ok(not final(e)["hearing"] and not final(e)["live"] and final(e)["code"] == 6,
       "corrupt frame: after the stop, code 6 is LAST KNOWN", final(e))
    mid = early(e)
    ok(not mid["hearing"] and mid["code"] == 6 and any("link lost" in p for p in mid["problems"]),
       "corrupt frame: read while the port is shut, the board is not heard", mid)

    e = "identity_change"
    foreign = [t for t, l in dated(whole[e]) if "LIFT=8" in l]
    ok(final(e)["code"] == 2 and final(e)["hearing"] and final(e)["since"] == first_row_after(e, "listening"),
       "wrong board: back on lift 9 at the end, 'at least since' its first row there", final(e))
    wrong = [g for g in exp[e]["unheard_stretches"] if "wrong board" in g["why"]]
    ok(len(wrong) == 1 and foreign and wrong[0]["from"] == str(foreign[0])
       and "searching for its port" in wrong[0]["why"],
       "wrong board: an unheard stretch opens at board 8's identity line ('wrong board', then the "
       "search)", exp[e]["unheard_stretches"])
    ident9 = [t for t, l in dated(whole[e]) if "LIFT=9" in l and kind_of(l) == "identity"]
    gaps = [(b - a).total_seconds() for a, b in zip(ident9, ident9[1:])]
    ok(all(abs(g / 30.236 - round(g / 30.236)) * 30.236 <= 1.0 for g in gaps),
       "wrong board: board 9's identity lines keep their 30 s phase across the swap (it never "
       "restarted)", gaps)
    info(30 not in codes(exp[e]),
         "today's decoder lists board 8's rows (code 30) as a state of lift 9 - a reader must hold "
         "rows back until an identity line confirms them", "board 8's rows are not lift 9's",
         codes(exp[e]))
    mid = early(e)
    info(mid.get("code") != 30,
         "read at %s, today's decoder reports lift 9 live at code 30 - board 8's position"
         % exp[e]["status_at_earlier_read_times"][0]["read_as_of"][11:],
         "a read while board 8's rows arrive does not report them as lift 9's", mid)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
