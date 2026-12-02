from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Iterable, Mapping, Sequence


def _fold(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _values(value: object) -> list[str]:
    # Only native scalar/container values belong to the loaded index.
    # Never traverse mappings or run an arbitrary provider object's str(),
    # __iter__ or repr(). Bound traversal even for malformed in-memory rows.
    # Native scalar values need no bounded container traversal.
    if value is None:
        return []
    if type(value) is str:
        return [value]
    out: list[str] = []
    stack = [(value, 0)]
    visited = 0
    while stack:
        item, depth = stack.pop()
        visited += 1
        if visited > 4096:
            return []
        if depth > 8:
            continue
        kind = type(item)
        if kind is str:
            out.append(item)
        elif kind is int and -2**63 <= item <= 2**63 - 1:
            out.append(str(item))
        elif kind is float or kind is bool:
            out.append(str(item))
        elif kind in (list, tuple, set, frozenset):
            if len(item) > 4096 or len(stack) + len(item) > 4096:
                return []
            stack.extend((child, depth + 1) for child in reversed(tuple(item)))
    return out


def _attested_author_names(value: object) -> list[str]:
    """Only already-indexed author names, never arbitrary nested provider data.

    Catalogues may project a list of authors without a single display author.
    Objects, URLs and credential-like strings are not proof of authorship.
    """
    if type(value) is str:
        candidates = (value,)
    elif type(value) in (list, tuple) and len(value) <= 32:
        candidates = value
    else:
        return []
    names = []
    for value in candidates:
        if type(value) is not str or not 0 < len(value.strip()) <= 240:
            continue
        lowered = value.casefold()
        if ("://" in lowered or any(marker in lowered for marker in
                                  ("token=", "password=", "cookie=", "bearer " ))
                or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            continue
        names.append(value)
    return names


def _metadata(row: Mapping[str, Any]) -> dict[str, Any]:
    value = row.get("metadata")
    return dict(value) if isinstance(value, Mapping) else {}


def _bundle_member_values(row: Mapping[str, Any], field: str = "all") -> list[str]:
    meta = _metadata(row)
    members = meta.get("bundle_members")
    if not isinstance(members, list):
        return []
    values: list[str] = []
    for member in members:
        if not isinstance(member, Mapping):
            continue
        member_meta = member.get("metadata") if isinstance(member.get("metadata"), Mapping) else {}
        if field in {"all", "title"}:
            values.extend(_values(member.get("title")))
        if field in {"all", "author"}:
            values.extend(_values(member.get("author")))
        if field in {"all", "subject"}:
            values.extend(_values(member_meta.get("subjects")))
        if field in {"all", "series"}:
            values.extend(_values(member_meta.get("series")))
        if field in {"all", "collection"}:
            values.extend(_values(member_meta.get("collection")))
        # A bundle member's filesystem path is placement metadata, not a
        # bibliographic field: never make private directory names searchable.
    return values


def _purchase_catalogue_values(row: Mapping[str, Any], field: str) -> list[str]:
    # Only a scoped Core Library packet, never loose provider metadata.
    if row.get("_purchase_library_notice") is None or type(row) is not dict:
        return []
    from .notice_c_purchase_library_projection import purchase_library_notice
    packet = purchase_library_notice(row)
    if packet is None:
        return []
    selected = ({"subject", "subjects", "genres", "genre", "tags", "keywords", "themes"}
                if field == "subject" else {field})
    values = [fact.value for fact in packet.notice.facts
              if fact.field in selected and type(fact.value) is str]
    return _attested_author_names(values) if field == "author" else values


def _local_isbn(value: object) -> str:
    """Canonical book ISBN for exact descriptive matching, never an edition join."""
    if type(value) is not str or not 10 <= len(value) <= 64:
        return ""
    if re.fullmatch(r"[0-9Xx -]+", value) is None:
        return ""
    from ..plugin_api.book_references import _isbn
    from .notice_strong_isbn_candidates import _isbn13
    checked = _isbn(value)
    if len(checked) == 13:
        return checked if checked.startswith(("978", "979")) else ""
    if len(checked) == 10:
        return _isbn13("isbn10", checked)
    return ""


def _field_values(row: Mapping[str, Any], field: str) -> list[str]:
    field = str(field or "all").casefold()
    meta = _metadata(row)
    if field == "title":
        return _values(row.get("title")) + _bundle_member_values(row, field) + _purchase_catalogue_values(row, field)
    if field == "author":
        return (_values(row.get("author")) + _attested_author_names(meta.get("authors"))
                + _bundle_member_values(row, field) + _purchase_catalogue_values(row, field))
    if field == "publisher":
        # Explicit field search cannot fall back to all bibliographic fields.
        return (_values(row.get("publisher")) + _values(meta.get("publisher"))
                + _purchase_catalogue_values(row, field))
    if field == "isbn":
        # Public C ISBN matching uses the sealed source receipt, not these
        # loose field values or the opaque supplier record coordinate.
        if row.get("source") == "notice_c_public":
            return []
        # A supplier ID is searchable as an identifier in All, not as an ISBN.
        # Only flat, explicitly named bibliographic fields are candidates.
        # These legacy declarations do not attest their manifestation role.
        values = []
        for raw in (row.get("isbn"), meta.get("isbn"), meta.get("isbns")):
            parts = (raw,) if type(raw) is str else raw
            if type(parts) not in (tuple, list) or len(parts) > 64:
                continue
            checked = [_local_isbn(value) for value in parts]
            if all(checked):
                values.extend(checked)
        return values
    if field == "subject":
        # The explicit Sujet filter must cover the same known, already
        # indexed bibliographic classifications as the all-fields search.
        # Do not traverse arbitrary nested supplier payloads or invent
        # provider-side filtering capabilities.
        search = meta.get("search_result")
        search = search if isinstance(search, Mapping) else {}
        return (
            _values(meta.get("subjects")) + _values(meta.get("subject"))
            + _values(meta.get("themes")) + _values(meta.get("keywords"))
            + _values(meta.get("tags")) + _values(meta.get("genres")) + _values(meta.get("genre"))
            + _values(meta.get("categories")) + _values(search.get("subjects"))
            + _bundle_member_values(row, field) + _purchase_catalogue_values(row, "subject")
        )
    if field == "series":
        return (_values(meta.get("series")) + _bundle_member_values(row, field)
                + _purchase_catalogue_values(row, "series"))
    if field == "collection":
        return _values(meta.get("collection")) + _bundle_member_values(row, field)
    if field == "language":
        # A commercial product declaration is searchable text, not a
        # qualified language facet of the acquired manifestation.
        from cifereca.language import normalize_language_tag
        raw = _values(meta.get("languages")) + _values(meta.get("language"))
        return [tag for value in raw if (tag := normalize_language_tag(value))]
    values = [
        *_values(row.get("title")), *_values(row.get("author")), *_values(row.get("item_id")),
        *_values(row.get("provider_id")), *_values(row.get("media_format")),
        *_values(meta.get("subjects")), *_values(meta.get("subject")), *_values(meta.get("series")),
        *_values(meta.get("collection")), *_values(row.get("publisher")), *_values(meta.get("publisher")), *_values(meta.get("languages")),
        *_values(meta.get("isbn")), *_values(meta.get("isbns")), *_bundle_member_values(row, "all"),
    ]
    return values


# Common French grammatical words should not hide a book whose meaningful
# terms occur in different attested fields. An all-stopword query still uses
# its original tokens; otherwise "du" would match the entire catalogue.
_LOCAL_STOPWORDS = frozenset({
    "a", "au", "aux", "d", "de", "des", "du", "en", "et", "l", "la",
    "le", "les", "un", "une",
})


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", _fold(value))


def _local_query_parts(query: str) -> tuple[list[str], list[str]]:
    # A quoted expression remains a contiguous, strict phrase within ONE
    # bibliographic field. It is never silently relaxed by stop-word removal.
    phrases = [" ".join(_words(text)) for text in re.findall(r'"([^"]+)"', query)]
    remainder = re.sub(r'"[^"]+"', " ", query)
    all_terms = _words(remainder)
    terms = [term for term in all_terms if term not in _LOCAL_STOPWORDS]
    return terms or (all_terms if not phrases else []), [p for p in phrases if p]


def local_search_evidence(row: Mapping[str, Any], query: str) -> tuple[int, tuple[str, ...]]:
    """Return a local, network-free relevance score and attested match fields.

    (0, ()) means no match. A result can match across title, awards, subjects
    and an already indexed summary, but never searches free-form credential,
    path, or token metadata. No fuzzy semantic/LLM claim is made.
    """
    if not isinstance(row, Mapping) or not isinstance(query, str):
        return 0, ()
    return _local_search_evidence_prepared(row, _prepare_local_query(query))


def _prepare_local_query(query: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """Immutable query-only work; no row, proof or identity is retained."""
    terms, phrases = _local_query_parts(query)
    return tuple(terms), tuple(phrases), _local_isbn(query) if terms or phrases else ""


def _local_search_evidence_prepared(
    row: Mapping[str, Any], prepared: tuple[tuple[str, ...], tuple[str, ...], str],
) -> tuple[int, tuple[str, ...]]:
    terms, phrases, isbn = prepared
    if not terms and not phrases:
        return 0, ()
    meta = _metadata(row)
    search = meta.get("search_result")
    search = search if isinstance(search, Mapping) else {}
    groups = (
        ("title", 100, _values(row.get("title")) + _values(search.get("title"))
         + _bundle_member_values(row, "title")),
        ("series", 80, _values(meta.get("series")) + _values(search.get("series"))
         + _bundle_member_values(row, "series")),
        ("collection", 75, _values(meta.get("collection")) + _values(search.get("collection"))
         + _bundle_member_values(row, "collection")),
        ("author", 70, _values(row.get("author")) + _values(search.get("author"))
         + _attested_author_names(meta.get("authors"))
         + _attested_author_names(search.get("authors"))
         + _bundle_member_values(row, "author")),
        ("subject", 50, _values(meta.get("subjects")) + _values(meta.get("subject"))
         + _values(meta.get("themes")) + _values(meta.get("keywords"))
         + _values(meta.get("tags")) + _values(meta.get("genres")) + _values(meta.get("genre"))
         + _values(meta.get("categories")) + _values(search.get("subjects"))
         + _bundle_member_values(row, "subject")),
        ("award", 45, _values(meta.get("awards")) + _values(meta.get("prizes"))
         + _values(meta.get("literary_prizes")) + _values(search.get("awards"))),
        ("description", 30, _values(row.get("description"))
         + _values(meta.get("description")) + _values(meta.get("summary"))
         + _values(meta.get("synopsis")) + _values(search.get("description"))),
        ("publisher", 20, _values(row.get("publisher")) + _values(meta.get("publisher"))
         + _values(search.get("publisher"))),
        ("identifier", 10, [] if row.get("source") == "notice_c_public" else
         _values(row.get("item_id")) + _values(row.get("isbn"))
         + _values(meta.get("isbn")) + _values(meta.get("isbns"))),
        ("language", 5, _values(meta.get("languages")) + _values(meta.get("language"))),
        *((f"public_purchase_{name}", weight, _purchase_catalogue_values(row, name))
          for name, weight in (("title", 90), ("author", 60), ("description", 25),
                               ("publisher", 15), ("published_at", 5), ("series", 65),
                               ("subject", 40), ("languages", 4))),
    )
    scored = [(name, weight, tuple(" ".join(_words(value)) for value in values
                                     if type(value) is str and value))
              for name, weight, values in groups]
    isbn_score = 0
    if isbn:
        if row.get("source") == "notice_c_public":
            from .notice_c_loaded_filter import matches_loaded_public_isbn
            if matches_loaded_public_isbn(row, isbn):
                isbn_score = 10
        elif (meta.get("search_provenance") == "known_catalog_stale"
              and meta.get("notice_c_query_status") in ("partial", "budget_exceeded")
              and isbn in _field_values(row, "isbn")):
            # A retained C fallback has already projected its descriptive
            # ISBN values into a stale SearchResult. Its loaded All filter
            # must keep the exact ISBN10/13 alias accepted by the C cursor.
            # No claim about manifestation, ownership or delivery follows.
            isbn_score = 10
    total = 0
    matched_fields: list[str] = []
    for token in [*terms, *phrases]:
        # A phrase must occur within one value; a word may match a value
        # in a different field from the previous word.
        matches = [(weight, name) for name, weight, values in scored
                   if any(token in value for value in values)]
        if not matches:
            return (isbn_score, ("identifier",)) if isbn_score else (0, ())
        weight, name = max(matches)
        total += weight
        if name not in matched_fields:
            matched_fields.append(name)
    if isbn_score > total:
        return isbn_score, ("identifier",)
    return total, tuple(matched_fields)


_LOCAL_MATCH_LABELS = {
    "title": "Titre",
    "series": "Série",
    "collection": "Collection",
    "author": "Auteur",
    "subject": "Sujet",
    "award": "Prix littéraire",
    "description": "Résumé",
    "publisher": "Éditeur",
    "identifier": "Identifiant",
    "language": "Langue",
    "public_purchase_title": "Titre (catalogue public)",
    "public_purchase_author": "Auteur (catalogue public)",
    "public_purchase_description": "Résumé (catalogue public)",
    "public_purchase_publisher": "Éditeur (catalogue public)",
    "public_purchase_published_at": "Parution (catalogue public)",
    "public_purchase_series": "Série (catalogue public)",
    "public_purchase_subject": "Sujet (catalogue public)",
    "public_purchase_languages": "Langues déclarées (catalogue public)",
}


def local_match_explanation(row: Mapping[str, Any], query: str, *, field: str = "all") -> str:
    """Explain attested local matches; never claim a remote catalogue hit.

    Explicit field searches retain their strict semantics and cannot acquire
    an all-fields reason. The score remains available via local_search_evidence.
    """
    if (type(query) is not str or not query.strip()
            or str(field or "all").casefold() != "all"):
        return ""
    score, fields = local_search_evidence(row, query)
    if not score or not fields:
        return ""
    return "Correspondance : " + " · ".join(
        _LOCAL_MATCH_LABELS[name] for name in fields if name in _LOCAL_MATCH_LABELS
    )


def _matches_query(row: Mapping[str, Any], query: str, field: str) -> bool:
    # Explicit Author/Title/ISBN/... keep their old strict field semantics.
    field = str(field or "all").casefold()
    if field == "all":
        return local_search_evidence(row, query)[0] > 0 if query.strip() else True
    if field == "isbn":
        if not query.strip():
            return True
        isbn = _local_isbn(query)
        if not isbn:
            return False
        if row.get("source") == "notice_c_public":
            from .notice_c_loaded_filter import matches_loaded_public_isbn
            return matches_loaded_public_isbn(row, isbn)
        return isbn in _field_values(row, field)
    if row.get("source") == "notice_c_public" and field in {"title", "author", "publisher"}:
        # The retained C cursor deliberately keeps literal substring
        # semantics for these explicit fields. Do not reinterpret a C hit
        # on the local UI pass as a different tokenized search.
        needle = _fold(query.strip())
        return bool(needle) and any(needle in _fold(value) for value in _field_values(row, field))
    tokens = [token for token in _fold(query).split() if token]
    if not tokens:
        return True
    folded = _fold(" ".join(_field_values(row, field)))
    if str(field or "").casefold() == "subject":
        # One-letter qualifiers in a multi-word subject (e.g. "Sujet A")
        # must be complete words, not letters inside unrelated tags such
        # as "Astronomie" or "Cartographie". Longer terms retain the
        # historical case/accent-insensitive substring matching.
        return all(
            bool(re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", folded))
            if len(token) == 1 else token in folded
            for token in tokens
        )
    return all(token in folded for token in tokens)


FILE_FORMATS = {'epub', 'kepub', 'pdf', 'mp3', 'm4a', 'ogg', 'opus', 'flac', 'wav'}

def file_format(value):
    raw = str(value or '').strip().casefold()
    mime = {'application/epub+zip':'epub', 'application/pdf':'pdf',
            'audio/mpeg':'mp3', 'audio/mp4':'m4a', 'audio/ogg':'ogg', 'audio/flac':'flac'}
    return raw if raw in FILE_FORMATS else mime.get(raw, '')


def format_family(value):
    normalized = file_format(value)
    return 'epub' if normalized == 'kepub' else normalized


def available_formats(row):
    """Explicit file formats only; bibliographic codes are never file formats.

    An observed local artifact is authoritative for its materialization.
    Remote records may advertise several alternatives.
    """
    meta = _metadata(row)
    if row.get('local') and file_format(row.get('media_format')):
        return (file_format(row['media_format']),)
    values = [row.get('media_format'), row.get('format')]
    for owner in (row, meta):
        for key in ('formats', 'available_formats', 'proposed_formats', 'audio_formats'):
            value = owner.get(key)
            values.extend(value if isinstance(value, (list, tuple)) else [value])
    out = []
    for value in values:
        if isinstance(value, Mapping):
            value = value.get('format') or value.get('media_format')
        normalized = file_format(value)
        if normalized and normalized not in out:
            out.append(normalized)
    return tuple(out)


def project_acquisition_offer_formats(
    row: Mapping[str, Any],
    offers: object,
) -> dict[str, Any]:
    """Add attested offer alternatives to filter metadata without choosing a format."""
    from cifereca.plugin_api import acquisition_offers_metadata

    projected = dict(row)
    meta = _metadata(row)
    offer_meta = acquisition_offers_metadata(offers)
    offered = tuple(offer_meta.get("available_formats") or ())
    if not offered:
        projected["metadata"] = meta
        return projected

    merged: list[str] = list(available_formats(row))
    for value in offered:
        normalized = file_format(value)
        if normalized and normalized not in merged:
            merged.append(normalized)
    meta["available_formats"] = merged
    meta["offer_format_source"] = "acquisition_offers"
    preferred = file_format(offer_meta.get("preferred_format"))
    if preferred and preferred in merged:
        meta["preferred_format"] = preferred
    projected["metadata"] = meta
    return projected


def support_kind(row: Mapping[str, Any]) -> str:
    """Return physical/digital only from explicit evidence; otherwise unknown."""
    raw = str(row.get("medium") or "").strip().casefold()
    if raw in {"physical", "digital"}:
        return raw
    meta = _metadata(row)
    declared = str(meta.get("medium") or meta.get("support") or "").strip().casefold()
    if declared in {"physical", "digital"}:
        return declared
    if row.get("local") or row.get("local_path") or file_format(row.get("media_format")) or file_format(row.get("format")):
        return "digital"
    explicit_type = str(row.get("content_type") or "").strip().casefold()
    if explicit_type in {"ebook", "audiobook"}:
        return "digital"
    return "unknown"


def _content_type(row: Mapping[str, Any]) -> str:
    explicit = str(row.get("content_type") or "").casefold()
    if explicit in {"ebook", "audiobook", "physical", "unknown"}:
        return explicit
    support = support_kind(row)
    if support == "physical":
        return "physical"
    media = str(row.get("media_format") or row.get("format") or "").casefold()
    kind = str(row.get("type") or "").casefold()
    audio_formats = {"mp3", "m4a", "ogg", "opus", "flac", "wav", "audiobook"}
    if media in audio_formats or "audio" in kind:
        return "audiobook"
    if file_format(media):
        return "ebook"
    return "unknown" if support == "unknown" else "ebook"


def _library_filter_providers(row: Mapping[str, Any]) -> set[str]:
    """Provider choices from a scoped Library card, not a remote search hit.

    A secondary provider must be present in both the Core Library projection
    and its source-reference coordinates for the same identity. This changes
    only *display filtering*: it does not establish a new OriginLink or right.
    """
    primary = str(row.get("provider_id") or row.get("source_provider") or "").casefold()
    providers = {primary} if primary else set()
    source_kind = row.get("source")
    if type(source_kind) is not str or source_kind not in {"catalog", "entitlement"}:
        return providers
    if row.get("local") is True:
        providers.add("local")
    identity = row.get("identity_id")
    projected = row.get("providers")
    references = row.get("source_refs")
    if (type(identity) is not str or not identity
            or not isinstance(projected, (list, tuple))
            or not isinstance(references, (list, tuple))):
        return providers
    declared = {value.casefold() for value in projected
                if type(value) is str and value.strip()}
    for ref in references:
        if not isinstance(ref, Mapping) or ref.get("identity_id") != identity:
            continue
        provider = ref.get("provider_id")
        edition = ref.get("item_id")
        if (type(provider) is str and provider.strip()
                and type(edition) is str and edition
                and provider.casefold() in declared):
            providers.add(provider.casefold())
    return providers

def filter_loaded_results(
    rows: Iterable[Mapping[str, Any]],
    query: str = "",
    *,
    providers: Sequence[str] | None = None,
    content_types: Sequence[str] | None = None,
    languages: Sequence[str] | None = None,
    scope: str = "all",
    field: str = "all",
    age: int | None = None,
    age_kind: str | None = None,
) -> list[dict[str, Any]]:
    """Pure in-memory filtering for UI state changes.

    It deliberately performs no provider call. The same filter state can later
    be supplied to an explicit online search, which is the only operation that
    may extend the loaded result set.
    """
    provider_set = {str(value).casefold() for value in (providers or ()) if str(value).strip() and str(value).casefold() != "all"}
    type_set = {str(value).casefold() for value in (content_types or ()) if str(value).strip() and str(value).casefold() != "all"}
    from cifereca.language import normalize_language_tag
    language_set = {tag for value in (languages or ()) if (tag := normalize_language_tag(value))}
    wanted_scope = str(scope or "all").casefold()
    result: list[dict[str, Any]] = []
    scored_rows: list[tuple[int, dict[str, Any]]] = []
    rank_local = bool(query and str(field or "all").casefold() == "all")
    prepared_query = None
    for raw in rows:
        row = dict(raw)
        if provider_set and not (provider_set & _library_filter_providers(row)):
            continue
        if type_set and _content_type(row) not in type_set and not ({format_family(v) for v in available_formats(row)} & {format_family(v) or v for v in type_set}):
            continue
        if language_set:
            row_languages = set(_field_values(row, "language"))
            if not row_languages.intersection(language_set):
                continue
        if (wanted_scope in {"physical", "digital", "unknown"}
                and support_kind(row) != wanted_scope):
            continue
        if age is not None:
            from .attested_age_filter import attested_age_status
            if attested_age_status(row, age, age_kind=age_kind) != "match":
                continue
        if rank_local:
            # Prepare only on the first surviving row. Non-native query
            # objects retain the public validation path. Each row still
            # reads and validates its own bibliographic evidence.
            if type(query) is str:
                if prepared_query is None:
                    prepared_query = _prepare_local_query(query)
                score, _fields = _local_search_evidence_prepared(row, prepared_query)
            else:
                score, _fields = local_search_evidence(row, query)
            if not score:
                continue
            scored_rows.append((score, row))
        else:
            if query and not _matches_query(row, query, field):
                continue
            result.append(row)
    # Stable sort: equal-strength matches retain their existing source order.
    if rank_local:
        scored_rows.sort(key=lambda item: item[0], reverse=True)
        return [row for _score, row in scored_rows]
    return result


class LocalLibrarySearch:
    """Network-free search over cifereca's durable possession projection."""

    def __init__(self, entries: Callable[..., Iterable[dict[str, Any]]]) -> None:
        self._entries = entries

    def search(
        self,
        query: str,
        *,
        identity_id: str | None = None,
        scope: str = "all",
        field: str = "all",
        age: int | None = None,
        age_kind: str | None = None,
    ) -> list[dict[str, Any]]:
        text = str(query or "").strip()
        if len(text) < 2:
            return []
        if str(scope or "all").strip().lower() == "physical":
            return []
        # No selected profile means no authorized local possession query.
        # Fail before invoking a legacy/mocked reader that may enumerate all
        # identities rather than relying on a downstream Library fence.
        if type(identity_id) is not str or not identity_id:
            return []
        rows = self._entries(identity_id=identity_id, scan=False)
        return filter_loaded_results(
            rows, text, scope=scope, field=field, age=age, age_kind=age_kind,
        )


def _known_catalogue_scope_key(
    provider: str, item_id: str, meta: Mapping[str, Any],
    *, catalog_entry_id: object = None,
) -> tuple[str, ...]:
    """Never collapse independent source editions before an index C lookup.

    v3 mirror keys are opaque immutable IDs of source, account, manifestation
    AND revision. They are descriptive/read-only: their metadata must not
    qualify a connected session or ownership. Do not use title/ISBN/image
    to match a local right to a v3 row. v2 keeps the prior exact behavior.
    """
    credential = meta.get("source_credential")
    docbase = meta.get("docbase")
    collection = meta.get("source_collection")
    if (meta.get("catalogue_scope_version") == 3
            and type(catalog_entry_id) is str
            and len(catalog_entry_id) == 64
            and all(ch in "0123456789abcdef" for ch in catalog_entry_id)):
        return ("revisioned-readonly", provider, item_id, catalog_entry_id)
    if (meta.get("catalogue_scope_version") == 2
            and type(credential) is str and credential
            and type(docbase) is str and docbase
            and (collection is None or type(collection) is str)):
        return ("exact", provider, item_id, credential, docbase, collection or "")
    return ("historical", provider, item_id, "", "", "")


class KnownCatalogSearch:
    """Network-free search over all already-known SQLite catalogue facts.

    The source may include local materializations, active rights and mirrored
    remote catalogue rows. Duplicate parent items are collapsed before the UI
    sees them. Bundle members contribute searchable text but never become rows.
    """

    def __init__(
        self,
        catalog_entries: Callable[..., Iterable[dict[str, Any]]],
        library_entries: Callable[..., Iterable[dict[str, Any]]],
    ) -> None:
        self._catalog_entries = catalog_entries
        self._library_entries = library_entries

    def search(
        self,
        query: str,
        *,
        identity_id: str | None = None,
        scope: str = "all",
        field: str = "all",
        providers: Sequence[str] | None = None,
        content_types: Sequence[str] | None = None,
        age: int | None = None,
        age_kind: str | None = None,
    ) -> list[dict[str, Any]]:
        text = str(query or "").strip()
        if len(text) < 2:
            return []
        # The persisted Known Catalog contains account- and identity-scoped
        # mirrored entries. With no effective identity the enumeration below
        # would read all SQLite rows (and overwrite same-edition keys across
        # owners), even if Library's local projection is fenced. Never produce
        # an implicit union-of-profiles catalogue or search result.
        if type(identity_id) is not str or not identity_id:
            return []
        merged: dict[tuple[str, ...], dict[str, Any]] = {}
        # Catalogue is the broad known set. Local/right rows below override it
        # because they carry stronger state and paths.
        for raw in self._catalog_entries():
            row = dict(raw)
            row_identity = str(row.get("identity_id") or "")
            if identity_id and row_identity not in {"", identity_id}:
                continue
            provider = str(row.get("provider_id") or "local")
            item_id = str(row.get("item_id") or row.get("artifact_id") or row.get("catalog_entry_id") or "")
            meta = _metadata(row)
            merged[_known_catalogue_scope_key(
                provider, item_id, meta,
                catalog_entry_id=row.get("catalog_entry_id"),
            )] = {
                "key": f"known:{row.get('catalog_entry_id')}",
                "title": str(row.get("title") or "Sans titre"),
                "author": row.get("author"),
                "provider_id": provider,
                "identity_id": row.get("identity_id"),
                "item_id": item_id,
                "state": str(row.get("local_state") or "remote_catalog"),
                "local": row.get("local_state") == "local",
                "local_path": meta.get("path"),
                "media_format": row.get("media_format"),
                "medium": str(meta.get("medium") or "unknown"),
                "source": "known_catalog",
                "thumbnail_url": meta.get("cover_url") or meta.get("thumbnail_url"),
                "metadata": meta,
                "artifact_id": row.get("artifact_id"),
                "placement_id": row.get("placement_id"),
            }
        for raw in self._library_entries(identity_id=identity_id, scan=False):
            row = dict(raw)
            provider = str(row.get("provider_id") or "local")
            item_id = str(row.get("item_id") or row.get("artifact_id") or row.get("key") or "")
            key = _known_catalogue_scope_key(provider, item_id, _metadata(row))
            previous = merged.get(key, {})
            merged[key] = {**previous, **row, "metadata": {**_metadata(previous), **_metadata(row)}}
        return filter_loaded_results(
            merged.values(), text, providers=providers, content_types=content_types,
            scope=scope, field=field, age=age, age_kind=age_kind,
        )


__all__ = ["LocalLibrarySearch", "KnownCatalogSearch", "filter_loaded_results", "local_search_evidence", "local_match_explanation", "available_formats", "project_acquisition_offer_formats", "support_kind"]
