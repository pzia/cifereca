"""#8564 FLUX: ingress adapter; cursor and corpus writes disabled.

The common engine owns backlog_compaction.py and backlog-compaction.yml. The caller must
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


def in_scope(issue, engine, excluded):
    n = engine.number(issue["number"])
    return (n not in PROTECTED and n not in engine.UNIT_EXCLUDED and n not in excluded
            and "pull_request" not in issue and issue.get("state") == "closed"
            and not any(label.get("name") == "PU" for label in issue.get("labels", []))
            and engine.timestamp(issue["closed_at"]) > engine.timestamp(CUTOFF))


def generation_ref(n, key, engine, stage):
    """One wildcard lookup binds the exact generation and rejects older refs."""
    refs = stage.run("ls-remote", "--refs", stage.remote,
                     f"refs/heads/staging/backlog/issue-{n}-*").splitlines()
    if not refs:
        return None
    engine.require(len(refs) == 1, "other generation or ref drift")
    fields = refs[0].decode("ascii").split("\t")
    engine.require(len(fields) == 2 and fields[1] == engine.stage_ref(key),
                   "other generation or ref drift")
    return engine.checked_sha(fields[0])


def inspect(n, *, engine, api, stage, excluded, measure=None):
    """Read a candidate; reuse manifest and reconciliation primitives only."""
    n = engine.number(n)
    if n in PROTECTED or n in engine.UNIT_EXCLUDED or n in excluded:
        return {"number": n, "status": "EXCLUDED"}
    live = engine.snapshot(api, n, closed=None)
    if not in_scope(live["issue"], engine, excluded):
        return {"number": n, "status": "EXCLUDED"}
    key = engine.unit_key(live["issue"])
    commit = generation_ref(n, key, engine, stage)
    terminal = engine.flow_purge_terminal(live, commit)
    if terminal is not None:
        engine.require(engine.snapshot(api, n, closed=None) == live
                       and generation_ref(n, key, engine, stage) == commit,
                       "flow terminal observation drift")
        return terminal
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
    admitted, journals = engine.unit_admission_tail(journals, digest + " " + str(commit))
    receipt = engine.UNIT_DONE + digest + " " + str(commit)
    engine.require(journals in ([], [receipt]) and (not journals or not pending),
                   "unit journal state conflict")
    engine.require(engine.snapshot(api, n, closed=None) == live
                   and generation_ref(n, key, engine, stage) == commit,
                   "flow observation drift")
    return {"number": n, "generation": live["issue"]["closed_at"],
            "status": "FLOW_DONE" if journals else status, "manifest_sha256": digest,
            "stage_sha": commit, "stage_bytes": len(raw), "pending": len(pending),
            "applied": applied, "authorization_verified": False,
            "admission_receipt_verified": admitted,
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
    overhead = 560 + engine.UNIT_ADMISSION_BYTES  # conservative standing-flow projection
    return {"original_bytes": before, "visible_bytes": visible, "staging_bytes": stage,
            "observed_delta_bytes": before - visible - stage,
            "projected_retained_bytes": targets + overhead + len(raw),
            "projected_after_authorized_purge_bytes": targets + overhead,
            "receipt_estimate_bytes": overhead, "global_gain_proven": False}


def cursor_step(raw, revision, now, *, engine, api, stage, excluded, read_page, visit=None, reserve=None):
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
    cost = snapshot_budget(engine, api) if reserve is None else reserve
    if api.remaining < (cost if lane["pending"] else 1):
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
    for n in list(lane["pending"]):
        if api.remaining < cost:
            break
        try:
            result = (observe(n, engine=engine, api=api, stage=stage, excluded=excluded,
                              measure=measurement) if visit is None else visit(n))
        except engine.Refusal as exc:
            if str(exc) not in retryable:
                raise
            result = {"number": n, "status": "FLOW_RETRY_ON_REPLAY", "reason": str(exc)}
        results.append(result)
        lane["pending"].remove(n)
        if result["status"] == "UNIT_PARTIAL":
            lane["pending"].append(n)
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
    if not rows:
        raise ValueError("empty flow gain scope")
    ids = [(r["number"], r["generation"]) for r in rows]
    if len(ids) != len(set(ids)) or len({n for n, _ in ids}) != len(ids):
        raise ValueError("duplicate flow gain scope")
    if type(cursor_bytes) is not int or cursor_bytes < 0 or type(document_delta_bytes) is not int:
        raise ValueError("invalid flow overhead")
    overhead = cursor_bytes + document_delta_bytes
    data = [r["measurement"] for r in rows]
    for row in data:
        fields = ("original_bytes", "visible_bytes", "staging_bytes", "projected_retained_bytes",
                  "projected_after_authorized_purge_bytes")
        if (any(type(row[k]) is not int or row[k] < 0 for k in fields)
                or type(row["observed_delta_bytes"]) is not int
                or row["observed_delta_bytes"] != row["original_bytes"] - row["visible_bytes"] - row["staging_bytes"]
                or row["projected_retained_bytes"] < row["projected_after_authorized_purge_bytes"]):
            raise ValueError("inconsistent flow measurement")
    before = sum(r["original_bytes"] for r in data)
    return {"issues": len(rows), "original_bytes": before,
            "observed_net_gain_bytes": sum(r["observed_delta_bytes"] for r in data) - overhead,
            "projected_retained_gain_bytes": before - sum(r["projected_retained_bytes"] for r in data) - overhead,
            "conditional_purge_gain_bytes": before - sum(r["projected_after_authorized_purge_bytes"] for r in data) - overhead,
            "cursor_bytes": cursor_bytes, "document_delta_bytes": document_delta_bytes,
            "global_gain_proven": False}


# Raccordement au workflow unique ; les variables de dépôt restent obligatoires.
FLOW_CURSOR_WRITES_ENABLED = True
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
    engine.require(all(env.get(k) != "true" for k in ("BACKLOG_UNIT_ENABLED",
        "BACKLOG_LEGACY_3205_ENABLED", "BACKLOG_FLOW_V1_8542_ENABLED")),
        "conflicting flow admission")
    kind = env.get("GITHUB_EVENT_NAME")
    engine.require(kind in ("issues", "schedule", "workflow_dispatch"), "invalid flow trigger")
    if kind == "workflow_dispatch":
        engine.require(env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == "pzia"
                       and env.get("GITHUB_ACTOR_ID") == str(engine.OWNER_ID), "unauthorized flow audit")
    return kind


# Permanent admission is separate from cursor permission. Never infer consent
# from a closure, a public URL, a label, or a successful preview.
FLOW_COMPACTION_ENABLED = True
# Separate, bounded headroom for one exact V1 reference review. No change to
# snapshot/writer reserves, STOCK, purge or read-only budgets.
FLOW_REFERENCE_REVIEW_MAX_API_REQUESTS = 360
# V2 only: the complete active inventory plus exclusions and the unchanged
# writer reserve exceeded 300 requests on the observed 78-object inventory.
FLOW_STANDING_MAX_API_REQUESTS = 360


def flow_policy(env, engine):
    engine.require(FLOW_COMPACTION_ENABLED and env.get("BACKLOG_FLOW_COMPACTION_ENABLED") == "true",
                   "flow compaction not activated")
    return parse_flow_policy(env.get("BACKLOG_FLOW_APPROVALS", ""), engine)


def nominal_policy(env, engine):
    """The nominal workflow admits standing V2 only, never a V1 exception."""
    policy = flow_policy(env, engine)
    engine.require(set(policy) == {"standing"}, "nominal V2 policy required")
    return policy


def parse_flow_policy(raw, engine):
    engine.require(type(raw) is str and 0 < len(raw.encode()) <= 65536, "invalid flow policy size")
    policy = engine.strict_json(raw)
    engine.require(type(policy["version"]) is int and policy["version"] in (1, 2)
                   and policy["repository"] == engine.REPO and policy["cutoff"] == CUTOFF,
                   "invalid flow policy identity")
    if policy["version"] == 2:
        return standing_policy(policy, engine)
    engine.exact_keys(policy, ("version", "repository", "cutoff", "approvals"))
    rows = policy["approvals"]
    engine.require(type(rows) is list and 0 < len(rows) <= 100, "invalid flow policy scope")
    result = {}
    for row in rows:
        keys = ("number", "generation", "manifest_sha256", "public_and_inactive")
        reviewed = type(row) is dict and "reference_review" in row
        engine.exact_keys(row, keys + ("reference_review",) if reviewed else keys)
        if reviewed:
            engine.require(type(row["reference_review"]) is dict, "invalid active reference review")
        n = engine.number(row["number"])
        engine.require(n not in result and engine.timestamp(row["generation"]) > engine.timestamp(CUTOFF),
                       "invalid flow generation or duplicate admission")
        approval = {k: row[k] for k in ("number", "manifest_sha256", "public_and_inactive")}
        engine.unit_authorized(n, approval, PROTECTED)
        result[n] = ((row["generation"], approval, row["reference_review"]) if reviewed
                     else (row["generation"], approval))
    return result


# Explicit opt-in only: owner-attributed actions through the observed connector.
# GitHub App identity is provenance, not independent authority to act as owner.
OWNER_CONNECTOR = {"id": 1144995, "slug": "chatgpt-codex-connector"}


def standing_policy(policy, engine):
    """Owner-approved class, not an inference that public content is safe."""
    keys = ("version", "repository", "cutoff", "scope",
            "public_and_inactive", "quiet_hours", "allowed_labels")
    engine.exact_keys(policy, keys + ("owner_connector",) if "owner_connector" in policy else keys)
    if "owner_connector" in policy:
        engine.exact_keys(policy["owner_connector"], ("id", "slug"))
        engine.require(type(policy["owner_connector"]["id"]) is int
                       and policy["owner_connector"] == OWNER_CONNECTOR,
                       "invalid standing owner connector")
    labels = policy["allowed_labels"]
    engine.require(policy["scope"] == "owner-public-quiescent"
                   and policy["public_and_inactive"] is True
                   and type(policy["quiet_hours"]) is int and 1 <= policy["quiet_hours"] <= 168
                   and type(labels) is list and len(labels) <= 20
                   and all(type(x) is str and 0 < len(x) <= 64 for x in labels)
                   and len(labels) == len(set(labels)) and "PU" not in labels,
                   "invalid standing flow policy")
    return {"standing": policy}


def require_public_repository(api, engine):
    repo = api.get("")
    engine.require(repo.get("full_name") == engine.REPO and repo.get("private") is False
                   and repo.get("visibility") == "public", "flow public repository not attested")


def standing_approval(policy, now, engine, live, manifest, raw, staged):
    """Derive exact digest only within the approved class; never publish here."""
    from datetime import timedelta
    clean = engine.unit_split(live)[0] if staged else live
    issue = clean["issue"]
    original = manifest["snapshot"]
    def owner(row):
        user = row.get("user") or {}
        app = row.get("performed_via_github_app")
        direct = "performed_via_github_app" in row and app is None
        delegated = (policy.get("owner_connector") == OWNER_CONNECTOR
                     and type(app) is dict
                     and type(app.get("id")) is int
                     and app.get("id") == OWNER_CONNECTOR["id"]
                     and app.get("slug") == OWNER_CONNECTOR["slug"])
        return (user.get("id") == engine.OWNER_ID and user.get("login") == "pzia"
                and row.get("author_association") == "OWNER"
                and (direct or delegated))
    engine.require(owner(issue) and all(owner(c) for c in clean["comments"])
                   and (issue.get("closed_by") or {}).get("id") == engine.OWNER_ID
                   and issue.get("locked") is False and issue.get("milestone") is None
                   and {label["name"] for label in issue["labels"]} <= set(policy["allowed_labels"])
                   and issue.get("sub_issues_summary", {}).get("total") == 0
                   and original["issue"]["author"]["id"] == engine.OWNER_ID
                   and all(c["author"]["id"] == engine.OWNER_ID for c in original["comments"]),
                   "flow standing provenance or scope refused")
    quiet = engine.timestamp(now) - timedelta(hours=policy["quiet_hours"])
    # The verified original timestamps avoid delaying a resume on our own edits.
    timing = original if staged else clean
    engine.require(all(engine.timestamp(v) <= quiet for v in
        [timing["issue"]["closed_at"], timing["issue"]["updated_at"],
         *(c["updated_at"] for c in timing["comments"])]),
        "flow standing quiescence pending")
    return {"number": issue["number"], "manifest_sha256": engine.sha256(raw),
            "public_and_inactive": True}


def apply_candidate(n, *, engine, api, stage, excluded, approvals, now=None):
    """Only the common writer may publish staging or change issue text."""
    if n in PROTECTED or n in engine.UNIT_EXCLUDED or n in excluded:
        return {"number": n, "status": "EXCLUDED"}
    if "standing" in approvals:
        received = []
        def admit(live, manifest, raw, staged):
            approval = standing_approval(approvals["standing"], now, engine, live, manifest, raw, staged)
            received.append(approval["manifest_sha256"])
            return approval
        approval = None
        options = {"flow_admit": admit}
    elif n in approvals:
        generation, approval = approvals[n][:2]
        received = [approval["manifest_sha256"]]
        options = {"flow_generation": generation}
    else:
        return {"number": n, "status": "FLOW_NOT_AUTHORIZED"}
    try:
        result = engine.unit_apply(api, stage, n, approval, PROTECTED | set(excluded), **options)
    except engine.Refusal as exc:
        if str(exc) not in engine.UNIT_SCAN_REFUSALS | FLOW_TERMINAL_REFUSALS | {
                "unit approval drift", "flow generation drift", "unit identity or generation drift",
                "unit metadata drift", "unit text divergence", "flow standing provenance or scope refused",
                "flow standing quiescence pending", "flow staging admission missing", "unit admission receipt drift"}:
            raise
        return {"number": n, "status": "REFUSED", "reason": str(exc)}
    if result["status"] in ("FLOW_PURGED", "FLOW_PURGE_PENDING"):
        engine.require(result["number"] == n, "unexpected flow terminal receipt")
        return result
    engine.require(result["status"] in ("UNIT_PARTIAL", "UNIT_DONE")
                   and result["number"] == n and received == [result["manifest_sha256"]]
                   and (result["status"] != "UNIT_DONE" or result["pending"] == 0),
                   "unexpected flow writer receipt")
    return result


def grant_reference_review_budget(approvals, engine, api):
    """Grant once per fresh port, only for one named V1 reference review."""
    if "standing" in approvals or not any(len(entry) == 3 for entry in approvals.values()):
        return
    engine.require(len(approvals) == 1, "reference review requires one named generation")
    engine.require(getattr(api, "_flow_standing_budget_granted", False) is not True,
                   "conflicting flow budget grant")
    if getattr(api, "_flow_reference_budget_granted", False) is True:
        return
    engine.require(api.remaining == engine.MAX_API_REQUESTS,
                   "reference review requires fresh API budget")
    engine.require(FLOW_REFERENCE_REVIEW_MAX_API_REQUESTS >= engine.MAX_API_REQUESTS,
                   "invalid reference review budget")
    api.remaining = FLOW_REFERENCE_REVIEW_MAX_API_REQUESTS
    api._flow_reference_budget_granted = True


def grant_standing_flow_budget(approvals, engine, api):
    """One fixed V2 allowance per authenticated writer invocation, never a refill."""
    engine.require(set(approvals) == {"standing"} and isinstance(api, engine.WriteAPI),
                   "standing flow writer policy required")
    engine.require(getattr(api, "_flow_reference_budget_granted", False) is not True
                   and getattr(api, "_flow_standing_budget_granted", False) is not True,
                   "conflicting flow budget grant")
    engine.require(type(api.remaining) is int and api.remaining == engine.MAX_API_REQUESTS,
                   "standing flow requires fresh API budget")
    engine.require(FLOW_STANDING_MAX_API_REQUESTS >= engine.MAX_API_REQUESTS,
                   "invalid standing flow budget")
    api.remaining = FLOW_STANDING_MAX_API_REQUESTS
    api._flow_standing_budget_granted = True


def run_flow(env, current, now, *, engine, api, stage, accept):
    """Existing workflow only; default read-only, separate guarded writer delegation.
    Caller must serialize it in backlog-compaction. No purge.
    """
    kind = workflow_context(env, current, engine)
    writing = env.get("BACKLOG_FLOW_COMPACTION_ENABLED") == "true"
    approvals = flow_policy(env, engine) if writing else None
    if writing:
        engine.require(isinstance(api, engine.WriteAPI), "flow writer port required")
        if "standing" in approvals:
            grant_standing_flow_budget(approvals, engine, api)
        else:
            grant_reference_review_budget(approvals, engine, api)
    if kind == "issues":
        n = engine.unit_event_number(env)
        if n in PROTECTED or n in engine.UNIT_EXCLUDED:
            return {"number": n, "status": "EXCLUDED", "destruction_enabled": False}
    if writing and "standing" in approvals:
        engine.main_guard(api, current)
        require_public_repository(api, engine)
    excluded = engine.stock_exclusions(api, stage)
    reserve = 9 * (2 + engine.MAX_PAGES) if writing else snapshot_budget(engine, api)
    def guarded_visit(n):
        if n not in PROTECTED and n not in engine.UNIT_EXCLUDED and n not in excluded:
            if "standing" in approvals or n in approvals:
                try:
                    entry = approvals.get(n)
                    if entry is not None and len(entry) == 3:
                        require_public_repository(api, engine)
                        engine.active_reference_guard(api, n, reserve=reserve,
                                                      review=entry[2], current=current)
                    else:
                        engine.active_reference_guard(api, n, reserve=reserve + int("standing" in approvals))
                        if "standing" in approvals:
                            engine.main_guard(api, current)
                except engine.Refusal as exc:
                    if str(exc) not in {"active incoming reference", "active reference budget insufficient",
                            "active reference review main or authorization drift",
                            "active reference evidence missing", "active reference evidence drift",
                            "invalid active reference review scope", "invalid active reference review entry",
                            "active reference review source drift", "active reference review scope drift"}:
                        raise
                    return {"number": n, "status": "REFUSED", "reason": str(exc)}
        return apply_candidate(n, engine=engine, api=api, stage=stage,
                               excluded=excluded, approvals=approvals, now=now)

    visit = guarded_visit if writing else None
    if kind == "issues":
        if api.remaining < reserve:
            return {"status": "FLOW_BUDGET_DEFERRED", "destruction_enabled": False}
        return (visit(n) if writing else observe(n, engine=engine, api=api, stage=stage, excluded=excluded, measure=measurement))
    raw, revision = load_cursor(engine, stage)
    proposal = cursor_step(raw, revision, now, engine=engine, api=api, stage=stage,
                           excluded=excluded, read_page=lambda s, p, k: flow_page(api, s, p, k),
                           visit=visit, reserve=reserve)
    commit = receive_cursor(proposal, engine=engine, stage=stage, accept=accept)
    # No raw cursor, text, secrets or unbounded logs in the workflow report.
    return {"status": proposal["status"], "cursor_sha": commit,
            "cursor_bytes": proposal.get("cursor_bytes", 0), "results": proposal["results"],
            "compaction_enabled": writing, "destruction_enabled": False}


# Temporary named V1 receipt only. This is not permission for the general
# FLUX cursor, closure/schedule triggers, a second generation or any purge.
NAMED_V1_NUMBER = 8542
NAMED_V1_GENERATION = "2026-12-01T14:19:15Z"
NAMED_V1_MANIFEST_SHA256 = "1edd11c0ef75de7ea516ee3a54f0c3aa3f481d0a23604ff805e74edf3d7b40ba"
NAMED_V1_MODE = "flow-v1-8542"
NAMED_V1_CONFLICTS = (
    "BACKLOG_FLOW_CURSOR_ENABLED", "BACKLOG_FLOW_COMPACTION_ENABLED",
    "BACKLOG_FLOW_PURGE_ENABLED", "BACKLOG_STOCK_ENABLED",
    "BACKLOG_STOCK_PURGE_ENABLED", "BACKLOG_UNIT_ENABLED",
    "BACKLOG_LEGACY_3205_ENABLED",
)


def named_v1_policy(env, current, engine):
    """Authenticate the manual owner dispatch before constructing remote ports."""
    engine.checked_sha(current)
    engine.require(env.get("BACKLOG_FLOW_V1_8542_ENABLED") == "true",
                   "named V1 not activated")
    engine.require(not FLOW_CURSOR_WRITES_ENABLED and not FLOW_COMPACTION_ENABLED
                   and all(env.get(k) != "true" for k in NAMED_V1_CONFLICTS),
                   "conflicting named V1 admission")
    engine.require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": engine.REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": current, "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_WORKFLOW_REF": engine.REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
        "GITHUB_ACTOR": "pzia", "GITHUB_TRIGGERING_ACTOR": "pzia",
        "GITHUB_ACTOR_ID": str(engine.OWNER_ID), "BACKLOG_FLOW_V1_MODE": NAMED_V1_MODE,
    }.items()), "invalid named V1 workflow context")
    approvals = parse_flow_policy(env.get("BACKLOG_FLOW_V1_REVIEW", ""), engine)
    engine.require(set(approvals) == {NAMED_V1_NUMBER}
                   and len(approvals[NAMED_V1_NUMBER]) == 3,
                   "named V1 scope refused")
    generation, approval, review = approvals[NAMED_V1_NUMBER]
    engine.require(generation == NAMED_V1_GENERATION
                   and approval["manifest_sha256"] == NAMED_V1_MANIFEST_SHA256,
                   "named V1 generation or manifest drift")
    engine.require(review.get("main_sha") == current and review.get("reviewed") is True,
                   "named V1 review main or authorization drift")
    return approvals


def run_named_v1(env, current, *, engine, api, stage):
    """Direct visit, without any cursor, through the existing common writer."""
    approvals = named_v1_policy(env, current, engine)
    engine.require(isinstance(api, engine.WriteAPI), "named V1 writer port required")
    grant_reference_review_budget(approvals, engine, api)
    engine.main_guard(api, current)
    excluded = engine.stock_exclusions(api, stage)
    n = NAMED_V1_NUMBER
    engine.require(n not in PROTECTED and n not in engine.UNIT_EXCLUDED
                   and n not in excluded, "protected named V1 issue")
    require_public_repository(api, engine)
    engine.active_reference_guard(api, n, reserve=9 * (2 + engine.MAX_PAGES),
                                  review=approvals[n][2], current=current)
    result = apply_candidate(n, engine=engine, api=api, stage=stage,
                             excluded=excluded, approvals=approvals)
    engine.require(result.get("number") == n
                   and result["status"] in ("UNIT_PARTIAL", "UNIT_DONE"),
                   "named V1 not received")
    return {**result, "main_sha": current, "cursor_written": False,
            "destruction_enabled": False}


def named_v1_main():
    """Workflow host only; the engine remains the sole staging/corpus writer."""
    import os
    import tempfile
    import json
    from . import backlog_compaction as engine
    try:
        current = engine.head()
        named_v1_policy(os.environ, current, engine)
        token = os.environ.get("GITHUB_TOKEN", "")
        with tempfile.TemporaryDirectory(prefix="backlog-flow-named-v1-") as directory:
            result = run_named_v1(os.environ, current, engine=engine,
                                  api=engine.WriteAPI(token),
                                  stage=engine.GitStage(directory, token))
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except engine.Refusal as exc:
        print(json.dumps({"status": "REFUSED", "reason": str(exc),
                          "destruction_enabled": False}, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(named_v1_main())
