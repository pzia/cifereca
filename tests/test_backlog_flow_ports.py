"""Synthetic integration of FLUX with the shared #8564 ports; no network."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from scripts import backlog_compaction as c, backlog_flow as f


class TestFlowPorts(unittest.TestCase):
    def test_exact_rest_allowlist(self):
        api = c.ReadOnlyAPI("synthetic")
        with patch.object(api, "_request", return_value=[]) as request:
            self.assertEqual(f.flow_page(api, f.CUTOFF, 1, 5), [])
            path = "/issues?state=closed&sort=updated&direction=asc&per_page=5&since=2026-12-01T00%3A00%3A00Z&page=1"
            request.assert_called_once_with("GET", path, 200)
            for bad in (path + "&x=1", path.replace("page=1", "page=0"),
                        path.replace("per_page=5", "per_page=100"), path.replace("12-01", "13-01"),
                        path.replace("sort=updated", "sort=created"), path.replace("%3A", ":")):
                with self.assertRaises(c.Refusal):
                    api.get(bad)
            request.assert_called_once()
            api.get("/issues?state=closed&sort=created&direction=asc&per_page=5&page=1")
            self.assertEqual(request.call_count, 2)

    def set_up_remote(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        paths = {name: root / name for name in ("remote", "a", "b", "reader")}
        for path in paths.values():
            path.mkdir()
        remote = c.GitStage(str(paths["remote"]))
        stages = [c.GitStage(str(paths[name])) for name in ("a", "b", "reader")]
        for stage in stages:
            stage.remote = remote.directory
        return stages

    def proposal(self, revision=None, turn="recent"):
        state = f.new_cursor(c)
        state["turn"] = turn
        raw = c.encode(state)
        return {"status": "FLOW_CURSOR_PROPOSAL", "cursor_key": f.CURSOR_KEY,
                "expected_revision": revision, "next_cursor": raw, "cursor_bytes": len(raw),
                "destruction_enabled": False, "results": []}

    def receive(self, stage, proposal, accept=lambda _: True):
        return f.receive_cursor(proposal, engine=c, stage=stage, accept=accept)

    def test_shared_cursor_isolation_and_fresh_read(self):
        a, _, reader = self.set_up_remote()
        a.advance_cursor(None, 1)
        stock = a.remote_head("cursor-v2")
        stock_raw = a.read_remote("cursor-v2", stock)
        x = self.receive(a, self.proposal())
        self.assertEqual(f.load_cursor(c, reader), (self.proposal()["next_cursor"], x))
        y = self.receive(a, self.proposal(x, "replay"))
        self.assertNotEqual(x, y)
        self.assertEqual(f.load_cursor(c, reader), (self.proposal(x, "replay")["next_cursor"], y))
        self.assertEqual(reader.read_remote("cursor-v2", stock), stock_raw)
        with self.assertRaises(c.Refusal):
            a.purge(f.CURSOR_KEY, y)
        with self.assertRaises(c.Refusal):
            a.publish(f.CURSOR_KEY, b"invalid")
        for raw in (b"", b"x" * 4097, "not bytes"):
            with self.assertRaises(c.Refusal):
                a.replace_flow_cursor(y, raw)
        self.assertEqual(reader.remote_head(f.CURSOR_KEY), y)

    def test_actual_git_lease_race_between_check_and_push(self):
        a, b, reader = self.set_up_remote()
        x = self.receive(a, self.proposal())
        original = a.make_commit
        winner = []
        def race(raw):
            winner.append(self.receive(b, self.proposal(x, "replay")))
            return original(raw)
        with patch.object(a, "make_commit", side_effect=race):
            with self.assertRaises(c.Refusal):
                self.receive(a, self.proposal(x))
        self.assertEqual(reader.remote_head(f.CURSOR_KEY), winner[0])

    def test_actual_git_lost_ack_recovery(self):
        a, _, reader = self.set_up_remote()
        original = a.replace_flow_cursor
        def lose(*args):
            original(*args)
            raise c.Refusal("ambiguous acknowledgement")
        with patch.object(a, "replace_flow_cursor", side_effect=lose) as call:
            with self.assertRaises(c.Refusal):
                self.receive(a, self.proposal())
            call.assert_called_once()
        raw, revision = f.load_cursor(c, reader)
        self.assertEqual(raw, self.proposal()["next_cursor"])
        self.receive(a, self.proposal(revision, "replay"))

    def test_compiled_gate_closed(self):
        with self.assertRaises(c.Refusal):
            f.workflow_context({"BACKLOG_FLOW_CURSOR_ENABLED": "true"}, "a" * 40, c)

    def test_create_race_after_accept(self):
        a, b, reader = self.set_up_remote()
        def race(_):
            self.receive(b, self.proposal(turn="replay"))
            return True
        with self.assertRaises(c.Refusal):
            self.receive(a, self.proposal(), accept=race)
        self.assertEqual(f.load_cursor(c, reader)[0], self.proposal(turn="replay")["next_cursor"])

    def test_stale_refused_before_accept(self):
        a, _, reader = self.set_up_remote()
        x = self.receive(a, self.proposal())
        accept = Mock(return_value=True)
        with self.assertRaises(c.Refusal):
            self.receive(a, self.proposal(turn="replay"), accept=accept)
        accept.assert_not_called()
        self.assertEqual(reader.remote_head(f.CURSOR_KEY), x)

    def test_rejection_invalid_and_deferred_leave_ref_absent(self):
        a, _, reader = self.set_up_remote()
        with self.assertRaises(c.Refusal):
            self.receive(a, self.proposal(), accept=lambda _: False)
        for proposal in (dict(self.proposal(), cursor_key="cursor-v2"),
                         dict(self.proposal(), next_cursor=b"{}", cursor_bytes=2),
                         dict(self.proposal(), destruction_enabled=True)):
            with self.assertRaises(c.Refusal):
                self.receive(a, proposal)
        accept = Mock()
        self.assertIsNone(self.receive(a, {"status": "FLOW_BUDGET_DEFERRED", "next_cursor": None}, accept=accept))
        accept.assert_not_called()
        self.assertIsNone(reader.remote_head(f.CURSOR_KEY))
        self.assertIsNone(reader.remote_head("cursor-v2"))

    def test_readback_drift_refused(self):
        a, b, reader = self.set_up_remote()
        original = a.read_remote
        def drift(key, commit):
            raw = original(key, commit)
            b.replace_flow_cursor(commit, self.proposal(turn="replay")["next_cursor"])
            return raw
        with patch.object(a, "read_remote", side_effect=drift):
            with self.assertRaises(c.Refusal):
                self.receive(a, self.proposal())
        self.assertEqual(f.load_cursor(c, reader)[0], self.proposal(turn="replay")["next_cursor"])

    def test_workflow_context_and_closed_entrypoint(self):
        current = "a" * 40
        api, stage, accept = Mock(), Mock(), Mock()
        with self.assertRaises(c.Refusal):
            f.run_flow({}, current, f.CUTOFF, engine=c, api=api, stage=stage, accept=accept)
        self.assertEqual(api.mock_calls, [])
        self.assertEqual(stage.mock_calls, [])
        accept.assert_not_called()
        env = {"BACKLOG_FLOW_CURSOR_ENABLED": "true", "GITHUB_ACTIONS": "true",
               "GITHUB_REPOSITORY": c.REPO, "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
               "GITHUB_SHA": current, "GITHUB_WORKFLOW_REF": c.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
               "GITHUB_EVENT_NAME": "schedule"}
        with patch.object(f, "FLOW_CURSOR_WRITES_ENABLED", True):
            self.assertEqual(f.workflow_context(env, current, c), "schedule")
            self.assertEqual(f.workflow_context(dict(env, BACKLOG_STOCK_ENABLED="true",
                                                    BACKLOG_STOCK_PURGE_ENABLED="true"), current, c), "schedule")
            for k, v in (("GITHUB_REF", "refs/heads/test"), ("GITHUB_RUN_ATTEMPT", "2"),
                         ("BACKLOG_UNIT_ENABLED", "true"), ("BACKLOG_LEGACY_3205_ENABLED", "true"),
                         ("GITHUB_EVENT_NAME", "push"),
                         ("GITHUB_EVENT_NAME", "workflow_dispatch")):
                with self.assertRaises(c.Refusal):
                    f.workflow_context(dict(env, **{k: v}), current, c)

    def test_budget_and_terminal_refusals(self):
        engine = Mock(MAX_PAGES=20, require=c.require, Refusal=c.Refusal, UNIT_SCAN_REFUSALS={"no unit gain"})
        self.assertEqual(f.snapshot_budget(engine, Mock(remaining=300)), 132)
        with self.assertRaises(c.Refusal):
            f.snapshot_budget(engine, Mock(remaining=True))
        for reason in f.FLOW_TERMINAL_REFUSALS | {"no unit gain"}:
            with patch.object(f, "inspect", side_effect=c.Refusal(reason)):
                self.assertEqual(f.observe(9000, engine=engine)["status"], "REFUSED")
        with patch.object(f, "inspect", side_effect=c.Refusal("GitHub request failed; do not retry mutations")):
            with self.assertRaises(c.Refusal):
                f.observe(9000, engine=engine)


# Synthetic adapter fixtures (no transport). Exact Git ports are tested above.
from scripts.backlog_flow import (CUTOFF, PAGE_SIZE, CURSOR_KEY, observe, inspect,
    cursor_step, cursor_decode, new_cursor, flow_page, in_scope, measurement, gain_summary)


class Refusal(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Refusal(reason)


class TestFlow(unittest.TestCase):
    def setUp(self):
        self.e = Mock(REPO="pzia/cifereca", UNIT_EXCLUDED={8564},
                      UNIT_SCAN_REFUSALS={"no unit gain"}, UNIT_DONE="done ",
                      Refusal=Refusal)
        self.e.require.side_effect = require
        self.e.number.side_effect = lambda n: n if type(n) is int and n > 0 else require(False, "id")
        self.e.timestamp.side_effect = lambda s: s
        self.row = {"number": 9000, "state": "closed", "closed_at": "2026-12-01T01:00:00Z"}
        self.live = {"issue": self.row, "comments": []}
        self.e.snapshot.return_value = self.live
        self.e.unit_key.return_value = "key"
        self.e.flow_purge_terminal.return_value = None
        self.e.unit_plan.return_value = {"manifest": 1}
        self.e.encode.return_value = b"manifest"
        self.e.sha256.return_value = "digest"
        self.e.unit_reconcile.return_value = ([(None, "target")], 0)
        self.e.unit_admission_tail.side_effect = c.unit_admission_tail
        self.stage = Mock(remote="origin")
        self.stage.run.return_value = b""
        self.stage.remote_head.return_value = None
        self.e.stage_ref.return_value = "refs/heads/staging/backlog/issue-9000-key"
        self.e.checked_sha.side_effect = lambda v: v
        self.ports = dict(engine=self.e, api=Mock(), stage=self.stage, excluded={9001})
        self.event = {"action": "closed", "repository": {"full_name": self.e.REPO}, "issue": self.row}

    def test_duplicate_observation_is_same_preview(self):
        first = observe(9000, **self.ports)
        self.assertEqual(first, observe(9000, **self.ports))
        self.assertEqual(first["status"], "FLOW_PREVIEW")
        self.assertFalse(first["authorization_verified"])
        self.e.unit_apply.assert_not_called()
        self.stage.publish.assert_not_called()
        self.stage.remote_head.assert_not_called()
        self.assertEqual(self.stage.run.call_count, 4)

    def test_invalid_event_refuses_before_exclusions(self):
        self.e.unit_event_number.side_effect = Refusal("invalid unit closure event")
        with patch.object(f, "workflow_context", return_value="issues"):
            with self.assertRaises(Refusal):
                f.run_flow({}, "a" * 40, CUTOFF, engine=self.e, api=self.ports["api"],
                           stage=self.stage, accept=Mock())
        self.e.stock_exclusions.assert_not_called()
        self.e.snapshot.assert_not_called()

    def test_protected_event_no_remote_access(self):
        self.e.unit_event_number.return_value = 874
        with patch.object(f, "workflow_context", return_value="issues"):
            result = f.run_flow({}, "a" * 40, CUTOFF, engine=self.e, api=self.ports["api"],
                                stage=self.stage, accept=Mock())
        self.assertEqual(result["status"], "EXCLUDED")
        self.e.stock_exclusions.assert_not_called()
        self.e.snapshot.assert_not_called()
        self.stage.assert_not_called()

    def test_protected(self):
        for n in (874, 3205, 8418, 8564, 9001):
            self.assertEqual(inspect(n, **self.ports)["status"], "EXCLUDED")
        self.e.snapshot.assert_not_called()

    def test_boundary_and_reopen(self):
        for patch in ({"closed_at": CUTOFF}, {"state": "open", "closed_at": None}):
            self.e.snapshot.return_value = {"issue": dict(self.row, **patch), "comments": []}
            self.assertEqual(inspect(9000, **self.ports)["status"], "EXCLUDED")
        self.e.unit_plan.assert_not_called()

    def test_existing_generation(self):
        commit = "a" * 40
        self.stage.run.return_value = (commit + "\t" + self.e.stage_ref.return_value + "\n").encode()
        self.e.unit_bound_stage.return_value = (b"manifest", {"manifest": 1})
        self.e.unit_split.return_value = (self.live, [])
        self.assertEqual(inspect(9000, **self.ports)["status"], "FLOW_RECONCILE")
        self.e.unit_plan.assert_not_called()
        self.e.unit_split.return_value = (self.live, ["done digest " + commit])
        self.e.unit_reconcile.return_value = ([], 1)
        self.assertEqual(inspect(9000, **self.ports)["status"], "FLOW_DONE")


    def test_terminal_observation_never_replans(self):
        for status in ("FLOW_PURGE_PENDING", "FLOW_PURGED"):
            terminal = {"number": 9000, "status": status, "destruction_enabled": False}
            self.e.flow_purge_terminal.return_value = terminal
            self.assertEqual(inspect(9000, **self.ports), terminal)
            self.e.flow_purge_terminal.assert_called_with(self.live, None)
        self.e.unit_plan.assert_not_called()
        self.e.unit_apply.assert_not_called()
        self.stage.publish.assert_not_called()

    def test_previous_generation(self):
        self.stage.run.return_value = ("a" * 40 + "\trefs/heads/staging/backlog/issue-9000-old\n").encode()
        with self.assertRaises(Refusal):
            inspect(9000, **self.ports)
        self.e.unit_plan.assert_not_called()

    def test_drift(self):
        self.e.snapshot.side_effect = [self.live, {"issue": dict(self.row, state="open")}]
        with self.assertRaises(Refusal):
            inspect(9000, **self.ports)

    def test_refusal_and_transport(self):
        self.e.unit_plan.side_effect = Refusal("no unit gain")
        self.assertEqual(observe(9000, **self.ports)["status"], "REFUSED")
        self.e.unit_plan.side_effect = Refusal("GitHub request failed; do not retry mutations")
        with self.assertRaises(Refusal):
            observe(9000, **self.ports)

class TestCycle(unittest.TestCase):
    def setUp(self):
        import json
        import hashlib
        self.e = Mock(REPO="pzia/cifereca", UNIT_EXCLUDED={8564}, MAX_PAGES=20,
                      UNIT_SCAN_REFUSALS={"no unit gain"}, Refusal=Refusal)
        self.e.require.side_effect = require
        self.e.number.side_effect = lambda n: n if type(n) is int and n > 0 else require(False, "id")
        self.e.timestamp.side_effect = lambda s: s
        self.e.checked_sha.side_effect = lambda s: s if s == "a" * 40 else require(False, "sha")
        self.e.strict_json.side_effect = json.loads
        self.e.encode.side_effect = lambda x: json.dumps(x, sort_keys=True, separators=(",", ":")).encode()
        self.e.exact_keys.side_effect = lambda obj, keys: require(type(obj) is dict and set(obj) == set(keys), "keys")
        self.e.metrics.side_effect = lambda texts: {"bytes": sum(len(t.encode()) for t in texts)}
        self.e.UNIT_ADMISSION_BYTES = c.UNIT_ADMISSION_BYTES
        self.e.issue_texts.side_effect = lambda snap: [snap["issue"]["body"]] + [c["body"] for c in snap["comments"]]
        self.e.unit_replacement.side_effect = lambda t, n: "stub"
        self.e.sha256.side_effect = lambda b: hashlib.sha256(b).hexdigest()
        self.api = Mock(remaining=300)
        self.stage = Mock()
        self.rows = [{"number": n, "state": "closed", "closed_at": "2026-12-01T01:00:00Z"}
                     for n in range(9000, 9005)]
        self.now = "2026-12-01T03:00:00Z"
        self.read = Mock(return_value=self.rows)
        self.ports = dict(engine=self.e, api=self.api, stage=self.stage, excluded={9004}, read_page=self.read)

    def test_cursor_roundtrip_and_identity(self):
        raw = self.e.encode(new_cursor(self.e))
        self.assertEqual(cursor_decode(raw, self.e), new_cursor(self.e))
        for change in ({"repository": "other"}, {"version": True}, {"turn": "stock"}):
            with self.assertRaises(Refusal):
                cursor_decode(self.e.encode(dict(new_cursor(self.e), **change)), self.e)
        with self.assertRaises(Refusal):
            cursor_decode(raw + b" ", self.e)

    def test_budget_closed(self):
        self.api.remaining = 0
        r = cursor_step(None, None, self.now, **self.ports)
        self.assertEqual(r["status"], "FLOW_BUDGET_DEFERRED")
        self.assertIsNone(r["next_cursor"])
        self.read.assert_not_called()

    def test_partial_queue_and_alternation(self):
        from unittest.mock import patch
        def consume(n, **ports):
            self.api.remaining -= 100
            return {"number": n, "status": "FLOW_PREVIEW"}
        with patch.object(f, "observe", side_effect=consume):
            a = cursor_step(None, None, self.now, **self.ports)
            self.assertEqual([x["number"] for x in a["results"]], [9000, 9001])
            state = cursor_decode(a["next_cursor"], self.e)
            self.assertEqual(state["recent"]["pending"], [9002, 9003])
            self.assertEqual(state["turn"], "replay")
            self.api.remaining = 300
            self.read.return_value = []
            b = cursor_step(a["next_cursor"], "a" * 40, self.now, **self.ports)
            self.api.remaining = 300
            c = cursor_step(b["next_cursor"], "a" * 40, self.now, **self.ports)
            self.assertEqual([x["number"] for x in c["results"]], [9002, 9003])
            self.assertEqual(self.read.call_count, 2)
            self.assertEqual(cursor_decode(c["next_cursor"], self.e)["recent"]["page"], 2)
            self.assertEqual(c["expected_revision"], "a" * 40)
            self.assertEqual(c["cursor_key"], CURSOR_KEY)

    def test_recent_overlap_and_fixed_replay(self):
        self.read.return_value = []
        a = cursor_step(None, None, self.now, **self.ports)
        state = cursor_decode(a["next_cursor"], self.e)
        self.assertEqual(state["recent"]["since"], "2026-12-01T02:00:00Z")
        b = cursor_step(a["next_cursor"], "a" * 40, self.now, **self.ports)
        self.assertEqual(cursor_decode(b["next_cursor"], self.e)["replay"]["since"], CUTOFF)
        self.assertEqual(self.read.call_args.args[0], CUTOFF)

    def test_transport_stops_without_proposal(self):
        from unittest.mock import patch
        with patch.object(f, "observe", side_effect=Refusal("GitHub request failed; do not retry mutations")):
            with self.assertRaises(Refusal):
                cursor_step(None, None, self.now, **self.ports)
        self.stage.assert_not_called()

    def test_drift_does_not_starve_neighbors(self):
        from unittest.mock import patch
        self.read.return_value = self.rows[:2]
        with patch.object(f, "observe", side_effect=[Refusal("unit text divergence"), {"number": 9001, "status": "FLOW_PREVIEW"}]):
            r = cursor_step(None, None, self.now, **self.ports)
        self.assertEqual(r["results"][0]["status"], "FLOW_RETRY_ON_REPLAY")
        self.assertEqual(r["results"][1]["number"], 9001)

    def test_revision_and_clock(self):
        raw = self.e.encode(new_cursor(self.e))
        for args in ((raw, None, self.now), (None, "a" * 40, self.now),
                     (raw, "bad", self.now), (raw, "a" * 40, "2026-11-30T00:00:00Z")):
            with self.assertRaises(Refusal):
                cursor_step(*args, **self.ports)
        self.read.assert_not_called()

    def test_measurement_counts_staging_and_receipts(self):
        original = {"issue": {"body": "x" * 1000}, "comments": []}
        live = {"issue": {"body": "stub"}, "comments": [{"body": "done"}]}
        m = measurement(self.e, {"snapshot": original, "number": 9000}, live, b"x" * 1100, "commit")
        self.assertEqual(m["observed_delta_bytes"], -108)
        self.assertEqual(m["projected_retained_bytes"], 1664 + c.UNIT_ADMISSION_BYTES)
        row = {"number": 9000, "generation": self.now, "measurement": m}
        g = gain_summary([row], cursor_bytes=100, document_delta_bytes=20)
        self.assertEqual(g["observed_net_gain_bytes"], -228)
        self.assertEqual(g["conditional_purge_gain_bytes"], 316 - c.UNIT_ADMISSION_BYTES)
        self.assertFalse(g["global_gain_proven"])
        with self.assertRaises(ValueError):
            gain_summary([row, row], cursor_bytes=0, document_delta_bytes=0)

    def test_read_path_and_suspended_filter(self):
        flow_page(self.api, CUTOFF, 1, PAGE_SIZE)
        self.api.get.assert_called_once_with("/issues?state=closed&sort=updated&direction=asc&per_page=5&since=2026-12-01T00%3A00%3A00Z&page=1")
        self.assertFalse(in_scope(dict(self.rows[0], labels=[{"name": "PU"}]), self.e, set()))

    def test_low_budget_can_filter_page_without_snapshots(self):
        self.api.remaining = 1
        self.read.return_value = [dict(row, closed_at=CUTOFF) for row in self.rows]
        with patch.object(f, "observe") as obs:
            result = cursor_step(None, None, self.now, **self.ports)
        obs.assert_not_called()
        self.assertEqual(cursor_decode(result["next_cursor"], self.e)["recent"]["page"], 2)

    def test_low_budget_keeps_unprocessed_candidate(self):
        self.api.remaining = 1
        self.read.return_value = self.rows[:1]
        with patch.object(f, "observe") as obs:
            result = cursor_step(None, None, self.now, **self.ports)
        obs.assert_not_called()
        self.assertEqual(cursor_decode(result["next_cursor"], self.e)["recent"]["pending"], [9000])

    def test_page_rejects_duplicate_and_overflow(self):
        for rows in ([self.rows[0], self.rows[0]], self.rows + [self.rows[0]]):
            self.read.return_value = rows
            with self.assertRaises(Refusal):
                cursor_step(None, None, self.now, **self.ports)

    def test_gain_refuses_inconsistent_measurement(self):
        m = {"original_bytes": 100, "visible_bytes": 50, "staging_bytes": 0,
             "observed_delta_bytes": 100, "projected_retained_bytes": 80,
             "projected_after_authorized_purge_bytes": 70}
        with self.assertRaises(ValueError):
            gain_summary([{"number": 9000, "generation": self.now, "measurement": m}],
                         cursor_bytes=1, document_delta_bytes=0)

class TestFlowAdmission(unittest.TestCase):
    n = 9000
    generation = "2026-12-01T01:00:00Z"

    def row(self, **changes):
        return dict({"number": self.n, "generation": self.generation,
                     "manifest_sha256": "a" * 64, "public_and_inactive": True}, **changes)

    def env(self, rows):
        return {"BACKLOG_FLOW_COMPACTION_ENABLED": "true", "BACKLOG_FLOW_APPROVALS": c.encode({
            "version": 1, "repository": c.REPO, "cutoff": f.CUTOFF, "approvals": rows}).decode()}

    @patch.object(f, "FLOW_COMPACTION_ENABLED", False)
    def test_compaction_gate_before_ports(self):
        api, stage, accept = Mock(), Mock(), Mock()
        with patch.object(f, "workflow_context", return_value="schedule"):
            with self.assertRaises(c.Refusal):
                f.run_flow(self.env([self.row()]), "a" * 40, self.generation,
                           engine=c, api=api, stage=stage, accept=accept)
        self.assertEqual(api.mock_calls, [])
        self.assertEqual(stage.mock_calls, [])
        accept.assert_not_called()

    def test_policy_exact_generation_and_provenance(self):
        with patch.object(f, "FLOW_COMPACTION_ENABLED", True):
            admitted = f.flow_policy(self.env([self.row()]), c)
            self.assertEqual(admitted[self.n], (self.generation, {"number": self.n,
                "manifest_sha256": "a" * 64, "public_and_inactive": True}))
            for rows in ([], [self.row(), self.row()], [self.row(number=874)],
                         [self.row(number=3205)], [self.row(number=8418)],
                         [self.row(generation=f.CUTOFF)], [self.row(public_and_inactive=False)],
                         [self.row(manifest_sha256="bad")], [self.row(extra=True)]):
                with self.subTest(rows=rows), self.assertRaises(c.Refusal):
                    f.flow_policy(self.env(rows), c)

    def test_no_implicit_authorization_or_protected_write(self):
        api, stage = Mock(), Mock()
        with patch.object(c, "unit_apply") as writer:
            for n, status in ((self.n, "FLOW_NOT_AUTHORIZED"), (874, "EXCLUDED"),
                              (3205, "EXCLUDED"), (8418, "EXCLUDED")):
                self.assertEqual(f.apply_candidate(n, engine=c, api=api, stage=stage,
                    excluded=set(), approvals={})["status"], status)
            writer.assert_not_called()
        self.assertEqual(api.mock_calls, [])
        self.assertEqual(stage.mock_calls, [])

    def test_delegate_only_exact_receipt(self):
        api, stage = Mock(), Mock()
        with patch.object(f, "FLOW_COMPACTION_ENABLED", True):
            approvals = f.flow_policy(self.env([self.row()]), c)
        kwargs = dict(engine=c, api=api, stage=stage, excluded={9001}, approvals=approvals)
        receipt = {"status": "UNIT_DONE", "number": self.n, "manifest_sha256": "a" * 64, "pending": 0}
        with patch.object(c, "unit_apply", return_value=receipt) as writer:
            self.assertEqual(f.apply_candidate(self.n, **kwargs), receipt)
            writer.assert_called_once_with(api, stage, self.n, approvals[self.n][1],
                                           f.PROTECTED | {9001}, flow_generation=self.generation)
            writer.return_value = dict(receipt, pending=1)
            with self.assertRaises(c.Refusal):
                f.apply_candidate(self.n, **kwargs)
            writer.side_effect = c.Refusal("unit approval drift")
            self.assertEqual(f.apply_candidate(self.n, **kwargs)["status"], "REFUSED")
            writer.side_effect = c.Refusal("GitHub request failed; do not retry mutations")
            with self.assertRaises(c.Refusal):
                f.apply_candidate(self.n, **kwargs)

    def test_wrong_generation_refuses_before_staging(self):
        api, stage = Mock(remaining=300), Mock()
        approval = {"number": self.n, "manifest_sha256": "a" * 64, "public_and_inactive": True}
        with patch.object(c, "snapshot", return_value={"issue": {"closed_at": f.CUTOFF}}):
            with self.assertRaises(c.Refusal):
                c.unit_apply(api, stage, self.n, approval, flow_generation=self.generation)
        stage.assert_not_called()

    def test_writer_reserves_budget_before_remote(self):
        api, stage = Mock(remaining=197), Mock()
        approval = {"number": self.n, "manifest_sha256": "a" * 64, "public_and_inactive": True}
        with patch.object(c, "snapshot") as snap:
            with self.assertRaises(c.Refusal):
                c.unit_apply(api, stage, self.n, approval, flow_generation=self.generation)
            snap.assert_not_called()
        self.assertEqual(stage.mock_calls, [])

    def test_writer_done_only_after_verified_journal_and_no_repeat(self):
        # Exercise the actual common writer orchestration with deterministic in-memory ports.
        from copy import deepcopy
        live = {"issue": {"number": self.n, "closed_at": self.generation, "labels": [], "body": "original"}, "comments": []}
        original = deepcopy(live)
        manifest = {"snapshot": original}
        raw = c.encode(manifest)
        digest = c.sha256(raw)
        approval = {"number": self.n, "manifest_sha256": digest, "public_and_inactive": True}
        api, stage = Mock(remaining=300), Mock(remote="local")
        commit = "b" * 40
        journal = []
        def snapshot(*args):
            api.remaining -= 66
            self.assertGreaterEqual(api.remaining, 0)
            return deepcopy(live)
        def reconcile(m, clean):
            return ([(None, "target")], 0) if clean["issue"]["body"] == "original" else ([], 1)
        def replace_body(n, target):
            api.remaining -= 1
            live["issue"]["body"] = target
        def mark(api_arg, n, before, marker):
            api.remaining -= 1
            journal.append(marker)
            return snapshot(api_arg, n)
        def publish(key, payload):
            self.assertEqual(payload, raw)
            stage.remote_head.return_value = commit
            stage.run.return_value = b"ref\n"
            return commit
        stage.run.return_value = b""
        stage.remote_head.return_value = None
        stage.read_remote.return_value = raw
        stage.publish.side_effect = publish
        api.replace_body.side_effect = replace_body
        with patch.multiple(c, snapshot=snapshot, unit_key=lambda _: "key", unit_plan=lambda *_: manifest,
                            unit_bound_stage=lambda *_: (raw, manifest), unit_split=lambda s: (s, journal[:]),
                            unit_reconcile=reconcile, expected_change=lambda *a, **k: None,
                            same_after_write=lambda *_: True, unit_mark=mark):
            first = c.unit_apply(api, stage, self.n, approval, flow_generation=self.generation)
            self.assertEqual((first["status"], first["pending"]), ("UNIT_PARTIAL", 0))
            self.assertEqual(journal, [])
            api.remaining = 300
            second = c.unit_apply(api, stage, self.n, approval, flow_generation=self.generation)
            self.assertEqual(second["status"], "UNIT_DONE")
            self.assertEqual(journal, [c.UNIT_DONE + digest + " " + commit])
            api.remaining = 300
            third = c.unit_apply(api, stage, self.n, approval, flow_generation=self.generation)
            self.assertEqual(third["status"], "UNIT_DONE")
        api.replace_body.assert_called_once_with(self.n, "target")
        stage.publish.assert_called_once()

class TestStandingFlow(unittest.TestCase):
    now = "2026-12-03T00:00:00Z"
    generation = "2026-12-01T01:00:00Z"

    def policy(self, **kw):
        return dict({"version": 2, "repository": c.REPO, "cutoff": f.CUTOFF,
                     "scope": "owner-public-quiescent", "public_and_inactive": True,
                     "quiet_hours": 24, "allowed_labels": []}, **kw)

    def approved(self, policy):
        env = {"BACKLOG_FLOW_COMPACTION_ENABLED": "true", "BACKLOG_FLOW_APPROVALS": c.encode(policy).decode()}
        with patch.object(f, "FLOW_COMPACTION_ENABLED", True):
            return f.flow_policy(env, c)

    def fixture(self):
        from copy import deepcopy
        author = {"user": {"id": c.OWNER_ID, "login": "pzia"},
                  "author_association": "OWNER", "performed_via_github_app": None}
        issue = dict(author, number=9000, closed_by={"id": c.OWNER_ID}, locked=False,
                     milestone=None, labels=[], sub_issues_summary={"total": 0},
                     comments=1, closed_at=self.generation, updated_at=self.generation)
        comment = dict(author, updated_at=self.generation, body="Original synthetic comment")
        live = {"issue": issue, "comments": [comment]}
        manifest = {"snapshot": {"issue": dict(deepcopy(issue), author={"id": c.OWNER_ID}),
                                 "comments": [dict(deepcopy(comment), author={"id": c.OWNER_ID})]}}
        return live, manifest

    def test_standing_policy_requires_explicit_scope(self):
        self.assertEqual(self.approved(self.policy()), {"standing": self.policy()})
        for changes in ({"public_and_inactive": False}, {"quiet_hours": True}, {"quiet_hours": 0},
                        {"allowed_labels": ["PU"]}, {"allowed_labels": ["a", "a"]},
                        {"scope": "all"}, {"cutoff": self.now}, {"extra": 1}):
            with self.subTest(changes=changes), self.assertRaises(c.Refusal):
                self.approved(self.policy(**changes))

    def test_public_repo_is_fixed_and_verified(self):
        api = c.ReadOnlyAPI("synthetic")
        good = {"full_name": c.REPO, "private": False, "visibility": "public"}
        with patch.object(api, "_request", return_value=good) as request:
            f.require_public_repository(api, c)
            request.assert_called_once_with("GET", "", 200)
        for changes in ({"private": True}, {"visibility": "internal"}, {"full_name": "other/repo"}):
            with self.subTest(changes=changes), self.assertRaises(c.Refusal):
                f.require_public_repository(Mock(get=Mock(return_value=dict(good, **changes))), c)

    def test_standing_digest_and_resume_ignore_own_timestamp(self):
        live, manifest = self.fixture()
        raw = c.encode(manifest)
        approval = f.standing_approval(self.policy(), self.now, c, live, manifest, raw, False)
        self.assertEqual(approval, {"number": 9000, "manifest_sha256": c.sha256(raw), "public_and_inactive": True})
        live["issue"]["updated_at"] = self.now
        with patch.object(c, "unit_split", return_value=(live, [])):
            self.assertEqual(f.standing_approval(self.policy(), self.now, c, live, manifest, raw, True), approval)
        with self.assertRaises(c.Refusal):
            f.standing_approval(self.policy(), self.now, c, live, manifest, raw, False)

    def test_standing_rejects_foreign_or_unattested_scope(self):
        for change in ({"user": None}, {"author_association": "CONTRIBUTOR"},
                       {"closed_by": {"id": 1}}, {"performed_via_github_app": {}},
                       {"labels": [{"name": "active"}]}, {"milestone": {}},
                       {"sub_issues_summary": {"total": 1}}, {"locked": True}):
            live, manifest = self.fixture()
            live["issue"].update(change)
            with self.subTest(change=change), self.assertRaises(c.Refusal):
                f.standing_approval(self.policy(), self.now, c, live, manifest, c.encode(manifest), False)
        live, manifest = self.fixture()
        live["comments"][0]["user"] = {"id": 1}
        with self.assertRaises(c.Refusal):
            f.standing_approval(self.policy(), self.now, c, live, manifest, c.encode(manifest), False)

    def test_standing_writer_refuses_before_publish(self):
        live, manifest = self.fixture()
        api, stage = Mock(remaining=300), Mock(remote="local")
        stage.run.return_value = b""
        stage.remote_head.return_value = None
        def reject(*args):
            raise c.Refusal("flow standing provenance or scope refused")
        with patch.multiple(c, snapshot=lambda *_: live, unit_key=lambda _: "key", unit_plan=lambda *_, **kw: manifest):
            with self.assertRaises(c.Refusal):
                c.unit_apply(api, stage, 9000, None, f.PROTECTED, flow_admit=reject)
        stage.publish.assert_not_called()
        api.replace_body.assert_not_called()
        api.replace_comment.assert_not_called()

    def test_standing_delegation_binds_exact_digest(self):
        live, manifest = self.fixture()
        raw = c.encode(manifest)
        def writer(api, stage, n, approval, excluded, *, flow_admit):
            self.assertIsNone(approval)
            self.assertEqual(excluded, f.PROTECTED)
            proof = flow_admit(live, manifest, raw, False)
            return {"status": "UNIT_DONE", "number": n, "pending": 0, "manifest_sha256": proof["manifest_sha256"]}
        with patch.object(c, "unit_apply", side_effect=writer) as port:
            result = f.apply_candidate(9000, engine=c, api=Mock(), stage=Mock(), excluded=set(),
                                       approvals=self.approved(self.policy()), now=self.now)
            self.assertEqual(result["manifest_sha256"], c.sha256(raw))
            port.assert_called_once()

    def test_partial_queue_retained_and_neighbor_not_starved(self):
        state = f.new_cursor(c)
        api = Mock(remaining=300)
        rows = [{"number": n, "state": "closed", "closed_at": self.generation} for n in (9000, 9001)]
        visit = Mock(side_effect=[{"number": 9000, "status": "UNIT_PARTIAL"}, {"number": 9001, "status": "UNIT_DONE"}])
        result = f.cursor_step(None, None, self.now, engine=c, api=api, stage=Mock(), excluded=set(),
                               read_page=lambda *_: rows, visit=visit, reserve=198)
        next_state = f.cursor_decode(result["next_cursor"], c)
        self.assertEqual(next_state["recent"]["pending"], [9000])
        self.assertEqual(next_state["turn"], "replay")
        self.assertEqual(visit.call_count, 2)

    def test_shared_writer_protects_reserved_issues_without_caller_filter(self):
        api, stage = Mock(remaining=300), Mock()
        for n in (874, 3205, 8418):
            with self.subTest(n=n), self.assertRaises(c.Refusal):
                c.unit_apply(api, stage, n, None, flow_admit=Mock())
        self.assertEqual(api.mock_calls, [])
        self.assertEqual(stage.mock_calls, [])


class TestDurableAdmission(unittest.TestCase):
    def setUp(self):
        from copy import deepcopy
        self.copy = deepcopy
        self.live = {"issue": {"number": 9000, "closed_at": "2026-12-01T01:00:00Z",
                               "labels": [], "body": "original", "comments": 0}, "comments": []}
        self.manifest = {"snapshot": self.copy(self.live)}
        self.raw = c.encode(self.manifest)
        self.commit = "b" * 40
        self.receipt = c.sha256(self.raw) + " " + self.commit
        self.api = Mock(remaining=300)
        self.stage = Mock(remote="local")
        self.stage.run.return_value = b"ref\n"
        self.stage.remote_head.return_value = self.commit
        self.stage.read_remote.return_value = self.raw
        self.api.replace_body.side_effect = self.replace_body
        self.admit = Mock(side_effect=lambda live, manifest, raw, staged: {
            "number": 9000, "manifest_sha256": c.sha256(raw), "public_and_inactive": True})

    def snapshot(self, *args):
        self.api.remaining -= 10
        return self.copy(self.live)

    def plan(self, live, *args, **kw):
        return {"snapshot": self.copy(live)}

    def replace_body(self, n, target):
        self.assertIn(c.UNIT_ADMITTED + self.receipt, c.unit_split(self.live)[1])
        self.live["issue"]["body"] = target

    def mark(self, api, n, before, marker, user=None):
        self.live["comments"].append({"body": marker, "user": user or dict(c.UNIT_BOT)})
        self.live["issue"]["comments"] += 1
        return self.snapshot(api, n)

    def run_writer(self):
        with patch.multiple(c, snapshot=self.snapshot, unit_key=lambda _: "key", unit_plan=self.plan,
                            unit_bound_stage=lambda *_: (self.raw, self.manifest),
                            unit_reconcile=lambda m, clean: ([(None, "target")], 0) if clean["issue"]["body"] == "original" else ([], 1),
                            expected_change=lambda *a, **k: None, same_after_write=lambda *_: True,
                            unit_mark=self.mark):
            return c.unit_apply(self.api, self.stage, 9000, None, f.PROTECTED, flow_admit=self.admit)

    def test_unmarked_pristine_stage_is_replanned_before_authenticated_admission(self):
        result = self.run_writer()
        self.assertEqual(result["status"], "UNIT_DONE")
        self.assertFalse(self.admit.call_args.args[-1])
        self.assertEqual(c.unit_split(self.live)[1], [c.UNIT_ADMITTED + self.receipt, c.UNIT_DONE + self.receipt])
        self.api.remaining = 300
        self.assertEqual(self.run_writer()["status"], "UNIT_DONE")
        self.assertTrue(self.admit.call_args.args[-1])
        self.api.replace_body.assert_called_once()
        self.stage.publish.assert_not_called()

    def test_unmarked_changed_stage_refuses_before_admission(self):
        self.live["issue"]["body"] = "target"
        with self.assertRaisesRegex(c.Refusal, "flow staging admission missing"):
            self.run_writer()
        self.admit.assert_not_called()
        self.api.replace_body.assert_not_called()
        self.assertEqual(self.live["comments"], [])

    def test_foreign_or_mismatched_admission_refuses(self):
        for marker, author in ((c.UNIT_ADMITTED + self.receipt, {"login": "other", "id": 1}),
                               (c.UNIT_ADMITTED + "f" * 64 + " " + self.commit, c.UNIT_BOT)):
            self.live["comments"] = [{"body": marker, "user": author}]
            self.live["issue"]["comments"] = 1
            self.api.remaining = 300
            with self.assertRaises(c.Refusal):
                self.run_writer()
        self.admit.assert_not_called()
        self.api.replace_body.assert_not_called()

    def test_admission_preserves_existing_purge_and_restore_journal_tail(self):
        done = c.UNIT_DONE + self.receipt
        for tail in ([], [done], [done, c.UNIT_PURGE_START + self.receipt + " review digest"],
                     [done, c.UNIT_PURGE_START + self.receipt + " review digest", c.UNIT_PURGED + self.receipt],
                     [c.UNIT_RESTORE_START + self.receipt + " review", c.UNIT_RESTORED + self.receipt]):
            self.assertEqual(c.unit_admission_tail(tail, self.receipt), (False, tail))
            self.assertEqual(c.unit_admission_tail([c.UNIT_ADMITTED + self.receipt] + tail, self.receipt), (True, tail))
