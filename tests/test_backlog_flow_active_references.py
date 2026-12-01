"""Bounded FLUX incoming-reference guard, no live GitHub."""
from copy import deepcopy
from unittest.mock import Mock, patch

import pytest

from scripts import backlog_compaction as core
from scripts import backlog_flow as flow


OPEN = "/issues?state=open&sort=created&direction=asc&per_page=100&page=1"
COMMENTS = "/issues/71/comments?per_page=100&page=1"
CHILDREN = "/issues/71/sub_issues?per_page=100&page=1"


class API:
    def __init__(self, body="", comments=(), children=(), remaining=300, pr=False):
        self.remaining = remaining
        row = {"number": 71, "state": "open", "body": body, "comments": len(comments),
               "sub_issues_summary": {"total": len(children)}}
        if pr:
            row["pull_request"] = {}
        self.rows = {OPEN: [row], COMMENTS: list(comments), CHILDREN: list(children)}

    def get(self, path):
        self.remaining -= 1
        return deepcopy(self.rows[path])


@pytest.mark.parametrize("body", ["#9000", "pzia/cifereca#9000",
                                 "https://github.com/pzia/cifereca/issues/9000#issuecomment-42"])
def test_open_body_reference_refused(body):
    with pytest.raises(core.Refusal, match="active incoming reference"):
        core.active_reference_guard(API(body), 9000)


def test_open_comment_and_native_child_refused():
    with pytest.raises(core.Refusal, match="active incoming reference"):
        core.active_reference_guard(API(comments=[{"id": 5, "body": "#9000"}], pr=True), 9000)
    with pytest.raises(core.Refusal, match="active incoming reference"):
        core.active_reference_guard(API(children=[{"number": 9000}]), 9000)


def test_nonmatching_and_stable_observations_pass():
    api = API("#90001", [{"id": 8, "body": "unrelated"}])
    core.active_reference_guard(api, 9000, reserve=198)
    assert api.remaining == 296


def test_zero_comment_inventory_saves_two_requests():
    api = API()
    del api.rows[COMMENTS]
    core.active_reference_guard(api, 9000, reserve=198)
    assert api.remaining == 298


def test_comment_created_between_inventories_is_refused():
    api = API()
    original = api.get
    def changed(path):
        rows = original(path)
        if path == OPEN and api.remaining == 298:
            rows[0]["comments"] = 1
            api.rows[COMMENTS] = [{"id": 17, "body": "#9000"}]
        return rows
    api.get = changed
    with pytest.raises(core.Refusal, match="active incoming reference"):
        core.active_reference_guard(api, 9000)


def test_budget_reserved_before_writer():
    api = API(remaining=199)
    with pytest.raises(core.Refusal, match="active reference budget insufficient"):
        core.active_reference_guard(api, 9000, reserve=198)
    assert api.remaining == 198


def test_drift_and_missing_relation_metadata_fail_closed():
    api = API()
    original = api.get
    def changed(path):
        rows = original(path)
        if path == OPEN and api.remaining < 299:
            rows[0]["body"] = "changed"
        return rows
    api.get = changed
    with pytest.raises(core.Refusal, match="active reference observation drift"):
        core.active_reference_guard(api, 9000)
    api = API()
    del api.rows[OPEN][0]["sub_issues_summary"]
    with pytest.raises(core.Refusal, match="active relation metadata missing"):
        core.active_reference_guard(api, 9000)


def test_incomplete_pagination_refused():
    api = API()
    api.get = lambda path: [{"number": i + 1} for i in range(100)]
    with patch.object(core, "MAX_PAGES", 2):
        with pytest.raises(core.Refusal, match="active reference pagination incomplete"):
            core.active_reference_guard(api, 9000)


def test_open_endpoint_allowlist_exact():
    api = core.ReadOnlyAPI("synthetic")
    with patch.object(api, "_request", return_value=[]) as transport:
        assert api.get(OPEN) == []
        transport.assert_called_once_with("GET", OPEN, 200)
        with pytest.raises(core.Refusal, match="forbidden API path"):
            api.get(OPEN.replace("per_page=100", "per_page=99"))


def test_real_flow_entry_refuses_before_writer():
    api = Mock(spec=core.WriteAPI)
    api.remaining = 300
    api.get.return_value = {"ref": "refs/heads/main", "object": {"sha": "a" * 40}}
    stage = Mock()
    with patch.object(flow, "workflow_context", return_value="issues"), \
         patch.object(flow, "flow_policy", return_value={"standing": {}}), \
         patch.object(flow, "require_public_repository"), \
         patch.object(core, "unit_event_number", return_value=9000), \
         patch.object(core, "stock_exclusions", return_value=set()), \
         patch.object(core, "active_reference_guard", side_effect=core.Refusal("active incoming reference")), \
         patch.object(flow, "apply_candidate") as writer:
        result = flow.run_flow({"BACKLOG_FLOW_COMPACTION_ENABLED": "true"}, "a" * 40,
                               flow.CUTOFF, engine=core, api=api, stage=stage, accept=Mock())
        assert result["status"] == "REFUSED"
        assert result["reason"] == "active incoming reference"
        writer.assert_not_called()
        api.get.assert_called_once_with("/git/ref/heads/main")
