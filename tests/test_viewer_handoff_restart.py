"""Offline checks for stale observations, timing evidence and replay across journals."""
from dataclasses import replace
from pathlib import Path
from runpy import run_path
import unittest

SOURCE = Path(__file__).with_name("test_viewer_handoff_simulation.py")
API = run_path(str(SOURCE))
STEPS = ("prepare", "stop", "start", "restore", "stop", "start")
OK = dict(http=True, feed=(1, 2, 3, 5))


def begin(n, api=API):
    m = api["Experiment"]()
    key = m.claim(0, 20)
    for t, op in enumerate(STEPS[:n]):
        if m.event(key, t, op) == "BLOCKED":
            raise AssertionError("setup")
    return m, key


def state(m):
    return (m.live, m.expected, tuple(m.log), m.lost, m.last, m.watermark,
            m.need_seen, m.t0, m.back, m.return_by, m.end, m.phase)


class Evidence(unittest.TestCase):
    def test_loss_survives_snapshot_refusal_and_takeover(self):
        for cut in range(1, 7):
            op = STEPS[cut] if cut < 6 else "sample"
            for reading in (None, ((0, 0), (10, 10), 300_001, 300_001, 1, [300_001]),
                            ((0, 0), (10, 10), 300_000, 300_000, 0, [])):
                with self.subTest(cut=cut, reading=reading):
                    m, key = begin(cut)
                    prior = m.observe(9)
                    effects = (m.live, tuple(m.log))
                    self.assertEqual(m.event(key, 10, op, seen=prior, reading=reading), "BLOCKED")
                    self.assertTrue(m.lost)
                    for at in (11, 20):
                        if at == 20:
                            key = m.claim(at)
                        self.assertEqual(m.event(key, at, op, seen=m.observe(at)), "BLOCKED")
                        self.assertEqual(effects, (m.live, tuple(m.log)))
                    self.assertTrue(m.lost)

    def test_older_committed_revision_also_preserves_loss(self):
        m, key = begin(1)
        old = m.observe(1)
        m.event(key, 2, "stop")
        self.assertEqual(m.event(key, 3, "start", seen=old, reading=None), "BLOCKED")
        self.assertTrue(m.lost)
        self.assertEqual(m.event(key, 4, "start", seen=m.observe(4)), "BLOCKED")

    def test_refused_seen_alone_allows_one_verified_retry(self):
        m, key = begin(2)
        self.assertEqual(m.event(key, 10, "start", seen=m.observe(9)), "BLOCKED")
        self.assertFalse(m.lost)
        self.assertEqual(m.event(key, 11, "start"), "BLOCKED")
        self.assertEqual(m.event(key, 12, "start", seen=m.observe(12)), "WAIT")
        self.assertEqual(m.event(key, 13, "start"), "BLOCKED")
        self.assertEqual(m.log.count("start"), 1)

    def test_grant_reading_with_an_expired_writer(self):
        m, old = begin(1)
        fresh = m.claim(20, 100, reading=None)
        self.assertTrue(m.lost)
        for key in old, fresh:
            self.assertEqual(m.event(key, 21, "stop", seen=m.observe(21)), "BLOCKED")
        self.assertEqual(m.log, ["prepare"])

    def test_rejected_envelopes_do_not_poison_an_active_writer(self):
        m, stale = begin(1)
        key = m.claim(20)
        other, _ = begin(1)
        for writer, at, seen in ((stale, 500_000, None), (True, 22, None), (key, True, None),
                                 (key, 19, None), (key, 22, (True, m.live)),
                                 (key, 22, (21, replace(m.live, proof=1))),
                                 (key, 22, other.observe(21)), (key, 22, (22, "forged"))):
            with self.subTest(writer=writer, at=at, seen=seen):
                original = state(m)
                self.assertEqual(m.event(writer, at, "stop", seen=seen, reading=None), "BLOCKED")
                self.assertEqual(state(m), original)
        self.assertEqual(m.event(key, 21, "stop"), "start")

    def test_loss_cannot_be_repaired_with_the_original_schedule(self):
        m, key = begin(2)
        self.assertEqual(m.event(key, 10, "start", seen=m.observe(9), reading=None), "BLOCKED")
        same = ((0, 0), (11, 11), 300_000, 300_000, 1, (300_000,))
        self.assertEqual(m.event(key, 11, "start", seen=m.observe(11), reading=same), "BLOCKED")
        self.assertTrue(m.lost)

    def test_ordinal_arithmetic_cannot_forge_a_successor(self):
        m, old = begin(1)
        writer = m.claim(20)
        original = state(m)
        self.assertEqual(m.event(old+1, 22, "stop", reading=None), "BLOCKED")
        self.assertEqual(state(m), original)
        self.assertEqual(m.event(writer, 21, "stop"), "start")

    def test_relabeling_a_timestamp_never_refreshes_a_stale_read(self):
        m, key = begin(2)
        seen = m.observe(8)
        self.assertEqual(m.event(key, 10, "start", seen=seen), "BLOCKED")
        original = state(m)
        self.assertEqual(m.event(key, 11, "start", seen=(11, seen[1])), "BLOCKED")
        self.assertEqual(state(m), original)
        self.assertEqual(m.event(key, 11, "start", seen=m.observe(11)), "WAIT")

    def test_takeover_cannot_reuse_a_predecessors_same_tick_read(self):
        m, _ = begin(2)
        prior = m.observe(20)
        current = m.claim(20)
        self.assertEqual(m.event(current, 20, "start", seen=prior), "BLOCKED")
        self.assertEqual(m.event(current, 20, "start", seen=m.observe(20)), "WAIT")

    def test_recovery_fields_alone_do_not_issue_authority(self):
        m, _ = begin(5)
        token = m.claim(20, 400_000)
        forged = API["Recovery"](token, 70_000, m.expected)
        self.assertEqual(m.event(token, 70_000, "start", recovery=forged), "BLOCKED")
        self.assertEqual(m.event(token, 70_000, "start", recovery=m.recovery_proof(70_000)), "WAIT")

    def test_loss_does_not_let_a_grant_resume_forward_work(self):
        m, key = begin(2)
        m.event(key, 10, "start", seen=m.observe(9), reading=None)
        self.assertEqual(m.event(key, 11, "start", seen=m.observe(11),
                                 recovery=m.recovery_proof(11)), "BLOCKED")
        self.assertEqual(m.event(key, 12, "restore", seen=m.observe(12),
                                 recovery=m.recovery_proof(12)), "start")
        self.assertEqual(m.event(key, 13, "start"), "BLOCKED")
        self.assertEqual(m.event(key, 14, "start", recovery=m.recovery_proof(14)), "WAIT")
        self.assertEqual(m.event(key, 15, "sample", recovery=m.recovery_proof(15), **OK), "RESTORED_LATE")
        self.assertFalse(m.budget_ok)


class Restart(unittest.TestCase):
    def test_reconstructed_report_on_a_fresh_import(self):
        old, _ = begin(3)
        api = run_path(str(SOURCE))
        m, key = begin(3, api)
        rows = tuple((n, "VALID", 9, 1) for n in API["CHANNELS"])
        foreign = api["Report"](old.live.instances[0].guid, "B", 10, rows)
        self.assertNotEqual(m.event(key, 10, "sample", report=foreign, **OK), "ACCEPTED")
        self.assertFalse(m.valid)
        self.assertNotEqual(old.live.instances[0].guid, m.live.instances[0].guid)

    def test_reconstructed_vacant_snapshot_and_grant(self):
        old, _ = begin(5)
        api = run_path(str(SOURCE))
        m, _ = begin(5, api)
        old_key = old.claim(20, 400_000)
        key = m.claim(20, 400_000)
        view = api["View"](**vars(old.live))
        self.assertNotEqual(view.journal, m.live.journal)
        self.assertNotEqual(old_key, key)
        original = state(m)
        self.assertEqual(m.event(old_key, 21, "start", reading=None), "BLOCKED")
        self.assertEqual(m.event(key, 21, "start", seen=(21, view), reading=None), "BLOCKED")
        self.assertEqual(m.event(key, 21, "start", recovery=api["Recovery"](key, 21, view)), "BLOCKED")
        self.assertEqual(state(m), original)
        self.assertEqual(m.event(key, 21, "start", seen=m.observe(21)), "WAIT")

    def test_new_grant_cannot_impersonate_an_old_ordinal(self):
        m, key = begin(2)
        self.assertNotEqual(key, 1)
        self.assertEqual(m.event(1, 10, "start"), "BLOCKED")
        second = m.claim(20)
        self.assertGreater(second, key)
        self.assertEqual(m.event(key, 21, "start"), "BLOCKED")
        self.assertEqual(m.event(second, 21, "start"), "WAIT")


if __name__ == "__main__":
    unittest.main(verbosity=2)
