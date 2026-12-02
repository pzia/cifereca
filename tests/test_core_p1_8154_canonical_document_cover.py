"""#8154: exact documentary source admission, not a rights or image join."""
from pathlib import Path

import pytest

from cifereca.core.covers import candidate
from cifereca.core.local_cover_evidence import (
    bind_canonical_local_cover_sources, exact_canonical_local_cover,
    project_verified_local_cover_evidence,
)

SOURCE = ("alice", "provider", "credential", "account", "edition")


def row(key="local", artifact="artifact", placement="placement"):
    facts = project_verified_local_cover_evidence(
        identity_id="alice", book_key=key, artifact_id=artifact,
        placement_id=placement, artifact_sha256="a" * 64,
        artifact_metadata={}, verified_path=Path("/fixture.pdf"),
        candidates=(candidate("https://example.org/cover.jpg",
                              tier="catalog", source="fixture"),),
    )
    assert facts is not None
    return {"key": key, "local": True, "identity_id": "alice",
            "artifact_id": artifact, "placement_id": placement,
            "_exact_local_cover_evidence": facts}


def admit():
    book = row()
    bind_canonical_local_cover_sources(
        {"local": book}, {SOURCE: {("local", "artifact")}},
        identity_id="alice",
    )
    return book


def test_exact_source_reuses_private_placement_packet():
    book = admit()
    facts = book["_exact_local_cover_evidence"]
    assert facts.canonical_sources == (SOURCE,)
    assert exact_canonical_local_cover(SOURCE, [book]) is facts


@pytest.mark.parametrize("index", range(5))
def test_no_cross_coordinate_borrowing(index):
    source = list(SOURCE)
    source[index] += "-foreign"
    assert exact_canonical_local_cover(tuple(source), [admit()]) is None


@pytest.mark.parametrize("field,value", [
    ("identity_id", "bob"), ("_library_view_owner", "bob"),
    ("key", "other"), ("artifact_id", "other"),
    ("placement_id", "other"), ("local", False),
])
def test_rebound_or_foreign_row_is_rejected(field, value):
    book = admit()
    book[field] = value
    assert exact_canonical_local_cover(SOURCE, [book]) is None


def test_ambiguous_source_even_on_same_row_key_is_not_attested():
    book = row()
    bind_canonical_local_cover_sources(
        {"local": book},
        {SOURCE: {("local", "artifact"), ("local", "other")}},
        identity_id="alice",
    )
    assert exact_canonical_local_cover(SOURCE, [book]) is None


def test_duplicate_admitted_rows_and_missing_projection_fail_closed():
    book = admit()
    assert exact_canonical_local_cover(SOURCE, [book, book.copy()]) is None
    assert exact_canonical_local_cover(SOURCE, []) is None


def test_wrong_owner_and_artifact_are_never_stamped():
    for owner, artifact in [("bob", "artifact"), ("alice", "other")]:
        book = row()
        bind_canonical_local_cover_sources(
            {"local": book}, {SOURCE: {("local", artifact)}},
            identity_id=owner,
        )
        assert exact_canonical_local_cover(SOURCE, [book]) is None


def test_unbounded_aliases_denied_without_losing_local_evidence():
    book = row()
    aliases = {(*SOURCE[:4], str(i)): {("local", "artifact")}
               for i in range(129)}
    original = book["_exact_local_cover_evidence"]
    bind_canonical_local_cover_sources({"local": book}, aliases, identity_id="alice")
    assert book["_exact_local_cover_evidence"] is original
    assert exact_canonical_local_cover((*SOURCE[:4], "0"), [book]) is None
