"""V1 named reference review: offline, default denial and purge unchanged."""
from copy import deepcopy
from unittest.mock import Mock, patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_flow as flow

MAIN = "a" * 40
PATH = "docs/reference-evidence.md"
EVIDENCE = b"reviewed essential proof"
OPEN = "/issues?state=open&sort=created&direction=asc&per_page=100&page=1"
COMMENTS = "/issues/71/comments?per_page=100&page=1"
CHILDREN = "/issues/71/sub_issues?per_page=100&page=1"
REF = "/git/ref/heads/main"
BODY = "Coordination #9000"
COMMENT = "Proof at #9000"

class API:
    def __init__(self):
        self.remaining = 300
        self.rows = {OPEN: [{"number": 71, "state": "open", "body": BODY,
                             "comments": 1, "sub_issues_summary": {"total": 0}}],
                     COMMENTS: [{"id": 5, "body": COMMENT}],
                     REF: {"ref": "refs/heads/main", "object": {"sha": MAIN}}}

    def get(self, path):
        self.remaining -= 1
        return deepcopy(self.rows[path])

def review():
    return {"main_sha": MAIN, "reviewed": True,
            "references": [{"number": 71, "comment_id": cid,
                            "body_sha256": core.sha256(body.encode()),
                            "evidence_paths": [PATH]}
                           for cid, body in [(None, BODY), (5, COMMENT)]],
            "evidence": [{"path": PATH, "sha256": core.sha256(EVIDENCE)}]}

def check(api, approved=None):
    with patch.object(core, "canonical_evidence", return_value=EVIDENCE):
        core.active_reference_guard(api, 9000, reserve=198,
                                    review=approved, current=MAIN)

def test_exact_review_and_default_refusal():
    api = API()
    check(api, review())
    assert api.remaining == 295
    with pytest.raises(core.Refusal, match="active incoming reference"):
        check(API())

@pytest.mark.parametrize("kind,reason", [
    ("new", "active incoming reference"),
    ("edit", "active reference review source drift"),
    ("gone", "active reference review scope drift"),
    ("native", "active incoming reference"),
    ("main", "active reference review main or authorization drift"),
    ("evidence", "active reference evidence drift"),
    ("unreviewed", "active reference review main or authorization drift"),
    ("duplicate", "invalid active reference review entry"),
    ("unmapped", "invalid active reference review entry"),
])
def test_review_drift_refused(kind, reason):
    api, approved = API(), review()
    if kind == "new":
        api.rows[OPEN][0]["comments"] = 2
        api.rows[COMMENTS].append({"id": 6, "body": BODY})
    elif kind == "edit":
        api.rows[COMMENTS][0]["body"] += " changed"
    elif kind == "gone":
        api.rows[COMMENTS][0]["body"] = "unrelated"
    elif kind == "native":
        api.rows[OPEN][0]["sub_issues_summary"]["total"] = 1
        api.rows[CHILDREN] = [{"number": 9000}]
    elif kind == "main":
        api.rows[REF]["object"]["sha"] = "b" * 40
    elif kind == "evidence":
        approved["evidence"][0]["sha256"] = "b" * 64
    elif kind == "unreviewed":
        approved["reviewed"] = False
    elif kind == "duplicate":
        approved["references"].append(approved["references"][0])
    elif kind == "unmapped":
        approved["references"][0]["evidence_paths"] = []
    with pytest.raises(core.Refusal, match=reason):
        check(api, approved)

def test_review_keeps_writer_reserve():
    api = API()
    api.remaining = 202
    with pytest.raises(core.Refusal, match="active reference budget insufficient"):
        check(api, review())
    assert api.remaining == 198

def test_second_scan_cannot_reuse_stale_review():
    api = API()
    get = api.get
    def changed(path):
        result = get(path)
        if path == COMMENTS and api.remaining == 296:
            result[0]["body"] += " changed"
        return result
    api.get = changed
    with pytest.raises(core.Refusal, match="active reference review source drift"):
        check(api, review())

def test_v1_policy_optional_review_and_guard_forwarding():
    approved = review()
    generation = "2026-12-01T14:19:15Z"
    row = {"number": 9000, "generation": generation,
           "manifest_sha256": "c" * 64, "public_and_inactive": True,
           "reference_review": approved}
    raw = core.encode({"version": 1, "repository": core.REPO, "cutoff": flow.CUTOFF,
                       "approvals": [row]}).decode()
    env = {"BACKLOG_FLOW_COMPACTION_ENABLED": "true", "BACKLOG_FLOW_APPROVALS": raw}
    api = Mock(spec=core.WriteAPI)
    api.remaining = 300
    with patch.object(flow, "FLOW_COMPACTION_ENABLED", True), \
         patch.object(flow, "workflow_context", return_value="issues"), \
         patch.object(flow, "require_public_repository") as public, \
         patch.object(core, "unit_event_number", return_value=9000), \
         patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(core, "active_reference_guard") as guard, \
         patch.object(flow, "apply_candidate", return_value={"status": "UNIT_DONE"}) as writer:
        result = flow.run_flow(env, MAIN, generation, engine=core, api=api,
                               stage=Mock(), accept=Mock())
        assert result["status"] == "UNIT_DONE"
        public.assert_called_once_with(api, core)
        guard.assert_called_once_with(api, 9000, reserve=198, review=approved, current=MAIN)
        writer.assert_called_once()
        guard.side_effect = core.Refusal("active reference review source drift")
        writer.reset_mock()
        result = flow.run_flow(env, MAIN, generation, engine=core, api=api,
                               stage=Mock(), accept=Mock())
        assert result["status"] == "REFUSED"
        writer.assert_not_called()
