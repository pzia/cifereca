"""#8564 FLUX: inert read-only ingress adapter; no CLI, writer or workflow.

STOCK owns backlog_compaction.py and backlog-compaction.yml. The caller must
supply the shared engine, read-only API/stage and freshly verified exclusions.
The caller persists a proposed cursor only after accepting the completed step
with an exact-ref lease. Pending IDs survive a partial page. No cursor is written here.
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
            and not any(label.get("name") == "PU" for label in issue.get("labels", []))
            and engine.timestamp(issue["closed_at"]) > engine.timestamp(CUTOFF))


def inspect(n, *, engine, api, stage, excluded, measure=None):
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
            "destruction_enabled": False,
            **({"measurement": measure(engine, manifest, live, raw, commit)} if measure else {})}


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


def dispatch(kind, *, event=None, since=None, page=None, read_page=None,
             cursor_raw=None, cursor_revision=None, now=None, **ports):
    """Existing workflow routing seam; inert until explicitly wired by STOCK."""
    engine = ports["engine"]
    if kind == "issues":
        return observe(event_number(event, engine), **ports)
    engine.require(kind in ("schedule", "workflow_dispatch"), "invalid flow trigger")
    if now is not None:
        return cursor_step(cursor_raw, cursor_revision, now, read_page=read_page, **ports)
    return sweep(since, page, read_page=read_page, **ports)


# Durable cursor protocol: independent of STOCK's cursor-v2. No live CAS here.
CURSOR_KEY = "flow-cursor-v1"
FLOW_READ_PATH = "/issues?state=closed&sort=updated&direction=asc&per_page=5&since={since}&page={page}"


def flow_page(api, since, page, size):
    """Requires STOCK to extend the existing ReadOnlyAPI.get allowlist exactly.
    No private transport bypass, no alternate API client.
    """
    from urllib.parse import quote
    if size != PAGE_SIZE or type(page) is not int or not 1 <= page <= MAX_PAGE:
        raise ValueError("invalid flow page request")
    return api.get(FLOW_READ_PATH.format(since=quote(since, safe=""), page=page))


def new_cursor(engine):
    def lane():
        return {"since": CUTOFF, "started": None, "page": 1,
                "pending": [], "full": False}
    return {"version": 1, "repository": engine.REPO, "cutoff": CUTOFF,
            "turn": "recent", "recent": lane(), "replay": lane()}


def cursor_decode(raw, engine):
    if raw is None:
        return new_cursor(engine)
    engine.require(type(raw) is bytes and len(raw) <= 4096, "invalid flow cursor size")
    value = engine.strict_json(raw)
    engine.exact_keys(value, ("version", "repository", "cutoff", "turn", "recent", "replay"))
    engine.require(engine.encode(value) == raw and type(value["version"]) is int
                   and value["version"] == 1 and value["repository"] == engine.REPO
                   and value["cutoff"] == CUTOFF and value["turn"] in ("recent", "replay"),
                   "invalid flow cursor identity")
    for name in ("recent", "replay"):
        lane = value[name]
        engine.exact_keys(lane, ("since", "started", "page", "pending", "full"))
        engine.require(type(lane["since"]) is str
                       and engine.timestamp(lane["since"]) >= engine.timestamp(CUTOFF)
                       and (name != "replay" or lane["since"] == CUTOFF)
                       and type(lane["page"]) is int and 1 <= lane["page"] <= MAX_PAGE
                       and type(lane["full"]) is bool and type(lane["pending"]) is list
                       and len(lane["pending"]) <= PAGE_SIZE, "invalid flow cursor lane")
        ids = [engine.number(n) for n in lane["pending"]]
        engine.require(len(ids) == len(set(ids)) and
                       (lane["started"] is not None or (lane["page"] == 1 and not ids and not lane["full"])),
                       "invalid flow cursor queue")
        if lane["started"] is not None:
            engine.require(engine.timestamp(lane["started"]) >= engine.timestamp(lane["since"]),
                           "invalid flow cursor anchor")
    return value


def overlap(anchor):
    from datetime import datetime, timedelta
    return max(CUTOFF, (datetime.fromisoformat(anchor.replace("Z", "+00:00"))
                        - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))


def measurement(engine, manifest, live, raw, commit):
    """Logical UTF-8 bytes, not Git storage billing. Future receipts are an estimate."""
    originals = engine.issue_texts(manifest["snapshot"])
    before = engine.metrics(originals)["bytes"]
    visible = engine.metrics(engine.issue_texts(live))["bytes"]
    targets = engine.metrics([engine.unit_replacement(t, manifest["number"]) for t in originals])["bytes"]
    stage = len(raw) if commit is not None else 0
    return {"original_bytes": before, "visible_bytes": visible, "staging_bytes": stage,
            "observed_delta_bytes": before - visible - stage,
            "projected_retained_bytes": targets + 560 + len(raw),
            "projected_after_authorized_purge_bytes": targets + 560,
            "receipt_estimate_bytes": 560, "global_gain_proven": False}


def cursor_step(raw, revision, now, *, engine, api, stage, excluded, read_page):
    """Propose one bounded step. The host must accept results before exact-ref CAS.
    raw/revision are from an independently verified read of CURSOR_KEY (or both None).
    Persist only next_cursor under expected_revision, never STOCK's cursor-v2.
    read_page must use the SAME budgeted API. No GitHub writes here.
    Alternate incremental and full-replay lanes; persist at most five pending IDs.
    REST offset pages can shift; replay provides eventual catch-up under finite churn.
    """
    engine.require((raw is None) == (revision is None), "unbound flow cursor")
    if revision is not None:
        engine.checked_sha(revision)
    value = cursor_decode(raw, engine)
    engine.require(type(now) is str and engine.timestamp(now) >= engine.timestamp(CUTOFF),
                   "invalid flow clock")
    name = value["turn"]
    lane = value[name]
    engine.require(engine.timestamp(now) >= engine.timestamp(lane["started"] or lane["since"]),
                   "flow clock regressed")
    # snapshot() permits three complete scans; inspect() invokes it twice.
    # Reserve the actual shared engine worst case, independent of stale list counts.
    cost = 6 * (2 + engine.MAX_PAGES)
    engine.require(type(api.remaining) is int and api.remaining >= 0, "invalid flow API budget")
    if api.remaining < cost + int(not lane["pending"]):
        return {"status": "FLOW_BUDGET_DEFERRED", "expected_revision": revision,
                "next_cursor": None, "results": [], "destruction_enabled": False}
    if not lane["pending"]:
        if lane["started"] is None:
            lane["started"] = now
        rows = read_page(lane["since"], lane["page"], PAGE_SIZE)
        engine.require(type(rows) is list and len(rows) <= PAGE_SIZE, "invalid flow page result")
        ids = [engine.number(row["number"]) for row in rows]
        engine.require(len(ids) == len(set(ids)), "duplicate flow candidate")
        lane["pending"] = [row["number"] for row in rows if in_scope(row, engine, excluded)]
        lane["full"] = len(rows) == PAGE_SIZE
        engine.require(not lane["full"] or lane["page"] < MAX_PAGE, "flow pagination limit")
    results = []
    # Drift is not a terminal success: retry via replay, without blocking neighbors.
    retryable = {"other generation or ref drift", "flow observation drift", "unit metadata drift",
                 "unit identity or generation drift", "unit text divergence", "unit journal state conflict",
                 "issue changed during scan", "unstable issue timestamp during scan"}
    while lane["pending"] and api.remaining >= cost:
        n = lane["pending"][0]
        try:
            result = observe(n, engine=engine, api=api, stage=stage, excluded=excluded,
                             measure=measurement)
        except engine.Refusal as exc:
            if str(exc) not in retryable:
                raise
            result = {"number": n, "status": "FLOW_RETRY_ON_REPLAY", "reason": str(exc)}
        results.append(result)
        lane["pending"].pop(0)
    if not lane["pending"]:
        if lane["full"]:
            lane["page"] += 1
            lane["full"] = False
        else:
            if name == "recent":
                lane["since"] = max(lane["since"], overlap(lane["started"]))
            lane.update(started=None, page=1, full=False)
    value["turn"] = "replay" if name == "recent" else "recent"
    payload = engine.encode(value)
    cursor_decode(payload, engine)
    return {"status": "FLOW_CURSOR_PROPOSAL", "expected_revision": revision,
            "cursor_key": CURSOR_KEY, "next_cursor": payload, "cursor_bytes": len(payload),
            "results": results, "destruction_enabled": False}


def gain_summary(measurements, *, cursor_bytes, document_delta_bytes):
    """One fixed, deduplicated cohort; positive document delta means growth.
    Caller supplies exact document delta and total persisted cursor bytes once.
    No global claim, no actual purge assumed in the observed result.
    """
    rows = list(measurements)
    ids = [(r["number"], r["generation"]) for r in rows]
    if len(ids) != len(set(ids)) or len({n for n, _ in ids}) != len(ids):
        raise ValueError("duplicate flow gain scope")
    if type(cursor_bytes) is not int or cursor_bytes < 0 or type(document_delta_bytes) is not int:
        raise ValueError("invalid flow overhead")
    overhead = cursor_bytes + document_delta_bytes
    data = [r["measurement"] for r in rows]
    before = sum(r["original_bytes"] for r in data)
    return {"issues": len(rows), "original_bytes": before,
            "observed_net_gain_bytes": sum(r["observed_delta_bytes"] for r in data) - overhead,
            "projected_retained_gain_bytes": before - sum(r["projected_retained_bytes"] for r in data) - overhead,
            "conditional_purge_gain_bytes": before - sum(r["projected_after_authorized_purge_bytes"] for r in data) - overhead,
            "cursor_bytes": cursor_bytes, "document_delta_bytes": document_delta_bytes,
            "global_gain_proven": False}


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
            self.api.remaining = 132
            r = cursor_step(None, None, self.now, **self.ports)
            self.assertEqual(r["status"], "FLOW_BUDGET_DEFERRED")
            self.assertIsNone(r["next_cursor"])
            self.read.assert_not_called()

        def test_partial_queue_and_alternation(self):
            from unittest.mock import patch
            def consume(n, **ports):
                self.api.remaining -= 100
                return {"number": n, "status": "FLOW_PREVIEW"}
            with patch(__name__ + ".observe", side_effect=consume):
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
            a = dispatch("schedule", now=self.now, **self.ports)
            state = cursor_decode(a["next_cursor"], self.e)
            self.assertEqual(state["recent"]["since"], "2026-12-01T02:00:00Z")
            b = dispatch("workflow_dispatch", cursor_raw=a["next_cursor"], cursor_revision="a" * 40,
                         now=self.now, **self.ports)
            self.assertEqual(cursor_decode(b["next_cursor"], self.e)["replay"]["since"], CUTOFF)
            self.assertEqual(self.read.call_args.args[0], CUTOFF)

        def test_transport_stops_without_proposal(self):
            from unittest.mock import patch
            with patch(__name__ + ".observe", side_effect=Refusal("GitHub request failed; do not retry mutations")):
                with self.assertRaises(Refusal):
                    cursor_step(None, None, self.now, **self.ports)
            self.stage.assert_not_called()

        def test_drift_does_not_starve_neighbors(self):
            from unittest.mock import patch
            self.read.return_value = self.rows[:2]
            with patch(__name__ + ".observe", side_effect=[Refusal("unit text divergence"), {"number": 9001}]):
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
            self.assertEqual(m["projected_retained_bytes"], 1664)
            row = {"number": 9000, "generation": self.now, "measurement": m}
            g = gain_summary([row], cursor_bytes=100, document_delta_bytes=20)
            self.assertEqual(g["observed_net_gain_bytes"], -228)
            self.assertEqual(g["conditional_purge_gain_bytes"], 316)
            self.assertFalse(g["global_gain_proven"])
            with self.assertRaises(ValueError):
                gain_summary([row, row], cursor_bytes=0, document_delta_bytes=0)

        def test_read_path_and_suspended_filter(self):
            flow_page(self.api, CUTOFF, 1, PAGE_SIZE)
            self.api.get.assert_called_once_with("/issues?state=closed&sort=updated&direction=asc&per_page=5&since=2026-12-01T00%3A00%3A00Z&page=1")
            self.assertFalse(in_scope(dict(self.rows[0], labels=[{"name": "PU"}]), self.e, set()))

    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(t) for t in (TestFlow, TestCycle))
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if _selftest() else 1)
