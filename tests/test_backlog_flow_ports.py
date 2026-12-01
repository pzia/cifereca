"""Synthetic integration of FLUX with the shared #8564 ports; no network."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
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

    def test_inherited_synthetic_adapter_cases(self):
        self.assertTrue(f._selftest())

    def test_inherited_synthetic_runtime_cases(self):
        self.assertTrue(f._runtime_selftest())
