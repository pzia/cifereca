from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from cifereca.plugin_api import (
    LibraryMutationPlan,
    LibraryMutationRequest,
    LibraryMutationResult,
    MaintenanceContext,
)
from cifereca_legacy_adoption import LegacyAdoptionTool

TOKEN = "a" * 64
FRESH_TOKEN = "b" * 64
PRIVATE = "PRIVATE-title-/secret/path-credential"


def placement(placement_id, bound):
    return NS(
        placement_id=placement_id,
        state="present",
        legacy_source_bound=bound,
    )


def pair(candidate="legacy-a", keeper="canonical-a"):
    return NS(
        status="candidate_review",
        reason="legacy_adoption_required",
        placements=(placement(keeper, False), placement(candidate, True)),
    )


def blocked_group():
    return NS(status="blocked", reason="placement_recovery_required", placements=())


class Cancelled(Exception):
    pass


class Control:
    def __init__(self):
        self.events = []
        self.cancelled = False

    def check_cancelled(self):
        if self.cancelled:
            raise Cancelled("cancelled")

    def report(self, **kwargs):
        self.events.append(kwargs)


class Broker:
    def __init__(self, groups=(), status="reviewed"):
        self.inventory = NS(status=status, groups=tuple(groups))
        self.blocked = set()
        self.blocked_reasons = {}
        self.behaviors = {}
        self.preview_defect = None
        self.commit_defect = None
        self.requests = []
        self.run_requests = []

    def canonical_placement_inventory(self, *, identity_id):
        assert identity_id == "A"
        return self.inventory

    def plan(self, request):
        self.requests.append(request)
        assert type(request) is LibraryMutationRequest
        assert request.operation == "legacy_adopt"
        candidate = request.placement_id
        action = request.options["action"]
        if action == "preview":
            if self.preview_defect == "exception":
                raise RuntimeError(PRIVATE)
            blocked = candidate in self.blocked
            status = "blocked" if blocked else "review_required"
            reason = (
                self.blocked_reasons.get(candidate, "active_checkpoint")
                if blocked else "verified_pair_source_scope"
            )
            token = "" if blocked else TOKEN
            if self.preview_defect == "reason":
                reason = "unexpected_reason"
            if self.preview_defect == "token":
                token = "not-a-token"
            return LibraryMutationPlan(
                "legacy_adopt",
                PRIVATE,
                request,
                destructive=False,
                warnings=(PRIVATE,),
                facts={
                    "action": "preview",
                    "status": status,
                    "reason": reason,
                    "review_token": token,
                },
            )
        assert action == "commit"
        assert request.options == {"action": "commit", "confirmed": True}
        planned = LibraryMutationPlan(
            "legacy_adopt",
            PRIVATE,
            request,
            destructive=True,
            changes=(candidate,),
            warnings=(PRIVATE,),
            facts={
                "action": "commit",
                "status": "review_required",
                "reason": "verified_pair_source_scope",
                "review_token": FRESH_TOKEN,
            },
        )
        if self.commit_defect == "status":
            return replace(
                planned,
                facts={**planned.facts, "status": "blocked"},
            )
        if self.commit_defect == "reason":
            return replace(
                planned,
                facts={**planned.facts, "reason": "unexpected_reason"},
            )
        if self.commit_defect == "token":
            return replace(
                planned,
                facts={**planned.facts, "review_token": "bad"},
            )
        if self.commit_defect == "destructive":
            return replace(planned, destructive=False)
        if self.commit_defect == "request":
            return replace(
                planned,
                request=replace(request, keep_placement_id="other-keeper"),
            )
        return planned

    def run(self, planned, control):
        request = planned.request
        self.run_requests.append(request)
        behavior = self.behaviors.get(request.placement_id, "success")
        if behavior == "exception":
            raise RuntimeError(PRIVATE)
        if behavior == "ok_false":
            return LibraryMutationResult(
                False, 1, PRIVATE,
                facts={"action": "commit", "status": "migrated", "removed_file": False},
            )
        if behavior == "changed_zero":
            return LibraryMutationResult(
                True, 0, PRIVATE,
                facts={"action": "commit", "status": "migrated", "removed_file": False},
            )
        if behavior == "changed_bool":
            return LibraryMutationResult(
                True, True, PRIVATE,
                facts={"action": "commit", "status": "migrated", "removed_file": False},
            )
        if behavior == "status":
            return LibraryMutationResult(
                True, 1, PRIVATE,
                facts={"action": "commit", "status": "blocked", "removed_file": False},
            )
        if behavior == "removed_true":
            return LibraryMutationResult(
                True, 1, PRIVATE,
                facts={"action": "commit", "status": "migrated", "removed_file": True},
            )
        if behavior == "removed_zero":
            return LibraryMutationResult(
                True, 1, PRIVATE,
                facts={"action": "commit", "status": "migrated", "removed_file": 0},
            )
        if behavior == "facts_missing":
            return LibraryMutationResult(True, 1, PRIVATE, facts={})
        return LibraryMutationResult(
            True,
            1,
            PRIVATE,
            warnings=(PRIVATE,),
            facts={
                "action": "commit",
                "status": "migrated",
                "reason": "legacy_label_cleared_no_file_mutation",
                "removed_file": False,
            },
        )


class Context:
    def __init__(self, broker):
        self.target = broker

    def broker(self, name):
        assert name == "library.maintenance"
        return self.target


def rig(groups=(pair(),), status="reviewed"):
    broker = Broker(groups, status)
    tool = LegacyAdoptionTool().activate(Context(broker))
    return tool, broker


def context():
    return MaintenanceContext(scope="identity", identity_id="A")


def public_text(plan_or_result):
    return " ".join((
        getattr(plan_or_result, "summary", ""),
        *getattr(plan_or_result, "changes", ()),
        *getattr(plan_or_result, "warnings", ()),
    ))


def test_preview_filters_every_pair_through_core_and_keeps_partial_inventory_reviewable():
    groups = (
        pair("legacy-b", "canonical-b"),
        blocked_group(),
        NS(
            status="candidate_review",
            reason="physical_and_reference_review_required",
            placements=(),
        ),
        pair("legacy-a", "canonical-a"),
    )
    tool, broker = rig(groups, "partial")
    broker.blocked.add("legacy-b")
    plan = tool.plan(context())
    assert plan.tool_id == "library.legacy.adoption"
    assert plan.facts == {
        "identity_id": "A",
        "inventory_status": "partial",
        "pairs": (("legacy-a", "canonical-a"),),
        "blocked_pairs": 1,
        "blocked_groups": 1,
        "deferred": 0,
        "read_failures": 0,
    }
    assert [request.options for request in broker.requests] == [
        {"action": "preview"}, {"action": "preview"},
    ]
    assert broker.run_requests == []
    assert TOKEN not in repr(plan.facts)
    assert "legacy-a" not in public_text(plan)
    assert "canonical-a" not in public_text(plan)
    assert PRIVATE not in public_text(plan)
    assert tool.info.danger_level == "destructive"
    assert tool.info.scope == "identity"


def test_confirmed_run_uses_fresh_core_commit_and_never_auto_deduplicates():
    tool, broker = rig()
    plan = tool.plan(context())
    control = Control()
    result = tool.run(plan, control)
    assert result.ok and result.changed == 1
    assert result.facts == {
        "planned": 1,
        "completed": 1,
        "failures": 0,
        "blocked_pairs": 0,
        "blocked_groups": 0,
        "deferred": 0,
        "read_failures": 0,
    }
    assert [request.options["action"] for request in broker.requests] == [
        "preview", "commit",
    ]
    assert broker.requests[-1].options == {"action": "commit", "confirmed": True}
    assert len(broker.run_requests) == 1
    assert {request.operation for request in broker.requests} == {"legacy_adopt"}
    assert "legacy-a" not in public_text(result)
    assert "canonical-a" not in public_text(result)
    assert PRIVATE not in public_text(result)
    assert PRIVATE not in repr(control.events)
    assert "legacy-a" not in repr(control.events)


@pytest.mark.parametrize("reason", ["active_checkpoint", "future_status", "opaque_reference"])
def test_active_unknown_and_opaque_core_refusals_are_not_adopted(reason):
    tool, broker = rig()
    broker.blocked.add("legacy-a")
    broker.blocked_reasons["legacy-a"] = reason
    plan = tool.plan(context())
    assert plan.facts["pairs"] == ()
    assert plan.facts["blocked_pairs"] == 1
    assert plan.facts["read_failures"] == 0
    result = tool.run(plan, Control())
    assert not result.ok and result.changed == 0
    assert result.facts["completed"] == 0
    assert broker.run_requests == []
    assert reason not in public_text(plan)
    assert reason not in public_text(result)


@pytest.mark.parametrize("status", ["over_budget", "unavailable"])
def test_unavailable_inventory_fails_closed(status):
    tool, broker = rig(status=status)
    plan = tool.plan(context())
    assert plan.facts["pairs"] == ()
    assert plan.facts["read_failures"] == 1
    assert broker.requests == []
    result = tool.run(plan, Control())
    assert not result.ok and result.changed == 0
    assert broker.run_requests == []


def test_missing_identity_and_malformed_inventory_never_reach_core_preview():
    tool, broker = rig()
    missing = tool.plan(MaintenanceContext(scope="identity", identity_id=None))
    assert missing.facts["read_failures"] == 1
    malformed, malformed_broker = rig((NS(
        status="candidate_review",
        reason="legacy_adoption_required",
        placements=(placement("same", False), placement("same", True)),
    ),))
    plan = malformed.plan(context())
    assert plan.facts["read_failures"] == 1
    assert plan.facts["pairs"] == ()
    assert broker.requests == []
    assert malformed_broker.requests == []


@pytest.mark.parametrize("defect", ["exception", "reason", "token"])
def test_unexpected_core_preview_is_private_and_fails_closed(defect):
    tool, broker = rig()
    broker.preview_defect = defect
    plan = tool.plan(context())
    assert plan.facts["read_failures"] == 1
    assert plan.facts["pairs"] == ()
    assert PRIVATE not in public_text(plan)
    assert not tool.run(plan, Control()).ok
    assert broker.run_requests == []


def test_forged_ambiguous_and_stale_plans_never_touch_mutation_broker():
    tool, broker = rig((pair(), pair("legacy-b", "canonical-b")))
    original = tool.plan(context())
    base = original.facts
    bad_facts = [
        {key: value for key, value in base.items() if key != "deferred"},
        {**base, "review_token": TOKEN},
        {**base, "pairs": list(base["pairs"])},
        {**base, "pairs": (("legacy-a", "canonical-a"), ("legacy-a", "canonical-b"))},
        {**base, "pairs": (("legacy-a", "canonical-a"), ("legacy-b", "canonical-a"))},
        {**base, "pairs": (("legacy-a", "canonical-a"), ("canonical-a", "canonical-b"))},
        {**base, "pairs": (("same", "same"),)},
        {**base, "pairs": (("legacy\n", "canonical-a"),)},
        {**base, "read_failures": 1},
        {**base, "inventory_status": "unavailable"},
        {**base, "blocked_pairs": True},
        {**base, "deferred": -1},
    ]
    forged = [replace(original, tool_id="other.tool")]
    forged.extend(replace(original, facts=facts) for facts in bad_facts)
    for candidate in forged:
        broker.requests.clear()
        broker.run_requests.clear()
        result = tool.run(candidate, Control())
        assert not result.ok and result.changed == 0
        assert result.facts["invalid_plan"] == 1
        assert broker.requests == []
        assert broker.run_requests == []


@pytest.mark.parametrize("defect", ["status", "reason", "token", "destructive", "request"])
def test_ambiguous_core_commit_plan_is_refused_before_run(defect):
    tool, broker = rig()
    plan = tool.plan(context())
    broker.commit_defect = defect
    result = tool.run(plan, Control())
    assert not result.ok and result.changed == 0
    assert result.facts["failures"] == 1
    assert broker.run_requests == []
    assert PRIVATE not in public_text(result)


@pytest.mark.parametrize("behavior", [
    "ok_false",
    "changed_zero",
    "changed_bool",
    "status",
    "removed_true",
    "removed_zero",
    "facts_missing",
])
def test_ambiguous_core_outcome_never_claims_success_or_exposes_private_data(behavior):
    tool, broker = rig()
    broker.behaviors["legacy-a"] = behavior
    result = tool.run(tool.plan(context()), Control())
    assert not result.ok and result.changed == 0
    assert result.facts["completed"] == 0
    assert result.facts["failures"] == 1
    assert PRIVATE not in public_text(result)
    assert {request.operation for request in broker.run_requests} == {"legacy_adopt"}


def test_independent_pairs_continue_after_an_ordinary_failure():
    tool, broker = rig((pair(), pair("legacy-b", "canonical-b")))
    broker.behaviors["legacy-a"] = "exception"
    result = tool.run(tool.plan(context()), Control())
    assert not result.ok and result.changed == 1
    assert result.facts["completed"] == 1
    assert result.facts["failures"] == 1
    assert len(broker.run_requests) == 2
    assert PRIVATE not in public_text(result)


def test_cancellation_stops_before_any_mutation():
    tool, broker = rig()
    plan = tool.plan(context())
    broker.requests.clear()
    control = Control()
    control.cancelled = True
    with pytest.raises(Cancelled):
        tool.run(plan, control)
    assert broker.requests == []
    assert broker.run_requests == []


def test_batch_is_bounded_and_changes_are_capped():
    groups = tuple(
        pair(f"legacy-{index:04d}", f"canonical-{index:04d}")
        for index in range(1001)
    )
    tool, broker = rig(groups)
    plan = tool.plan(context())
    assert len(plan.facts["pairs"]) == 1000
    assert plan.facts["deferred"] == 1
    assert len(broker.requests) == 1000
    assert len(plan.changes) == 100
    assert tool.info.supports_dry_run is True
