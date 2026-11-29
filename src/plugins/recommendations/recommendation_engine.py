from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
import re
import unicodedata
from typing import Any, Iterable, Mapping, Sequence

_STOPWORDS = {
    "a", "au", "aux", "avec", "ce", "ces", "dans", "de", "des", "du", "elle", "en", "et",
    "eux", "il", "je", "la", "le", "les", "leur", "lui", "ma", "mais", "me", "meme", "mes",
    "moi", "mon", "ne", "nos", "notre", "nous", "on", "ou", "par", "pas", "pour", "qu", "que",
    "qui", "sa", "se", "ses", "son", "sur", "ta", "te", "tes", "toi", "ton", "tu", "un", "une",
    "vos", "votre", "vous", "the", "and", "of", "to", "in", "for", "on", "with", "an", "is",
}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def normalize(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", _text(value)).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.findall(r"[a-z0-9]+", raw.lower()))


def tokens(value: Any) -> set[str]:
    return {t for t in normalize(value).split() if len(t) >= 3 and t not in _STOPWORDS}


def get_field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def metadata(item: Any) -> Mapping[str, Any]:
    value = get_field(item, "metadata", {})
    return value if isinstance(value, Mapping) else {}


def _as_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        preferred = _text(value.get("value") or value.get("label") or value.get("name") or "")
        if preferred:
            return [preferred]
        return [_text(v) for v in value.values() if _text(v)]
    if isinstance(value, Iterable):
        out: list[str] = []
        for row in value:
            if isinstance(row, Mapping):
                out.append(_text(row.get("value") or row.get("label") or row.get("name") or ""))
            else:
                out.append(_text(row))
        return [x for x in out if x]
    return [_text(value)]


def field_values(item: Any, *names: str) -> list[str]:
    md = metadata(item)
    epub = md.get("epub_metadata") if isinstance(md.get("epub_metadata"), Mapping) else {}
    out: list[str] = []
    for name in names:
        out.extend(_as_values(get_field(item, name, None)))
        out.extend(_as_values(md.get(name)))
        out.extend(_as_values(epub.get(name)))
    return [x for x in out if _text(x)]


def author_values(item: Any) -> list[str]:
    values = field_values(item, "author", "authors", "creator", "creators")
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = normalize(value)
        if key and key not in seen:
            seen.add(key)
            out.append(value)
    return out


def subject_values(item: Any) -> list[str]:
    values = field_values(item, "subjects", "subject", "tags", "genres", "genre", "categories")
    # The existing public C projection also carries explicit keywords and
    # themes. Treat those labels as ordinary documentary subjects, never
    # as a new preference, award, identity or entitlement signal.
    # Only the current row's own declared text is admitted: no traversal
    # of alternative notices, arbitrary mappings or opaque proof objects.
    md = metadata(item)
    epub = md.get("epub_metadata")
    epub = epub if isinstance(epub, Mapping) else {}
    for name in ("keywords", "themes"):
        for raw in (get_field(item, name, None), md.get(name), epub.get(name)):
            if type(raw) is str:
                parts = (raw,)
            elif type(raw) in (list, tuple) and len(raw) <= 32:
                parts = raw
            else:
                continue
            if all(type(part) is str and len(part) <= 8192
                   and part.isprintable() for part in parts):
                values.extend(part for part in parts if part.strip())
    return values


def series_values(item: Any) -> list[str]:
    return field_values(item, "series", "collection")


def _canonical_isbn(value: Any) -> str:
    raw = re.sub(r"[^0-9Xx]", "", _text(value)).upper()
    if len(raw) == 10 and re.fullmatch(r"[0-9]{9}[0-9X]", raw):
        total = sum((10 - index) * (10 if char == "X" else int(char)) for index, char in enumerate(raw))
        if total % 11:
            return ""
        prefix = "978" + raw[:9]
        check = (10 - sum(int(char) * (1 if index % 2 == 0 else 3) for index, char in enumerate(prefix)) % 10) % 10
        return prefix + str(check)
    if len(raw) == 13 and raw.isdigit():
        total = sum(int(char) * (1 if index % 2 == 0 else 3) for index, char in enumerate(raw))
        return raw if total % 10 == 0 else ""
    return ""


def _identifier_mappings(item: Any) -> tuple[Mapping[str, Any], ...]:
    out: list[Mapping[str, Any]] = []
    direct = get_field(item, "identifiers", {})
    if isinstance(direct, Mapping):
        out.append(direct)
    md = metadata(item)
    nested = md.get("identifiers")
    if isinstance(nested, Mapping):
        out.append(nested)
    epub = md.get("epub_metadata")
    if isinstance(epub, Mapping):
        nested = epub.get("identifiers")
        if isinstance(nested, Mapping):
            out.append(nested)
    return tuple(out)


# These are bibliographic identifier namespaces, never arbitrary keys from
# provider or account metadata. Unknown keys may carry access tokens or other
# private application coordinates and must not enter public ranking keys.
_PUBLIC_IDENTIFIER_SCHEMES = frozenset((
    "doi", "ark", "oclc", "lccn", "issn", "ismn", "isni",
    "asin", "ean", "urn", "idref", "viaf", "wikidata",
))


def _identifier_scalar(value: Any) -> str:
    if type(value) is not str or not 0 < len(value) <= 256:
        return ""
    raw = value.strip()
    if (not raw or not raw.isprintable()
            or any(char in raw for char in "?&#=@\\")
            or raw.startswith(("http:", "https:", "//"))):
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", raw)).casefold()


def _source_scope(item: Any) -> tuple[tuple[Any, Any, Any], bool]:
    """Presence of even incomplete scoping facts forbids legacy fuzzy IDs."""
    values = tuple(get_field(item, key, None) for key in (
        "source_credential", "docbase", "source_collection",
    ))
    present = any(
        (type(value) is str and bool(value))
        or (value is not None and type(value) is not str)
        for value in values
    )
    return values, present


def identifier_values(item: Any) -> set[str]:
    """Return only strong, namespaced bibliographic identifiers.

    Provider names and source item ids are never authoritative alone. ISBNs are
    checksum-validated and canonicalised to ISBN-13. Other explicit identifier
    fields stay namespaced by their key so unrelated schemes cannot collide.
    """

    cleaned: set[str] = set()

    def _first_string(mapping: Mapping[str, Any], names: tuple[str, ...]) -> str:
        for name in names:
            value = mapping.get(name)
            if type(value) is str and value:
                return value
        return ""

    # Legacy source identity may be read from one projection only. Never
    # splice a provider from one nested mapping with an item from another:
    # the resulting synthetic key could suppress an unrelated edition.
    top = {
        name: get_field(item, name, None)
        for name in ("source_provider", "provider_id", "provider",
                     "source_item_id", "item_id", "record_id")
    }
    provider = _first_string(top, ("source_provider", "provider_id", "provider"))
    source_item = _first_string(top, ("source_item_id", "item_id", "record_id"))
    legacy_sources: set[str] = set()

    def _legacy_key(provider_value: str, item_value: str) -> str:
        provider_key = _identifier_scalar(provider_value)
        source_key = _identifier_scalar(item_value)
        return f"source:{provider_key}:{source_key}" if provider_key and source_key else ""

    top_legacy = _legacy_key(provider, source_item)
    if top_legacy:
        legacy_sources.add(top_legacy)

    isbn_values = field_values(
        item,
        "isbn",
        "isbns",
        "isbn10",
        "isbn_10",
        "isbn13",
        "isbn_13",
    )
    for value in isbn_values:
        isbn = _canonical_isbn(value)
        if isbn:
            cleaned.add("isbn:" + isbn)

    ignored_mapping_keys = {
        "provider",
        "provider_id",
        "source_provider",
        "source",
        "source_id",
        "item_id",
        "source_item_id",
        "record_id",
        "id",
    }
    isbn_mapping_keys = {"isbn", "isbns", "isbn10", "isbn_10", "isbn13", "isbn_13"}

    for mapping in _identifier_mappings(item):
        # Nested coordinates are one independent pair; partial values
        # cannot borrow a missing half from top-level or another mapping.
        nested_provider = _first_string(
            mapping, ("provider", "provider_id", "source_provider"))
        nested_item = _first_string(
            mapping, ("source_item_id", "item_id", "record_id"))
        nested_legacy = _legacy_key(nested_provider, nested_item)
        if nested_legacy:
            legacy_sources.add(nested_legacy)
        for raw_key, raw_value in mapping.items():
            key = normalize(raw_key).replace(" ", "_")
            if not key:
                continue
            # Do not even coerce opaque account/token payloads from an
            # unknown key; only descriptive bibliographic schemes are read.
            if key in ignored_mapping_keys or (
                key not in isbn_mapping_keys
                and key not in _PUBLIC_IDENTIFIER_SCHEMES
            ):
                continue
            values = _as_values(raw_value)
            if key in isbn_mapping_keys:
                for value in values:
                    isbn = _canonical_isbn(value)
                    if isbn:
                        cleaned.add("isbn:" + isbn)
                continue
            for value in values:
                scalar = _identifier_scalar(value)
                if scalar:
                    cleaned.add(f"{key}:{scalar}")

    # A provider + record_id is NOT globally unique once the same provider
    # serves several credentials, docbases or collections. The old generic
    # key remains only for legacy rows without any scoping coordinates.
    # With partially present coordinates, do not fall back to an ambiguous
    # key and incorrectly mark a different offer as already owned.
    scope, scoped = _source_scope(item)
    if scoped:
        exact_provider = get_field(item, "source_provider", None)
        exact_record = get_field(item, "record_id", None)
        credential, docbase, collection = scope
        required = (exact_provider, exact_record, credential, docbase)
        if (all(type(v) is str and 0 < len(v) <= 512
                and v.isprintable() and v == v.strip()
                for v in required)
                and (collection is None or
                     (type(collection) is str and len(collection) <= 512
                      and collection.isprintable()
                      and collection == collection.strip()))):
            exact = (
                exact_provider, credential, docbase,
                collection or "", exact_record,
            )
            digest = sha256(json.dumps(
                exact, ensure_ascii=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            cleaned.add("source-exact.v1:" + digest)
    elif len(legacy_sources) == 1:
        # Multiple different coordinate pairs are contradictory, not
        # alternatives that may be treated as the same book.
        cleaned.update(legacy_sources)
    return cleaned


def candidate_key(item: Any) -> str:
    ids = identifier_values(item)
    if ids:
        return "id:" + sorted(ids)[0]
    title = normalize(get_field(item, "title", ""))
    authors = sorted(normalize(a) for a in author_values(item) if normalize(a))
    return f"ta:{title}|{'/'.join(authors)}"


@dataclass(frozen=True, slots=True)
class ExplicitReadingSignal:
    """Caller-attested user preference, never inferred from a loan/purchase.

    Only the trusted Core preference owner may provide these observations.
    Catalogue or EPUB metadata must never be promoted into this DTO.
    """

    identity_id: str
    library_key: str
    preference: str  # liked | not_interested
    provenance: str = "user_explicit"


def _profile_feedback_weights(
    books: Sequence[Any], *, identity_id: str | None,
    explicit_signals: Sequence[ExplicitReadingSignal] | None,
) -> list[int]:
    """Keep all unselected books neutral; never join on title/ISBN/provider.

    Invalid or conflicting explicit advice is rejected as a whole. Rejected
    books still remain in the presence/exclusion projection; weighting only
    changes descriptive query and ranking inputs.
    """
    if explicit_signals is None:
        return [1] * len(books)
    if type(explicit_signals) not in (tuple, list) or len(explicit_signals) > 2048:
        raise ValueError("invalid_explicit_reading_signal_scope")
    if not explicit_signals:
        return [1] * len(books)
    if (type(identity_id) is not str or not 0 < len(identity_id) <= 160
            or not identity_id.isprintable()):
        raise ValueError("invalid_explicit_reading_signal_scope")
    by_key: dict[str, int] = {}
    for signal in explicit_signals:
        if (type(signal) is not ExplicitReadingSignal
                or signal.identity_id != identity_id
                or type(signal.library_key) is not str
                or not 0 < len(signal.library_key) <= 256
                or not signal.library_key.isprintable()
                or signal.preference not in ("liked", "not_interested")
                or signal.provenance != "user_explicit"):
            raise ValueError("invalid_explicit_reading_signal")
        if signal.library_key in by_key:
            raise ValueError("conflicting_explicit_reading_signal")
        by_key[signal.library_key] = (
            2 if signal.preference == "liked" else 0
        )
    weights: list[int] = []
    matched_keys: set[str] = set()
    for book in books:
        key = get_field(book, "key")
        owner = get_field(book, "identity_id")
        if type(key) is str and owner == identity_id and key in by_key:
            # One explicit preference targets one exact Core library row.
            # Two rows with the same key are ambiguous, even if their title
            # and ISBN agree: applying a weight to both doubles its effect.
            if key in matched_keys:
                raise ValueError("ambiguous_explicit_reading_signal_target")
            matched_keys.add(key)
            weights.append(by_key[key])
        else:
            weights.append(1)
    return weights


def _attested_local_documentary_weights(
    books: Sequence[Any], *, identity_id: str,
) -> list[int]:
    """Explicit documentary scope, not a reading preference or a right.

    Core's library projection already proves physical owner containment.
    Recheck the bounded, exact Placement+Artifact coordinates that projection
    exposes. A remote entitlement, unbound legacy path or a foreign owner
    contributes no descriptive query terms, but remains in *presence*
    exclusions. Never inspect an arbitrary filesystem path or provider.
    """
    if (type(identity_id) is not str or not 0 < len(identity_id) <= 160
            or not identity_id.isprintable() or identity_id != identity_id.strip()):
        raise ValueError("invalid_documentary_source_scope")
    weights = []
    for book in books:
        if type(book) is not dict:
            weights.append(0)
            continue
        placements = book.get("placements")
        artifact = book.get("artifact_id")
        placement_id = book.get("placement_id")
        if (book.get("identity_id") != identity_id
                or book.get("state") != "local"
                or book.get("local") is not True
                or type(artifact) is not str or not artifact
                or not artifact.isprintable() or len(artifact) > 256
                or type(placements) not in (list, tuple)
                or not 0 < len(placements) <= 256):
            weights.append(0)
            continue
        verified = [
            row["placement_id"] for row in placements
            if type(row) is dict
            and row.get("identity_id") == identity_id
            and row.get("state") == "present"
            and type(row.get("placement_id")) is str
            and 0 < len(row["placement_id"]) <= 256
            and row["placement_id"].isprintable()
        ]
        # A row with an explicitly specified placement must match a physical
        # placement in the same profile; ambiguous duplicates are denied.
        if (type(placement_id) is str and placement_id
                and (placement_id not in verified or
                     verified.count(placement_id) != 1)):
            weights.append(0)
            continue
        weights.append(int(len(verified) == len(set(verified)) and bool(verified)))
    return weights


@dataclass(frozen=True)
class ProfileVector:
    authors: Counter[str]
    author_book_counts: Counter[str]
    subjects: Counter[str]
    series: Counter[str]
    title_terms: Counter[str]
    description_terms: Counter[str]
    lexical_terms: Counter[str]
    author_labels: dict[str, str]
    series_labels: dict[str, str]
    max_author_count: int
    max_subject_count: int
    max_series_count: int
    max_lexical_count: int
    identifiers: frozenset[str]
    existing_pairs: frozenset[str]
    total_books: int


def _query_label_order(value: str) -> tuple[bool, str, str]:
    # Prefer an observed non-all-caps label, then a deterministic spelling.
    # Do not synthesize labels or let a duplicate metadata projection
    # override the first occurrence of that fact within the same book.
    return (value.isupper(), value.casefold(), value)


def _public_documentary_values(book: Any, identity_id: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Consume only the closed Core library facet, never candidate metadata."""
    if type(book) is not dict or book.get("identity_id") != identity_id:
        return (), ()
    if book.get("state") != "local" or book.get("local") is not True:
        return (), ()
    artifact, placement = book.get("artifact_id"), book.get("placement_id")
    if any(type(value) is not str or not 0 < len(value) <= 256
           or not value.isprintable() for value in (artifact, placement)):
        return (), ()
    placements = book.get("placements")
    if type(placements) not in (tuple, list) or not 0 < len(placements) <= 256:
        return (), ()
    matches = [row for row in placements if type(row) is dict
               and row.get("placement_id") == placement]
    if (len(matches) != 1 or matches[0].get("identity_id") != identity_id
            or matches[0].get("state") != "present"):
        return (), ()
    facts = book.get("public_documentary")
    if type(facts) is not dict or not facts or not facts.keys() <= {"subjects", "series"}:
        return (), ()
    for values in facts.values():
        if (type(values) is not tuple or not 0 < len(values) <= 32
                or any(type(value) is not str or not 0 < len(value) <= 8192
                       or not value.isprintable() or value != value.strip()
                       for value in values)
                or sum(len(value.encode("utf-8")) for value in values) > 32768):
            return (), ()
    return facts.get("subjects", ()), facts.get("series", ())


def build_profile(
    books: Sequence[Any], *,
    identity_id: str | None = None,
    explicit_signals: Sequence[ExplicitReadingSignal] | None = None,
    documentary_source_policy: str = "neutral",
    include_public_documentary: bool = False,
) -> ProfileVector:
    if type(include_public_documentary) is not bool:
        raise ValueError("invalid_public_documentary_mode")
    if include_public_documentary and (
        type(identity_id) is not str or not 0 < len(identity_id) <= 256
        or identity_id != identity_id.strip() or not identity_id.isprintable()
    ):
        raise ValueError("invalid_public_documentary_scope")
    if type(documentary_source_policy) is not str or documentary_source_policy not in (
        "neutral", "attested_local",
    ):
        raise ValueError("invalid_documentary_source_policy")
    weights = _profile_feedback_weights(
        books, identity_id=identity_id, explicit_signals=explicit_signals,
    )
    if documentary_source_policy == "attested_local":
        # This is a separately selected documentary *source* filter, not a
        # deduction that buying/borrowing/owning is equivalent to liking.
        # Explicitly saved "liked" overrides the filter; "not_interested"
        # still suppresses it. No feedback means use the source presence bit.
        local_weights = _attested_local_documentary_weights(
            books, identity_id=identity_id,
        )
        weights = [
            local_weight if feedback == 1 else feedback
            for local_weight, feedback in zip(local_weights, weights)
        ]
    authors: Counter[str] = Counter()
    author_book_counts: Counter[str] = Counter()
    subjects: Counter[str] = Counter()
    series: Counter[str] = Counter()
    title_terms: Counter[str] = Counter()
    description_terms: Counter[str] = Counter()
    lexical_terms: Counter[str] = Counter()
    author_labels: dict[str, str] = {}
    series_labels: dict[str, str] = {}
    identifiers: set[str] = set()
    existing_pairs: set[str] = set()

    for book, signal_weight in zip(books, weights):
        book_authors = {normalize(author): author for author in author_values(book)}
        if signal_weight:
            authors.update({key: signal_weight for key in book_authors})
            # Public rationale counts books, never the amplified preference
            # weights (one liked book must not appear as two owned books).
            author_book_counts.update(book_authors.keys())
        for key, author in book_authors.items():
            previous = author_labels.get(key)
            if previous is None or _query_label_order(author) < _query_label_order(previous):
                author_labels[key] = author
        # The same descriptive fact may be projected at the top level, in
        # catalogue metadata and in EPUB metadata. Count books, not copies
        # of a fact. A title/description overlap is one lexical signal too.
        public_subjects, public_series = (
            _public_documentary_values(book, identity_id)
            if include_public_documentary else ((), ())
        )
        book_subjects = {
            token for subject in (*subject_values(book), *public_subjects)
            for token in tokens(subject)
        }
        if signal_weight:
            subjects.update({token: signal_weight for token in sorted(book_subjects)})
        book_series: set[str] = set()
        native_series = series_values(book)
        # A distinct public series must not replace a native declaration.
        # The public facet supplies a series only when the native row is silent.
        series_labels_for_book = native_series if any(map(normalize, native_series)) else public_series
        for value in series_labels_for_book:
            key = normalize(value)
            if key and key not in book_series:
                # The first projection of a fact in one book keeps its
                # established precedence (top-level before metadata/EPUB).
                # Between books, choose a stable observed spelling.
                book_series.add(key)
                previous = series_labels.get(key)
                if previous is None or _query_label_order(value) < _query_label_order(previous):
                    series_labels[key] = value
        if signal_weight:
            series.update({key: signal_weight for key in sorted(book_series)})
        book_title = get_field(book, "title", "")
        title_tokens = tokens(book_title)
        description_tokens = tokens(
            get_field(book, "description", "") or metadata(book).get("description")
        )
        if signal_weight:
            title_terms.update({key: signal_weight for key in sorted(title_tokens)})
            description_terms.update({key: signal_weight for key in sorted(description_tokens)})
            lexical_terms.update({
                key: signal_weight for key in sorted(title_tokens | description_tokens)
            })
        identifiers.update(identifier_values(book))
        title = normalize(book_title)
        auth = "/".join(sorted(book_authors))
        if title and auth:
            existing_pairs.add(f"{title}|{auth}")

    return ProfileVector(
        authors=authors,
        author_book_counts=author_book_counts,
        subjects=subjects,
        series=series,
        title_terms=title_terms,
        description_terms=description_terms,
        lexical_terms=lexical_terms,
        author_labels=author_labels,
        series_labels=series_labels,
        max_author_count=max(authors.values(), default=1),
        max_subject_count=max(subjects.values(), default=1),
        max_series_count=max(series.values(), default=1),
        max_lexical_count=max(lexical_terms.values(), default=1),
        identifiers=frozenset(identifiers),
        existing_pairs=frozenset(existing_pairs),
        total_books=len(books),
    )


def is_already_present(profile: ProfileVector, item: Any) -> bool:
    ids = identifier_values(item)
    if ids:
        # Explicit identifiers are authoritative for edition-level ownership.
        # If the candidate carries identifiers and none match the library,
        # do not collapse a different edition merely because title/author match.
        return bool(profile.identifiers.intersection(ids))
    if _source_scope(item)[1]:
        # Partial or malformed source coordinates are not proof of ownership:
        # never fall back to a homonymous title/author for a scoped notice.
        return False
    title = normalize(get_field(item, "title", ""))
    auth = "/".join(sorted(normalize(a) for a in author_values(item) if normalize(a)))
    return bool(title and auth and f"{title}|{auth}" in profile.existing_pairs)


def _weighted_exact(
    counter: Counter[str],
    values: Iterable[str],
    cap: float,
    *,
    max_count: int | None = None,
) -> tuple[float, list[str]]:
    if not counter:
        return 0.0, []
    max_count = max(1, int(max_count if max_count is not None else max(counter.values(), default=1)))
    raw = 0.0
    matched: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = normalize(value)
        if key in counter and key not in seen:
            seen.add(key)
            matched.append(value)
            raw += 0.65 + 0.35 * counter[key] / max_count
    return min(cap, cap * (1.0 - math.exp(-raw))), matched


def _weighted_tokens(
    counter: Counter[str],
    values: set[str],
    cap: float,
    *,
    max_count: int | None = None,
) -> tuple[float, list[str]]:
    if not counter or not values:
        return 0.0, []
    common = sorted(values.intersection(counter.keys()), key=lambda x: (-counter[x], x))
    if not common:
        return 0.0, []
    max_count = max(1, int(max_count if max_count is not None else max(counter.values(), default=1)))
    strength = sum(0.5 + 0.5 * counter[x] / max_count for x in common[:8])
    return min(cap, cap * (1.0 - math.exp(-strength / 2.0))), common


def content_score(profile: ProfileVector, item: Any) -> tuple[float, tuple[str, ...]]:
    if profile.total_books <= 0 or is_already_present(profile, item):
        return 0.0, ()
    return _content_score_prevalidated(profile, item)


def _content_score_prevalidated(
    profile: ProfileVector,
    item: Any,
) -> tuple[float, tuple[str, ...]]:
    """Score an item after the caller has already excluded library presence."""
    if profile.total_books <= 0:
        return 0.0, ()
    score = 0.0
    reasons: list[str] = []

    author_score, authors = _weighted_exact(
        profile.authors,
        author_values(item),
        42.0,
        max_count=profile.max_author_count,
    )
    score += author_score
    if authors:
        count = max(profile.author_book_counts[normalize(a)] for a in authors)
        reasons.append(f"auteur déjà présent ({count} livre{'s' if count > 1 else ''})")

    subject_tokens: set[str] = set()
    for value in subject_values(item):
        subject_tokens.update(tokens(value))
    subject_score, subjects = _weighted_tokens(
        profile.subjects,
        subject_tokens,
        27.0,
        max_count=profile.max_subject_count,
    )
    score += subject_score
    if subjects:
        reasons.append("thèmes proches : " + ", ".join(subjects[:3]))

    series_score, series = _weighted_exact(
        profile.series,
        series_values(item),
        16.0,
        max_count=profile.max_series_count,
    )
    score += series_score
    if series:
        reasons.append("série / collection proche")

    candidate_text = tokens(get_field(item, "title", ""))
    candidate_text.update(tokens(get_field(item, "description", "") or metadata(item).get("description")))
    lexical_score, lexical = _weighted_tokens(
        profile.lexical_terms,
        candidate_text,
        10.0,
        max_count=profile.max_lexical_count,
    )
    score += lexical_score
    if lexical and len(reasons) < 3:
        reasons.append("vocabulaire proche : " + ", ".join(lexical[:3]))

    # Small quality tiebreaker only: it cannot create a recommendation alone.
    if reasons:
        completeness = sum(bool(_text(get_field(item, name, ""))) for name in ("author", "description", "published_at", "format"))
        score += min(5.0, completeness * 1.25)
    return min(100.0, score), tuple(reasons[:3])


def build_queries(
    books: Sequence[Any],
    max_queries: int = 8,
    *,
    profile: ProfileVector | None = None,
) -> tuple[str, ...]:
    profile = profile if profile is not None else build_profile(books)

    def strongest(counter: Counter[str], limit: int) -> list[tuple[str, int]]:
        # Stable admission when equally weighted facts arrive in a different
        # order (same corpus, same budget). A reordered projection must not
        # churn the set of catalogue queries or its cache keys.
        return sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]

    queries: list[str] = []
    for key, _ in strongest(profile.authors, 4):
        if key in profile.author_labels:
            queries.append(profile.author_labels[key])
    for key, _ in strongest(profile.series, 2):
        if key in profile.series_labels:
            queries.append(profile.series_labels[key])
    queries.extend(term for term, _ in strongest(profile.subjects, 4))
    if len(queries) < 3:
        terms = [term for term, _ in strongest(profile.title_terms, 5)]
        if terms:
            queries.append(" ".join(terms[:3]))

    seen: set[str] = set()
    out: list[str] = []
    for query in queries:
        key = normalize(query)
        if key and key not in seen:
            seen.add(key)
            out.append(query)
        if len(out) >= max(1, int(max_queries)):
            break
    return tuple(out)


@dataclass(frozen=True)
class CatalogNoticeVariant:
    """One original catalogue row, not an authorization to act on it.

    In particular, missing provider/credential/record coordinates must never
    be reconstructed from a title, ISBN, friendly URL or merged source label.
    """

    item: Any = field(repr=False, compare=False)
    source_provider: str
    source_credential: str
    record_id: str
    docbase: str
    source_collection: str
    isbn: str

    @property
    def has_source_coordinates(self) -> bool:
        """Presence only; identity binding and provider capabilities still need verification."""
        return bool(self.source_provider and self.source_credential and self.record_id)


def _remember_notice(
    variants: dict[tuple[str, ...], CatalogNoticeVariant], item: Any,
    *, exact_group: bool = False,
) -> None:
    """Keep distinct credential-bound catalogue records in first-seen order.

    Unresolved rows are deliberately only coalesced by *object identity*, not
    title/ISBN or provider name: absent credentials cannot prove equivalence.
    """
    identifiers = identifier_values(item)
    isbn = next((raw[5:] for raw in sorted(identifiers) if raw.startswith("isbn:")), "")
    notice = CatalogNoticeVariant(
        item=item,
        source_provider=_text(get_field(item, "source_provider", "")),
        source_credential=_text(get_field(item, "source_credential", "")),
        record_id=_text(get_field(item, "record_id", "")),
        docbase=_text(get_field(item, "docbase", "")),
        source_collection=_text(get_field(item, "source_collection", "")),
        isbn=isbn,
    )
    if exact_group:
        # Keep each original attested occurrence. Actions still deduplicate
        # exact source coordinates; paint must validate every retained member.
        key = ("attested-original", str(id(item)))
    elif notice.has_source_coordinates:
        key = (
            "exact",
            notice.source_provider,
            notice.source_credential,
            notice.record_id,
            notice.docbase,
            notice.source_collection,
            notice.isbn,
        )
    else:
        key = ("unresolved", str(id(item)))
    variants.setdefault(key, notice)


@dataclass(frozen=True)
class RankedCandidate:
    item: Any
    score: int
    reasons: tuple[str, ...]
    sources: tuple[str, ...]
    query_hits: int = 0
    notices: tuple[CatalogNoticeVariant, ...] = field(default=(), repr=False)
    # Ephemeral display/ranking identity, never an ownership or action key.
    group_key: str = field(default="", repr=False)


def _rrf_scores(batches: Sequence[Sequence[Any]], k: int = 60, *, group_key=None) -> tuple[dict[str, float], dict[str, int]]:
    raw: defaultdict[str, float] = defaultdict(float)
    hits: defaultdict[str, int] = defaultdict(int)
    for batch in batches:
        seen: set[str] = set()
        group_duplicates = 0
        for rank, item in enumerate(batch, 1):
            group = group_key(item) if group_key is not None else None
            key = group or candidate_key(item)
            if key in seen:
                # A second attested occurrence is not another position or hit.
                group_duplicates += int(group is not None)
                continue
            seen.add(key)
            raw[key] += 1.0 / (k + rank - group_duplicates)
            hits[key] += 1
    if not raw:
        return {}, {}
    maximum = max(raw.values()) or 1.0
    return {key: value / maximum * 100.0 for key, value in raw.items()}, dict(hits)


def _candidate_features(item: Any) -> tuple[set[str], set[str], set[str], set[str]]:
    authors = {normalize(x) for x in author_values(item) if normalize(x)}
    subjects: set[str] = set()
    for value in subject_values(item):
        subjects.update(tokens(value))
    title = tokens(get_field(item, "title", ""))
    series = {normalize(x) for x in series_values(item) if normalize(x)}
    return authors, subjects, title, series


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def candidate_similarity(left: Any, right: Any) -> float:
    la, ls, lt, lser = _candidate_features(left)
    ra, rs, rt, rser = _candidate_features(right)
    return min(1.0, 0.45 * _jaccard(la, ra) + 0.25 * _jaccard(ls, rs) + 0.20 * _jaccard(lt, rt) + 0.10 * _jaccard(lser, rser))


def _mmr(order: Sequence[RankedCandidate], exploration: int, limit: int) -> list[RankedCandidate]:
    if exploration <= 0 or len(order) <= 2:
        return list(order[:limit])
    remaining = list(order)
    selected: list[RankedCandidate] = []
    penalty = min(0.60, max(0.0, exploration / 100.0 * 0.60))
    while remaining and len(selected) < limit:
        if not selected:
            selected.append(remaining.pop(0))
            continue
        best_i = 0
        best_value = -1e9
        for index, candidate in enumerate(remaining):
            similarity = max(candidate_similarity(candidate.item, chosen.item) for chosen in selected)
            value = candidate.score / 100.0 - penalty * similarity
            if value > best_value:
                best_value = value
                best_i = index
        selected.append(remaining.pop(best_i))
    return selected


def rank_candidates(
    books: Sequence[Any],
    batches: Sequence[Sequence[Any]],
    *,
    limit: int = 120,
    exploration: int = 25,
    exclude_owned: bool = True,
) -> list[RankedCandidate]:
    profile = build_profile(books)
    rrf, query_hits = _rrf_scores(batches)
    merged: dict[str, tuple[Any, tuple[str, ...]]] = {}
    sources_by_key: defaultdict[str, list[str]] = defaultdict(list)
    notices_by_key: defaultdict[str, dict[tuple[str, ...], CatalogNoticeVariant]] = defaultdict(dict)

    for batch in batches:
        for item in batch:
            key = candidate_key(item)
            if exclude_owned and is_already_present(profile, item):
                continue
            _remember_notice(notices_by_key[key], item)
            source = _text(get_field(item, "source_provider", ""))
            if source and source not in sources_by_key[key]:
                sources_by_key[key].append(source)
            scorer = content_score if exclude_owned else _content_score_prevalidated
            cscore, reasons = scorer(profile, item)
            previous = merged.get(key)
            if previous is None or cscore > scorer(profile, previous[0])[0]:
                merged[key] = (item, reasons)

    ranked: list[RankedCandidate] = []
    scorer = content_score if exclude_owned else _content_score_prevalidated
    for key, (item, reasons) in merged.items():
        cscore, current_reasons = scorer(profile, item)
        rscore = rrf.get(key, 0.0)
        hits = query_hits.get(key, 0)
        # RRF can rescue sparse catalogue metadata, but not arbitrary zero-signal rows.
        if cscore <= 0.0 and hits < 2:
            continue
        final = 0.72 * cscore + 0.28 * rscore
        reason_list = list(current_reasons or reasons)
        if hits >= 2 and len(reason_list) < 3:
            reason_list.append(f"retrouvé par {hits} signaux du profil")
        if not reason_list:
            reason_list.append("plusieurs signaux concordants")
        ranked.append(RankedCandidate(
            item=item,
            score=max(1, min(100, int(round(final)))),
            reasons=tuple(reason_list[:3]),
            sources=tuple(sources_by_key.get(key, ())),
            query_hits=hits,
            notices=tuple(notices_by_key[key].values()),
        ))

    ranked.sort(key=lambda row: (-row.score, normalize(get_field(row.item, "title", "")), normalize(get_field(row.item, "author", ""))))
    return _mmr(ranked, exploration=max(0, min(100, int(exploration))), limit=max(1, int(limit)))
