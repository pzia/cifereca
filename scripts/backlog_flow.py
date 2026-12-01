"""#8564 FLUX: inert read-only ingress adapter; no CLI, writer or workflow.

STOCK owns backlog_compaction.py and backlog-compaction.yml. The caller must
supply the shared engine, read-only API/stage and freshly verified exclusions.
The caller persists a proposed cursor only after accepting the completed step
with an exact-ref lease. Pending IDs survive a partial page. Runtime gate is closed.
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
        if str(exc) not in engine.UNIT_SCAN_REFUSALS | FLOW_TERMINAL_REFUSALS:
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
    cost = snapshot_budget(engine, api)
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
    retryable = {"flow observation drift", "unit metadata drift",
                 "unit identity or generation drift", "unit text divergence",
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


# Raccordement au workflow unique. Aucune activation par simple variable.
FLOW_CURSOR_WRITES_ENABLED = False
FLOW_TERMINAL_REFUSALS = frozenset({"not a repository issue", "foreign or unauthenticated journal",
    "other generation or ref drift", "unit journal state conflict"})


def snapshot_budget(engine, api):
    """Deux snapshots, chacun au plus trois scans complets du moteur commun."""
    engine.require(type(api.remaining) is int and api.remaining >= 0, "invalid flow API budget")
    return 6 * (2 + engine.MAX_PAGES)


def load_cursor(engine, stage):
    """Lecture authentifiée du namespace FLUX; jamais du curseur STOCK."""
    revision = stage.remote_head(CURSOR_KEY)
    if revision is None:
        return None, None
    engine.checked_sha(revision)
    raw = stage.read_remote(CURSOR_KEY, revision)
    cursor_decode(raw, engine)
    engine.require(stage.remote_head(CURSOR_KEY) == revision, "flow cursor ref drift")
    return raw, revision


def receive_cursor(proposal, *, engine, stage, accept):
    """Contract for synthetic or future host. Accept results before exact-ref CAS.
    Shared stage.replace_flow_cursor(expected, raw) must atomically replace ONLY
    flow-cursor-v1 using an exact lease (empty lease on creation), return the
    new commit SHA and refuse ambiguous push; no retry on ambiguous outcomes.
    The next invocation always reloads the remote state. No corpus writer here.
    """
    if proposal["status"] == "FLOW_BUDGET_DEFERRED":
        engine.require(proposal["next_cursor"] is None, "invalid deferred flow proposal")
        return None
    engine.require(proposal["status"] == "FLOW_CURSOR_PROPOSAL"
                   and proposal["cursor_key"] == CURSOR_KEY, "invalid flow proposal")
    previous, raw = proposal["expected_revision"], proposal["next_cursor"]
    engine.require(type(raw) is bytes and proposal["cursor_bytes"] == len(raw)
                   and proposal["destruction_enabled"] is False, "invalid flow proposal")
    cursor_decode(raw, engine)
    if previous is not None:
        engine.checked_sha(previous)
    engine.require(stage.remote_head(CURSOR_KEY) == previous, "flow cursor ref drift")
    engine.require(accept(proposal["results"]) is True, "flow results not received")
    # The acceptance callback is not a CAS. The shared writer MUST enforce the lease.
    commit = engine.checked_sha(stage.replace_flow_cursor(previous, raw))
    engine.require(stage.read_remote(CURSOR_KEY, commit) == raw
                   and stage.remote_head(CURSOR_KEY) == commit, "flow cursor verification failed")
    return commit


def workflow_context(env, current, engine):
    """Future host: same pinned workflow, separate cursor-only admission.
    Never called by the existing workflow until coordinated integration.
    """
    engine.require(FLOW_CURSOR_WRITES_ENABLED and env.get("BACKLOG_FLOW_CURSOR_ENABLED") == "true",
                   "flow cursor writes not activated")
    engine.checked_sha(current)
    engine.require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": engine.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": current,
        "GITHUB_WORKFLOW_REF": engine.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
    }.items()), "invalid flow workflow context")
    engine.require(all(env.get(k) != "true" for k in ("BACKLOG_STOCK_ENABLED",
        "BACKLOG_STOCK_PURGE_ENABLED", "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED")),
        "conflicting flow admission")
    kind = env.get("GITHUB_EVENT_NAME")
    engine.require(kind in ("issues", "schedule", "workflow_dispatch"), "invalid flow trigger")
    if kind == "workflow_dispatch":
        engine.require(env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == "pzia"
                       and env.get("GITHUB_ACTOR_ID") == str(engine.OWNER_ID), "unauthorized flow audit")
    return kind


def run_flow(env, current, now, *, engine, api, stage, accept):
    """Inert future entrypoint. Existing workflow only, contents write/issues read.
    Caller must serialize it in backlog-compaction; never call unit_apply or purge.
    """
    kind = workflow_context(env, current, engine)
    excluded = engine.stock_exclusions(api, stage)
    if kind == "issues":
        n = engine.unit_event_number(env)
        if api.remaining < snapshot_budget(engine, api):
            return {"status": "FLOW_BUDGET_DEFERRED", "destruction_enabled": False}
        return observe(n, engine=engine, api=api, stage=stage, excluded=excluded, measure=measurement)
    raw, revision = load_cursor(engine, stage)
    proposal = cursor_step(raw, revision, now, engine=engine, api=api, stage=stage,
                           excluded=excluded, read_page=lambda s, p, k: flow_page(api, s, p, k))
    commit = receive_cursor(proposal, engine=engine, stage=stage, accept=accept)
    # No raw cursor, text, secrets or unbounded logs in the workflow report.
    return {"status": proposal["status"], "cursor_sha": commit,
            "cursor_bytes": proposal.get("cursor_bytes", 0), "results": proposal["results"],
            "destruction_enabled": False}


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


def _runtime_selftest():
    """Offline exact-lease qualification with a local bare remote, no credentials."""
    import datetime as dt, json, os, re, subprocess, tempfile, unittest
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    import sys
    f = sys.modules[__name__]

    class Refusal(Exception): pass

    def require(ok, reason):
        if not ok: raise Refusal(reason)

    def sha(s):
        require(type(s) is str and bool(re.fullmatch(r'[0-9a-f]{40}', s)), 'invalid SHA')
        return s

    def timestamp(v):
        require(type(v) is str and bool(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ',v)), 'invalid UTC time')
        return dt.datetime.fromisoformat(v.replace('Z','+00:00'))

    def encode(x): return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

    def keys(x, k): require(type(x) is dict and set(x)==set(k),'invalid keys')

    def number(n):
        require(type(n) is int and 0<n<2**53,'invalid number');return n

    E=SimpleNamespace(require=require,checked_sha=sha,REPO='pzia/cifereca',OWNER_ID=11092036,
                      MAX_PAGES=20,timestamp=timestamp,encode=encode,strict_json=json.loads,
                      UNIT_SCAN_REFUSALS={"no unit gain"},
                      exact_keys=keys,number=number,UNIT_EXCLUDED={8564},Refusal=Refusal)
    class LocalStage:
        """Synthetic port using real local Git; no network, no GitHub credentials."""
        def __init__(self, base, remote):
            self.base=Path(base); self.remote=str(remote)
            self.env=dict(os.environ, GIT_AUTHOR_NAME='test',GIT_AUTHOR_EMAIL='test@invalid',
                          GIT_COMMITTER_NAME='test',GIT_COMMITTER_EMAIL='test@invalid')
            self.run('init','--bare','--quiet')
            self.writes=0
        def run(self,*args,data=None):
            try: return subprocess.run(['git','-C',str(self.base),*args],input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=self.env,check=True,timeout=10).stdout
            except subprocess.CalledProcessError: raise Refusal('local Git refusal') from None
        @staticmethod
        def ref(key):
            require(key in ('flow-cursor-v1','cursor-v2'),'wrong ref')
            return 'refs/heads/staging/backlog/'+key
        def remote_head(self,key):
            ref=self.ref(key); rows=self.run('ls-remote','--refs',self.remote,ref).splitlines()
            if not rows:return None
            require(len(rows)==1,'ambiguous'); s,n=rows[0].decode().split('\t');require(n==ref,'wrong ref');return sha(s)
        def make_commit(self,raw):
            blob=self.run('hash-object','-w','--stdin',data=raw).strip()
            tree=self.run('mktree',data=b'100644 blob '+blob+b'\tmanifest.json\n').strip()
            return sha(self.run('commit-tree',tree.decode(),data=b'Temporary backlog staging\n').decode().strip())
        def read_remote(self,key,commit):
            require(self.remote_head(key)==commit,'staging ref drift')
            self.run('fetch','--no-tags',self.remote,self.ref(key))
            require(self.run('rev-parse','FETCH_HEAD').decode().strip()==commit,'staging fetch drift')
            require(self.remote_head(key)==commit,'staging ref drift')
            require(self.run('rev-list','--count',commit).strip()==b'1','ancestry')
            require(bool(re.fullmatch(rb'100644 blob [0-9a-f]{40}\tmanifest\.json',self.run('ls-tree',commit).strip())),'unexpected tree')
            return self.run('show',commit+':manifest.json')
        def replace_flow_cursor(self,previous,raw):
            commit=self.make_commit(raw);ref=self.ref(f.CURSOR_KEY)
            self.run('push','--force-with-lease='+ref+':'+(previous or ''),self.remote,commit+':'+ref)
            self.writes+=1
            return commit

    class TestRuntime(unittest.TestCase):
        def setUp(self):
            self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
            root=Path(self.tmp.name)
            for name in ('remote','a','b','reader'):(root/name).mkdir()
            subprocess.run(['git','-C',str(root/'remote'),'init','--bare','--quiet'],check=True)
            self.a=LocalStage(root/'a',root/'remote');self.b=LocalStage(root/'b',root/'remote');self.reader=LocalStage(root/'reader',root/'remote')
            self.stock=self.a.make_commit(b'stock-only'); ref=self.a.ref('cursor-v2')
            self.a.run('push','--force-with-lease='+ref+':',self.a.remote,self.stock+':'+ref)
        def payload(self,turn='recent'):
            c=new_cursor(E); c['turn']=turn;return encode(c)
        def proposal(self,previous=None,turn='recent'):
            raw=self.payload(turn)
            return {'status':'FLOW_CURSOR_PROPOSAL','cursor_key':f.CURSOR_KEY,'expected_revision':previous,
                    'next_cursor':raw,'cursor_bytes':len(raw),'destruction_enabled':False,'results':[{'number':9000}]}
        def receive(self,p,stage=None,accept=lambda r:True):
            return f.receive_cursor(p,engine=E,stage=stage or self.a,accept=accept)
        def assert_stock(self): self.assertEqual(self.a.remote_head('cursor-v2'),self.stock)
        def test_create_and_update_fresh_read(self):
            self.assertEqual(f.load_cursor(E,self.reader),(None,None))
            x=self.receive(self.proposal()); self.assertEqual(f.load_cursor(E,self.reader),(self.payload(),x))
            y=self.receive(self.proposal(x,'replay')); self.assertNotEqual(x,y)
            self.assertEqual(f.load_cursor(E,self.reader),(self.payload('replay'),y)); self.assert_stock()
        def test_race_after_accept_create(self):
            def race(results): self.receive(self.proposal(turn='replay'),self.b); return True
            with self.assertRaises(Refusal):self.receive(self.proposal(),accept=race)
            self.assertEqual(self.a.writes,0);self.assertEqual(f.load_cursor(E,self.reader)[0],self.payload('replay'));self.assert_stock()
        def test_race_after_accept_update(self):
            x=self.receive(self.proposal())
            def race(results): self.receive(self.proposal(x,'replay'),self.b);return True
            with self.assertRaises(Refusal):self.receive(self.proposal(x),accept=race)
            self.assertEqual(self.a.writes,1);self.assertEqual(f.load_cursor(E,self.reader)[0],self.payload('replay'));self.assert_stock()
        def test_reject_stale_before_accept(self):
            self.receive(self.proposal()); accept=Mock(return_value=True)
            with self.assertRaises(Refusal):self.receive(self.proposal(turn='replay'),accept=accept)
            accept.assert_not_called();self.assertEqual(self.a.writes,1)
        def test_lost_ack_reload_no_retry(self):
            original=self.a.replace_flow_cursor
            def lost(*args):original(*args);raise Refusal('ambiguous push')
            with patch.object(self.a,'replace_flow_cursor',side_effect=lost) as call:
                with self.assertRaises(Refusal): self.receive(self.proposal())
                call.assert_called_once()
            raw,rev=f.load_cursor(E,self.reader);self.assertEqual(raw,self.payload())
            self.receive(self.proposal(rev,'replay'));self.assertEqual(self.a.writes,2);self.assert_stock()
        def test_rejection_and_deferred_zero_writes(self):
            with self.assertRaises(Refusal):self.receive(self.proposal(),accept=lambda r:False)
            accept=Mock(); self.assertIsNone(self.receive({'status':'FLOW_BUDGET_DEFERRED','next_cursor':None},accept=accept))
            accept.assert_not_called();self.assertEqual(self.a.writes,0);self.assert_stock()
        def test_invalid_key_and_payload_refused(self):
            for p in (dict(self.proposal(),cursor_key='cursor-v2'),dict(self.proposal(),next_cursor=b'{}',cursor_bytes=2),dict(self.proposal(),destruction_enabled=True)):
                with self.assertRaises(Refusal):self.receive(p)
            self.assertEqual(self.a.writes,0);self.assert_stock()
        def test_readback_drift_refused(self):
            original=self.a.read_remote
            def drift(key,commit):
                raw=original(key,commit);self.b.replace_flow_cursor(commit,self.payload('replay'));return raw
            with patch.object(self.a,'read_remote',side_effect=drift):
                with self.assertRaises(Refusal):self.receive(self.proposal())
            self.assertEqual(f.load_cursor(E,self.reader)[0],self.payload('replay'));self.assert_stock()
        def test_compiled_gate_and_context(self):
            current='a'*40
            env={'BACKLOG_FLOW_CURSOR_ENABLED':'true','GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':E.REPO,'GITHUB_REF':'refs/heads/main','GITHUB_RUN_ATTEMPT':'1','GITHUB_SHA':current,'GITHUB_WORKFLOW_REF':E.REPO+'/.github/workflows/backlog-compaction.yml@refs/heads/main','GITHUB_EVENT_NAME':'schedule'}
            with self.assertRaises(Refusal):f.workflow_context(env,current,E)
            with patch.object(f,'FLOW_CURSOR_WRITES_ENABLED',True):
                self.assertEqual(f.workflow_context(env,current,E),'schedule')
                for k,v in [('GITHUB_REF','refs/heads/test'),('GITHUB_RUN_ATTEMPT','2'),('BACKLOG_STOCK_ENABLED','true'),('GITHUB_EVENT_NAME','push'),('GITHUB_EVENT_NAME','workflow_dispatch')]:
                    with self.assertRaises(Refusal):f.workflow_context(dict(env,**{k:v}),current,E)
        def test_budget(self):
            self.assertEqual(f.snapshot_budget(E,SimpleNamespace(remaining=300)),132)
            with self.assertRaises(Refusal): f.snapshot_budget(E,SimpleNamespace(remaining=True))
        def test_closed_entrypoint_no_ports(self):
            api,stage,accept=Mock(),Mock(),Mock()
            with self.assertRaises(Refusal):f.run_flow({},'a'*40,'2026-12-01T01:00:00Z',engine=E,api=api,stage=stage,accept=accept)
            self.assertEqual(api.mock_calls,[]);self.assertEqual(stage.mock_calls,[]);accept.assert_not_called()

        def test_terminal_refusals_do_not_starve_page(self):
            for reason in f.FLOW_TERMINAL_REFUSALS | {"no unit gain"}:
                with patch.object(f, "inspect", side_effect=Refusal(reason)):
                    self.assertEqual(f.observe(9000, engine=E)["status"], "REFUSED")
            with patch.object(f, "inspect", side_effect=Refusal("GitHub request failed; do not retry mutations")):
                with self.assertRaises(Refusal): f.observe(9000, engine=E)

    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(TestRuntime)).wasSuccessful()


if __name__ == "__main__":
    prior_ok = _selftest()
    runtime_ok = _runtime_selftest()
    raise SystemExit(0 if prior_ok and runtime_ok else 1)
