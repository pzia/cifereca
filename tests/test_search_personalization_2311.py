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


def test_same_kind_overlapping_bounds_remain_conflicting():
    item = row("overlap", "fr", [(8, 12), (9, 14)])
    projected = projection((item,), strict=True)
    assert projected.evidence[0].age == "conflict"
    assert projected.rows == ()
    assert projection((item,)).rows == (item,)


def test_sealed_c_contradictions_and_forged_language_remain_distinct(tmp_path):
    from contextlib import closing
    from copy import deepcopy
    from cifereca.storage import Storage
    from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover
    from cifereca.core.notice_c_known_projection import merge_public_notice_c_known_rows
    from cifereca.core.notice_c_public_search import search_public_notice_c
    from cifereca.gui.search_personalization_view import primary_c_preference_packet
    from tests.test_core_p0_4530_public_age_c import original, project
    from tests.test_core_p0_6366_public_c_sqlite_source_search import persist

    remote = original()
    remote.metadata["bibliography_evidence"]["youth_age"]["ranges"].append(
        {"age_min": 8, "age_max": 15, "age_kind": "publisher",
         "source_label": "8–15 ans"})
    with closing(Storage(tmp_path / "conflicting-c.sqlite")) as db:
        source = persist(db, project(remote), at=100)
        persist_exact_public_search_cover(db, source)
        item, = merge_public_notice_c_known_rows(
            [], search_public_notice_c(db, "Même titre", now=100), identity_id="a",
        )
        packet = primary_c_preference_packet(item, "a")
        assert projection((packet,)).evidence[0].age == "conflict"
        assert projection((packet,), strict=True).rows == ()
        altered = {**item, "metadata": deepcopy(item["metadata"])}
        altered["metadata"]["languages"] = ["fr"]
        forged = primary_c_preference_packet(altered, "a")
        assert projection((forged,)).evidence[0].language == "unknown"
        assert projection((primary_c_preference_packet(item, "b"),)).evidence[0].age == "unknown"
        altered["metadata"]["bibliography_evidence"]["youth_age"]["ranges"][0]["age_min"] = 1
        assert projection((primary_c_preference_packet(altered, "a"),)).evidence[0].age == "unknown"
        assert db.entitlements() == db.acquisitions() == db.placements() == []


def test_structured_language_codes_and_indeterminate_values():
    known = row("known", {"code": "fr-FR"}, [(8, 12)])
    unknown = row("unknown", ["und", "mul", "zxx", "mis"], [(8, 12)])
    unrelated = row("unrelated", {"description": "fr"}, [(8, 12)])
    result = projection((unknown, unrelated, known))
    assert result.rows[0] is known
    assert [e.language for e in result.evidence] == ["unknown", "unknown", "match"]
    assert projection((unknown, unrelated, known), strict=True).rows == (known,)


def test_remote_same_call_age_uses_native_witness_not_serialized_claim():
    from dataclasses import replace
    from cifereca.gui.query_model import result_row
    from cifereca.gui.search_personalization_view import remote_preference_packet
    from tests.test_core_p0_4530_public_age_c import original, project

    item = project(original())
    prefs = IdentityPreferences(reading_languages=("fr",), search_target_age=13)
    packet = remote_preference_packet(result_row(item), item)
    assert projection((packet,), preferences=prefs).evidence[0].age == "match"
    prefs = IdentityPreferences(reading_languages=("fr",), search_target_age=9)
    assert projection((packet,), preferences=prefs).evidence[0].age == "incompatible"
    # Same title and coordinates are not authority to clone the proof.
    copied = replace(item)
    forged = result_row(copied)
    forged["youth_age_ranges"] = [{"age_min": 8, "age_max": 15,
                                   "age_kind": "publisher", "source_label": "fixture"}]
    assert projection((remote_preference_packet(forged, copied),)).evidence[0].age == "unknown"
    other = {**result_row(item), "item_id": "unrelated"}
    assert projection((remote_preference_packet(other, item),)).evidence[0].age == "unknown"
