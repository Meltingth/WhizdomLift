"""Offline regressions for the handoff protocol. No operating-system actions."""
from dataclasses import replace
from pathlib import Path
from runpy import run_path
import unittest

M = run_path(str(Path(__file__).with_name("test_viewer_handoff_simulation.py")))
Experiment = M["Experiment"]
C = M["CHANNELS"]
OK = dict(http=True, feed=C)


def proof(span, start=1, wall=40_000):
    return (wall-1, start-1), (wall, start), wall+span, wall+span, 1, (wall+span,)


def send(m, at, op="sample", **kw):
    return m.event(m.epoch, at, op, **kw)


def begin(duration=400_000, **kw):
    m = Experiment(**kw)
    m.claim(1, duration)
    for at, op in ((1, "prepare"), (1, "stop"), (2, "start")):
        send(m, at, op)
    return m


def report(m, at, stamps):
    run, = m.live.instances
    rows = []
    for n in C:
        t = stamps.get(n)
        age = None if t is None else at-t
        state = "UNKNOWN" if age is None else "STALE" if age >= 90_000 else "VALID"
        rows.append((n, state, t, age))
    return M["Report"](run.guid, run.action, at, tuple(rows))


class Regressions(unittest.TestCase):
    def test_no_implicit_late_restore_on_takeover(self):
        m = begin(180_001)
        send(m, 4, **OK)
        self.assertEqual(send(m, 180_001), "ROLLBACK_REQUIRED")
        m.claim(310_001)
        self.assertEqual(send(m, 310_002, "restore"), "BLOCKED")
        self.assertEqual(m.live.action, "B")

    def test_current_contradiction_after_past_valid(self):
        for stamp in (1, 2, 10_000):
            with self.subTest(stamp=stamp):
                m = begin()
                send(m, 5, st={1: 4, 2: 4, 3: 4}, **OK)
                self.assertEqual(send(m, 6, st={1: stamp, 5: 6}, **OK), "ROLLBACK_REQUIRED")

    def test_invalid_claim_never_permits_a_clock_rewind(self):
        m = begin(19)
        self.assertIsNone(m.claim(20, -20))
        self.assertIsNone(m.claim(0, 40))
        self.assertEqual(send(m, 4, st=dict.fromkeys(C, 4), **OK), "BLOCKED")
        self.assertEqual(m.generation, 1)

    def test_no_bool_or_number_impersonation(self):
        for key, fake in (("proof", 1), ("revision", 4.0)):
            m = begin()
            m.live = replace(m.live, **{key: fake})
            self.assertEqual(send(m, 6, st=dict.fromkeys(C, 6), **OK), "BLOCKED")
        m = Experiment()
        m.claim(0)
        for token in (True, 1.0, "1", None):
            self.assertEqual(m.event(token, 0, "prepare"), "BLOCKED")

    def test_bad_duration_time_and_token_do_not_change_identity(self):
        for bad in (True, 1.0, -1, "2", None, 0):
            m = Experiment()
            self.assertIsNone(m.claim(0, bad))
            self.assertEqual(m.epoch, 0)
        for bad in (True, 0.0, -1, "2", None):
            m = Experiment()
            self.assertIsNone(m.claim(bad))
            f = m.claim(0)
            self.assertEqual(m.event(f, bad, "prepare"), "BLOCKED")
            self.assertFalse(m.log)

    def test_gate_bound_to_last_read_and_remaining_time(self):
        for span in (269_999, 270_000, 270_001, 370_001):
            for lapse in (False, True):
                with self.subTest(span=span, lapse=lapse):
                    m = Experiment(evidence=proof(span))
                    m.claim(1, 1 if lapse else 500_000)
                    reply = send(m, 1, "prepare")
                    if span < 270_000:
                        self.assertEqual(reply, "BLOCKED")
                        self.assertFalse(m.log)
                        continue
                    self.assertEqual(reply, "stop")
                    if lapse:
                        m.claim(2)
                    answer = send(m, 1+int(lapse), "stop")
                    if span-int(lapse) < 270_000:
                        self.assertEqual(answer, "BLOCKED")
                        self.assertIsNone(m.t0)
                        continue
                    self.assertEqual(answer, "start")
                    self.assertEqual(m.end, min(span+1, m.t0+270_000))

    def test_missing_unknown_or_changed_evidence_cannot_start(self):
        a, b, n, c, count, runs = proof(270_000)
        for bad in (None, (), (a, b, n, c, 0, ()), (a, b, 0, c, count, runs),
                    (a, b, n, c+1, count, runs), (a, b, n, "N/A", count, runs),
                    (a, (b[0]-2, 1), n, c, count, runs), (a, b, n, c, True, runs)):
            m = Experiment(evidence=bad)
            m.claim(1)
            self.assertEqual(send(m, 1, "prepare"), "BLOCKED")
            self.assertFalse(m.log)
        m = begin(evidence=proof(270_000))
        self.assertEqual(send(m, 4, reading=proof(270_000, 4, 40_003), **OK), "BLOCKED")
        self.assertEqual(send(m, 5, st=dict.fromkeys(C, 5), **OK), "BLOCKED")

    def test_same_horizon_recheck_and_loss_after_takeover(self):
        m = begin(duration=5, evidence=proof(270_000))
        self.assertEqual(send(m, 4, reading=proof(269_997, 4, 40_003), **OK), "WAIT")
        m.claim(6, reading=None)
        self.assertEqual(send(m, 7, st=dict.fromkeys(C, 7), **OK), "BLOCKED")
        self.assertEqual((m.t0, m.end), (1, 270_001))

    def test_late_service_is_not_timing_success(self):
        for elapsed in (269_999, 270_000, 270_001, 370_001):
            for lapse in (False, True):
                with self.subTest(elapsed=elapsed, lapse=lapse):
                    m = begin(180_001 if lapse else 500_000, evidence=proof(270_000))
                    send(m, 4, **OK)
                    self.assertEqual(send(m, 180_001), "ROLLBACK_REQUIRED")
                    restore = elapsed+1-60_000
                    if lapse:
                        m.claim(restore-1)
                    for at, op in ((restore, "restore"), (restore+1, "stop"), (restore+2, "start")):
                        send(m, at, op, recovery=m.recovery_proof(at))
                    finish = elapsed+1
                    self.assertEqual(send(m, finish, recovery=m.recovery_proof(finish), **OK), "RESTORED_LATE")
                    self.assertEqual((m.t0, m.required, m.back, m.return_by), (1, 180_001, restore, 240_001))
                    self.assertEqual((m.service_restored, m.within_60, m.budget_ok), (True, True, False))
                    self.assertEqual(m.within_window, elapsed <= 270_000)

    def test_expired_or_unresolved_recovery_has_no_effect(self):
        m = begin(180_001)
        send(m, 10, **OK)
        stale = m.recovery_proof(310_000)
        m.claim(310_000)
        self.assertEqual(send(m, 310_000, "restore", recovery=stale), "BLOCKED")
        self.assertEqual(m.required, 180_001)
        self.assertEqual(send(m, 310_000, "restore", recovery=True), "BLOCKED")
        m.unresolved = True
        self.assertEqual(send(m, 310_000, "restore", recovery=m.recovery_proof(310_000)), "BLOCKED")
        self.assertIsNone(m.back)

    def test_earliest_missed_deadline_not_first_callback(self):
        for prior, limit in (({}, 20_000), (dict(http=True), 60_000), (OK, 180_000)):
            m = begin(10)
            send(m, 5, **prior)
            m.claim(310_000)
            self.assertEqual((m.t0, m.required, m.return_by), (1, limit+1, limit+60_001))
            self.assertEqual(send(m, 310_000, st=dict.fromkeys(C, 310_000), **OK), "BLOCKED")
            self.assertFalse(m.budget_ok)

    def test_recovery_truncated_or_interrupted_preserves_original_clocks(self):
        m = begin(10)
        send(m, 4, "restore")
        send(m, 5, "stop")
        self.assertEqual(m.claim(11, 10), m.epoch)
        self.assertEqual(m.generation, 2)
        self.assertEqual(send(m, 12, "start"), "WAIT")
        self.assertEqual(m.claim(21), m.epoch)
        self.assertEqual(m.generation, 3)
        self.assertEqual(send(m, 60_005, **OK), "BLOCKED")
        self.assertEqual(send(m, 60_005, recovery=m.recovery_proof(60_005), **OK), "RESTORED_LATE")
        self.assertEqual((m.back, m.return_by, m.within_60), (4, 60_004, False))

    def test_bound_report_past_valid_and_true_stale_can_coexist(self):
        m = begin()
        for at in (5, 90_003):
            self.assertEqual(send(m, at, report=report(m, at, {1: 4, 2: 5}), **OK), "WAIT")
        current = report(m, 90_004, {1: 4, 2: 5, 3: 90_003, 5: 90_004})
        self.assertEqual(send(m, 90_004, report=current, **OK), "ACCEPTED")
        self.assertEqual(m.latest[1][0], "STALE")
        self.assertEqual(m.latest[2][0], "VALID")

    def test_legacy_receipts_cannot_upgrade_into_verified_history(self):
        m = begin()
        send(m, 5, st={1: 4, 2: 4, 3: 4}, **OK)
        full = report(m, 100_000, {1: 4, 2: 4, 3: 4, 5: 100_000})
        self.assertEqual(send(m, 100_000, report=full, **OK), "WAIT")
        self.assertEqual(m.valid, {5})

    def test_only_trusted_observations_advance_the_clock(self):
        for kind in ("read", "old_writer", "proof"):
            m = begin()
            if kind == "read":
                m.observe(310_000)
            elif kind == "old_writer":
                self.assertEqual(m.event(77, 310_000, "sample"), "BLOCKED")
                self.assertEqual(send(m, 5, st=dict.fromkeys(C, 4), **OK), "ACCEPTED")
                continue
            else:
                m.recovery_proof(310_000)
            self.assertEqual(send(m, 5, st=dict.fromkeys(C, 4), **OK), "BLOCKED")
            self.assertIsNone(m.claim(10))

    def test_other_journal_grants_and_reports_do_not_transfer(self):
        a, b = begin(), begin()
        self.assertEqual(send(b, 5, report=report(a, 5, dict.fromkeys(C, 4)), **OK), "ROLLBACK_REQUIRED")
        self.assertEqual(send(b, 310_000, "restore", recovery=a.recovery_proof(310_000)), "BLOCKED")

    def test_unknown_or_bad_clock_mid_switch_blocks_takeover_and_forward_effects(self):
        for bad in (None, ((0, 0), (3, 3), 270_001, 270_001, 0, ()),
                    ((0, 0), (2, 3), 270_001, 270_001, 1, (270_001,))):
            m = begin(2, evidence=proof(270_000))
            m.claim(3, reading=bad)
            self.assertEqual(send(m, 4, st=dict.fromkeys(C, 3), **OK), "BLOCKED")
            self.assertEqual(send(m, 4, "restore"), "BLOCKED")
            self.assertFalse(m.budget_ok)

    def test_exact_rollback_deadline_can_still_be_observed_late_under_new_authority(self):
        m = begin()
        for t, op in ((5, "restore"), (6, "stop"), (7, "start")):
            send(m, t, op)
        self.assertEqual(send(m, 60_005, http=True), "BLOCKED")
        self.assertEqual(send(m, 60_006, **OK), "BLOCKED")
        self.assertEqual(send(m, 60_006, recovery=m.recovery_proof(60_006), **OK), "RESTORED_LATE")
        self.assertEqual((m.return_by, m.within_60, m.budget_ok), (60_005, False, False))

    def test_false_valid_claim_is_fatal_even_with_history(self):
        for stamp, age in ((1, 100_000), (2, 99_999), (100_002, -1), (4, 99_997),
                           (10_001, 90_000), (100_000, 8), (True, 1), (100_000, True)):
            m = begin()
            send(m, 5, report=report(m, 5, {1: 4, 2: 4, 3: 4}), **OK)
            full = report(m, 100_001, dict.fromkeys(C, 100_000))
            bad = replace(full, rows=((1, "VALID", stamp, age),) + full.rows[1:])
            self.assertEqual(send(m, 100_001, report=bad, **OK), "ROLLBACK_REQUIRED")
            self.assertNotIn(5, m.valid)

    def test_missing_wrong_or_unbound_report_cannot_close(self):
        for issue in ("sender", "action", "sampled", "disabled", "missing", "duplicate", "bool", "lift4",
                      "stale", "unknown", "rewind", "mixed", "omitted"):
            with self.subTest(issue=issue):
                m = begin()
                send(m, 5, report=report(m, 5, dict.fromkeys(C, 4)))
                r = report(m, 6, dict.fromkeys(C, 6))
                bad = dict(sender=None, action="A", sampled=5, disabled=1)
                row = {"bool": (True, "VALID", 6, 0), "lift4": (4, "VALID", 6, 0),
                       "stale": (1, "STALE", 6, 0), "unknown": (1, "UNKNOWN", 6, 0),
                       "rewind": (1, "VALID", 3, 3)}
                if issue in bad:
                    r = replace(r, **{issue: bad[issue]})
                elif issue in row:
                    r = replace(r, rows=(row[issue],)+r.rows[1:])
                elif issue == "missing":
                    r = replace(r, rows=r.rows[:-1])
                elif issue == "duplicate":
                    r = replace(r, rows=r.rows[:-1]+r.rows[:1])
                elif issue == "omitted":
                    r = None
                self.assertEqual(send(m, 6, report=r, st={1: 6} if issue == "mixed" else None, **OK),
                                 "ROLLBACK_REQUIRED")

    def test_stale_without_valid_history_and_cross_release_not_accepted(self):
        m = begin()
        send(m, 5, report=report(m, 5, {}), **OK)
        b = report(m, 100_000, {1: 3, 2: 100_000, 3: 100_000, 5: 100_000})
        self.assertEqual(send(m, 100_000, report=b, **OK), "WAIT")
        self.assertNotIn(1, m.valid)
        for at, op in ((100_001, "restore"), (100_002, "stop"), (100_003, "start")):
            send(m, at, op)
        self.assertFalse(m.valid)
        self.assertEqual(send(m, 100_004, report=b, **OK), "BLOCKED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
