import copy
import fnmatch
import hashlib
import json
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from scripts import backlog_capitalization as c
from scripts import backlog_compaction as core

HEAD = "a" * 40


class API:
    def __init__(self):
        self.issue = {
            "id": 100, "number": 123, "title": "Synthetic capitalization",
            "body": "Decision #42\n" + "evidence " * 500,
            "state": "closed", "state_reason": "completed",
            "created_at": "2026-11-27T11:00:00Z", "updated_at": "2026-11-27T12:00:00Z",
            "closed_at": "2026-11-27T12:00:00Z",
            "html_url": "https://github.com/pzia/cifereca/issues/123",
            "labels": [{"name": "P2"}], "comments": 1,
            "sub_issues_summary": {"total": 0},
            "user": {"login": "pzia", "id": 11092036},
        }
        self.comments = [{
            "id": 8, "body": "Preuve " * 600,
            "html_url": "https://github.com/pzia/cifereca/issues/123#issuecomment-8",
            "created_at": "2026-11-27T11:00:00Z", "updated_at": "2026-11-27T11:00:00Z",
            "user": {"login": "pzia", "id": 11092036},
        }]
        self.writes = []
        self.remaining = c.MAX_API_REQUESTS
        self.rate_limit = 5000
        self.rate_remaining = 4999
        self.rate_reset_at = None
        self.next_id = 1000

    def tick(self):
        self.remaining -= 1

    def get(self, path):
        self.tick()
        if path == "/issues/123":
            return copy.deepcopy(self.issue)
        if path.startswith("/issues/123/comments?"):
            page = int(path.rsplit("=", 1)[1])
            return copy.deepcopy(self.comments[(page - 1) * 100:page * 100])
        if path == "/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"sha": HEAD}}
        if path == "":
            return {"full_name": core.REPO, "private": False, "visibility": "public"}
        raise AssertionError(path)

    def post_comment(self, n, body):
        self.tick()
        self.next_id += 1
        comment = {"id": self.next_id, "body": body,
                   "html_url": f"https://github.com/pzia/cifereca/issues/{n}#issuecomment-{self.next_id}",
                   "created_at": "2026-11-27T12:00:00Z", "updated_at": "2026-11-27T12:00:00Z",
                   "user": {"login": "github-actions[bot]", "id": 41898282}}
        self.comments.append(comment)
        self.issue["comments"] += 1
        self.writes.append(("post", n, self.next_id))
        return copy.deepcopy(comment)

    def replace_body(self, n, body):
        self.tick()
        self.issue["body"] = body
        self.writes.append(("body", n))

    def replace_comment(self, comment_id, body):
        self.tick()
        next(comment for comment in self.comments if comment["id"] == comment_id)["body"] = body
        self.writes.append(("comment", comment_id))


class Stage:
    def __init__(self):
        self.refs = {}
        self.remote = "synthetic"
        self.published = 0

    def run(self, *args, data=None):
        assert args[:3] == ("ls-remote", "--refs", self.remote)
        return b"".join((commit + "\t" + core.stage_ref(key) + "\n").encode()
                        for key, (commit, raw) in self.refs.items()
                        if fnmatch.fnmatch(core.stage_ref(key), args[3]))

    def remote_head(self, key):
        return self.refs.get(key, (None, None))[0]

    def publish(self, key, raw):
        core.require(self.remote_head(key) is None, "staging already exists")
        commit = hashlib.sha256(raw).hexdigest()[:40]
        self.refs[key] = (commit, raw)
        self.published += 1
        return commit

    def read_remote(self, key, commit):
        core.require(self.remote_head(key) == commit, "staging changed")
        return self.refs[key][1]

    def purge(self, key, commit):
        core.require(self.remote_head(key) == commit, "staging changed")
        del self.refs[key]

    def _replace_cursor(self, key, previous, raw):
        core.require(self.remote_head(key) == previous, "cursor ref drift")
        commit = hashlib.sha256(raw + (previous or "").encode()).hexdigest()[:40]
        self.refs[key] = (commit, raw)
        return commit


class Client:
    def __init__(self):
        self.calls = 0

    def metrics(self):
        return {"calls": self.calls, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0}


def fake_synthesis(client, manifest, stage_ref, commit):
    client.calls += 1
    final = {"domain": "core", "status": "historical", "decision": "Conserver la décision documentée.",
             "evidence": ["Le corpus source contient une preuve explicite."],
             "limits": ["La revue humaine reste requise pour une décision active."],
             "sources": [manifest["snapshot"]["issue"]["html_url"]], "chunk_ids": []}
    body = c.render_synthesis(manifest["number"], manifest, stage_ref, commit, final, 1, 2)
    return body, final


class CapitalizationTests(unittest.TestCase):
    def setUp(self):
        self.api = API()
        self.stage = Stage()
        self.client = Client()
        self.guard = patch.object(c, "reference_guard").start()
        self.synthesis = patch.object(c, "synthesize", side_effect=fake_synthesis).start()
        self.addCleanup(patch.stopall)

    def process(self, **kwargs):
        return c.process_issue(self.api, self.stage, self.client, 123, HEAD, **kwargs)

    def test_full_cycle_is_sourced_compacted_purged_and_idempotent(self):
        original_body = self.api.issue["body"]
        result = self.process()
        self.assertEqual(result["status"], "PURGED")
        self.assertEqual(self.stage.refs, {})
        snap = core.snapshot(self.api, 123)
        comment, state = c.find_state(snap, 123)
        self.assertEqual(state["status"], "PURGED")
        synthesis = c.find_synthesis(snap, 123, state["manifest_sha256"])
        self.assertIsNotNone(synthesis)
        self.assertIn(synthesis["html_url"], self.api.issue["body"])
        self.assertIn(synthesis["html_url"], self.api.comments[0]["body"])
        self.assertNotEqual(self.api.issue["body"], original_body)
        writes = list(self.api.writes)
        self.assertEqual(self.process()["status"], "PURGED")
        self.assertEqual(self.api.writes, writes)
        self.assertEqual(self.stage.published, 1)
        self.assertEqual(self.guard.call_count, 2)

    def test_purged_state_with_reappearing_ref_is_refused(self):
        self.process()
        snap = core.snapshot(self.api, 123)
        _, state = c.find_state(snap, 123)
        key = state["stage_ref"].removeprefix("refs/heads/staging/backlog/")
        self.stage.refs[key] = (state["stage_sha"], b"unexpected")
        with self.assertRaisesRegex(core.Refusal, "purged capitalization staging remains"):
            self.process()

    def test_terminal_state_requires_compaction_receipt(self):
        self.process()
        snap = core.snapshot(self.api, 123)
        comment, state = c.find_state(snap, 123)
        invalid = dict(state, compacted_sha256=None)
        forged = dict(comment, body=c.render_state(invalid))
        with self.assertRaisesRegex(core.Refusal, "compaction receipt missing"):
            c.parse_state(forged, 123)

    def test_interrupted_issue_writes_resume_without_duplicate_synthesis(self):
        for method in ("post_comment", "replace_body", "replace_comment"):
            for after in (False, True):
                with self.subTest(method=method, after=after):
                    self.setUp()
                    original = getattr(self.api, method)
                    def interrupted(*args):
                        if after:
                            original(*args)
                        raise core.Refusal("interrupted")
                    with patch.object(self.api, method, side_effect=interrupted):
                        with self.assertRaisesRegex(core.Refusal, "interrupted"):
                            self.process()
                    self.assertEqual(self.process()["status"], "PURGED")
                    snap = core.snapshot(self.api, 123)
                    _, state = c.find_state(snap, 123)
                    syntheses = [comment for comment in snap["comments"]
                                 if comment["body"].startswith(c.SYNTHESIS_MARKER)]
                    self.assertEqual(len(syntheses), 1)
                    self.assertEqual(state["status"], "PURGED")

    def test_interrupted_stage_publish_and_purge_resume(self):
        for method in ("publish", "purge"):
            with self.subTest(method=method):
                self.setUp()
                original = getattr(self.stage, method)
                def interrupted(*args):
                    original(*args)
                    raise core.Refusal("interrupted")
                with patch.object(self.stage, method, side_effect=interrupted):
                    with self.assertRaisesRegex(core.Refusal, "interrupted"):
                        self.process()
                self.assertEqual(self.process()["status"], "PURGED")
                self.assertEqual(self.stage.refs, {})

    def test_deferral_never_compacts_and_permanent_failure_is_not_retried(self):
        original = core.snapshot(self.api, 123)
        self.synthesis.side_effect = c.Deferred("invalid_synthesis", False)
        result = self.process()
        self.assertEqual(result["status"], "DEFERRED")
        self.assertEqual(result["reason"], "invalid_synthesis")
        self.assertEqual(self.api.issue["body"], original["issue"]["body"])
        self.assertEqual(self.api.comments[0]["body"], original["comments"][0]["body"])
        self.assertEqual(len(self.stage.refs), 1)
        self.assertEqual(self.process()["status"], "DEFERRED")
        self.assertEqual(self.synthesis.call_count, 1)

    def test_existing_partial_staging_resumes_with_synthesis_links(self):
        original = core.snapshot(self.api, 123)
        manifest = core.unit_plan(original)
        raw = core.encode(manifest)
        key = core.unit_key(self.api.issue)
        commit = self.stage.publish(key, raw)
        receipt = core.sha256(raw) + " " + commit
        self.api.post_comment(123, core.UNIT_ADMITTED + receipt)
        self.api.replace_body(123, core.unit_replacement(original["issue"]["body"], 123))
        with patch.object(c, "PILOT_EXISTING", frozenset({123})):
            result = self.process(allow_existing=True)
        self.assertEqual(result["status"], "PURGED")
        snap = core.snapshot(self.api, 123)
        _, state = c.find_state(snap, 123)
        synthesis = c.find_synthesis(snap, 123, state["manifest_sha256"])
        self.assertIn(synthesis["html_url"], self.api.issue["body"])
        self.assertIn(synthesis["html_url"], self.api.comments[0]["body"])
        self.assertTrue(any(comment["body"] == core.UNIT_ADMITTED + receipt for comment in snap["comments"]))

    def test_external_divergence_blocks_compaction_and_purge(self):
        original = self.api.replace_body
        def interrupt(*args):
            raise core.Refusal("interrupted")
        with patch.object(self.api, "replace_body", side_effect=interrupt):
            with self.assertRaises(core.Refusal):
                self.process()
        self.api.comments[0]["body"] = "external edit"
        with self.assertRaisesRegex(core.Refusal, "capitalization text divergence"):
            self.process()
        self.assertEqual(len(self.stage.refs), 1)

    def test_preview_purged_state_does_not_require_staging(self):
        self.process()
        result = c.preview_issue(self.api, self.stage, 123, HEAD)
        self.assertEqual(result["status"], "STATE")
        self.assertEqual(result["state"], "PURGED")

    def test_protected_issue_is_refused_before_any_write(self):
        with self.assertRaisesRegex(core.Refusal, "protected capitalization issue"):
            c.process_issue(self.api, self.stage, self.client, 874, HEAD)
        self.assertEqual(self.api.writes, [])
        self.assertEqual(self.stage.refs, {})


class ExistingPurgeTests(unittest.TestCase):
    def setUp(self):
        self.api = API()
        self.stage = Stage()
        patch.object(c, "reference_guard").start()
        self.addCleanup(patch.stopall)
        original = core.snapshot(self.api, 123)
        self.manifest = core.unit_plan(original)
        self.raw = core.encode(self.manifest)
        self.key = core.unit_key(self.api.issue)
        self.commit = self.stage.publish(self.key, self.raw)
        self.digest = core.sha256(self.raw)
        receipt = self.digest + " " + self.commit
        self.api.post_comment(123, core.UNIT_ADMITTED + receipt)
        self.api.replace_body(123, core.unit_replacement(original["issue"]["body"], 123))
        self.api.replace_comment(8, core.unit_replacement(original["comments"][0]["body"], 123))
        self.api.post_comment(123, core.UNIT_DONE + receipt)
        self.spec = {"key": self.key, "commit": self.commit, "manifest_sha256": self.digest,
                     "path": "docs/backlog/capitalizations/test.md"}
        self.scope = patch.dict(c.EXISTING_PURGE, {123: self.spec}, clear=True)
        self.scope.start()

    def document(self, ref, path):
        self.assertEqual((ref, path), (HEAD, self.spec["path"]))
        return (f"<!-- backlog-capitalization-source:123:{self.digest} -->\n"
                "https://github.com/pzia/cifereca/issues/123\n").encode()

    def purge(self):
        return c.purge_existing(self.api, self.stage, 123, HEAD, doc_reader=self.document)

    def test_existing_done_and_document_allow_idempotent_purge(self):
        result = self.purge()
        self.assertEqual(result["status"], "PURGED")
        self.assertIsNone(self.stage.remote_head(self.key))
        writes = list(self.api.writes)
        self.assertEqual(self.purge()["status"], "PURGED")
        self.assertEqual(self.api.writes, writes)

    def test_existing_purge_recovers_after_ref_delete(self):
        original = self.stage.purge
        def interrupted(*args):
            original(*args)
            raise core.Refusal("interrupted")
        with patch.object(self.stage, "purge", side_effect=interrupted):
            with self.assertRaisesRegex(core.Refusal, "interrupted"):
                self.purge()
        self.assertEqual(self.purge()["status"], "PURGED")

    def test_missing_document_marker_preserves_staging(self):
        with patch.dict(c.EXISTING_PURGE, {123: dict(self.spec, manifest_sha256="0" * 64)}):
            with self.assertRaisesRegex(core.Refusal, "existing capitalization document not verified"):
                self.purge()
        self.assertEqual(self.stage.remote_head(self.key), self.commit)

    def test_approved_live_scope_has_exact_digests(self):
        self.scope.stop()
        self.assertEqual(set(c.EXISTING_PURGE), {615, 8164})
        for spec in c.EXISTING_PURGE.values():
            self.assertEqual(len(spec["manifest_sha256"]), 64)
            self.assertEqual(len(spec["commit"]), 40)
            self.assertEqual(core.stage_ref(spec["key"]).endswith(spec["key"]), True)


class DenseTests(unittest.TestCase):
    def projection(self, body, comments=0):
        return {"issue": {"id": 100, "number": 123, "body": body,
                          "html_url": "https://github.com/pzia/cifereca/issues/123"},
                "comments": [{"id": index + 1, "body": "comment " * 10000,
                              "html_url": f"https://github.com/pzia/cifereca/issues/123#issuecomment-{index + 1}"}
                             for index in range(comments)]}

    def test_dense_source_is_chunked_within_bounds_and_coverage_is_unique(self):
        chunks = c.chunk_sources(self.projection("x" * 625_000))
        self.assertLessEqual(len(chunks), c.MAX_CHUNKS)
        self.assertTrue(all(sum(len(source["text"].encode("utf-8")) for source in chunk["sources"])
                            <= c.MAX_CHUNK_BYTES for chunk in chunks))
        ids = [source["source_id"] for chunk in chunks for source in chunk["sources"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreater(len(ids), 1)

    def test_625k_character_ticket_fits_complete_map_reduce_budget(self):
        class BudgetClient(Client):
            def __init__(self):
                super().__init__()
                self.input = 0
                self.output = 0
            def complete(self, system, user, max_output):
                self.calls += 1
                self.input += c.estimated_tokens(system + "\n" + user)
                self.output += max_output
                value = json.loads(user)
                if "chunk_id" in value:
                    return json.dumps({"chunk_id": value["chunk_id"], "summary": "Résumé factuel",
                                       "decisions": [], "limits": []})
                return json.dumps({"domain": "core", "status": "historical", "decision": "Decision",
                                   "evidence": ["Evidence"], "limits": [],
                                   "sources": [value["allowed_sources"][0]],
                                   "chunk_ids": [chunk["chunk_id"] for chunk in value["chunks"]]})

        manifest = {"number": 123, "snapshot": self.projection("x" * 625_000)}
        client = BudgetClient()
        body, _ = c.synthesize(client, manifest, core.stage_ref("issue-123-" + "a" * 64), "b" * 40)
        self.assertIn(c.SYNTHESIS_MARKER, body)
        self.assertLessEqual(client.calls, c.MAX_CALLS)
        self.assertLessEqual(client.input, c.MAX_ESTIMATED_INPUT_TOKENS)
        self.assertLessEqual(client.output, c.MAX_ESTIMATED_OUTPUT_TOKENS)

    def test_excessive_chunk_count_defers_synthesis(self):
        projection = self.projection("issue " * 1000, comments=40)
        manifest = {"number": 123, "snapshot": projection}
        with self.assertRaisesRegex(c.Deferred, "invalid_synthesis"):
            c.synthesize(Client(), manifest, core.stage_ref("issue-123-" + "a" * 64), "b" * 40)

    def test_final_validation_rejects_missing_coverage_and_invented_source(self):
        chunks = [{"chunk_id": "chunk-01", "sources": []}]
        base = {"domain": "core", "status": "historical", "decision": "Decision",
                "evidence": ["Evidence"], "limits": [], "sources": ["https://example.test/source"],
                "chunk_ids": ["chunk-01"]}
        self.assertEqual(c.parse_final(json.dumps(base), chunks, ["https://example.test/source"])["domain"], "core")
        with self.assertRaisesRegex(core.Refusal, "incomplete final chunk coverage"):
            c.parse_final(json.dumps(dict(base, chunk_ids=[])), chunks, ["https://example.test/source"])
        with self.assertRaisesRegex(core.Refusal, "invented or duplicate synthesis source"):
            c.parse_final(json.dumps(dict(base, sources=["https://example.test/invented"])),
                          chunks, ["https://example.test/source"])
        with self.assertRaisesRegex(core.Refusal, "unsafe synthesis text"):
            c.parse_final(json.dumps(dict(base, decision="<!-- hidden -->")), chunks,
                          ["https://example.test/source"])

    def test_map_reduce_uses_structured_chunk_and_final_outputs(self):
        class MapReduceClient(Client):
            def complete(self, system, user, max_output):
                self.calls += 1
                value = json.loads(user)
                if "chunk_id" in value:
                    return json.dumps({"chunk_id": value["chunk_id"], "summary": "Résumé factuel",
                                       "decisions": [], "limits": []})
                ids = [chunk["chunk_id"] for chunk in value["chunks"]]
                return json.dumps({"domain": "core", "status": "historical", "decision": "Decision",
                                   "evidence": ["Evidence"], "limits": [],
                                   "sources": [value["allowed_sources"][0]], "chunk_ids": ids})

        api = API()
        manifest = c.build_manifest(core.snapshot(api, 123))
        client = MapReduceClient()
        body, final = c.synthesize(client, manifest, core.stage_ref(core.unit_key(api.issue)), "b" * 40)
        self.assertEqual(client.calls, 1 + len(c.chunk_sources(manifest["snapshot"])))
        self.assertIn(c.SYNTHESIS_MARKER, body)
        self.assertEqual(final["domain"], "core")


class Response:
    status = 200
    def __init__(self, value):
        self.raw = json.dumps(value).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, limit):
        return self.raw[:limit]


class Opener:
    def __init__(self):
        self.calls = 0
    def open(self, request, timeout):
        self.calls += 1
        if self.calls < 3:
            raise urllib.error.HTTPError(request.full_url, 429, "rate limited", {}, None)
        return Response({"choices": [{"message": {"content": "{}"}}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


class MistralTests(unittest.TestCase):
    def test_retries_are_bounded_and_usage_is_measured(self):
        opener = Opener()
        sleeps = []
        client = c.MistralClient("synthetic", opener=opener, sleep=sleeps.append)
        self.assertEqual(client.complete("system", "user", 100), "{}")
        self.assertEqual(opener.calls, 3)
        self.assertEqual(sleeps, [1, 2])
        self.assertEqual(client.metrics()["input_tokens"], 10)
        self.assertEqual(client.metrics()["output_tokens"], 5)

    def test_permanent_http_rejection_is_not_retried(self):
        opener = Opener()
        error = urllib.error.HTTPError("https://api.mistral.ai/v1/chat/completions", 400, "bad request", {}, None)
        with patch.object(opener, "open", side_effect=error):
            client = c.MistralClient("synthetic", opener=opener, sleep=lambda _: self.fail("unexpected retry"))
            with self.assertRaises(c.Deferred) as caught:
                client.complete("system", "user", 100)
        self.assertEqual(caught.exception.reason, "mistral_rejected")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(client.calls, 1)

    def test_token_budget_defers_before_transport(self):
        opener = Opener()
        client = c.MistralClient("synthetic", opener=opener)
        client.estimated_input = c.MAX_ESTIMATED_INPUT_TOKENS
        with self.assertRaisesRegex(c.Deferred, "token_budget_exceeded"):
            client.complete("system", "user", 100)
        self.assertEqual(opener.calls, 0)


class ScanAPI(API):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def get(self, path):
        if path.startswith("/issues?state=closed&sort=updated&direction=asc&per_page=100&page="):
            self.tick()
            page = int(path.split("&page=", 1)[1].split("&", 1)[0])
            return copy.deepcopy(self.rows[(page - 1) * 100:page * 100])
        return super().get(path)


class CursorTests(unittest.TestCase):
    NOW = "2026-12-27T12:00:00Z"
    SINCE = "2026-12-27T11:00:00Z"

    def rows(self, *numbers):
        return [{"number": n, "state": "closed", "body": "Evidence " * 500,
                 "updated_at": "2026-12-27T11:30:00Z", "closed_at": "2026-12-27T11:00:00Z",
                 "labels": []} for n in numbers]

    def test_recent_boundary_and_empty_resume(self):
        api = ScanAPI([])
        stage = Stage()
        with self.assertRaisesRegex(core.Refusal, "outside recent boundary"):
            c.run_auto(api, stage, Client(), HEAD, since="2026-12-01T00:00:00Z", now=self.NOW)
        result = c.run_auto(api, stage, Client(), HEAD, since=self.SINCE, now=self.NOW)
        self.assertEqual(result["results"], [])
        first = stage.remote_head(c.CURSOR_KEY)
        self.assertIsNotNone(first)
        again = c.run_auto(api, stage, Client(), HEAD, now=self.NOW)
        self.assertEqual(again["cursor_sha"], first)
        self.assertEqual(c.decode_cursor(stage.read_remote(c.CURSOR_KEY, first))["pending"], [])

    def test_retry_is_durable_then_terminal(self):
        api = ScanAPI(self.rows(123, 124))
        stage = Stage()
        outcomes = iter([
            {"status": "DEFERRED", "number": 123, "retryable": True, "attempts": 1},
            {"status": "PURGED", "number": 124, "attempts": 0},
        ])
        with patch.object(c, "process_issue", side_effect=lambda *args: next(outcomes)):
            result = c.run_auto(api, stage, Client(), HEAD, since=self.SINCE, now=self.NOW)
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["retry"], [123])
        with patch.object(c, "process_issue", return_value={"status": "PURGED", "number": 123, "attempts": 1}):
            result = c.run_auto(api, stage, Client(), HEAD, now=self.NOW)
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["retry"], [])

    def test_partial_stays_pending_and_active_reference_is_skipped(self):
        api = ScanAPI(self.rows(123))
        stage = Stage()
        with patch.object(c, "process_issue", return_value={"status": "PARTIAL", "number": 123}):
            result = c.run_auto(api, stage, Client(), HEAD, since=self.SINCE, now=self.NOW)
        self.assertEqual(result["pending"], [123])
        with patch.object(c, "process_issue", side_effect=core.Refusal("active incoming reference")):
            result = c.run_auto(api, stage, Client(), HEAD, now=self.NOW)
        self.assertEqual(result["results"][0]["status"], "SKIPPED")
        self.assertEqual(result["pending"], [])

    def test_technical_drift_aborts_without_dequeue(self):
        api = ScanAPI(self.rows(123))
        stage = Stage()
        with patch.object(c, "process_issue", side_effect=core.Refusal("capitalization text divergence")):
            with self.assertRaisesRegex(core.Refusal, "divergence"):
                c.run_auto(api, stage, Client(), HEAD, since=self.SINCE, now=self.NOW)
        _, _, cursor = c.read_cursor(stage)
        self.assertEqual(cursor["pending"], [123])


class DocumentationTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def read(self, path):
        return (self.ROOT / path).read_text()

    def test_agent_context_and_domain_budgets(self):
        common = ["AGENTS.md", ".agents/roles/backlog.md", "docs/backlog/index.md"]
        total = sum(c.estimated_tokens(self.read(path)) for path in common)
        self.assertLessEqual(total, 12_000)
        for path in (self.ROOT / "docs/backlog/capitalizations").glob("*.md"):
            self.assertLessEqual(c.estimated_tokens(path.read_text()), 4_000, str(path))

    def test_existing_purge_documents_have_exact_source_markers(self):
        for n, spec in c.EXISTING_PURGE.items():
            body = self.read(spec["path"])
            self.assertIn(f"<!-- backlog-capitalization-source:{n}:{spec['manifest_sha256']} -->", body)
            self.assertIn(f"https://github.com/{core.REPO}/issues/{n}", body)

    def test_direct_scripts_are_classified_in_diagnostic_inventory(self):
        body = self.read("docs/CORE-P1-3913-DIAGNOSTIC-TOOLS.md")
        self.assertIn("scripts/backlog_capitalization.py", body)
        self.assertIn("scripts/backlog_capitalization_docs.py", body)
        self.assertIn("T/N : preview ; N+M : pilote et auto", body)
        self.assertIn("T/N+M", body)

    def test_active_routing_uses_operations_and_domain_index(self):
        for path in ("AGENTS.md", ".agents/roles/backlog.md"):
            body = self.read(path)
            self.assertIn("BACKLOG-OPERATIONS.md", body)
            self.assertIn("docs/backlog/index.md", body)
            self.assertNotIn("BACKLOG-COMPACTION.md", body)
        operations = self.read("docs/BACKLOG-OPERATIONS.md")
        self.assertIn("désactivée par défaut", operations)
        for n in (874, 3205, 8418):
            self.assertIn(f"#{n}", operations)


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = Path(__file__).resolve().parents[1] / ".github/workflows/backlog-capitalization.yml"
        cls.text = cls.path.read_text()
        cls.preview = cls.text.split("  preview:", 1)[1].split("  pilot:", 1)[0]
        cls.pilot = cls.text.split("  pilot:", 1)[1].split("  auto:", 1)[0]
        cls.auto = cls.text.split("  auto:", 1)[1].split("  docs:", 1)[0]
        cls.docs = cls.text.split("  docs:", 1)[1]

    def test_triggers_and_concurrency_are_bounded(self):
        self.assertIn("issues:", self.text)
        self.assertIn("schedule:", self.text)
        self.assertNotIn("pull_request:", self.text)
        self.assertEqual(self.text.count("group: backlog-compaction"), 2)
        self.assertEqual(self.text.count("cancel-in-progress: false"), 3)
        self.assertIn("cron: '17 * * * *'", self.text)

    def test_preview_is_read_only_and_has_no_mistral_secret(self):
        self.assertIn("contents: read", self.preview)
        self.assertIn("issues: read", self.preview)
        self.assertNotIn("issues: write", self.preview)
        self.assertNotIn("MISTRAL_API_KEY", self.preview)
        self.assertIn("backlog_capitalization preview", self.preview)

    def test_writers_require_new_switch_and_disable_every_legacy_writer(self):
        for block in (self.pilot, self.auto):
            self.assertIn("issues: write", block)
            self.assertIn("MISTRAL_API_KEY", block)
            for switch in c.OLD_SWITCHES:
                self.assertIn(f"vars.{switch} != 'true'", block)
        self.assertIn("vars.BACKLOG_CAPITALIZATION_PILOT_ENABLED == 'true'", self.pilot)
        self.assertIn("vars.BACKLOG_CAPITALIZATION_ENABLED == 'true'", self.auto)
        self.assertIn("BACKLOG_CAPITALIZATION_SINCE", self.auto)

    def test_documentation_job_is_budgeted_and_draft_only(self):
        self.assertIn("cron: '37 3 * * 1'", self.text)
        self.assertIn("group: backlog-capitalization-docs", self.docs)
        self.assertIn("pull-requests: write", self.docs)
        self.assertIn("issues: read", self.docs)
        self.assertNotIn("issues: write", self.docs)
        self.assertIn("git add -- docs/backlog", self.docs)
        self.assertIn("gh pr create --repo pzia/cifereca --draft", self.docs)
        self.assertNotIn("--auto-merge", self.docs)
        self.assertNotIn("MISTRAL_API_KEY", self.docs)


class AdmissionTests(unittest.TestCase):
    def env(self, mode="pilot"):
        return {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": core.REPO,
                "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_WORKFLOW_REF": c.WORKFLOW, "GITHUB_SHA": HEAD,
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "pzia",
                "GITHUB_TRIGGERING_ACTOR": "pzia", "GITHUB_ACTOR_ID": str(core.OWNER_ID),
                "BACKLOG_CAPITALIZATION_PILOT_ENABLED": "true"}

    def test_pilot_context_and_legacy_exclusion(self):
        env = self.env()
        c.workflow_context(env, HEAD, mode="pilot")
        with self.assertRaisesRegex(core.Refusal, "legacy backlog writer still enabled"):
            c.workflow_context(dict(env, BACKLOG_FLOW_COMPACTION_ENABLED="true"), HEAD, mode="pilot")
        with self.assertRaisesRegex(core.Refusal, "capitalization pilot not authorized"):
            c.workflow_context(dict(env, BACKLOG_CAPITALIZATION_PILOT_ENABLED="false"), HEAD, mode="pilot")

    def test_auto_requires_distinct_general_switch(self):
        env = self.env()
        env["GITHUB_EVENT_NAME"] = "schedule"
        with self.assertRaisesRegex(core.Refusal, "capitalization automation not enabled"):
            c.workflow_context(env, HEAD, mode="auto")
        env["BACKLOG_CAPITALIZATION_ENABLED"] = "true"
        env["BACKLOG_CAPITALIZATION_PILOT_ENABLED"] = "false"
        c.workflow_context(env, HEAD, mode="auto")


if __name__ == "__main__":
    unittest.main()
