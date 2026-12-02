"""P1 #2385: flatten the Core's read-only, owner-scoped global Library view.

The upstream API keeps each profile's entry independent. Never merge rows
by ISBN, SHA, title or provider, and never turn a descriptive row into a
provider permission or a new physical placement.
"""
from __future__ import annotations


# Canonical public Library entry fields produced by library_projection.
# A foreign read shares business bibliography, placements and provenance,
# not the raw provider/transport envelope. Core may attach internal fields
# such as _exact_loan_cover_proofs to *owner* rows; a shallow dict(book)
# would otherwise hand those signed/local cover witnesses to another GTK
# profile, and any future unreviewed key would be public by default.
_FOREIGN_BOOK_FIELDS = frozenset({
    "key", "book_id", "title", "author", "provider_id", "providers",
    "identity_id", "identity_ids", "item_id", "source_refs",
    "state", "local", "local_path", "media_format", "artifact_kind",
    "bundle_members", "playlist", "entitlement_type", "entitlement_id",
    "due_at", "source", "loan_id", "thumbnail_url", "artifact_id",
    "sha256", "placement_id", "placements", "possessions", "metadata",
    # Existing optional read-side enrichment; never a transfer permission.
    "source_item_id", "sync_status", "device_statuses",
})


_FOREIGN_BIBLIOGRAPHY = frozenset({
    "title", "author", "authors", "creator", "creators",
    "isbn", "isbns", "language", "languages", "original_language",
    "series", "collection", "publisher", "subjects", "subject", "tags",
    "genres", "genre", "edition", "description", "summary", "synopsis",
    "published_at", "publication_date", "format", "media_format",
    "transfer_kind", "file_origin_identity_id", "materialized_from",
})


def _foreign_descriptive_metadata(raw: object) -> dict:
    """Do not carry arbitrary supplier metadata into another reader's GTK.

    The global Library shares business bibliographies, not technical signed
    URLs, provider response bodies, cookies, keys, headers or nested accounts.
    We reuse the Core's bounded, URL/credential-refusing bibliographic cleaner.
    """
    if type(raw) is not dict or len(raw) > 512:
        return {}
    from ..core.search_orchestration import _safe_public_search_text

    cleaned = {}
    for name in _FOREIGN_BIBLIOGRAPHY:
        value = _safe_public_search_text(name, raw.get(name))
        if value is not None:
            cleaned[name] = value
    nested = raw.get("epub_metadata")
    if type(nested) is dict and len(nested) <= 128:
        epub = {}
        for name in _FOREIGN_BIBLIOGRAPHY:
            value = _safe_public_search_text(name, nested.get(name))
            if value is not None:
                epub[name] = value
        if epub:
            cleaned["epub_metadata"] = epub
    return cleaned


def _foreign_public_cover(book: dict) -> str | None:
    """Only a Core-selected *catalogue* image may cross the view boundary.

    A loan/entitlement origin, signed URL and arbitrary file:// path are not
    proof of a safe shared cover. The separate Core cover resolver can later
    admit an attested local embedded cover without weakening this gate.
    """
    from ..core.search_orchestration import _shared_catalogue_cover_url

    raw = book.get("metadata")
    resolution = raw.get("cover_resolution") if type(raw) is dict else None
    url = book.get("thumbnail_url")
    if (type(resolution) is not dict
            or resolution.get("status") != "selected"
            or resolution.get("tier") != "catalog"
            or resolution.get("url") != url):
        return None
    return _shared_catalogue_cover_url(url)


def global_library_display_rows(
    rows: object, *, viewing_identity_id: str | None = None,
) -> list[dict]:
    """Return bounded independent UI rows with collision-safe display keys."""
    if type(rows) not in (list, tuple) or len(rows) > 20000:
        return []
    from .consultation_document_groups import documentary_group_key, group_occurrences

    seen: set[tuple[str, str]] = set()
    duplicated: set[tuple[str, str]] = set()
    staged: list[tuple[tuple[str, str], dict, object]] = []
    for wrapper in rows:
        if type(wrapper) is not dict or set(wrapper) != {
            "identity_id", "entry",
        }:
            continue
        owner, book = wrapper["identity_id"], wrapper["entry"]
        if (type(owner) is not str or not 0 < len(owner) <= 160
                or not owner.isprintable() or type(book) is not dict):
            continue
        declared_owner = book.get("identity_id")
        if declared_owner not in (None, owner):
            continue
        key = book.get("key")
        if (type(key) is not str or not 0 < len(key) <= 1024
                or not key.isprintable()):
            continue
        identity = (owner, key)
        if identity in seen:
            duplicated.add(identity)
            continue
        seen.add(identity)
        # Current profile retains the complete owner-scoped Core record.
        # Foreign profiles see only explicitly reviewed business fields;
        # do not accidentally export future raw/session/proof fields.
        row = (dict(book) if owner == viewing_identity_id else {
            name: value for name, value in book.items()
            if name in _FOREIGN_BOOK_FIELDS
        })
        row["identity_id"] = owner
        # A global read is deliberately accessible between profiles, but a
        # raw signed cover URL or provider-auth metadata is not business
        # bibliography. Keep the profile's owned row fully intact, and pass
        # foreign rows through the stricter read-only projection only.
        if owner != viewing_identity_id:
            if "thumbnail_url" in row:
                row["thumbnail_url"] = _foreign_public_cover(book)
            if "metadata" in row:
                row["metadata"] = _foreign_descriptive_metadata(
                    book.get("metadata"),
                )
            for unsafe_key in (
                "download_url", "friendly_url", "session_url",
                "authorization", "cookie", "signed_url", "access_token",
                "refresh_token", "secret", "password",
            ):
                row.pop(unsafe_key, None)
        # Presentation-only list key; book["key"] remains the exact Core
        # identity for subsequent read-only library and reference operations.
        row["_library_ui_key"] = (
            f"global:{len(owner)}:{owner}:{len(key)}:{key}"
        )
        row["_library_view_owner"] = owner
        staged.append((identity, row, documentary_group_key(book, owner=owner)))
    # Ambiguous book keys for the same owner are neither selectable nor
    # sufficient to resolve an action. Foreign profiles may share a key.
    return group_occurrences([
        (row, document) for identity, row, document in staged
        if identity not in duplicated
    ])


__all__ = ["global_library_display_rows"]
