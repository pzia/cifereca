from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
from cifereca.core.search_personalization import project_loaded_preferences
from cifereca.identities.models import IdentityPreferences


def row(key, language=None, bounds=()):
    return {"provider_id": "p", "item_id": key, "title": "Same title",
            "metadata": {"language": language, "youth_age_ranges": [
                {"age_min": lo, "age_max": hi, "age_kind": "publisher",
                 "source_label": "fixture"} for lo, hi in bounds]}}


def projection(rows, **changes):
    generation = object()
    kwargs = dict(scope=ConsultationScope(ConsultationKind.PROFILE, "a"),
                  identity_id="a", preferences=IdentityPreferences(
                      reading_languages=("fr", "en"), search_target_age=9),
                  enabled=True, admitted_generation=generation,
                  current_generation=generation)
    kwargs.update(changes)
    return project_loaded_preferences(rows, **kwargs)


def test_age_configuration_native_optional_and_legacy():
    assert IdentityPreferences.from_value({}).search_target_age is None
    for bad in (True, "9", -1, 18, 9.0):
        assert IdentityPreferences.from_value({"search_target_age": bad}).search_target_age is None
    assert IdentityPreferences.from_value({"search_target_age": 0}).search_target_age == 0


def test_prefer_preserve_and_strict_reversible_with_conflicting_editions():
    unknown = row("unknown")
    wrong = row("wrong", "fr", [(0, 3)])
    conflict = row("conflict", "fr", [(8, 12), (0, 3)])
    en = row("en", "en", [(8, None)])
    fr = row("fr", "fr-FR", [(None, 10)])
    equal = row("equal", "fra", [(9, 9)])
    rows = (unknown, wrong, conflict, en, fr, equal)
    before = projection(rows)
    assert before.rows == (fr, equal, wrong, conflict, en, unknown)
    assert [e.age for e in before.evidence] == [
        "unknown", "incompatible", "conflict", "match", "match", "match"]
    strict = projection(rows, strict=True)
    assert strict.rows == (fr, equal, en)
    assert strict.total == 6 and strict.shown == 3
    assert projection(rows).rows == before.rows
    assert before.rows[0] is fr


def test_virtual_scope_disabled_and_aba():
    rows = (row("unknown"), row("match", "fr", [(8, 12)]))
    for scope in (ConsultationScope(ConsultationKind.ALL),
                  ConsultationScope(ConsultationKind.GROUP, "a"),
                  ConsultationScope(ConsultationKind.PROFILE, "b"), None):
        assert projection(rows, scope=scope, strict=True).rows == rows
    assert projection(rows, enabled=False, strict=True).rows == rows
    assert projection(rows, current_generation=object()).rows == ()


def test_wrong_edition_proof_never_matches():
    item = row("actual", "fr", [(8, 12)])
    item["metadata"]["youth_age_ranges"][0]["item_id"] = "other"
    projected = projection((item,), strict=True)
    assert projected.rows == ()
    assert projected.evidence[0].age == "unknown"
