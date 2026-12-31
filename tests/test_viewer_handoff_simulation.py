"""Offline paper model. Only immutable synthetic observations and virtual ms.

The experiment assumes a durable journal and an atomic, fenced comparison at
the point of effect, including an authenticated receipt for each new instance.
Neither a local mutex nor a reread provides these guarantees on a real host.
"""
from dataclasses import dataclass, replace
import unittest
from uuid import UUID, uuid4


CHANNELS = (1, 2, 3, 5)


def window(before, after, com, cim, count, runs):
    """Synthetic integer milliseconds, paired (wall, monotonic) readings."""
    for pair in before, after:
        if not isinstance(pair, tuple) or len(pair) != 2 or any(type(v) is not int or v < 0 for v in pair):
            return "UNKNOWN"
    elapsed = after[1] - before[1]
    if elapsed < 0 or after[0] - before[0] != elapsed:
        return "UNKNOWN"  # exact paired virtual clocks only
    if type(count) is not int or not isinstance(runs, (list, tuple)) or not runs or len(runs) != count:
        return "UNKNOWN"
    if any(type(t) is not int or t <= after[0] for t in (com, cim, *runs)):
        return "UNKNOWN"
    if not com == cim == runs[0] or any(x >= y for x, y in zip(runs, runs[1:])):
        return "UNKNOWN"
    return "WINDOW_ONLY" if com - after[0] >= 270_000 else "SHORT"


def current_policy(*args):
    return "WINDOW_ONLY" if window(*args) == "WINDOW_ONLY" else "BLOCKED"


class Window(unittest.TestCase):
    def test_positive_controls_use_remaining_time_at_second_read(self):
        for ms, result in ((269_999, "SHORT"), (270_000, "WINDOW_ONLY"), (270_001, "WINDOW_ONLY")):
            nxt = 11_000 + ms
            args = (10_000, 0), (11_000, 1000), nxt, nxt, 1, [nxt]
            self.assertEqual(window(*args), result)
            self.assertEqual(current_policy(*args), "BLOCKED" if ms < 270_000 else "WINDOW_ONLY")

    def test_no_next_time_inferred_from_an_empty_or_conflicting_schedule(self):
        b, a, n = (10_000, 0), (11_000, 1000), 281_000
        cases = [(b, a, n, n, 0, []), (b, a, n, n, 1, []), (b, a, n, n, 1, [n+1]),
                 (b, a, n, n-1, 1, [n]), (b, a, n, n, 2, [n, n-1]), (b, a, 9999, 9999, 1, [9999]),
                 (b, (9999, 1000), n, n, 1, [n]), (b, (11_000, -1), n, n, 1, [n]),
                 (b, (10_999, 1000), n, n, 1, [n]), (b, a, n, n, None, None)]
        for invalid in (None, 0, "", "N/A", "1899-12-30", False):
            cases.extend([(b, a, invalid, n, 1, [n]), (b, a, n, invalid, 1, [n]), (b, a, n, n, 1, [invalid])])
        for args in cases:
            with self.subTest(args=args):
                self.assertEqual(window(*args), "UNKNOWN")
                self.assertEqual(current_policy(*args), "BLOCKED")


@dataclass(frozen=True)
class Run:
    guid: UUID
    pid: int
    engine: int
    born: int
    action: str
    source: str
    owner: str = "principal-A"
    session: int = 0
    parent: int = 42
    parent_born: int = -1


@dataclass(frozen=True)
class View:
    revision: int
    journal: int
    action: str                     # registered action, distinct from the running command
    instances: tuple = ()
    listeners: tuple = ()
    task: str = "fixture-A"
    principal: str = "principal-A"
    proof: bool = True              # all other inspector evidence verified independently

    def launch(self, at, source):
        seq = self.revision + 1
        pid = 100 + seq
        run = Run(uuid4(), pid, pid, at, self.action, source)
        return replace(self, revision=seq, instances=(run,), listeners=(("loopback", pid),))

    def vacant(self):
        return replace(self, revision=self.revision+1, instances=(), listeners=())


# A named, positive synthetic fixture for the original replay API. Passing
# absent/invalid evidence is different from selecting this fixed test case.
DEMO = ((0, 0), (0, 0), 300_000, 300_000, 1, (300_000,))
UNCHANGED = object()


def ms(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class Horizon:
    observed: int
    offset: int
    end: int

    @classmethod
    def read(cls, args):
        if type(args) is not tuple or len(args) != 6:
            return None
        status = window(*args)
        if status == "UNKNOWN":
            return None
        wall, mono = args[1]
        return cls(mono, wall-mono, mono+(args[2]-wall))


@dataclass(frozen=True)
class Report:
    sender: UUID
    action: str
    sampled: int
    rows: tuple  # (lift, VALID|STALE|UNKNOWN, last ST ms, age ms)
    disabled: bool = True  # explicit positive proof that channel 4 is off


@dataclass(frozen=True)
class Recovery:
    """An independent, single-observation recovery grant assumed by the model."""
    epoch: int
    at: int
    view: View
    receipt: int = 0


def identical(a, b):
    # Dataclass equality alone permits proof=1, session=False or pid=101.0.
    if type(a) is not type(b):
        return False
    if isinstance(a, (View, Run, Recovery)):
        return all(identical(getattr(a, name), getattr(b, name)) for name in a.__dataclass_fields__)
    if type(a) is tuple:
        return len(a) == len(b) and all(identical(x, y) for x, y in zip(a, b))
    return a == b


class Experiment:
    """Paper experiment only. Virtual monotonic ms, no scheduler or real clock."""

    def __init__(self, evidence=DEMO):
        # Synthetic identifiers only. Independent imports and process restarts
        # must not reproduce a journal, launch GUID or writer at the same step.
        self.expected = self.live = View(0, uuid4().int, "A").launch(0, "verified-initial")
        self.views = {self.live.revision: self.live}
        self.generation = 0
        self.observations = {}
        self.grant = None
        self.horizon = Horizon.read(evidence)
        self.end = self.horizon.end if self.horizon else None
        self.lost = self.horizon is None or self.end-self.horizon.observed < 270_000
        self.epoch = self.until = self.last = self.watermark = 0
        self.phase, self.log = "prepare", []
        self.t0 = self.back = self.retry_at = self.required = self.return_by = None
        self.http = self.feed = self.unresolved = self.need_seen = False
        self.valid, self.latest = set(), {}
        self.reports = self.service_restored = self.budget_ok = False
        self.within_60 = self.within_window = None

    def _clock(self, at):
        if not ms(at) or at < self.watermark:
            return False
        # An elapsed lease cannot become active again after a rejected claim.
        self.watermark = at
        return True

    def _evidence(self, at, reading):
        # Later readings can invalidate the proof, never extend it.
        if reading is not UNCHANGED:
            x = Horizon.read(reading)
            if not x or x.observed != at or not self.horizon or (
                    x.offset != self.horizon.offset or x.end != self.horizon.end):
                self.lost = True
        return not self.lost and self.horizon.observed <= at <= self.end

    def _due(self, at):
        if self.t0 is None or self.back is not None or self.phase == "ACCEPTED":
            return
        deadline = self.t0 + (20_000 if not self.http else 60_000 if not self.feed else 180_000)
        if at > deadline:
            self._require_return(deadline)

    def _require_return(self, at):
        if self.required is None:
            self.required = at
            self.return_by = min(at+60_000, self.end-30_000)
        self.phase = "ROLLBACK_REQUIRED"
        return self.phase

    def claim(self, at, duration=250_000, *, reading=UNCHANGED):
        if not self._clock(at) or not ms(duration) or not duration or at < self.until:
            return None
        self._evidence(at, reading)
        self._due(at)
        # The ordinal alone cannot fence writers from a different journal.
        self.generation += 1
        self.epoch = (self.generation << 128) | uuid4().int
        self.grant = None
        self.last, self.until = at, at + duration
        return self.epoch

    def observe(self, at):
        if self._clock(at) and identical(self.live, self.expected):
            self.observations[at, self.live.revision] = self.epoch
        return at, self.live

    def recovery_proof(self, at):
        # Test fixture for independently re-established authority, never an
        # inference from identity, elapsed time, lease renewal or Idle.
        if self._clock(at) and self.epoch and at < self.until and not self.unresolved:
            self.grant = Recovery(self.epoch, at, self.expected, uuid4().int)
            return self.grant
        return Recovery(self.epoch, at, self.expected)

    def outside_start(self, at, source):
        if self._clock(at):
            self.live = self.live.launch(at, source)

    def child_crash(self, at):
        if self._clock(at):
            self.live = self.live.vacant()
            self.retry_at = at+60_000

    def retry(self, at):
        if (self._clock(at) and self.retry_at is not None and at >= self.retry_at
                and not self.live.instances):
            self.outside_start(at, "retry")
            self.retry_at = None

    def _authorized(self, fence, at, seen, recovery):
        # Authenticate the synthetic writer and evidence envelope without
        # advancing any clock on behalf of an invalid or superseded writer.
        if (not self.epoch or type(fence) is not int or fence != self.epoch or not ms(at)
                or not self.last <= at < self.until or at < self.watermark):
            return False
        if recovery is not None and (not identical(recovery, self.grant)
                                     or recovery.at != at or not identical(recovery.view, self.expected)):
            return False
        if seen is None:
            return True
        if (type(seen) is not tuple or len(seen) != 2 or not ms(seen[0]) or seen[0] > at
                or type(seen[1]) is not View or not ms(seen[1].revision)):
            return False
        # A stale but genuine observation can carry independent clock evidence.
        # Reject a fabricated/foreign view even if the task looks identical.
        return ((seen[0], seen[1].revision) in self.observations
                and identical(seen[1], self.views.get(seen[1].revision)))

    def _snapshot(self, at, seen):
        if self.unresolved or not identical(self.live, self.expected):
            return False
        if seen is not None:
            self.need_seen = (not identical(seen, (at, self.live))
                              or self.observations[at, self.live.revision] != self.epoch)
        return not self.need_seen

    def _restore(self, at):
        # The first required deadline survives even when restore was delayed.
        self._require_return(at)
        self.back = at
        self.feed = self.http = False
        self.valid.clear()
        self.latest.clear()
        self.live = replace(self.live, action="A", revision=self.live.revision+1)
        self.phase = "start" if not self.live.instances else (
            "sample" if self.live.instances[0].action == "A" else "stop")

    def event(self, fence, at, op, *, seen=None, http=False, feed=None, st=None,
              report=None, reading=UNCHANGED, recovery=None):
        # Observation + comparison + effect + receipt are indivisible here.
        # No real API or external actor has been proved to share that fence.
        if (self.phase in ("ACCEPTED", "RESTORED", "RESTORED_LATE", "BLOCKED")
                or op not in ("prepare", "stop", "start", "restore", "sample")
                or not self._authorized(fence, at, seen, recovery)):
            return "BLOCKED"
        # Never discard a lost horizon on a stale read, even when no effect
        # can be committed. A refresh or a new claim cannot undo this loss.
        self.last = self.watermark = at
        in_window = self._evidence(at, reading)
        if not self._snapshot(at, seen):
            return "BLOCKED"
        already_due = self.required is not None
        self._due(at)
        returning = op == "restore" or self.back is not None
        expired = (not in_window or at > self.end-30_000
                   or (self.return_by is not None and at > self.return_by))
        if expired and (not returning or recovery is None):
            return "BLOCKED"
        if op == "restore":
            if self.back is not None or self.phase == "prepare":
                return "BLOCKED"
            self._restore(at)
        elif self.phase == "ROLLBACK_REQUIRED":
            return self.phase if not already_due and op in ("start", "sample") else "BLOCKED"
        elif op != self.phase:
            return "BLOCKED"
        elif op == "prepare":
            if at + 270_000 > self.end:
                return "BLOCKED"
            self.live = replace(self.live, action="B", revision=self.live.revision+1)
            self.phase = "stop"
        elif op == "stop":
            if self.t0 is None:
                if at + 270_000 > self.end:
                    return "BLOCKED"
                self.t0 = at
                self.end = min(self.end, at+270_000)
            self.live = self.live.vacant()
            self.phase = "start"
        elif op == "start":
            if self.live.instances or self.live.listeners:
                return "BLOCKED"
            self.live = self.live.launch(at, f"coordinator-{self.generation}")
            self.phase = "sample"
        elif op == "sample":
            if not self._sample(at, http, feed, st, report, expired):
                if self.back is None:
                    return self._require_return(at)
                self.phase = "BLOCKED"
                return self.phase
            if self.back is not None and self.phase == "sample" and at >= self.return_by:
                return "BLOCKED"  # safe late observation requires a new recovery grant
        else:
            return "BLOCKED"
        self.expected = self.live
        self.views[self.live.revision] = self.live
        self.log.append(op)
        return "WAIT" if self.phase == "sample" else self.phase

    def _compact(self, run, at, st):
        # Original fixtures supply raw candidates rather than claims of
        # VALID. Associate them with this sample and this exact sender.
        if type(st) is not dict or any(type(n) is not int or n not in CHANNELS or not ms(t)
                                       for n, t in st.items()):
            return None
        rows = []
        for n in CHANNELS:
            last = self.latest.get(n, (None, None))[1]
            t = st.get(n, last)
            if t is not None and not run.born < t <= at:
                if last is not None:
                    return None  # contradictory current evidence
                t = None  # no usable observation yet
            age = at-t if t is not None else None
            status = "UNKNOWN" if age is None else "STALE" if age >= 90_000 else "VALID"
            rows.append((n, status, t, age))
        return Report(run.guid, run.action, at, tuple(rows))

    def _validate(self, run, at, report):
        if (type(report) is not Report or report.disabled is not True
                or type(report.sender) is not UUID or report.sender != run.guid
                or report.action != run.action or not ms(report.sampled) or report.sampled != at
                or type(report.rows) is not tuple or len(report.rows) != len(CHANNELS)):
            return None
        current = {}
        for row in report.rows:
            if type(row) is not tuple or len(row) != 4:
                return None
            n, state, stamp, age = row
            if type(n) is not int or n not in CHANNELS or n in current:
                return None
            previous = self.latest.get(n, (None, None))[1]
            if state == "UNKNOWN":
                if stamp is not None or age is not None or previous is not None:
                    return None
            elif (self.back is not None or not ms(stamp) or not run.born < stamp <= at
                  or not ms(age) or age != at-stamp
                  or state != ("VALID" if age < 90_000 else "STALE")
                  or (previous is not None and stamp < previous)):
                return None
            current[n] = (state, stamp, age)
        return current

    def _sample(self, at, http, feed, st, report, expired):
        if (type(http) is not bool or (feed is not None and not identical(feed, CHANNELS))
                or (self.back is not None and st is not None and st != {})):
            return False
        run, = self.live.instances
        promote = report is not None and not self.reports
        if report is not None:
            if st is not None:
                return False
        elif self.reports:
            return False  # do not fall back to compact observations mid-stream
        else:
            report = self._compact(run, at, {} if st is None else st)
        current = self._validate(run, at, report)
        if current is None:
            return False
        if promote:
            # Do not inherit a compact fixture as verified history.
            self.reports = True
            self.valid.clear()
        self.latest = current
        self.valid.update(n for n, row in current.items() if row[0] == "VALID")
        self.http |= http
        self.feed |= feed == CHANNELS
        if http and feed == CHANNELS:
            if self.back is not None:
                self.service_restored = True
                self.within_60 = at <= self.back + 60_000
                self.within_window = not self.lost and at <= self.end
                self.budget_ok = self.within_60 and not expired
                self.phase = "RESTORED" if self.budget_ok else "RESTORED_LATE"
            elif self.valid == set(CHANNELS) and (self.reports or st):
                self.phase = "ACCEPTED"
                self.budget_ok = True
        if self.phase == "sample" and self.back is None and (
                (not self.http and at-self.t0 >= 20_000)
                or (not self.feed and at-self.t0 >= 60_000)
                or at-self.t0 >= 180_000):
            self._require_return(at)
        return True


class Handoff(unittest.TestCase):
    def setUp(self):
        self.begin()

    def begin(self, duration=250_000):
        self.m = Experiment()
        self.f = self.m.claim(0, duration)

    def advance(self, at, op, **kw):
        return self.m.event(self.f, at, op, **kw)

    def switched(self):
        self.advance(0, "prepare")
        self.advance(1, "stop")
        self.advance(2, "start")

    def denied(self, at, op, **kw):
        before = self.m.live, tuple(self.m.log)
        self.assertEqual(self.advance(at, op, **kw), "BLOCKED")
        self.assertEqual(before, (self.m.live, tuple(self.m.log)))

    def test_switch_at_limits_st_receipts_need_not_coincide(self):
        self.switched()
        self.assertEqual(self.advance(20_001, "sample", http=True, st={1: 3}), "WAIT")
        self.assertEqual(self.advance(60_001, "sample", feed=CHANNELS, st={2: 3}), "WAIT")
        self.assertEqual(self.advance(180_001, "sample", http=True, feed=CHANNELS,
                                      st={3: 90_002, 5: 180_001}), "ACCEPTED")
        self.assertEqual(self.m.live.action, "B")
        self.denied(180_002, "start")

    def test_absent_or_stale_proof_and_disabled_channel(self):
        self.switched()
        self.assertEqual(self.advance(20, "sample", http=True, feed=CHANNELS, st={1: 1, 2: 21}), "WAIT")
        self.assertEqual(self.advance(90_002, "sample", st={3: 2}), "WAIT")
        self.assertEqual(self.m.valid, set())
        self.assertEqual(self.advance(90_003, "sample", feed=(1, 2, 3, 4), st={4: 12}), "ROLLBACK_REQUIRED")

    def test_deadlines_are_absolute_and_recovery_is_bounded(self):
        for late, prior in [(20_002, {}), (60_002, dict(http=True)),
                            (180_002, dict(http=True, feed=CHANNELS))]:
            with self.subTest(late=late):
                self.begin()
                self.switched()
                self.advance(10, "sample", **prior)
                self.assertEqual(self.advance(late, "sample", http=True, feed=CHANNELS,
                                              st=dict.fromkeys(CHANNELS, late)), "ROLLBACK_REQUIRED")
                self.advance(late, "restore")
                self.advance(late+1, "stop")
                self.advance(late+2, "start")
                # A callback one ms late must not move the original return deadline.
                self.assertEqual(self.m.return_by, late+59_999)
                self.denied(late+60_000, "sample", http=True, feed=CHANNELS)
                self.assertEqual(self.advance(late+60_000, "sample", http=True, feed=CHANNELS,
                                              recovery=self.m.recovery_proof(late+60_000)), "RESTORED_LATE")
                self.assertFalse(self.m.budget_ok)
                self.assertEqual(self.m.live.action, "A")
                self.assertEqual(self.m.t0, 1)
        self.begin()
        self.switched()
        self.advance(10, "restore")
        self.denied(60_011, "restore")
        self.denied(60_011, "stop")

    def test_changed_proof_never_authorizes_an_effect(self):
        self.advance(0, "prepare")
        for at in (1, 5):
            if at == 5:
                self.advance(1, "stop")
                self.advance(2, "start")
                self.advance(3, "restore")
            base = self.m.live
            run, = base.instances
            mutations = dict(guid=UUID(int=88), pid=99, engine=99, born=88, owner="other", source="outside",
                             session=7, action="foreign", parent=98, parent_born=99)
            for key, value in mutations.items():
                with self.subTest(at=at, field=key):
                    self.m.live = replace(base, instances=(replace(run, **{key: value}),))
                    self.denied(at, "stop")
            for edit in (dict(instances=()), dict(instances=(run, run)), dict(action="foreign"),
                         dict(task="other"), dict(principal="other"), dict(listeners=()),
                         dict(listeners=base.listeners * 2), dict(listeners=(("other", run.pid),)),
                         dict(listeners=(("loopback", 99),)), dict(proof=False)):
                self.m.live = replace(base, **edit)
                self.denied(at, "stop")
            self.m.live = base

    def test_late_start_and_lost_acknowledgement(self):
        self.advance(0, "prepare")
        self.advance(1, "stop")
        self.assertEqual(self.advance(20_002, "start"), "ROLLBACK_REQUIRED")
        self.assertFalse(self.m.live.instances)
        self.assertNotIn("start", self.m.log)
        self.advance(20_003, "restore")
        self.advance(20_004, "start")
        self.denied(20_005, "start")  # receipt already journalled, response lost
        self.m.live = replace(self.m.live, listeners=())
        self.denied(20_006, "sample", http=True, feed=CHANNELS)

    def test_gap_looks_empty_again_after_an_outside_run(self):
        self.advance(0, "prepare")
        self.advance(1, "stop")
        self.m.outside_start(2, "other")
        self.m.child_crash(3)
        self.denied(4, "start")  # empty again, but revision changed

    def test_rollback_interruption_does_not_restart_the_deadline(self):
        self.begin(duration=11)
        self.switched()
        self.advance(9, "restore")
        self.advance(10, "stop")
        self.f = self.m.claim(11)
        self.denied(12, "restore")
        self.advance(12, "start")
        self.denied(60_010, "sample", http=True, feed=CHANNELS)

    def test_race_in_both_directions_even_with_a_correct_looking_instance(self):
        for reverse in (False, True):
            for source in ("external", "retry"):
                with self.subTest(reverse=reverse, source=source):
                    self.begin()
                    if reverse:
                        self.switched()
                        self.advance(3, "restore")
                    else:
                        self.advance(0, "prepare")
                    self.advance(4, "stop")
                    seen = self.m.observe(5)
                    self.m.outside_start(5, source)
                    self.denied(5, "start", seen=seen)
                    self.denied(5, "start")
                    self.denied(5, "stop")
                    self.denied(5, "restore")
                    self.assertEqual(len(self.m.live.instances), 1)

    def test_retry_after_child_crash_never_transfers_ownership(self):
        self.switched()
        self.m.child_crash(7)
        self.m.retry(60_006)
        self.assertFalse(self.m.live.instances)
        self.denied(60_006, "start")
        self.m.retry(60_007)
        self.assertEqual(len(self.m.live.instances), 1)
        self.denied(60_007, "restore")
        self.denied(60_007, "stop")

    def test_interruption_fences_old_writer_and_restores_without_replaying(self):
        for cut in (1, 2, 3):
            self.begin(duration=10)
            for t, op in enumerate(("prepare", "stop", "start")[:cut]):
                self.advance(t, op)
            self.assertIsNone(self.m.claim(9))
            self.denied(10, "restore")
            successor = self.m.claim(10)
            self.denied(11, "restore")
            self.f = successor
            self.advance(12, "restore")
            if cut == 3:
                self.advance(13, "stop")
            if cut >= 2:
                self.advance(14, "start")
            self.assertEqual(self.advance(15, "sample", http=True, feed=CHANNELS), "RESTORED")
            self.assertEqual(self.m.log.count("start"), cut-1)

    def test_reread_without_fencing_has_a_counterexample(self):
        # Both observations can be correct and still not protect an effect.
        self.advance(0, "prepare")
        self.advance(1, "stop")
        empty = self.m.live
        self.assertEqual(empty, self.m.observe(2)[1])
        self.assertEqual(empty, self.m.observe(3)[1])
        self.m.outside_start(3, "automatic")
        self.assertFalse(empty.instances)
        self.assertTrue(self.m.live.instances)
        self.denied(3, "start")
        self.denied(4, "stop")
        self.assertNotIn("start", self.m.log)

    def test_second_arrival_after_our_start_in_either_direction(self):
        for reverse in (False, True):
            self.begin()
            self.switched()
            if reverse:
                self.advance(3, "restore")
                self.advance(4, "stop")
                self.advance(5, "start")
            # A second actor wins a race after our receipt. Never assume
            # that IgnoreNew or a local lease prevented it.
            initial = self.m.live
            other = initial.launch(5, "automatic")
            self.m.live = replace(other, instances=initial.instances + other.instances)
            self.denied(5, "sample", http=True, feed=CHANNELS, st=dict.fromkeys(CHANNELS, 5))
            self.denied(6, "start")
            self.denied(6, "stop")
            self.denied(6, "restore")

    def test_five_one_minute_retries_during_switch_and_rollback(self):
        for reverse in (False, True):
            self.begin(duration=400_000)
            self.switched()
            if reverse:
                self.advance(3, "restore")
                self.advance(4, "stop")
                self.advance(5, "start")
            for i in range(5):
                failed = 10 + i*60_001
                self.m.child_crash(failed)
                self.m.retry(failed+59_999)
                self.assertFalse(self.m.live.instances)
                self.denied(failed+59_999, "start")
                self.m.retry(failed+60_000)
                self.assertEqual(self.m.live.instances[0].source, "retry")
                self.denied(failed+60_000, "stop")
                self.denied(failed+60_000, "restore")
            self.assertEqual(self.m.log.count("start"), 1 + int(reverse))

    def test_missing_at_each_deadline_and_no_reset_of_rollback_clock(self):
        for elapsed, sample in ((20_000, {}), (60_000, dict(http=True)),
                                (180_000, dict(http=True, feed=CHANNELS))):
            self.begin()
            self.switched()
            self.advance(5, "sample", **sample)
            self.assertEqual(self.advance(elapsed+1, "sample"), "ROLLBACK_REQUIRED")
            self.advance(elapsed+1, "restore")
            self.advance(elapsed+2, "stop")
            self.advance(elapsed+3, "start")
            self.assertEqual(self.advance(elapsed+60_001, "sample", http=True), "BLOCKED")
            self.denied(elapsed+60_002, "sample", feed=CHANNELS)

    def test_surprise_disabled_id_or_pre_start_sample_cannot_pass(self):
        self.switched()
        self.assertEqual(self.advance(5, "sample", http=True, feed=CHANNELS,
                                      st={1: 2, 2: 3, 3: 4, 5: 5}), "WAIT")
        self.assertEqual(self.m.valid, {2, 3, 5})
        self.assertEqual(self.advance(6, "sample", st={1: 6, 4: 6}), "ROLLBACK_REQUIRED")
        self.denied(7, "sample", st={1: 7})

    def test_milestones_are_not_current_health_and_rollback_needs_its_own_sample(self):
        self.switched()
        self.advance(3, "sample", http=True, feed=CHANNELS)
        self.assertEqual(self.advance(120_000, "sample", st=dict.fromkeys(CHANNELS, 120_000)), "WAIT")
        self.assertEqual(self.advance(120_001, "sample", http=True, feed=CHANNELS), "WAIT")
        self.assertEqual(self.advance(120_002, "sample", http=True, feed=CHANNELS,
                                      st=dict.fromkeys(CHANNELS, 120_000)), "ACCEPTED")
        self.begin()
        self.switched()
        self.advance(4, "sample", http=True, feed=CHANNELS, st={1: 3})
        self.advance(5, "restore")
        self.advance(6, "stop")
        self.advance(7, "start")
        self.assertEqual(self.advance(8, "sample"), "WAIT")
        self.assertEqual(self.advance(9, "sample", http=True, feed=CHANNELS, st={1: 9}), "BLOCKED")

    def test_malformed_id_cannot_stand_for_an_enabled_lift(self):
        for feed, st in (((True, 2, 3, 5), {}), (CHANNELS, {True: 5}), (CHANNELS, {1: True})):
            self.begin()
            self.switched()
            self.assertEqual(self.advance(5, "sample", http=True, feed=feed, st=st), "ROLLBACK_REQUIRED")

    def test_stale_read_and_uncertain_delivery_are_not_retried(self):
        self.advance(0, "prepare")
        self.denied(2, "stop", seen=self.m.observe(1))
        self.denied(2, "stop")
        self.assertEqual(self.advance(2, "stop", seen=self.m.observe(2)), "start")
        self.m.unresolved = True  # coordinator lost its response before a durable receipt
        self.denied(3, "start")
        self.f = self.m.claim(self.m.until)
        self.denied(300_000, "start")
        self.denied(300_000, "restore")


if __name__ == "__main__":
    unittest.main(verbosity=2)
