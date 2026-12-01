"""#8564 FLUX: inert read-only ingress adapter; no CLI, writer or workflow.

STOCK owns backlog_compaction.py and backlog-compaction.yml. The caller must
supply the shared engine, read-only API/stage and freshly verified exclusions.
The caller persists a proposed sweep cursor only after accepting the entire
page; it must use a separate namespace from STOCK. No cursor is written here.
The future workflow must pin trusted code, use the existing concurrency group,
and keep writer admission closed until separate owner authorization.
"""

CUTOFF = "2026-12-01T00:00:00Z"
PROTECTED = frozenset({874, 3205, 8418})
PAGE_SIZE = 5
MAX_PAGE = 9999


def event_number(event, engine):
    """Use the event only as a hint; authoritative state is reread."""
    engine.require(event.get("action") == "closed"
                   and event.get("repository", {}).get("full_name") == engine.REPO,
                   "invalid flow event")
    issue = event.get("issue", {})
    engine.require("pull_request" not in issue, "not a repository issue")
    return engine.number(issue.get("number"))


def in_scope(issue, engine, excluded):
    n = engine.number(issue["number"])
    return (n not in PROTECTED and n not in engine.UNIT_EXCLUDED and n not in excluded
            and "pull_request" not in issue and issue.get("state") == "closed"
            and engine.timestamp(issue["closed_at"]) > engine.timestamp(CUTOFF))


def inspect(n, *, engine, api, stage, excluded):
    """Read a candidate; reuse manifest and reconciliation primitives only."""
    n = engine.number(n)
    if n in PROTECTED or n in engine.UNIT_EXCLUDED or n in excluded:
        return {"number": n, "status": "EXCLUDED"}
    live = engine.snapshot(api, n, closed=None)
    if not in_scope(live["issue"], engine, excluded):
        return {"number": n, "status": "EXCLUDED"}
    key = engine.unit_key(live["issue"])
    refs = stage.run("ls-remote", "--refs", stage.remote,
                     f"refs/heads/staging/backlog/issue-{n}-*").splitlines()
    commit = stage.remote_head(key)
    engine.require(len(refs) == int(commit is not None), "other generation or ref drift")
    if commit is None:
        manifest = engine.unit_plan(live, PROTECTED | set(excluded))
        raw = engine.encode(manifest)
        status = "FLOW_PREVIEW"
        clean = live
        journals = []
    else:
        raw, manifest = engine.unit_bound_stage(stage, key, commit)
        clean, journals = engine.unit_split(live)
        status = "FLOW_RECONCILE"
    digest = engine.sha256(raw)
    pending, applied = engine.unit_reconcile(manifest, clean)
    receipt = engine.UNIT_DONE + digest + " " + str(commit)
    engine.require(journals in ([], [receipt]) and (not journals or not pending),
                   "unit journal state conflict")
    engine.require(engine.snapshot(api, n, closed=None) == live
                   and stage.remote_head(key) == commit
                   and stage.run("ls-remote", "--refs", stage.remote,
                                 f"refs/heads/staging/backlog/issue-{n}-*").splitlines() == refs,
                   "flow observation drift")
    return {"number": n, "generation": live["issue"]["closed_at"],
            "status": "FLOW_DONE" if journals else status, "manifest_sha256": digest,
            "stage_sha": commit, "stage_bytes": len(raw), "pending": len(pending),
            "applied": applied, "authorization_verified": False,
            "destruction_enabled": False}


def observe(n, **ports):
    """Known policy refusals are safe terminal observations; transport/drift aborts page."""
    engine = ports["engine"]
    try:
        return inspect(n, **ports)
    except engine.Refusal as exc:
        if str(exc) not in engine.UNIT_SCAN_REFUSALS:
            raise
        return {"number": n, "status": "REFUSED", "reason": str(exc)}


def sweep(since, page, *, read_page, engine, api, stage, excluded):
    """One incremental page. read_page(since,page,5) returns closed issues,
    sorted by updated asc; since is inclusive via a caller-side overlap.
    Caller must periodically replay from CUTOFF to catch shifting REST pages.
    Cursor advancement is proposed only on success, never on a partial failure.
    """
    engine.require(type(since) is str and engine.timestamp(since) >= engine.timestamp(CUTOFF),
                   "invalid flow watermark")
    engine.require(type(page) is int and 1 <= page <= MAX_PAGE, "invalid flow page")
    rows = read_page(since, page, PAGE_SIZE)
    engine.require(type(rows) is list and len(rows) <= PAGE_SIZE, "invalid flow page result")
    ids = [engine.number(row["number"]) for row in rows]
    engine.require(len(ids) == len(set(ids)), "duplicate flow candidate")
    results = []
    for row in rows:
        n = row["number"]
        if in_scope(row, engine, excluded):
            results.append(observe(n, engine=engine, api=api, stage=stage, excluded=excluded))
    engine.require(len(rows) < PAGE_SIZE or page < MAX_PAGE, "flow pagination limit")
    return {"status": "FLOW_READ_ONLY_PAGE", "since": since, "page": page,
            "next_page": page + 1 if len(rows) == PAGE_SIZE else 1,
            "complete": len(rows) < PAGE_SIZE, "results": results,
            "destruction_enabled": False}


def dispatch(kind, *, event=None, since=None, page=None, read_page=None, **ports):
    """Existing workflow routing seam; inert until explicitly wired by STOCK."""
    engine = ports["engine"]
    if kind == "issues":
        return observe(event_number(event, engine), **ports)
    engine.require(kind in ("schedule", "workflow_dispatch"), "invalid flow trigger")
    return sweep(since, page, read_page=read_page, **ports)


def _selftest():
    """Synthetic adapter qualification only; never imports or calls a writer."""
    import unittest
    from unittest.mock import Mock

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
            self.e.unit_plan.return_value = {"manifest": 1}
            self.e.encode.return_value = b"manifest"
            self.e.sha256.return_value = "digest"
            self.e.unit_reconcile.return_value = ([(None, "target")], 0)
            self.stage = Mock(remote="origin")
            self.stage.run.return_value = b""
            self.stage.remote_head.return_value = None
            self.ports = dict(engine=self.e, api=Mock(), stage=self.stage, excluded={9001})
            self.event = {"action": "closed", "repository": {"full_name": self.e.REPO}, "issue": self.row}

        def test_duplicate_event_is_same_preview(self):
            first = dispatch("issues", event=self.event, **self.ports)
            self.assertEqual(first, dispatch("issues", event=self.event, **self.ports))
            self.assertEqual(first["status"], "FLOW_PREVIEW")
            self.assertFalse(first["authorization_verified"])
            self.e.unit_apply.assert_not_called()
            self.stage.publish.assert_not_called()

        def test_wrong_event(self):
            for patch in ({"action": "opened"}, {"repository": {"full_name": "other/repo"}},
                          {"issue": dict(self.row, pull_request={})}):
                with self.assertRaises(Refusal):
                    dispatch("issues", event=dict(self.event, **patch), **self.ports)
            self.e.snapshot.assert_not_called()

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
            self.stage.run.return_value = b"ref\n"
            self.stage.remote_head.return_value = "commit"
            self.e.unit_bound_stage.return_value = (b"manifest", {"manifest": 1})
            self.e.unit_split.return_value = (self.live, [])
            self.assertEqual(inspect(9000, **self.ports)["status"], "FLOW_RECONCILE")
            self.e.unit_plan.assert_not_called()
            self.e.unit_split.return_value = (self.live, ["done digest commit"])
            self.e.unit_reconcile.return_value = ([], 1)
            self.assertEqual(inspect(9000, **self.ports)["status"], "FLOW_DONE")

        def test_previous_generation(self):
            self.stage.run.return_value = b"old-ref\n"
            with self.assertRaises(Refusal):
                inspect(9000, **self.ports)
            self.e.unit_plan.assert_not_called()

        def test_drift(self):
            self.e.snapshot.side_effect = [self.live, {"issue": dict(self.row, state="open")}]
            with self.assertRaises(Refusal):
                inspect(9000, **self.ports)

        def test_lost_event_sweep(self):
            read = Mock(return_value=[self.row, dict(self.row, number=874), dict(self.row, number=9001)])
            result = dispatch("schedule", since=CUTOFF, page=2, read_page=read, **self.ports)
            read.assert_called_once_with(CUTOFF, 2, PAGE_SIZE)
            self.assertEqual([r["number"] for r in result["results"]], [9000])
            self.assertEqual(result["next_page"], 1)

        def test_page_and_duplicates(self):
            rows = [dict(self.row, number=874+i, closed_at=CUTOFF) for i in range(PAGE_SIZE)]
            result = sweep(CUTOFF, 2, read_page=lambda *a: rows, **self.ports)
            self.assertEqual(result["next_page"], 3)
            for bad in ([self.row, self.row], rows + [self.row]):
                with self.assertRaises(Refusal):
                    sweep(CUTOFF, 1, read_page=lambda *a: bad, **self.ports)

        def test_refusal_and_transport(self):
            self.e.unit_plan.side_effect = Refusal("no unit gain")
            self.assertEqual(observe(9000, **self.ports)["status"], "REFUSED")
            self.e.unit_plan.side_effect = Refusal("GitHub request failed; do not retry mutations")
            with self.assertRaises(Refusal):
                sweep(CUTOFF, 1, read_page=lambda *a: [self.row], **self.ports)

    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(TestFlow)).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if _selftest() else 1)
