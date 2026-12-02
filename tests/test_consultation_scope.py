"""#4325: consultation is a filter, not an identity or permission."""
import pytest

from cifereca.core.consultation_scope import (
    ConsultationGroup,
    ConsultationKind,
    ConsultationScope,
    resolve_consultation_members,
    scoped_library_wrappers,
)


def resolve(scope, roster, groups=None):
    return resolve_consultation_members(
        scope, real_profile_ids=roster, groups=groups or {},
    )


@pytest.mark.parametrize("roster", [[], ["a"], ["a", "b", "c"]])
def test_ensemble_current_real_profiles(roster):
    scope = ConsultationScope(ConsultationKind.ALL)
    assert scope.key is None
    assert resolve(scope, roster) == frozenset(roster)


def test_same_key_for_real_profile_and_group_is_unambiguous():
    groups = {"a": ConsultationGroup("Enfants", frozenset({"b", "c"}))}
    assert resolve(ConsultationScope(ConsultationKind.PROFILE, "a"),
                   ["a", "b", "c"], groups) == {"a"}
    assert resolve(ConsultationScope(ConsultationKind.GROUP, "a"),
                   ["a", "b", "c"], groups) == {"b", "c"}


def test_group_membership_recomputed_on_every_resolution():
    scope = ConsultationScope(ConsultationKind.GROUP, "g")
    groups = {"g": ConsultationGroup("Enfants", frozenset({"a", "b"}))}
    assert resolve(scope, ["a", "b", "c"], groups) == {"a", "b"}
    assert resolve(scope, ["a", "c"], groups) == {"a"}
    groups["g"] = ConsultationGroup("Enfants", frozenset({"c"}))
    assert resolve(scope, ["a", "b", "c"], groups) == {"c"}
    groups["g"] = ConsultationGroup("Enfants", frozenset())
    assert resolve(scope, ["a", "b", "c"], groups) == set()
    del groups["g"]
    assert resolve(scope, ["a", "b", "c"], groups) == set()
    assert resolve(ConsultationScope(ConsultationKind.PROFILE, "b"),
                   ["a", "c"]) == set()


@pytest.mark.parametrize("kind,key", [
    ("ensemble", None), (ConsultationKind.ALL, "a"),
    (ConsultationKind.PROFILE, None), (ConsultationKind.GROUP, ""),
    (ConsultationKind.PROFILE, "a\x00b"),
])
def test_invalid_scope_is_refused(kind, key):
    with pytest.raises(ValueError):
        ConsultationScope(kind, key)


def test_group_has_no_nested_members_or_synthetic_profile():
    with pytest.raises(ValueError):
        ConsultationGroup("Nested", frozenset({
            ConsultationScope(ConsultationKind.GROUP, "other"),
        }))
    groups = {"g": ConsultationGroup("Group", frozenset({"other", "a"}))}
    assert resolve(ConsultationScope(ConsultationKind.GROUP, "g"),
                   ["a"], groups) == {"a"}


def test_library_filter_preserves_independent_ownership_and_entries():
    a = {"identity_id": "a", "entry": {
        "identity_id": "a", "key": "same", "title": "Same",
        "sha256": "same", "placement_id": "pa",
        "entitlement_id": "ea", "source_refs": ["oa"],
    }}
    b = {"identity_id": "b", "entry": {
        "identity_id": "b", "key": "same", "title": "Same",
        "sha256": "same", "placement_id": "pb",
        "entitlement_id": "eb", "source_refs": ["ob"],
    }}
    bad = {"identity_id": "b", "entry": a["entry"]}
    rows = [a, b, bad, {"identity_id": "ghost", "entry": {}}]
    groups = {"g": ConsultationGroup("Group", frozenset({"b"}))}
    result = scoped_library_wrappers(
        rows, ConsultationScope(ConsultationKind.ALL),
        real_profile_ids=["a", "b"], groups=groups,
    )
    assert result == [a, b]
    assert result[0] is a and result[1] is b
    assert scoped_library_wrappers(
        rows, ConsultationScope(ConsultationKind.GROUP, "g"),
        real_profile_ids=["a", "b"], groups=groups,
    ) == [b]
    assert scoped_library_wrappers(
        rows, ConsultationScope(ConsultationKind.GROUP, "missing"),
        real_profile_ids=["a", "b"], groups=groups,
    ) == []
