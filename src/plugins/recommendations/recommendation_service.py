from __future__ import annotations

from dataclasses import dataclass
import heapq
import logging
from threading import Event, Lock
import time
from typing import Any, Callable

from recommendation_engine import (
    CatalogNoticeVariant,
    ExplicitReadingSignal,
    RankedCandidate,
    _remember_notice,
    build_profile,
    build_queries,
    candidate_key,
    get_field,
    is_already_present,
    normalize,
)
from recommendation_engine_fast import rank_candidates_prepared, score_candidate_cached


_LOG = logging.getLogger("cifereca.plugin.recommendations")


@dataclass(frozen=True)
class LibrarySnapshotLoad:
    books: tuple[Any, ...]
    elapsed_ms: float
    cached: bool


class LibrarySnapshotCache:
    """Session cache for persisted library projections, keyed by identity."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._generation = 0
        self._identity_generations: dict[str, int] = {}
        self._books: dict[str, tuple[Any, ...]] = {}
        self._inflight: dict[tuple[str, int, int], Event] = {}

    def invalidate(self, identity_id: str | None = None) -> None:
        with self._lock:
            if identity_id is None:
                self._generation += 1
                self._books.clear()
                return
            identity_key = str(identity_id or "")
            self._identity_generations[identity_key] = (
                self._identity_generations.get(identity_key, 0) + 1
            )
            self._books.pop(identity_key, None)

    def load(self, metadata_broker: Any, identity_id: str) -> LibrarySnapshotLoad:
        identity_key = str(identity_id or "")
        while True:
            with self._lock:
                if identity_key in self._books:
                    books = self._books[identity_key]
                    _LOG.info(
                        "TRACE recommendations library-snapshot books=%s snapshot_ms=%.3f cached=true",
                        len(books),
                        0.0,
                    )
                    return LibrarySnapshotLoad(books, 0.0, True)

                generation = self._generation
                identity_generation = self._identity_generations.get(identity_key, 0)
                inflight_key = (identity_key, generation, identity_generation)
                waiter = self._inflight.get(inflight_key)
                leader = waiter is None
                if leader:
                    waiter = Event()
                    self._inflight[inflight_key] = waiter

            if not leader:
                waiter.wait()
                continue

            started = time.perf_counter()
            try:
                books = tuple(
                    metadata_broker.library_entries(
                        identity_id=identity_id,
                        scan=False,
                    )
                    or ()
                )
            except Exception:
                with self._lock:
                    current = self._inflight.get(inflight_key)
                    if current is waiter:
                        self._inflight.pop(inflight_key, None)
                        waiter.set()
                raise
            elapsed_ms = (time.perf_counter() - started) * 1000.0

            with self._lock:
                fresh = (
                    generation == self._generation
                    and identity_generation
                    == self._identity_generations.get(identity_key, 0)
                )
                if fresh:
                    self._books[identity_key] = books
                current = self._inflight.get(inflight_key)
                if current is waiter:
                    self._inflight.pop(inflight_key, None)
                    waiter.set()

            if not fresh:
                _LOG.info(
                    "TRACE recommendations library-snapshot books=%s snapshot_ms=%.3f cached=false stale=true",
                    len(books),
                    elapsed_ms,
                )
                continue

            _LOG.info(
                "TRACE recommendations library-snapshot books=%s snapshot_ms=%.3f cached=false",
                len(books),
                elapsed_ms,
            )
            return LibrarySnapshotLoad(books, elapsed_ms, False)


@dataclass(frozen=True)
class CatalogueSearchObservation:
    """Closed per-provider evidence from Core progressive batches, not rights.

    Zero batches means no observed response, not a confirmed empty catalogue.
    The counters are diagnostics only: no raw search or provider error string.
    """
    provider_id: str
    batches: int = 0
    results_seen: int = 0
    failures: int = 0
    partial_batches: int = 0
    stale_batches: int = 0


@dataclass(frozen=True)
class RecommendationResult:
    books_count: int
    queries: tuple[str, ...]
    ranked: tuple[RankedCandidate, ...]
    providers: tuple[tuple[str, str], ...]
    warnings: tuple[str, ...] = ()
    cache_batches: int = 0
    network_batches: int = 0
    cache_unknown_calls: int = 0
    cancelled: bool = False
    profile_books: tuple[Any, ...] = ()
    catalogue_observations: tuple[CatalogueSearchObservation, ...] = ()


@dataclass(frozen=True)
class RecommendationPartial:
    ranked: tuple[RankedCandidate, ...]
    query_index: int
    query_total: int
    provider_done: int
    provider_total: int
    results_seen: int
    cache_batches: int
    network_batches: int
    providers: tuple[tuple[str, str], ...] = ()


def _merge_provider_rows(grouped: dict[str, list[Any]], providers: tuple[tuple[str, str], ...]) -> list[Any]:
    order = [str(pid) for pid, _label in providers if str(pid) in grouped]
    order.extend(sorted(pid for pid in grouped if pid not in order))
    maximum = max((len(grouped[pid]) for pid in order), default=0)
    return [grouped[pid][rank] for rank in range(maximum) for pid in order if rank < len(grouped[pid])]


def _cancelled(control: Any) -> bool:
    if control is None:
        return False
    try:
        fn = getattr(control, "cancelled", None)
        return bool(fn()) if callable(fn) else False
    except Exception:
        return True


def _provisional_head(
    provisional: dict[
        str, tuple[Any, float, tuple[str, ...], list[str], dict[tuple[str, ...], CatalogNoticeVariant]]
    ],
    limit: int,
) -> list[RankedCandidate]:
    """Return only the useful provisional head without sorting the full candidate set."""
    maximum = max(1, int(limit))
    rows = (
        RankedCandidate(
            item=item,
            score=max(1, min(100, int(round(score)))),
            reasons=reasons,
            sources=tuple(sources),
            query_hits=0,
            notices=tuple(notices.values()),
            group_key=key if key.startswith("c-group:") else "",
        )
        for key, (item, score, reasons, sources, notices) in provisional.items()
        if score > 0.0
    )
    return heapq.nsmallest(
        maximum,
        rows,
        key=lambda row: (
            -row.score,
            normalize(get_field(row.item, "title", "")),
            normalize(get_field(row.item, "author", "")),
        ),
    )


def compute_recommendations(
    metadata_broker: Any,
    catalog_broker: Any,
    identity_id: str,
    *,
    scope: str = "digital",
    max_queries: int = 8,
    per_query: int = 50,
    max_results: int = 120,
    exploration: int = 25,
    exclude_owned: bool = True,
    explicit_signals: tuple[ExplicitReadingSignal, ...] | None = None,
    use_saved_explicit_preferences: bool = False,
    documentary_source_policy: str = "neutral",
    use_public_documentary: bool = False,
    snapshot_cache: LibrarySnapshotCache | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    partial: Callable[[RecommendationPartial], None] | None = None,
    control: Any = None,
) -> RecommendationResult:
    total_started = time.perf_counter()

    # Direct Core clients can supply the unbound public broker. The UI
    # normally binds it already, before enqueue.
    bind_catalog = getattr(type(catalog_broker), "for_identity", None)
    if callable(bind_catalog):
        catalog_broker = bind_catalog(catalog_broker, identity_id)

    # A declared additive port is optional on old Core and test hosts.
    # Do not keep its C evidence in the identity-only historical cache:
    # unchanged book counts do not certify its freshness.
    if type(use_public_documentary) is not bool:
        raise ValueError("invalid_public_documentary_mode")
    documentary_reader = (
        getattr(type(metadata_broker), "library_documentary_entries", None)
        if use_public_documentary else None
    )
    documentary_loaded = callable(documentary_reader)
    if documentary_loaded:
        snapshot_started = time.perf_counter()
        books = list(documentary_reader(metadata_broker, identity_id=identity_id) or ())
        snapshot_ms = (time.perf_counter() - snapshot_started) * 1000.0
        snapshot_cached = False
        _LOG.info(
            "TRACE recommendations library-snapshot books=%s snapshot_ms=%.3f cached=false documentary=true",
            len(books), snapshot_ms,
        )
    # Persisted projection only: never trigger a filesystem scan here.
    elif snapshot_cache is None:
        snapshot_started = time.perf_counter()
        books = list(
            metadata_broker.library_entries(identity_id=identity_id, scan=False) or []
        )
        snapshot_ms = (time.perf_counter() - snapshot_started) * 1000.0
        snapshot_cached = False
    else:
        snapshot = snapshot_cache.load(metadata_broker, identity_id)
        books = list(snapshot.books)
        snapshot_ms = snapshot.elapsed_ms
        snapshot_cached = snapshot.cached

    # Opt-in only. Legacy and GUI callers do not read or apply persisted
    # preferences unless they explicitly enable this mode. The Core broker
    # rejects foreign/previous identities; invalid sources fail closed.
    saved_revision: int | None = None
    saved_reader = None
    if type(use_saved_explicit_preferences) is not bool:
        raise ValueError("reading_preference_mode_invalid")
    if use_saved_explicit_preferences:
        if explicit_signals is not None:
            raise ValueError("reading_preference_modes_conflict")
        saved_reader = getattr(metadata_broker, "reading_preference_snapshot", None)
        if not callable(saved_reader):
            raise ValueError("reading_preference_broker_unavailable")
        saved = saved_reader(identity_id=identity_id)
        saved_revision = getattr(saved, "revision", None)
        values = getattr(saved, "preferences", None)
        if (type(saved_revision) is not int or not 0 <= saved_revision < 2**63
                or type(values) is not tuple or len(values) > 256):
            raise ValueError("reading_preference_snapshot_invalid")
        prepared = []
        for row in values:
            if (type(row) is not tuple or len(row) != 2
                    or type(row[0]) is not str or not 0 < len(row[0]) <= 256
                    or not row[0].isprintable()
                    or type(row[1]) is not str
                    or row[1] not in ("liked", "not_interested")):
                raise ValueError("reading_preference_snapshot_invalid")
            prepared.append(ExplicitReadingSignal(identity_id, row[0], row[1]))
        explicit_signals = tuple(prepared)

    def saved_epoch_changed() -> bool:
        if saved_reader is None:
            return False
        try:
            current = saved_reader(identity_id=identity_id)
            return (type(getattr(current, "revision", None)) is not int
                    or current.revision != saved_revision)
        except Exception:
            return True

    def cancelled_or_revoked() -> bool:
        return _cancelled(control) or saved_epoch_changed()

    profile_started = time.perf_counter()
    # Trusted Core explicit feedback is optional: no implicit extraction from
    # purchases, loans, EPUB data or catalogue provenance.
    # Preserve the original call contract for the default path (including
    # instrumentation that wraps build_profile(books) with one positional arg).
    if (type(documentary_source_policy) is not str
            or documentary_source_policy not in ("neutral", "attested_local")):
        raise ValueError("invalid_documentary_source_policy")
    if documentary_loaded:
        profile = build_profile(
            books, identity_id=identity_id, explicit_signals=explicit_signals,
            documentary_source_policy=documentary_source_policy,
            include_public_documentary=True,
        )
    elif documentary_source_policy == "attested_local":
        profile = build_profile(
            books, identity_id=identity_id, explicit_signals=explicit_signals,
            documentary_source_policy="attested_local",
        )
    else:
        # Unchanged historical baseline, including its public mockable call
        # contract and optional explicit-feedback arguments.
        profile = (build_profile(books) if explicit_signals is None
                   else build_profile(
                       books, identity_id=identity_id,
                       explicit_signals=explicit_signals,
                   ))
    queries = build_queries(books, max_queries=max_queries, profile=profile)
    profile_ms = (time.perf_counter() - profile_started) * 1000.0

    providers_started = time.perf_counter()
    providers = tuple(catalog_broker.searchable_providers() or ())
    providers_ms = (time.perf_counter() - providers_started) * 1000.0

    # Count broker dispatches, not HTTP requests. A non-cache batch is
    # not proof of a transport call (offline fallback/error are possible).
    broker_search_calls = known_notice_calls = 0
    cache_batches = network_batches = cache_unknown_calls = 0

    def trace_performance(*, catalog_ms: float = 0.0, rank_ms: float = 0.0, cancelled: bool = False) -> None:
        _LOG.info(
            "TRACE recommendations performance books=%s queries=%s providers=%s "
            "snapshot_ms=%.3f snapshot_cached=%s profile_ms=%.3f providers_ms=%.3f "
            "catalog_ms=%.3f rank_ms=%.3f total_ms=%.3f cancelled=%s "
            "snapshot_policy=%s",
            len(books),
            len(queries),
            len(providers),
            snapshot_ms,
            str(bool(snapshot_cached)).lower(),
            profile_ms,
            providers_ms,
            catalog_ms,
            rank_ms,
            (time.perf_counter() - total_started) * 1000.0,
            str(bool(cancelled)).lower(),
            "documentary_fresh" if documentary_loaded else (
                "legacy_cache" if snapshot_cache is not None else "legacy_direct"
            ),
        )
        _LOG.info(
            "TRACE recommendations catalogue-dispatch broker_search_calls=%s "
            "known_notice_calls=%s cached_batches=%s noncached_batches=%s "
            "legacy_observed_calls=%s",
            broker_search_calls, known_notice_calls, cache_batches,
            network_batches, cache_unknown_calls,
        )

    known_reader = getattr(catalog_broker, "known_public_notices", None)
    if not books or not queries or (not providers and not callable(known_reader)):
        # The saved preference revision can change during provider discovery,
        # including when no provider is returned. Never mark that run fresh.
        revoked = cancelled_or_revoked()
        trace_performance(cancelled=revoked)
        return RecommendationResult(
            len(books), queries, (), providers,
            cancelled=revoked, profile_books=tuple(books),
        )

    batches: list[list[Any]] = []
    warnings: list[str] = []
    results_seen = 0
    provider_total = max(1, len(providers))
    total_units = max(1, len(queries) * provider_total)
    progressive = getattr(catalog_broker, "search_progressive", None)
    # Do not equate a provider in the discovery inventory with an observed
    # response, or an observed result with a candidate kept by ranking.
    observed: dict[str, list[int]] = {}
    if callable(progressive):
        for provider_id, _label in providers[:128]:
            if type(provider_id) is str and provider_id:
                observed.setdefault(provider_id, [0, 0, 0, 0, 0])

    def observations_snapshot() -> tuple[CatalogueSearchObservation, ...]:
        return tuple(
            CatalogueSearchObservation(provider_id, *values)
            for provider_id, values in observed.items()
        )

    was_cancelled = False

    if progress:
        progress(
            0,
            total_units,
            f"Profil prêt · {len(books)} livres · {len(queries)} signaux · catalogues 0/{provider_total}",
        )

    # Provisional ranking is intentionally lightweight: content score once per
    # candidate, no RRF/MMR. Full ranking runs once after all catalog queries.
    provisional: dict[
        str, tuple[Any, float, tuple[str, ...], list[str], dict[tuple[str, ...], CatalogNoticeVariant]]
    ] = {}
    score_cache: dict[tuple[Any, ...], tuple[float, tuple[str, ...]]] = {}
    # A read-only C projection has no credential. Preserve its original
    # object across repeated signals within this ranking run; otherwise
    # the unresolved-variant policy correctly treats each new object as
    # another occurrence and rejects the sole-edition cover.
    local_candidates: dict[tuple[str, ...], Any] = {}
    read_group = getattr(type(catalog_broker), "public_c_ranking_group_key", None)
    group_keys: dict[int, tuple[Any, str | None]] = {}

    def group_key(item):
        if not callable(read_group):
            return None
        original = group_keys.get(id(item))
        if original is not None:
            return original[1]
        try:
            opaque = read_group(catalog_broker, item)
        except Exception:
            opaque = None
        key = ("c-group:" + opaque
               if type(opaque) is str and 0 < len(opaque) <= 256
               and opaque.isprintable() else None)
        # Keep original alive; object id cannot be reused in this computation.
        group_keys[id(item)] = (item, key)
        return key

    def ingest_provisional(rows: list[Any]) -> None:
        for item in rows:
            if exclude_owned and is_already_present(profile, item):
                continue
            group = group_key(item)
            key = group or candidate_key(item)
            score, reasons = score_candidate_cached(
                profile, item, score_cache, known_absent=True
            )
            source = str(get_field(item, "source_provider", "") or "")
            previous = provisional.get(key)
            if previous is None:
                notices: dict[tuple[str, ...], CatalogNoticeVariant] = {}
                _remember_notice(notices, item, exact_group=group is not None)
                provisional[key] = (item, score, reasons, [source] if source else [], notices)
                continue
            prev_item, prev_score, prev_reasons, sources, notices = previous
            _remember_notice(notices, item, exact_group=group is not None)
            if source and source not in sources:
                sources.append(source)
            provisional[key] = (
                (item, score, reasons, sources, notices)
                if score > prev_score
                else (prev_item, prev_score, prev_reasons, sources, notices)
            )

    def emit_partial(query_index: int, provider_done: int) -> None:
        if partial is None or cancelled_or_revoked():
            return
        ranked = _provisional_head(
            provisional,
            min(40, max(1, int(max_results))),
        )
        partial(
            RecommendationPartial(
                ranked=tuple(ranked),
                query_index=query_index,
                query_total=len(queries),
                provider_done=provider_done,
                provider_total=provider_total,
                results_seen=results_seen,
                cache_batches=cache_batches,
                network_batches=network_batches,
                providers=providers,
            )
        )

    catalog_started = time.perf_counter()
    for query_index, query in enumerate(queries, 1):
        if cancelled_or_revoked():
            was_cancelled = True
            break
        grouped: dict[str, list[Any]] = {}
        provider_done = 0
        if progress:
            progress(
                (query_index - 1) * provider_total,
                total_units,
                f"{query} · requête {query_index}/{len(queries)} · catalogues 0/{provider_total} · {results_seen} résultats",
            )

        # Durable public C is a partial descriptive input, independent of
        # live provider replies. Read it on this ranking worker before any GET.
        # A nonempty supplier batch does not make unrelated admitted C vanish.
        known_rows = []
        if callable(known_reader):
            try:
                known_notice_calls += 1
                raw_known = list(known_reader(
                    query, scope=scope,
                    # Public C is installation-scoped and persists without
                    # a corresponding active supplier session. The catalogue
                    # inventory below limits only live provider dispatch;
                    # source facets apply later via the common view filter.
                    provider_ids=(),
                ) or ())[:max(10, int(per_query))]
                for item in raw_known:
                    # C can return multiple source branches for the same
                    # public record. Object reuse within one ranking run is
                    # safe only for the SAME exact original occurrence; a
                    # credential/collection/ISBN variant must remain distinct
                    # for Search/Recommendations detail and source actions.
                    key = tuple(str(get_field(item, field, "") or "") for field in (
                        "id", "source_provider", "source_credential",
                        "source_collection", "record_id", "docbase",
                        "medium", "revision_id", "isbn",
                    ))
                    # A different witnessed C revision must not reuse the
                    # previous original merely because its fields look equal.
                    key += (group_key(item) or "",)
                    known_rows.append(local_candidates.setdefault(key, item))
            except Exception:
                warnings.append("known_public_notice_read_failed")
        if cancelled_or_revoked():
            was_cancelled = True
            break

        if not providers:
            # No session to consult. Use durable public C without inventing
            # a provider inventory or attempting a supplier request.
            batches.append(known_rows)
            results_seen += len(known_rows)
            ingest_provisional(known_rows)
            emit_partial(query_index, 0)
            continue

        # Keep the C-first batch visible even when a live provider later
        # returns other editions. This is NOT a supplier response or a right:
        # provider coverage counters still measure only on_batch.
        if known_rows:
            results_seen += len(known_rows)
            ingest_provisional(known_rows)
            emit_partial(query_index, 0)

        if callable(progressive):
            def on_batch(batch: Any) -> None:
                nonlocal provider_done, cache_batches, network_batches, results_seen, was_cancelled
                if cancelled_or_revoked():
                    was_cancelled = True
                    return
                provider_id = str(getattr(batch, "provider_id", "") or f"provider-{provider_done + 1}")
                rows = list(getattr(batch, "results", ()) or ())
                grouped.setdefault(provider_id, []).extend(rows)
                provider_done += 1
                results_seen += len(rows)
                ingest_provisional(rows)
                if bool(getattr(batch, "cached", False)):
                    cache_batches += 1
                else:
                    network_batches += 1
                warnings.extend("catalogue_batch_warning" for _ in tuple(getattr(batch, "warnings", ()) or ()))
                error_reported = bool(getattr(batch, "error_message", None))
                failure_code = getattr(batch, "error_code", None)
                status = getattr(batch, "result_status", None)
                status = status if type(status) is str else None
                if provider_id in observed:
                    counters = observed[provider_id]
                    counters[0] += 1
                    counters[1] += len(rows)
                    counters[2] += int(bool(error_reported or failure_code or status == "unavailable"))
                    counters[3] += int(status == "partial")
                    counters[4] += int(status == "known_catalog_stale")
                if error_reported:
                    warnings.append("catalogue_provider_failed")
                if progress:
                    done = (query_index - 1) * provider_total + min(provider_done, provider_total)
                    progress(
                        max(0, done - 1),
                        total_units,
                        f"{query} · requête {query_index}/{len(queries)} · catalogues {min(provider_done, provider_total)}/{provider_total} · "
                        f"{results_seen} résultats · cache {cache_batches} / hors cache {network_batches}",
                    )
                emit_partial(query_index, provider_done)

            try:
                broker_search_calls += 1
                summary = progressive(
                    query,
                    scope=scope,
                    force=False,
                    on_batch=on_batch,
                    control=control,
                )
                warnings.extend("catalogue_summary_warning" for _ in tuple(getattr(summary, "warnings", ()) or ()))
                if bool(getattr(summary, "cancelled", False)):
                    was_cancelled = True
            except Exception:
                if cancelled_or_revoked():
                    was_cancelled = True
                else:
                    warnings.append("catalogue_search_failed")
            rows = _merge_provider_rows(grouped, providers)[:max(10, int(per_query))]
            # Preserve BOTH independently admitted inputs. A live search
            # window is not an exhaustive catalogue census; dropping known
            # C simply because another source replied hides offline editions.
            # The existing ranking/host gates still distinguish C description
            # from credential-bearing source actions.
            batches.append([*known_rows, *rows])
        else:
            try:
                broker_search_calls += 1
                rows = list(catalog_broker.search(query, scope=scope, force=False) or [])
                results_seen += len(rows)
                cache_unknown_calls += 1
                ingest_provisional(rows)
                batches.append([*known_rows, *rows[:max(10, int(per_query))]])
                emit_partial(query_index, provider_total)
            except Exception:
                if cancelled_or_revoked():
                    was_cancelled = True
                else:
                    warnings.append("catalogue_search_failed")
                # The independently read C batch already entered the
                # provisional view; a failed supplier must not add it twice.
                batches.append([] if was_cancelled else known_rows)
                if known_rows and not was_cancelled:
                    emit_partial(query_index, 0)

        if progress and not was_cancelled:
            progress(
                query_index * provider_total - 1,
                total_units,
                f"{query} · requête {query_index}/{len(queries)} terminée · {results_seen} résultats · "
                f"cache {cache_batches} / hors cache {network_batches}",
            )
        if was_cancelled or cancelled_or_revoked():
            was_cancelled = True
            break

    catalog_ms = (time.perf_counter() - catalog_started) * 1000.0

    if was_cancelled:
        provisional_rows = ([] if saved_epoch_changed() else
                            _provisional_head(provisional, max_results))
        trace_performance(catalog_ms=catalog_ms, cancelled=True)
        return RecommendationResult(
            len(books),
            queries,
            tuple(provisional_rows[:max_results]),
            providers,
            tuple(dict.fromkeys(warnings)),
            cache_batches,
            network_batches,
            cache_unknown_calls,
            True,
            tuple(books),
            observations_snapshot(),
        )

    # A preference change after a provider batch, or even during the CPU
    # ranking pass, must not publish a stale weighted result. This does not
    # affect the historical neutral algorithm or the explicit caller DTO path.
    def stale_result() -> RecommendationResult:
        trace_performance(catalog_ms=catalog_ms, cancelled=True)
        return RecommendationResult(
            len(books), queries, (), providers,
            tuple(dict.fromkeys(warnings)), cache_batches, network_batches,
            cache_unknown_calls, True, tuple(books), observations_snapshot(),
        )

    if cancelled_or_revoked():
        return stale_result()

    if progress:
        progress(total_units, total_units, "")
    rank_started = time.perf_counter()
    ranked = rank_candidates_prepared(
        profile,
        batches,
        limit=max_results,
        exploration=exploration,
        score_cache=score_cache,
        exclude_owned=exclude_owned,
        **({"group_key": group_key} if callable(read_group) else {}),
    )
    rank_ms = (time.perf_counter() - rank_started) * 1000.0
    if cancelled_or_revoked():
        return stale_result()
    trace_performance(catalog_ms=catalog_ms, rank_ms=rank_ms)
    return RecommendationResult(
        len(books),
        queries,
        tuple(ranked),
        providers,
        tuple(dict.fromkeys(warnings)),
        cache_batches,
        network_batches,
        cache_unknown_calls,
        False,
        tuple(books),
        observations_snapshot(),
    )
