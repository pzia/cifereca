import tempfile
import unittest
from unittest.mock import patch
from scripts import backlog_compaction as c

HEAD = "a" * 40
STAGE = "b" * 40

class API:
    def __init__(self):
        self.issue = {"number": 123, "state": "closed", "body": "Evidence #42",
                      "comments": 1, "labels": [{"name": "P2"}]}
        self.comments = [{"id": 8, "body": "Repeated text " * 1000}]
        self.pilot = {"number": 999, "state": "open", "body": "", "comments": 0}
        self.retained = {"number": 42, "state": "open", "body": "Canonical evidence #42", "comments": 0}
        self.pilot_comments = []
        self.calls = []
        self.writes = []
        self.main_sha = HEAD

    def get(self, path):
        self.calls.append(path)
        if path == "/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"sha": self.main_sha}}
        if path == "/issues/123":
            return dict(self.issue)
        if path == "/issues/999":
            return dict(self.pilot)
        if path == "/issues/42":
            return dict(self.retained)
        if path == "/issues/999/comments?per_page=100&page=1":
            return list(self.pilot_comments)
        if path == "/issues/42/comments?per_page=100&page=1":
            return []
        if path == "/issues/123/comments?per_page=100&page=1":
            return [dict(x) for x in self.comments[:100]]
        if path == "/issues/123/comments?per_page=100&page=2":
            return [dict(x) for x in self.comments[100:]]
        raise AssertionError("unexpected path")

    def replace_body(self, n, body):
        self.writes.append(("body", n))
        self.issue["body"] = body

    def mark(self, n, body):
        self.writes.append(("mark", n))
        value = {"id": 100 + len(self.comments), "body": body,
                 "user": {"id": 41898282, "login": "github-actions[bot]"},
                 "html_url": "https://github.com/pzia/cifereca/issues/123#issuecomment-" + str(100 + len(self.comments)),
                 "created_at": "2026-11-27T12:00:00Z", "updated_at": "2026-11-27T12:00:00Z"}
        self.comments.append(value)
        self.issue["comments"] += 1
        return dict(value)

    def replace_comment(self, cid, body):
        self.writes.append(("comment", cid))
        next(c for c in self.comments if c["id"] == cid)["body"] = body

class Stage:
    def __init__(self):
        self.refs = {}
        self.remote = "synthetic"
        self.published = 0

    def run(self, *args):
        import fnmatch
        assert args[:3] == ("ls-remote", "--refs", self.remote)
        return b"".join((commit + "\t" + c.stage_ref(key) + "\n").encode()
                        for key, (commit, raw) in self.refs.items()
                        if fnmatch.fnmatch(c.stage_ref(key), args[3]))

    def remote_head(self, key):
        return self.refs.get(key, (None, None))[0]

    def publish(self, key, raw):
        c.require(self.remote_head(key) is None, "staging already exists")
        self.published += 1
        self.refs[key] = (STAGE, raw)
        return STAGE

    def read_remote(self, key, commit):
        c.require(self.remote_head(key) == commit, "staging changed")
        return self.refs[key][1]

    def purge(self, key, commit):
        c.require(self.remote_head(key) == commit, "staging changed")
        del self.refs[key]

    def advance_cursor(self, previous, page, *, campaign=None, stock_total=None, stock_ids=None):
        c.require(self.remote_head("cursor-v2") == previous, "cursor ref drift")
        self.refs["cursor-v2"] = (STAGE, c.encode({"version": 2, "repository": c.REPO,
            "next_page": page, **({"campaign": campaign, "stock_total": stock_total, "stock_ids": stock_ids}
                                  if campaign is not None else {})}))


class Tests(unittest.TestCase):
    def setUp(self):
        self.api = API()

    def staging_issue(self):
        issue = dict(self.api.issue)
        issue.update(id=100, title="Synthetic issue", body="Long evidence #42 " * 100,
                     state_reason="completed", created_at="2026-11-27T11:00:00Z",
                     updated_at="2026-11-27T12:00:00Z", closed_at="2026-11-27T12:00:00Z",
                     html_url="https://github.com/pzia/cifereca/issues/123",
                     labels=[{"name": "P0"}], sub_issues_summary={"total": 0},
                     user={"login": "pzia", "id": 11092036, "email": "not-exported"})
        self.api.issue = issue
        self.api.comments[0].update(user={"login": "pzia", "id": 11092036},
            html_url="https://github.com/pzia/cifereca/issues/123#issuecomment-8",
            created_at="2026-11-27T11:00:00Z", updated_at="2026-11-27T11:00:00Z")
        return dict(issue)


    def test_stock_scope_cutoff_categories_and_protected(self):
        self.staging_issue()
        snap = c.snapshot(self.api, 123)
        self.assertEqual([c.stock_category(n) for n in (0, 49, 50, 139, 140)],
                         ["diffuse", "diffuse", "intermediate", "intermediate", "dense"])
        self.assertEqual(c.stock_scope(snap, c.STOCK_CUTOFF, "diffuse"), 123)
        with self.assertRaisesRegex(c.Refusal, "stock category drift"):
            c.stock_scope(snap, c.STOCK_CUTOFF, "dense")
        with self.assertRaisesRegex(c.Refusal, "outside historical stock"):
            c.stock_scope(snap, "2026-11-26T00:00:00Z", "diffuse")
        with self.assertRaisesRegex(c.Refusal, "stock cutoff exceeds"):
            c.stock_scope(snap, "2026-12-02T00:00:00Z", "diffuse")
        for n in (874, 3205, 8418, 8200, 8249, 8564):
            protected = dict(snap, issue=dict(snap["issue"], number=n))
            with self.assertRaisesRegex(c.Refusal, "protected stock issue"):
                c.stock_scope(protected, c.STOCK_CUTOFF, "diffuse")
        with self.assertRaisesRegex(c.Refusal, "protected stock issue"):
            c.stock_scope(snap, c.STOCK_CUTOFF, "diffuse", {123})
        self.assertEqual(self.api.writes, [])

    def test_stock_preview_never_authorizes_mutation(self):
        self.staging_issue()
        result = c.unit_preview(self.api, 123, stock=(c.STOCK_CUTOFF, "diffuse"))
        self.assertEqual(result["stock_category"], "diffuse")
        self.assertEqual(result["stock_cutoff"], c.STOCK_CUTOFF)
        self.assertEqual(result["generation"], self.api.issue["closed_at"])
        self.assertFalse(result["destruction_enabled"])
        self.assertFalse(result["authorization_verified"])
        self.assertEqual(self.api.writes, [])
        self.assertFalse(c.UNIT_WRITES_ENABLED)
        self.assertFalse(c.LEGACY_3205_PURGE_ENABLED)
        self.assertIn("BACKLOG.md", c.DOCS)

    def test_stock_protection_requires_all_three_stagings(self):
        stage = Stage()
        raw = b"synthetic protected manifest"
        stage.refs = {3205: (c.LEGACY_3205_COMMIT, b"x"),
                      8418: (c.LEGACY_8418_COMMIT, b"y"),
                      c.STOCK_874_KEY: (c.STOCK_874_COMMIT, raw)}
        with patch.object(c, "unit_legacy_exclusions", return_value={8249, 987}), \
                patch.object(c, "STOCK_874_DIGEST", c.sha256(raw)):
            excluded = c.stock_exclusions(self.api, stage)
            self.assertTrue({874, 3205, 8418, 8249, 987} <= excluded)
            for key in (3205, 8418, c.STOCK_874_KEY):
                original = stage.refs.pop(key)
                with self.assertRaisesRegex(c.Refusal, "protected .*staging drift"):
                    c.stock_exclusions(self.api, stage)
                stage.refs[key] = original
            stage.refs[c.STOCK_874_KEY] = (c.STOCK_874_COMMIT, b"changed")
            with self.assertRaisesRegex(c.Refusal, "protected pilot staging drift"):
                c.stock_exclusions(self.api, stage)
        self.assertEqual(self.api.writes, [])

    def test_stock_preview_cli_has_only_read_permissions(self):
        with patch.object(c, "head", return_value=HEAD), \
                patch.dict(c.os.environ, {"GITHUB_TOKEN": "synthetic-token"}), \
                patch.object(c, "ReadOnlyAPI") as reader, \
                patch.object(c, "WriteAPI") as writer, \
                patch.object(c, "GitStage") as stage, \
                patch.object(c, "stock_exclusions", return_value={874, 3205, 8418}), \
                patch.object(c, "unit_preview", return_value={"status": "UNIT_READ_ONLY_PREVIEW"}) as preview, \
                patch("builtins.print"):
            self.assertEqual(c.main(["stock-preview", "--issues", "123",
                                     "--stock-category", "diffuse"]), 0)
            preview.assert_called_once_with(reader.return_value, 123, {874, 3205, 8418},
                                            stock=(c.STOCK_CUTOFF, "diffuse"))
            writer.assert_not_called()

    def test_unit_postcheck_reused_without_extra_full_snapshot(self):
        _, approval, stage = self.unit_fixture()
        with patch.object(c, "snapshot", wraps=c.snapshot) as reads:
            result = c.unit_apply(self.api, stage, 123, approval)
        self.assertEqual(result["status"], "UNIT_DONE")
        self.assertEqual(reads.call_count, 7)
        self.assertEqual(self.api.writes, [("body", 123), ("comment", 8), ("mark", 123)])

    def test_unit_postcheck_rejects_external_change_before_next_write(self):
        _, approval, stage = self.unit_fixture()
        write = self.api.replace_body
        def concurrent(n, body):
            write(n, body)
            self.api.comments[0]["body"] = "external modification"
        with patch.object(self.api, "replace_body", side_effect=concurrent):
            with self.assertRaisesRegex(c.Refusal, "unexpected post-mutation state"):
                c.unit_apply(self.api, stage, 123, approval)
        self.assertEqual(self.api.writes, [("body", 123)])
        self.assertIsNotNone(stage.remote_head(c.unit_key(self.api.issue)))

    def test_stock_admission_requires_distinct_manual_authorization(self):
        _, approval, _ = self.unit_fixture()
        policy = {"cutoff": c.STOCK_CUTOFF, "category": "diffuse", "approvals": [approval]}
        env = self.pilot_env()
        env.update(BACKLOG_UNIT_ENABLED="false", BACKLOG_STOCK_ENABLED="true",
                   BACKLOG_STOCK_POLICY=c.encode(policy).decode())
        with patch.object(c, "STOCK_WRITES_ENABLED", False), self.assertRaisesRegex(c.Refusal, "stock writes not activated"):
            c.stock_admission(env, HEAD)
        with patch.object(c, "STOCK_WRITES_ENABLED", True):
            self.assertEqual(c.stock_admission(env, HEAD), (policy, {123: approval}))
            for changes in ({"GITHUB_EVENT_NAME": "schedule"},
                            {"BACKLOG_UNIT_ENABLED": "true"},
                            {"BACKLOG_LEGACY_3205_ENABLED": "true"},
                            {"GITHUB_ACTOR": "other"}):
                with self.assertRaises(c.Refusal):
                    c.stock_admission(dict(env, **changes), HEAD)
            bad = dict(policy, approvals=[dict(approval, number=874)])
            with self.assertRaisesRegex(c.Refusal, "invalid stock admissions"):
                c.stock_admission(dict(env, BACKLOG_STOCK_POLICY=c.encode(bad).decode()), HEAD)
        self.assertEqual(self.api.writes, [])

    def test_stock_cycle_finite_resume_and_campaign_binding(self):
        stage = Stage()
        approvals = {n: {"number": n, "manifest_sha256": "a"*64,
                         "public_and_inactive": True} for n in (123, 124)}
        stock = (c.STOCK_CUTOFF, "diffuse")
        with patch.object(c, "stock_reference_guard") as guard, patch.object(c, "unit_apply", side_effect=[
                {"status": "UNIT_PARTIAL"}, {"status": "UNIT_DONE"},
                {"status": "UNIT_DONE"}]) as apply:
            partial = c.unit_cycle(self.api, stage, approvals, (), stock=stock, current=HEAD)
            self.assertEqual((partial["status"], partial["next_page"]), ("STOCK_PROGRESS", 1))
            self.assertIsNotNone(stage.remote_head("cursor-v2"))
            with self.assertRaisesRegex(c.Refusal, "campaign drift"):
                c.unit_cycle(self.api, stage, approvals, (), stock=(c.STOCK_CUTOFF, "dense"), current=HEAD)
            progress = c.unit_cycle(self.api, stage, approvals, (), stock=stock, current=HEAD)
            self.assertEqual(progress["next_page"], 2)
            with self.assertRaisesRegex(c.Refusal, "campaign drift"):
                c.unit_cycle(self.api, stage, approvals, (), stock=(c.STOCK_CUTOFF, "dense"), current=HEAD)
            done = c.unit_cycle(self.api, stage, approvals, (), stock=stock, current=HEAD)
            self.assertEqual((done["status"], done["next_page"]), ("STOCK_DONE", 3))
            self.assertEqual(c.unit_cycle(self.api, stage, approvals, (), stock=stock, current=HEAD)["status"],
                             "STOCK_DONE")
            self.assertEqual([call.args[2] for call in apply.call_args_list], [123, 123, 124])
            self.assertEqual([call.args[1] for call in guard.call_args_list], [123, 123, 124])
        with self.assertRaisesRegex(c.Refusal, "manual bounded"):
            c.unit_cycle(self.api, stage, approvals, (), closure=123, stock=stock, current=HEAD)
        with self.assertRaisesRegex(c.Refusal, "protected stock admission"):
            c.unit_cycle(self.api, stage, approvals, {124}, stock=stock, current=HEAD)
        self.assertEqual(self.api.writes, [])

    @patch.object(c, "STOCK_WRITES_ENABLED", False)
    def test_stock_cycle_cli_closed_even_with_environment_switch(self):
        env = self.pilot_env()
        env.update(BACKLOG_UNIT_ENABLED="false", BACKLOG_STOCK_ENABLED="true")
        with patch.object(c, "head", return_value=HEAD), patch.dict(c.os.environ, env), \
                patch.object(c, "WriteAPI") as writer, patch.object(c, "GitStage") as stage, \
                patch.object(c, "unit_cycle") as cycle, patch("builtins.print"):
            self.assertEqual(c.main(["stock-cycle"]), 2)
            stage.assert_not_called()
            cycle.assert_not_called()
            writer.return_value.replace_body.assert_not_called()

    def test_stock_apply_adaptive_batch_and_exact_resume(self):
        self.staging_issue()
        self.api.comments = [dict(self.api.comments[0], id=i+1000) for i in range(12)]
        self.api.issue["comments"] = len(self.api.comments)
        approval = {"number": 123, "manifest_sha256": c.sha256(c.encode(c.unit_plan(c.snapshot(self.api, 123)))),
                    "public_and_inactive": True}
        stage = Stage()
        self.api.remaining = 90
        stock = (c.STOCK_CUTOFF, "diffuse")
        result = c.unit_apply(self.api, stage, 123, approval, stock=stock)
        self.assertEqual((result["status"], result["applied"]), ("UNIT_PARTIAL", 7))
        self.api.remaining = 300
        result = c.unit_apply(self.api, stage, 123, approval, stock=stock)
        self.assertEqual((result["status"], result["applied"]), ("UNIT_DONE", 13))
        self.assertEqual(stage.published, 1)
        self.assertEqual(len(self.api.writes), 14)

    def test_stock_cohorts_require_completed_predecessor_and_disjoint_scope(self):
        stage = Stage()
        def approval(n):
            return {n: {"number": n, "manifest_sha256": "a"*64, "public_and_inactive": True}}
        stock = (c.STOCK_CUTOFF, "diffuse")
        with patch.object(c, "stock_reference_guard"), patch.object(c, "unit_apply", return_value={"status": "UNIT_PARTIAL"}) as apply:
            first = c.unit_cycle(self.api, stage, approval(123), (), stock=stock, current=HEAD)
            successor = (c.STOCK_CUTOFF, "dense", first["campaign"])
            with self.assertRaisesRegex(c.Refusal, "campaign drift"):
                c.unit_cycle(self.api, stage, approval(124), (), stock=successor, current=HEAD)
            apply.return_value = {"status": "UNIT_DONE"}
            self.assertEqual(c.unit_cycle(self.api, stage, approval(123), (), stock=stock, current=HEAD)["status"],
                             "STOCK_DONE")
            with self.assertRaisesRegex(c.Refusal, "already recorded"):
                c.unit_cycle(self.api, stage, approval(123), (), stock=successor, current=HEAD)
            with self.assertRaisesRegex(c.Refusal, "campaign drift"):
                c.unit_cycle(self.api, stage, approval(124), (), stock=(c.STOCK_CUTOFF, "dense"), current=HEAD)
            second = c.unit_cycle(self.api, stage, approval(124), (), stock=successor, current=HEAD)
            self.assertEqual(second["status"], "STOCK_DONE")
            self.assertEqual(c.stock_cursor(stage, stage.remote_head("cursor-v2"))["stock_ids"], [123, 124])
            self.assertEqual([x.args[2] for x in apply.call_args_list], [123, 123, 124])
        self.assertEqual(self.api.writes, [])

    def test_stock_purge_distinct_gate_and_received_scope(self):
        _, approval, stage = self.unit_fixture()
        review = self.review(approval)
        env = self.pilot_env()
        env.update(BACKLOG_UNIT_ENABLED="false", BACKLOG_STOCK_PURGE_ENABLED="true",
                   BACKLOG_STOCK_REVIEW=c.encode(review).decode())
        with patch.object(c, "STOCK_PURGE_ENABLED", False):
            with self.assertRaisesRegex(c.Refusal, "stock purge not activated"):
                c.stock_purge_admission(env, HEAD)
        with patch.object(c, "STOCK_PURGE_ENABLED", True):
            self.assertEqual(c.stock_purge_admission(env, HEAD), review)
            for change in ({"BACKLOG_STOCK_ENABLED": "true"}, {"GITHUB_EVENT_NAME": "schedule"},
                           {"GITHUB_ACTOR": "other"}):
                with self.assertRaises(c.Refusal):
                    c.stock_purge_admission(dict(env, **change), HEAD)
        with patch.object(c, "stock_reference_guard") as guard, patch.object(c, "unit_purge", return_value={"status": "UNIT_PURGED"}) as purge:
            with self.assertRaisesRegex(c.Refusal, "stock campaign missing"):
                c.stock_purge(self.api, stage, review, HEAD, ())
            stage.advance_cursor(None, 1, campaign="a"*64, stock_total=1, stock_ids=[123])
            with self.assertRaisesRegex(c.Refusal, "campaign not received"):
                c.stock_purge(self.api, stage, review, HEAD, ())
            stage.advance_cursor(STAGE, 2, campaign="a"*64, stock_total=1, stock_ids=[123])
            with self.assertRaises(c.Refusal):
                c.stock_purge(self.api, stage, dict(review, number=874), HEAD, ())
            with self.assertRaisesRegex(c.Refusal, "outside historical stock"):
                c.stock_purge(self.api, stage, dict(review, generation="2026-12-02T00:00:00Z"), HEAD, ())
            purge.assert_not_called()
            self.assertEqual(c.stock_purge(self.api, stage, review, HEAD, ())["status"], "UNIT_PURGED")
            purge.assert_called_once_with(self.api, stage, review, HEAD, ())
            guard.assert_called_once_with(self.api, 123, HEAD)
        self.assertEqual(self.api.writes, [])

    def test_stock_gain_counts_staging_documents_and_cursor_on_fixed_scope(self):
        report = {"scope": [123, 124], "before_main": HEAD, "after_main": STAGE,
                  "before": [{"number": 123, "bytes": 600, "staging_bytes": 0},
                             {"number": 124, "bytes": 300, "staging_bytes": 0}],
                  "after": [{"number": 123, "bytes": 100, "staging_bytes": 200},
                            {"number": 124, "bytes": 300, "staging_bytes": 0}],
                  "cursor_bytes": 10}
        docs = lambda ref: {"BACKLOG.md": "x" * (100 if ref == HEAD else 90)}
        result = c.stock_gain(report, docs)
        self.assertEqual((result["before_bytes"], result["after_bytes"], result["net_gain_bytes"]),
                         (1000, 700, 300))
        self.assertTrue(result["target_met_on_reported_scope"])
        self.assertFalse(result["global_gain_proven"])
        self.assertFalse(c.stock_gain(dict(report, cursor_bytes=11), docs)["target_met_on_reported_scope"])
        for bad in (dict(report, scope=[123, 123]), dict(report, scope=[123, 874]),
                    dict(report, after=report["after"][:1]),
                    dict(report, after=[report["after"][0]]*2),
                    dict(report, cursor_bytes=-1)):
            with self.assertRaises(c.Refusal):
                c.stock_gain(bad, docs)

    def test_stock_purge_cli_closed_without_static_gate_even_with_environment_switch(self):
        env = self.pilot_env()
        env.update(BACKLOG_UNIT_ENABLED="false", BACKLOG_STOCK_PURGE_ENABLED="true")
        with patch.object(c, "STOCK_PURGE_ENABLED", False), \
                patch.object(c, "head", return_value=HEAD), patch.dict(c.os.environ, env), \
                patch.object(c, "WriteAPI") as writer, patch.object(c, "GitStage") as stage, \
                patch.object(c, "stock_purge") as purge, patch("builtins.print"):
            self.assertEqual(c.main(["stock-purge"]), 2)
            stage.assert_not_called()
            purge.assert_not_called()
            writer.return_value.replace_body.assert_not_called()

    def test_unit_plan_any_priority_and_reason(self):
        self.staging_issue()
        self.api.issue["body"] = "Long evidence #42 " * 100
        for label in ("P0", "P-1", "P1", "P2", "P3"):
            for reason in ("completed", "not_planned", "duplicate", None):
                self.api.issue.update(labels=[{"name": label}], state_reason=reason)
                snap = c.snapshot(self.api, 123)
                manifest = c.unit_plan(snap)
                pending, applied = c.unit_reconcile(manifest, snap)
                self.assertEqual(len(pending), 2)
                self.assertEqual(applied, 0)
                self.assertIn("#42", pending[0][1])
                self.assertNotIn("not-exported", str(manifest))
        self.assertEqual(self.api.writes, [])

    def test_unit_reconciliation_partial_and_drift(self):
        self.staging_issue()
        self.api.issue["body"] = "Long evidence #42 " * 100
        original = c.snapshot(self.api, 123)
        manifest = c.unit_plan(original)
        pending, _ = c.unit_reconcile(manifest, original)
        self.api.issue["body"] = pending[0][1]
        remaining, applied = c.unit_reconcile(manifest, c.snapshot(self.api, 123))
        self.assertEqual(remaining, pending[1:])
        self.assertEqual(applied, 1)
        self.api.comments[0]["body"] = remaining[0][1]
        self.assertEqual(c.unit_reconcile(manifest, c.snapshot(self.api, 123)), ([], 2))
        self.api.comments[0]["body"] = "Concurrent modification"
        with self.assertRaisesRegex(c.Refusal, "text divergence"):
            c.unit_reconcile(manifest, c.snapshot(self.api, 123))
        self.api.issue["closed_at"] = "2026-11-28T12:00:00Z"
        with self.assertRaisesRegex(c.Refusal, "generation drift"):
            c.unit_reconcile(manifest, c.snapshot(self.api, 123))
        self.assertEqual(self.api.writes, [])

    def test_unit_preview_refusals_and_read_only(self):
        self.staging_issue()
        self.api.issue["body"] = "Long evidence #42 " * 100
        result = c.unit_preview(self.api, 123)
        self.assertLess(result["after"]["bytes"], result["before"]["bytes"])
        self.assertFalse(result["destruction_enabled"])
        self.assertFalse(result["authorization_verified"])
        snap = c.snapshot(self.api, 123)
        with self.assertRaisesRegex(c.Refusal, "protected issue"):
            c.unit_plan(snap, excluded={123})
        self.api.comments[0]["body"] = "ghp_" + "X" * 36
        with self.assertRaisesRegex(c.Refusal, "possible secret"):
            c.unit_preview(self.api, 123)
        self.api.comments[0]["body"] = "BACKLOG-STAGING-START v1 test"
        with self.assertRaisesRegex(c.Refusal, "existing staging"):
            c.unit_preview(self.api, 123)
        self.assertEqual(self.api.writes, [])

    def test_unit_scan_bounded_and_exclusions(self):
        page = [{"number": 123}, {"number": 124}, {"number": 3205},
                {"number": 125, "pull_request": {}}, {"number": 126}]
        with patch.object(self.api, "get", return_value=page) as get, \
                patch.object(c, "unit_preview", return_value={"status": "PREVIEW"}) as preview:
            report = c.unit_scan(self.api, 7, excluded={124})
        get.assert_called_once_with("/issues?state=closed&sort=created&direction=asc&per_page=5&page=7")
        self.assertEqual(preview.call_count, 2)
        self.assertEqual(report["next_page"], 8)
        self.assertEqual(sum(r["status"] == "EXCLUDED" for r in report["results"]), 3)
        self.assertFalse(report["destruction_enabled"])
        self.assertEqual(self.api.writes, [])

    def test_unit_scan_stops_on_transport_failure(self):
        with patch.object(self.api, "get", return_value=[{"number": 123}]), \
                patch.object(c, "unit_preview", side_effect=c.Refusal("GitHub request failed; do not retry mutations")):
            with self.assertRaisesRegex(c.Refusal, "GitHub request failed"):
                c.unit_scan(self.api, 1)
        self.assertEqual(self.api.writes, [])

    def test_snapshot_retries_only_stable_timestamp_drift(self):
        self.staging_issue()
        original = self.api.get
        old = self.api.issue["updated_at"]
        new = "2026-11-27T12:00:01Z"
        for change in ("timestamp", "body", "comment", "regression"):
            reads = 0
            self.api.issue["updated_at"] = old
            def get(path):
                nonlocal reads
                value = original(path)
                if path == "/issues/123":
                    reads += 1
                    if reads > 1:
                        value["updated_at"] = new if change != "regression" else "2026-11-27T11:59:59Z"
                        if change == "body":
                            value["body"] = "external edit"
                if change == "comment" and "/comments?" in path and reads >= 3:
                    value[0]["body"] = "external edit"
                return value
            with self.subTest(change=change), patch.object(self.api,"get",side_effect=get):
                if change == "timestamp":
                    self.assertEqual(c.snapshot(self.api,123)["issue"]["updated_at"],new)
                    self.assertEqual(reads,4)
                else:
                    with self.assertRaises(c.Refusal):
                        c.snapshot(self.api,123)
        self.assertEqual(self.api.writes,[])

    def test_api_path_injection(self):
        api = c.ReadOnlyAPI("synthetic-token")
        with patch.object(api.opener, "open") as opener:
            with self.assertRaises(c.Refusal):
                api.get("/issues/1/../../actions/workflows")
            opener.assert_not_called()

    def test_utf8_metrics_and_duplicate_candidates(self):
        self.assertEqual(c.metrics(["é"])["bytes"], 2)
        text = "a" * 100
        report = c.doc_report({"a": text, "b": text})
        self.assertEqual(report["duplicate_paragraph_candidates"][0]["copies"], 2)
        self.assertNotIn(text, str(report))



    def unit_fixture(self):
        self.staging_issue()
        original = c.snapshot(self.api, 123)
        manifest = c.unit_plan(original)
        approval = {"number": 123, "manifest_sha256": c.sha256(c.encode(manifest)),
                    "public_and_inactive": True}
        return original, approval, Stage()

    def review(self, approval):
        return {"action": "purge", "number": 123, "generation": self.api.issue["closed_at"],
                "stage_sha": STAGE, "manifest_sha256": approval["manifest_sha256"],
                "main_sha": HEAD, "reviewed": True, "reason": "No new durable knowledge",
                "evidence": []}

    def test_unit_apply_and_duplicate_event(self):
        original, approval, stage = self.unit_fixture()
        report = c.unit_apply(self.api, stage, 123, approval)
        self.assertEqual(report["status"], "UNIT_DONE")
        self.assertEqual(report["applied"], 2)
        self.assertEqual(self.api.writes, [("body", 123), ("comment", 8), ("mark", 123)])
        key = c.unit_key(self.api.issue)
        stored = c.strict_json(stage.read_remote(key, STAGE))
        self.assertEqual(stored["snapshot"], c.public_projection(original))
        self.assertIn("#42", self.api.issue["body"])
        self.assertEqual(c.unit_apply(self.api, stage, 123, approval)["status"], "UNIT_DONE")
        self.assertEqual(stage.published, 1)
        self.assertEqual(len(self.api.writes), 3)

    def test_unit_stage_verification_and_approval_before_write(self):
        _, approval, stage = self.unit_fixture()
        with self.assertRaisesRegex(c.Refusal, "unit approval drift"):
            c.unit_apply(self.api, stage, 123, dict(approval, manifest_sha256="0"*64))
        self.assertEqual(stage.published, 0)
        with patch.object(stage, "read_remote", return_value=b"changed"):
            with self.assertRaisesRegex(c.Refusal, "unit staging drift"):
                c.unit_apply(self.api, stage, 123, approval)
        self.assertEqual(self.api.writes, [])
        self.assertEqual(stage.published, 1)

    def test_unit_interrupted_before_or_after_each_write(self):
        for method in ("replace_body", "replace_comment", "mark"):
            for after in (False, True):
                with self.subTest(method=method, after=after):
                    self.api = API()
                    _, approval, stage = self.unit_fixture()
                    original = getattr(self.api, method)
                    def interrupted(*args):
                        if after:
                            original(*args)
                        raise c.Refusal("interrupted")
                    with patch.object(self.api, method, side_effect=interrupted):
                        with self.assertRaisesRegex(c.Refusal, "interrupted"):
                            c.unit_apply(self.api, stage, 123, approval)
                    self.assertEqual(stage.published, 1)
                    self.assertEqual(c.unit_apply(self.api, stage, 123, approval)["status"], "UNIT_DONE")
                    self.assertEqual(self.api.writes, [("body", 123), ("comment", 8), ("mark", 123)])

    def test_unit_partial_batch_and_generation_conflict(self):
        self.staging_issue()
        self.api.comments = [dict(self.api.comments[0], id=i+1000) for i in range(7)]
        self.api.issue["comments"] = len(self.api.comments)
        approval = {"number": 123, "manifest_sha256": c.sha256(c.encode(c.unit_plan(c.snapshot(self.api, 123)))),
                    "public_and_inactive": True}
        stage = Stage()
        result = c.unit_apply(self.api, stage, 123, approval)
        self.assertEqual((result["status"], result["applied"], result["pending"]), ("UNIT_PARTIAL", 5, 3))
        self.assertEqual(len(self.api.writes), 5)
        self.api.issue["closed_at"] = "2026-11-28T12:00:00Z"
        with self.assertRaisesRegex(c.Refusal, "other generation"):
            c.unit_apply(self.api, stage, 123, approval)
        self.api.issue["closed_at"] = "2026-11-27T12:00:00Z"
        self.assertEqual(c.unit_apply(self.api, stage, 123, approval)["status"], "UNIT_DONE")
        self.assertEqual(len(self.api.writes), 9)

    def test_unit_purge_review_without_document_and_replay(self):
        _, approval, stage = self.unit_fixture()
        c.unit_apply(self.api, stage, 123, approval)
        review = self.review(approval)
        key = c.unit_key(self.api.issue)
        with self.assertRaisesRegex(c.Refusal, "invalid Backlog review"):
            c.unit_purge(self.api, stage, dict(review, reviewed=False), HEAD)
        with self.assertRaisesRegex(c.Refusal, "canonical evidence changed"):
            c.unit_purge(self.api, stage, dict(review, evidence=[{"path":"AGENTS.md", "sha256":"0"*64}]),
                         HEAD, evidence_at=lambda *_: b"bad")
        self.assertEqual(stage.remote_head(key), STAGE)
        self.assertEqual(c.unit_purge(self.api, stage, review, HEAD)["status"], "UNIT_PURGED")
        self.assertIsNone(stage.remote_head(key))
        before = list(self.api.writes)
        self.assertEqual(c.unit_purge(self.api, stage, review, HEAD)["status"], "UNIT_PURGED")
        self.assertEqual(self.api.writes, before)

    def test_unit_purge_refuses_partial_and_recovers_after_delete(self):
        _, approval, stage = self.unit_fixture()
        review = self.review(approval)
        with patch.object(self.api, "replace_comment", side_effect=c.Refusal("interrupted")):
            with self.assertRaises(c.Refusal):
                c.unit_apply(self.api, stage, 123, approval)
        with self.assertRaisesRegex(c.Refusal, "unit not received"):
            c.unit_purge(self.api, stage, review, HEAD)
        c.unit_apply(self.api, stage, 123, approval)
        purge = stage.purge
        def interrupted(*args):
            purge(*args)
            raise c.Refusal("interrupted after delete")
        with patch.object(stage, "purge", side_effect=interrupted):
            with self.assertRaisesRegex(c.Refusal, "interrupted after delete"):
                c.unit_purge(self.api, stage, review, HEAD)
        self.assertEqual(c.unit_purge(self.api, stage, review, HEAD)["status"], "UNIT_PURGED")

    def test_reviewed_flow_purge_resume_on_changed_main(self):
        _, approval, stage = self.unit_fixture()
        c.unit_apply(self.api, stage, 123, approval)
        review = self.review(approval)
        refs = {"main_sha": HEAD, "reviewed": True, "evidence": [],
                "references": [{"number": 42, "comment_id": None,
                                "body_sha256": "f" * 64, "evidence_paths": ["AGENTS.md"]}]}
        key = c.unit_key(self.api.issue)
        next_main = "d" * 40
        self.api.main_sha = next_main
        before = list(self.api.writes)
        with self.assertRaisesRegex(c.Refusal, "prior-main review"):
            c.unit_purge(self.api, stage, review, next_main, reference_review=refs)
        self.assertEqual(self.api.writes, before)
        self.assertEqual(stage.remote_head(key), STAGE)
        self.api.main_sha = HEAD
        with patch.object(stage, "purge", side_effect=c.Refusal("interrupted")):
            with self.assertRaisesRegex(c.Refusal, "interrupted"):
                c.unit_purge(self.api, stage, review, HEAD, reference_review=refs)
        self.api.main_sha = next_main
        before = list(self.api.writes)
        with self.assertRaisesRegex(c.Refusal, "prior-main review"):
            c.unit_purge(self.api, stage, review, next_main,
                         reference_review=dict(refs, reviewed=False))
        self.assertEqual(self.api.writes, before)
        self.assertEqual(stage.remote_head(key), STAGE)
        self.assertEqual(c.unit_purge(self.api, stage, review, next_main,
                                     reference_review=refs)["status"], "UNIT_PURGED")
        self.assertIsNone(stage.remote_head(key))
        before = list(self.api.writes)
        self.assertEqual(c.unit_purge(self.api, stage, review, next_main,
                                     reference_review=refs)["status"], "UNIT_PURGED")
        self.assertEqual(self.api.writes, before)

    def test_unit_purge_refuses_forged_journal(self):
        _, approval, stage = self.unit_fixture()
        c.unit_apply(self.api, stage, 123, approval)
        self.api.comments[-1]["user"] = {"login":"pzia", "id":11092036}
        with self.assertRaisesRegex(c.Refusal, "unauthenticated journal"):
            c.unit_purge(self.api, stage, self.review(approval), HEAD)
        self.assertEqual(stage.remote_head(c.unit_key(self.api.issue)), STAGE)

    def test_unit_no_gain_and_short_evidence(self):
        self.staging_issue()
        self.api.issue["body"] = "Evidence #42"
        self.api.comments[0]["body"] = "Unique proof"
        with self.assertRaisesRegex(c.Refusal, "no unit gain"):
            c.unit_plan(c.snapshot(self.api, 123))
        self.assertEqual(c.unit_replacement("Unique proof", 123), "Unique proof")
        self.assertEqual(self.api.writes, [])


    def test_unit_restore_keeps_stage_and_refuses_divergence(self):
        original, approval, stage = self.unit_fixture()
        c.unit_apply(self.api, stage, 123, approval)
        review = dict(self.review(approval), action="restore", reason="Restore exact staged originals")
        target = self.api.comments[0]["body"]
        self.api.comments[0]["body"] = "external edit"
        with self.assertRaisesRegex(c.Refusal, "unit text divergence"):
            c.unit_restore(self.api, stage, review, HEAD)
        self.api.comments[0]["body"] = target
        with patch.object(self.api, "replace_comment", side_effect=c.Refusal("interrupted restore")):
            with self.assertRaisesRegex(c.Refusal, "interrupted restore"):
                c.unit_restore(self.api, stage, review, HEAD)
        self.assertEqual(c.unit_restore(self.api, stage, review, HEAD)["status"], "UNIT_RESTORED")
        clean, markers = c.unit_split(c.snapshot(self.api, 123))
        self.assertEqual(c.issue_texts(clean), c.issue_texts(original))
        self.assertTrue(markers[-1].startswith(c.UNIT_RESTORED))
        self.assertEqual(stage.remote_head(c.unit_key(self.api.issue)), STAGE)
        with self.assertRaises(c.Refusal):
            c.unit_purge(self.api, stage, self.review(approval), HEAD)

    def test_unit_cycle_catches_missed_event_and_reuses_writer(self):
        _, approval, stage = self.unit_fixture()
        approvals = c.unit_policy(c.encode([approval]))
        self.assertEqual(c.unit_cycle(self.api, stage, approvals, (), closure=124)["status"],
                         "UNIT_NOT_AUTHORIZED")
        report = c.unit_cycle(self.api, stage, approvals, ())
        self.assertEqual(report["results"][0]["status"], "UNIT_DONE")
        self.assertEqual(report["next_page"], 1)
        self.assertEqual(c.unit_cycle(self.api, stage, approvals, (), closure=123)["status"], "UNIT_DONE")
        self.assertEqual(len(self.api.writes), 3)
        self.assertEqual(stage.published, 1)
        self.assertIsNotNone(stage.remote_head("cursor-v2"))

    def test_unit_cycle_cursor_fair_and_excluded(self):
        stage = Stage()
        approvals = {n: {} for n in range(101, 109)}
        with patch.object(c, "unit_apply", return_value={"status":"UNIT_DONE"}) as apply:
            first = c.unit_cycle(self.api, stage, approvals, {102})
            second = c.unit_cycle(self.api, stage, approvals, {102})
        self.assertEqual((first["page"], first["next_page"], second["page"], second["next_page"]),
                         (1, 2, 2, 1))
        self.assertEqual([call.args[2] for call in apply.call_args_list],
                         [101, 103, 104, 105, 106, 107, 108])

    def test_api_budget_refuses_before_transport(self):
        api = c.ReadOnlyAPI("synthetic-token")
        api.remaining = 0
        with patch.object(api.opener, "open") as opener:
            with self.assertRaisesRegex(c.Refusal, "budget exhausted"):
                api.get("/issues/123")
            opener.assert_not_called()

    def test_legacy_inventory_absent_refuses_before_writer(self):
        with self.assertRaisesRegex(c.Refusal, "protected legacy staging missing"):
            c.unit_legacy_exclusions(self.api, Stage())
        self.assertEqual(self.api.writes, [])

    def test_unit_activation_closed(self):
        with self.assertRaisesRegex(c.Refusal, "not activated"):
            c.unit_workflow_context({}, HEAD)

    def pilot_env(self):
        return {
            "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": c.REPO,
            "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_WORKFLOW_REF": c.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
            "GITHUB_SHA": HEAD, "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_ACTOR": "pzia", "GITHUB_TRIGGERING_ACTOR": "pzia",
            "GITHUB_ACTOR_ID": str(c.OWNER_ID), "BACKLOG_UNIT_ENABLED": "true",
            "BACKLOG_UNIT_APPROVALS": c.encode([c.UNIT_PILOT_APPROVAL]).decode(),
            "GITHUB_TOKEN": "synthetic-token",
        }

    def test_pilot_admission_exact_and_manual_only(self):
        env = self.pilot_env()
        self.assertEqual(c.unit_pilot_admission(env, HEAD, "unit-cycle"),
                         c.UNIT_PILOT_APPROVAL)
        for key, value in (("GITHUB_EVENT_NAME", "schedule"),
                           ("GITHUB_EVENT_NAME", "issues"),
                           ("GITHUB_ACTOR", "other"),
                           ("GITHUB_TRIGGERING_ACTOR", "other"),
                           ("GITHUB_ACTOR_ID", "1"),
                           ("GITHUB_REF", "refs/heads/other"),
                           ("GITHUB_SHA", STAGE),
                           ("GITHUB_RUN_ATTEMPT", "2"),
                           ("BACKLOG_UNIT_ENABLED", "false"),
                           ("BACKLOG_UNIT_APPROVALS", "[]")):
            with self.subTest(key=key, value=value), self.assertRaises(c.Refusal):
                c.unit_pilot_admission(dict(env, **{key: value}), HEAD, "unit-cycle")
        for entries in ([dict(c.UNIT_PILOT_APPROVAL, number=875)],
                        [dict(c.UNIT_PILOT_APPROVAL, manifest_sha256="b" * 64)],
                        [c.UNIT_PILOT_APPROVAL, dict(c.UNIT_PILOT_APPROVAL, number=875)],
                        [c.UNIT_PILOT_APPROVAL, c.UNIT_PILOT_APPROVAL]):
            with self.subTest(entries=entries), self.assertRaises(c.Refusal):
                c.unit_pilot_admission(dict(env, BACKLOG_UNIT_APPROVALS=c.encode(entries).decode()),
                                       HEAD, "unit-cycle")
        for mode in ("unit-purge", "unit-restore"):
            with self.assertRaisesRegex(c.Refusal, "pilot mode refused"):
                c.unit_pilot_admission(env, HEAD, mode)
        with patch.object(c, "UNIT_PILOT_ENABLED", False), self.assertRaises(c.Refusal):
            c.unit_pilot_admission(env, HEAD, "unit-cycle")
        self.assertFalse(c.UNIT_WRITES_ENABLED)

    def test_pilot_cli_routes_only_single_writer_without_cursor(self):
        with patch.dict(c.os.environ, self.pilot_env(), clear=True), \
                patch.object(c, "head", return_value=HEAD), \
                patch.object(c, "WriteAPI") as writer, \
                patch.object(c, "GitStage") as stage, \
                patch.object(c, "unit_legacy_exclusions", return_value={3205, 8418}), \
                patch.object(c, "unit_apply", return_value={"status": "UNIT_DONE"}) as apply, \
                patch.object(c, "unit_cycle") as cycle, \
                patch.object(c, "unit_purge") as purge, \
                patch.object(c, "unit_restore") as restore, patch("builtins.print"):
            self.assertEqual(c.main(["unit-cycle"]), 0)
            apply.assert_called_once_with(writer.return_value, stage.return_value, 874,
                                          c.UNIT_PILOT_APPROVAL, {3205, 8418})
            for mode in ("unit-purge", "unit-restore"):
                self.assertEqual(c.main([mode]), 2)
            self.assertEqual(apply.call_count, 1)
            cycle.assert_not_called()
            purge.assert_not_called()
            restore.assert_not_called()

    def test_git_transport_and_lease(self):
        with tempfile.TemporaryDirectory() as remote_dir, tempfile.TemporaryDirectory() as writer_dir:
            remote = c.GitStage(remote_dir)
            writer = c.GitStage(writer_dir)
            writer.remote = remote_dir
            self.staging_issue()
            key = c.unit_key(self.api.issue)
            raw = b'{"version":2}'
            commit = writer.publish(key, raw)
            self.assertEqual(writer.read_remote(key, commit), raw)
            self.assertEqual(writer.remote_head(key), commit)
            with self.assertRaises(c.Refusal):
                writer.publish(key, raw)
            with self.assertRaises(c.Refusal):
                writer.purge(key, "a" * 40)
            with self.assertRaisesRegex(c.Refusal, "legacy staging is read-only"):
                writer.purge(3205, commit)
            writer.purge(key, commit)
            self.assertIsNone(writer.remote_head(key))
            writer.advance_cursor(None, 2)
            cursor = writer.remote_head("cursor-v2")
            self.assertEqual(c.strict_json(writer.read_remote("cursor-v2", cursor))["next_page"], 2)
            with self.assertRaises(c.Refusal):
                writer.advance_cursor(None, 3)

    def test_pagination_and_duplicate(self):
        self.api.comments = [{"id":i+1,"body":"x"} for i in range(101)]
        self.api.issue["comments"] = 101
        self.assertEqual(len(c.snapshot(self.api,123)["comments"]),101)
        self.api.comments[-1]["id"] = 1
        with self.assertRaises(c.Refusal):
            c.snapshot(self.api,123)

    def test_duplicate_json(self):
        with self.assertRaises(c.Refusal):
            c.strict_json(b'{"x":1,"x":2}')

    def test_ref_injection(self):
        with self.assertRaises(c.Refusal):
            c.stage_ref("1/../../main")

    def test_comment_mutation_endpoint(self):
        api = c.WriteAPI("synthetic-token")
        with patch.object(api.opener,"open") as opener:
            response = opener.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{}'
            api.replace_comment(8, "stub")
            req = opener.call_args.args[0]
            self.assertEqual((req.method,req.full_url,c.strict_json(req.data)),
                             ("PATCH",c.API+"/issues/comments/8",{"body":"stub"}))
            with self.assertRaises(c.Refusal):
                api.replace_comment("8/../../main","stub")

class Legacy3205Tests(unittest.TestCase):
    def setUp(self):
        import copy
        from unittest.mock import Mock
        self.copy = copy.deepcopy
        self.api = Mock()
        self.stage = Stage()
        self.states = {}
        stamp = "2026-11-30T17:45:48Z"
        self.stamp = stamp
        originals = []
        for n, count in zip(sorted(c.LEGACY_3205_MEMBERS), (3, 2, 10, 6, 5)):
            issue = {"id": 6028807045 if n == 3205 else n + 100000,
                     "number": n, "title": "Synthetic legacy", "body": "Evidence #42 " * 100,
                     "state": "closed", "state_reason": "completed", "comments": count,
                     "created_at": stamp, "updated_at": stamp, "closed_at": stamp,
                     "html_url": f"https://github.com/pzia/cifereca/issues/{n}",
                     "labels": [{"name": "P0" if n == 3205 else "P-1"}],
                     "sub_issues_summary": {"total": 0},
                     "user": {"id": c.OWNER_ID, "login": "pzia"}}
            comments = [self.comment(n, i + 1, "Repeated #42 " * 100, False)
                        for i in range(count)]
            self.states[n] = {"issue": issue, "comments": comments}
            originals.append(c.public_projection(self.states[n]))
            expected = "Corpus transféré — P0 #3205 (consolidation #8195).\nRéférences : #42"
            issue["body"] = expected
            for comment in comments:
                comment["body"] = expected
        raw = c.encode({"version": 1, "repository": c.REPO, "p0": 3205,
                        "edges": {str(n): [] for n in self.states}, "snapshots": originals})
        old = c.encode({"version": 1, "repository": c.REPO, "p0": 8418, "snapshots": []})
        constants = patch.multiple(c, LEGACY_3205_COMMIT=STAGE, LEGACY_3205_DIGEST=c.sha256(raw),
                                   LEGACY_8418_COMMIT="c" * 40, LEGACY_8418_DIGEST=c.sha256(old))
        constants.start()
        self.addCleanup(constants.stop)
        self.stage.refs = {3205: (STAGE, raw), 8418: ("c" * 40, old)}
        self.stage.purge_3205 = Mock(side_effect=lambda commit: self.stage.purge(3205, commit))
        receipt = c.legacy_3205_receipt()
        for marker in ["BACKLOG-STAGING-START v1 " + receipt,
                       *["BACKLOG-STAGING-PROGRESS v1 " + receipt + " " + str(i)
                         for i in (10, 20, 30)], "BACKLOG-STAGING-DONE v1 " + receipt]:
            self.mark(3205, marker)
        self.api.get.side_effect = self.get
        self.api.mark.side_effect = self.mark
        self.env = {
            "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": c.REPO,
            "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_WORKFLOW_REF": c.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
            "GITHUB_SHA": HEAD, "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_ACTOR": "pzia", "GITHUB_TRIGGERING_ACTOR": "pzia",
            "GITHUB_ACTOR_ID": str(c.OWNER_ID), "BACKLOG_LEGACY_3205_ENABLED": "true",
            "BACKLOG_UNIT_ENABLED": "false"}
        self.review = {"action": "legacy-3205-purge", "number": 3205,
                       "stage_sha": STAGE, "manifest_sha256": c.sha256(raw),
                       "main_sha": HEAD, "reviewed": True, "authorized": True,
                       "reason": "No new durable knowledge"}

    def comment(self, n, cid, body, bot=True):
        return {"id": cid, "body": body, "user": dict(c.UNIT_BOT) if bot else
                {"id": c.OWNER_ID, "login": "pzia"},
                "html_url": f"https://github.com/pzia/cifereca/issues/{n}#issuecomment-{cid}",
                "created_at": self.stamp, "updated_at": self.stamp}

    def mark(self, n, body):
        self.assertEqual(n, 3205)
        snap = self.states[n]
        value = self.comment(n, len(snap["comments"]) + 100, body)
        snap["comments"].append(value)
        snap["issue"]["comments"] += 1
        return self.copy(value)

    def get(self, path):
        if path == "/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"sha": HEAD}}
        if path == "/issues/8249":
            return {"id": 6653848355, "number": 8249, "state": "closed",
                    "updated_at": "2026-11-27T20:46:26Z",
                    "body": "\n".join(f"<!-- backlog-master-lot-v1: {10000+i} ; {20000+i},{30000+i} ; public -->"
                                      for i in range(100))}
        parts = path.split("/")
        snap = self.states[int(parts[2])]
        if len(parts) == 3:
            return self.copy(snap["issue"])
        if parts[3].startswith("sub_issues?"):
            return []
        if parts[3] == "comments?per_page=100&page=1":
            return self.copy(snap["comments"])
        raise AssertionError(path)

    def run_purge(self, review=None, env=None):
        return c.legacy_3205_purge(self.api, self.stage, review or self.review,
                                   HEAD, env or self.env)

    def test_legacy_3205_inventory_requires_terminal_proof_and_8418(self):
        self.assertTrue(c.LEGACY_3205_MEMBERS <= c.unit_legacy_exclusions(self.api, self.stage))
        for n in c.LEGACY_3205_MEMBERS:
            with self.assertRaisesRegex(c.Refusal, "protected issue"):
                c.unit_eligible(self.states[n])
        stored = self.stage.refs.pop(3205)
        with self.assertRaisesRegex(c.Refusal, "protected legacy staging missing"):
            c.unit_legacy_exclusions(self.api, self.stage)
        self.stage.refs[3205] = stored
        self.stage.refs.pop(8418)
        with self.assertRaisesRegex(c.Refusal, "protected legacy staging missing"):
            c.unit_legacy_exclusions(self.api, self.stage)
        self.api.mark.assert_not_called()
        self.stage.purge_3205.assert_not_called()

    def test_legacy_3205_guard_refusals(self):
        with self.assertRaisesRegex(c.Refusal, "purge closed"):
            self.run_purge()
        with patch.object(c, "LEGACY_3205_PURGE_ENABLED", True):
            for field, value in (("number", 8418), ("stage_sha", "d" * 40),
                                 ("manifest_sha256", "0" * 64), ("authorized", False),
                                 ("reviewed", False), ("main_sha", STAGE)):
                with self.subTest(field=field), self.assertRaises(c.Refusal):
                    self.run_purge(dict(self.review, **{field: value}))
            for field, value in (("GITHUB_ACTOR", "other"), ("GITHUB_RUN_ATTEMPT", "2"),
                                 ("GITHUB_EVENT_NAME", "schedule"), ("BACKLOG_UNIT_ENABLED", "true"),
                                 ("BACKLOG_LEGACY_3205_ENABLED", "false")):
                with self.subTest(field=field), self.assertRaises(c.Refusal):
                    self.run_purge(env=dict(self.env, **{field: value}))
        self.api.mark.assert_not_called()
        self.stage.purge_3205.assert_not_called()

    def test_legacy_3205_purge_and_idempotence(self):
        retained = self.stage.refs[8418]
        with patch.object(c, "LEGACY_3205_PURGE_ENABLED", True):
            self.assertEqual(self.run_purge()["status"], "LEGACY_3205_PURGED")
            self.assertEqual(self.run_purge()["status"], "LEGACY_3205_PURGED")
        self.assertEqual(self.api.mark.call_count, 2)
        self.stage.purge_3205.assert_called_once_with(STAGE)
        self.assertEqual(self.stage.refs, {8418: retained})
        self.assertTrue(c.LEGACY_3205_MEMBERS <= c.unit_legacy_exclusions(self.api, self.stage))
        self.api.replace_body.assert_not_called()
        self.api.replace_comment.assert_not_called()
        self.stage.refs.pop(8418)
        with self.assertRaisesRegex(c.Refusal, "protected legacy staging missing"):
            c.unit_legacy_exclusions(self.api, self.stage)

    def test_legacy_3205_crash_before_or_after_delete(self):
        for after in (False, True):
            with self.subTest(after=after):
                # Reset only the synthetic state for each independent interruption.
                states, refs = self.copy(self.states), dict(self.stage.refs)
                def interrupted(commit):
                    if after:
                        self.stage.purge(3205, commit)
                    raise c.Refusal("interrupted")
                with patch.object(c, "LEGACY_3205_PURGE_ENABLED", True):
                    with patch.object(self.stage, "purge_3205", side_effect=interrupted):
                        with self.assertRaisesRegex(c.Refusal, "interrupted"):
                            self.run_purge()
                    self.assertEqual(self.stage.remote_head(3205) is None, after)
                    with self.assertRaises(c.Refusal):
                        c.unit_legacy_exclusions(self.api, self.stage)
                    self.assertEqual(self.run_purge()["status"], "LEGACY_3205_PURGED")
                self.assertEqual(self.api.mark.call_count, 2)
                self.states, self.stage.refs = states, refs
                self.api.mark.reset_mock()

    def test_legacy_3205_rejects_drift_and_forged_journal(self):
        original = self.copy(self.states)
        original_refs = dict(self.stage.refs)
        with patch.object(c, "LEGACY_3205_PURGE_ENABLED", True):
            for case in ("text", "reopen", "author", "ref", "8418", "done"):
                with self.subTest(case=case):
                    self.states, self.stage.refs = self.copy(original), dict(original_refs)
                    if case == "text":
                        self.states[8534]["comments"][0]["body"] = "Divergent"
                    elif case == "reopen":
                        self.states[8535]["issue"]["state"] = "open"
                    elif case == "author":
                        self.states[3205]["comments"][-1]["user"] = {"id": c.OWNER_ID, "login": "pzia"}
                    elif case == "ref":
                        self.stage.refs[3205] = ("d" * 40, original_refs[3205][1])
                    elif case == "8418":
                        self.stage.refs[8418] = (original_refs[8418][0], b"changed")
                    else:
                        self.states[3205]["comments"][-1]["body"] += " forged"
                    with self.assertRaises(c.Refusal):
                        self.run_purge()
                    self.assertEqual(self.stage.refs.get(3205)[1], original_refs[3205][1])
        self.api.mark.assert_not_called()
        self.stage.purge_3205.assert_not_called()

    def test_legacy_3205_git_lease_exact_only(self):
        with tempfile.TemporaryDirectory() as remote_dir, tempfile.TemporaryDirectory() as writer_dir:
            remote = c.GitStage(remote_dir)
            writer = c.GitStage(writer_dir)
            writer.remote = remote_dir
            commit = remote.make_commit(b'{"version":1}')
            remote.run("update-ref", c.stage_ref(3205), commit)
            remote.run("update-ref", c.stage_ref(8418), commit)
            with self.assertRaises(c.Refusal):
                writer.purge_3205(commit)
            with patch.multiple(c, LEGACY_3205_PURGE_ENABLED=True, LEGACY_3205_COMMIT=commit):
                with self.assertRaises(c.Refusal):
                    writer.purge_3205("d" * 40)
                writer.purge_3205(commit)
            self.assertIsNone(writer.remote_head(3205))
            self.assertEqual(writer.remote_head(8418), commit)


if __name__ == "__main__":
    unittest.main()
