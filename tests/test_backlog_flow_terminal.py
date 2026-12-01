"""Terminal FLUX journals, synthetic ports only; no GitHub request or ref deletion."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch
from scripts import backlog_compaction as c


class TestFlowTerminal(unittest.TestCase):
    def setUp(self):
        self.current = "a" * 40
        self.commit = "b" * 40
        self.generation = "2026-12-01T01:00:00Z"
        self.live = {"issue": {"number": 9000, "closed_at": self.generation,
                               "body": "target", "comments": 0}, "comments": []}
        self.manifest = {"snapshot": deepcopy(self.live)}
        self.manifest["snapshot"]["issue"]["body"] = "original"
        self.raw = c.encode(self.manifest)
        self.receipt = c.sha256(self.raw) + " " + self.commit
        self.append(c.UNIT_ADMITTED + self.receipt)
        self.append(c.UNIT_DONE + self.receipt)
        self.review = {"action": "purge", "number": 9000, "generation": self.generation,
                       "stage_sha": self.commit, "manifest_sha256": c.sha256(self.raw),
                       "main_sha": self.current, "reviewed": True, "reason": "no new knowledge",
                       "evidence": []}
        self.api = Mock()
        self.api.replace_body.side_effect = self.replace_body
        self.stage = Mock()
        self.stage.remote_head.return_value = self.commit
        self.stage.purge.side_effect = self.remove_ref
        mocks = patch.multiple(c, snapshot=lambda *_: deepcopy(self.live),
                               main_guard=Mock(), unit_key=lambda _: "key",
                               unit_bound_stage=lambda *_: (self.raw, self.manifest),
                               unit_reconcile=self.reconcile, unit_mark=self.mark,
                               same_after_write=lambda a, b: a == b,
                               expected_change=self.expected_change)
        mocks.start()
        self.addCleanup(mocks.stop)

    def append(self, body):
        self.live["comments"].append({"body": body, "user": dict(c.UNIT_BOT)})
        self.live["issue"]["comments"] += 1

    def mark(self, api, n, before, marker):
        self.assertEqual(before, self.live)
        self.append(marker)
        return deepcopy(self.live)

    def replace_body(self, n, body):
        self.live["issue"]["body"] = body

    def expected_change(self, before, after, *, body):
        before = deepcopy(before)
        before["issue"]["body"] = body
        self.assertEqual(before, after)

    def remove_ref(self, key, commit):
        self.assertEqual((key, commit), ("key", self.commit))
        self.stage.remote_head.return_value = None

    def reconcile(self, manifest, clean, *, restoring=False):
        self.assertEqual(manifest, self.manifest)
        actual = clean["issue"]["body"]
        c.require(actual in ("original", "target"), "unit text divergence")
        target = "original" if restoring else "target"
        return ([], 1) if actual == target else ([(None, target)], 0)

    def purge(self):
        return c.unit_purge(self.api, self.stage, self.review, self.current)

    def test_admission_marker_allowed_by_real_write_port(self):
        api = c.WriteAPI("synthetic")
        marker = c.UNIT_ADMITTED + self.receipt
        with patch.object(api, "_request", return_value={"body": marker}) as request:
            self.assertEqual(api.mark(9000, marker), {"body": marker})
            request.assert_called_once_with("POST", "/issues/9000/comments", 201, {"body": marker})
            with self.assertRaises(c.Refusal):
                api.mark(9000, "unrelated marker")
            request.assert_called_once()

    def test_purge_admitted_journal_and_idempotent_terminal(self):
        result = self.purge()
        self.assertEqual(result["status"], "UNIT_PURGED")
        self.assertFalse(result["physical_erasure_proven"])
        self.assertEqual(result["staging_bytes"], 0)
        self.assertEqual(c.unit_split(self.live)[1][-1], c.UNIT_PURGED + self.receipt)
        terminal = deepcopy(self.live)
        self.assertEqual(self.purge()["status"], "UNIT_PURGED")
        self.assertEqual(self.live, terminal)
        self.stage.purge.assert_called_once_with("key", self.commit)

    def test_missing_ack_after_simulated_ref_deletion_resumes(self):
        def lost(key, commit):
            self.remove_ref(key, commit)
            raise c.Refusal("ambiguous deletion acknowledgement")
        self.stage.purge.side_effect = lost
        with self.assertRaisesRegex(c.Refusal, "ambiguous deletion"):
            self.purge()
        self.assertTrue(c.unit_split(self.live)[1][-1].startswith(c.UNIT_PURGE_START))
        self.assertEqual(self.purge()["status"], "UNIT_PURGED")
        self.stage.purge.assert_called_once()

    def test_purge_refuses_pending_or_unapproved_or_forged_admission(self):
        self.live["issue"]["body"] = "original"
        with self.assertRaisesRegex(c.Refusal, "unit not received"):
            self.purge()
        self.live["issue"]["body"] = "target"
        self.review["reviewed"] = False
        with self.assertRaisesRegex(c.Refusal, "invalid Backlog review"):
            self.purge()
        self.review["reviewed"] = True
        self.live["comments"][0]["body"] = c.UNIT_ADMITTED + "f" * 64 + " " + self.commit
        with self.assertRaisesRegex(c.Refusal, "unit admission receipt drift"):
            self.purge()
        self.stage.purge.assert_not_called()

    def test_restore_with_admission_retains_stage_and_is_idempotent(self):
        self.review["action"] = "restore"
        for _ in range(2):
            result = c.unit_restore(self.api, self.stage, self.review, self.current)
            self.assertEqual(result["status"], "UNIT_RESTORED")
            self.assertTrue(result["staging_retained"])
        self.api.replace_body.assert_called_once_with(9000, "original")
        self.stage.purge.assert_not_called()
        self.assertEqual(c.unit_split(self.live)[1][-1], c.UNIT_RESTORED + self.receipt)

    def test_prior_main_review_requires_exact_started_purge(self):
        old = self.current
        self.current = "d" * 40
        with self.assertRaisesRegex(c.Refusal, "prior-main review"):
            self.purge()
        self.stage.purge.assert_not_called()
        self.current = old
        def lost(key, commit):
            self.remove_ref(key, commit)
            raise c.Refusal("ambiguous deletion acknowledgement")
        self.stage.purge.side_effect = lost
        with self.assertRaisesRegex(c.Refusal, "ambiguous deletion"):
            self.purge()
        self.current = "d" * 40
        self.assertEqual(self.purge()["status"], "UNIT_PURGED")
        self.assertEqual(self.purge()["status"], "UNIT_PURGED")
        self.stage.purge.assert_called_once()

    def test_prior_main_review_with_changed_evidence_refused(self):
        self.review["evidence"] = [{"path": "AGENTS.md", "sha256": c.sha256(b"old")}]
        def lost(key, commit):
            self.remove_ref(key, commit)
            raise c.Refusal("ambiguous deletion acknowledgement")
        self.stage.purge.side_effect = lost
        with self.assertRaisesRegex(c.Refusal, "ambiguous deletion"):
            c.unit_purge(self.api, self.stage, self.review, self.current, evidence_at=lambda *_: b"old")
        with self.assertRaisesRegex(c.Refusal, "canonical evidence changed"):
            c.unit_purge(self.api, self.stage, self.review, "d" * 40, evidence_at=lambda *_: b"new")
        self.assertFalse(c.unit_split(self.live)[1][-1].startswith(c.UNIT_PURGED))

    def test_flow_terminal_recognizes_pending_and_purged_without_reopening(self):
        def lost(key, commit):
            self.remove_ref(key, commit)
            raise c.Refusal("ambiguous deletion acknowledgement")
        self.stage.purge.side_effect = lost
        with self.assertRaisesRegex(c.Refusal, "ambiguous deletion"):
            self.purge()
        self.assertEqual(c.flow_purge_terminal(self.live, None)["status"], "FLOW_PURGE_PENDING")
        self.assertEqual(self.purge()["status"], "UNIT_PURGED")
        self.assertEqual(c.flow_purge_terminal(self.live, None)["status"], "FLOW_PURGED")
        with self.assertRaisesRegex(c.Refusal, "journal state conflict"):
            c.flow_purge_terminal(self.live, self.commit)
        self.live["issue"]["body"] = "diverged"
        with self.assertRaisesRegex(c.Refusal, "journal state conflict"):
            c.flow_purge_terminal(self.live, None)
