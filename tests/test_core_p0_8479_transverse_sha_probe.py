"""Temporary Focus #8479 paired historical probe. DO NOT MERGE.

Common harness, exact product worktrees, isolated synthetic data, no actual
supplier or GTK. Counts at controller/task admission and mock transport seams,
plus real offline 653-book SQLite recommendation worker. Not a terrain SLA.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import inspect
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter
from types import SimpleNamespace as NS

import pytest

BASE = "7843d6e9824e5588407f4ad96575a28808e05f98"
CANDIDATE = "adc4b51c7485891b9cb3cd93dae3348af399ecd9"
BOOKS = 653
ATTESTED = 32
PAIRS = 20
MARK = "CIFERECA_8479_WORKER="


def _ms(start):
    return (perf_counter() - start) * 1000


def _stats(values):
    ordered = sorted(values)
    return {"n": len(ordered), "p50": round(ordered[math.ceil(.5 * len(ordered)) - 1], 3),
            "p95": round(ordered[math.ceil(.95 * len(ordered)) - 1], 3)}


def _source(db, provider, record, url, *, themes, series="Série commune"):
    row = verified_public(source_provider=provider, record_id=record,
                          title="Un ouvrage commun", thumbnail_url=url)
    row.metadata = {
        "keywords": themes, "awards": ["Prix hors affinité"],
        "series": [series], "bibliography_evidence": {
            "series": {"source": provider + ".fixture", "source_field": "Search.series",
                       "scope": row.scenario, "confidence": "linked_search_relation",
                       "freshness": "search_response"},
        },
    }
    return persist(db, row, at=100)


def _populate(service, root):
    db = service.storage
    register(db, "default", "seller-a", "card-A")
    db.identity_put({"identity_id": "default", "directory_name": "hugues", "label": "Hugues"})
    artifacts = set()
    for i in range(BOOKS):
        record = f"volume-{i:04d}"
        path = target(root, "hugues", filename=record + ".pdf")
        payload = path.read_bytes() + record.encode("ascii")
        path.write_bytes(payload)
        digest = sha256(payload).hexdigest()
        artifact = "sha256:" + digest
        if i < ATTESTED:
            key, snapshot = new_source(
                "default", provider="seller-a", credential="card-A",
                edition=record, right="purchase-" + record,
            )
            result = publish_completed_acquisition(
                db, library_root=service.library_dir(), path=path,
                source=key, snapshot=snapshot, final_sha256=digest,
                delivery_receipt_ref="synthetic-completed-delivery",
            )
            assert result.artifact_id == artifact
            placement = result.placement_id
            source = _source(
                db, "seller-a", record, "https://covers.example.org/" + record + ".jpg",
                themes=["Cosmos"],
            )
            persist_exact_public_search_cover(db, source)
        else:
            db.artifact_put({
                "artifact_id": artifact, "sha256": digest, "size": len(payload),
                "media_format": "pdf", "metadata": {},
            })
            placement = db.placement_put({
                "artifact_id": artifact, "identity_id": "default",
                "path": str(path), "provider_id": "local",
                "source_item_id": record, "state": "present",
                "metadata": {"placement_kind": "library"},
            })
        db.catalog_entry_put({
            "artifact_id": artifact, "placement_id": placement,
            "identity_id": "default", "provider_id": "local", "item_id": record,
            "title": f"Volume historique {i:04d}", "author": "Autrice locale",
            "local_state": "local", "media_format": "pdf",
            "metadata": {"subjects": ["histoire"], "path": str(path)},
        })
        artifacts.add(artifact)
    assert len(artifacts) == BOOKS
    return artifacts


def _candidate(db, record, title, label):
    public = verified_public(
        source_provider="fixture-catalogue", record_id=record, title=title,
        author="Autrice distante", thumbnail_url="https://covers.example.org/" + record + ".jpg",
        metadata={"keywords": [label]},
    )
    return persist_exact_public_search_cover(db, persist(db, public))


class _OfflineCatalogue:
    def __init__(self, service):
        self.delegate = CatalogBrokerImpl(service).for_identity("default")
        self.reads = []
        self.group_reads = []

    def public_c_ranking_group_key(self, item):
        # The identical harness wraps the real admitted broker on both
        # checkouts. Baseline has no consumer/port, final does.
        reader = getattr(type(self.delegate), "public_c_ranking_group_key", None)
        assert callable(reader)
        key = reader(self.delegate, item)
        self.group_reads.append((id(item), key is not None))
        return key

    def searchable_providers(self):
        return ()

    def known_public_notices(self, query, **kwargs):
        self.reads.append((query, kwargs))
        return self.delegate.known_public_notices(query, **kwargs)

    def search(self, *args, **kwargs):
        pytest.fail("supplier dispatch during offline documentary qualification")

    search_progressive = search


class Widget:
    def __init__(self):
        self.mapped = False

    def get_mapped(self):
        return self.mapped

    def connect(self, signal, callback):
        assert signal == "map"
        self.callback = callback
        return 1

    def emit_map(self):
        self.mapped = True
        self.callback(self)


class Loop:
    def __init__(self):
        self.sources = {}
        self.next = 0

    def idle_add(self, callback):
        self.next += 1
        self.sources[self.next] = callback
        return self.next

    def timeout_add(self, delay, callback):
        assert delay > 0
        return self.idle_add(callback)

    def source_remove(self, source_id):
        self.sources.pop(source_id, None)

    def drain(self):
        pending = list(self.sources.values())
        self.sources.clear()
        for callback in pending:
            assert not callback()


def _controller_probe():
    from cifereca.gui import plugin_reload_controller, startup_coordinator
    from tests.test_core_ui_1130_plugin_reload_controller import _window
    window, calls, _, _ = _window()
    submissions, posted, requests, outcomes, callers = [], [], [], [], []
    def handler(request):
        requests.append(request.url.path)
        assert request.url.host == "fixture.invalid"
        return httpx.Response(200, json={"status": "partial"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        def connect(*, caller_category):
            callers.append(caller_category)
            client.get("https://fixture.invalid/connect").raise_for_status()
            return {"connected": [], "errors": {}}
        def opening():
            result = client.get("https://fixture.invalid/opening")
            outcomes.append(result.json()["status"])
        window.service.connect_configured = lambda: connect(caller_category="legacy")
        window.service.connect_configured_with_caller = connect
        window.service.last_loans = []
        window._populate_loans = lambda rows: None
        window._activity_result = lambda *a, **k: None
        window._render_dashboard = lambda: None
        window.run_opening_sync = opening
        window.runner = NS(submit=lambda *a, **k: submissions.append((a, k)))
        window._connect_sources_if_open = lambda: startup_coordinator.connect_configured_sources(
            window, idle_add=posted.append,
        )
        def published(category, name):
            return NS(descriptor=NS(id=name, type=category, version="1", package_id=name,
                                    package_version="1", capabilities=("synthetic",)),
                      state="ready", effective_priority=10, service=object())
        items = {"fixture": published("provider.library", "fixture")}
        manager = window.plugin_manager
        manager.candidates = lambda category: [row for row in items.values() if row.descriptor.type == category]
        manager.service = lambda key: items[key].service
        plugin_reload_controller.plugins_changed(window)
        assert submissions == []
        calls.clear()
        def drain():
            batch = list(submissions)
            for args, kw in batch:
                assert kw["kind"] == "provider-connect"
                args[2](args[1]())
            while posted:
                posted.pop(0)()
        def reset():
            for value in (calls, submissions, posted, requests, outcomes, callers):
                value.clear()
        def request(hint):
            previous = getattr(window, "_provider_connect_caller_hint", None)
            window._provider_connect_caller_hint = hint
            try:
                window._connect_sources_if_open()
            finally:
                window._provider_connect_caller_hint = previous
        def receipt(demands, start):
            return {"demands": demands, "admitted": len(submissions), "connect_calls": len(callers),
                    "opening_calls": len(outcomes), "partial_fixture": outcomes.count("partial"),
                    "transport_mock": len(requests), "attach": sum(c[0] == "attach" for c in calls),
                    "shell_rebuild": calls.count(("header",)), "ms": _ms(start)}
        start = perf_counter()
        for _ in range(5):
            request("startup/connect_configured")
        drain()
        startup = receipt(5, start)
        reset()
        start = perf_counter()
        for i in range(8):
            items[str(i)] = published("maintenance.tool", "tool-" + str(i))
            plugin_reload_controller.plugins_changed(window)
        plugin_reload_controller.plugins_changed(window)
        drain()
        activation = receipt(9, start)
        reset()
        start = perf_counter()
        request("explicit_refresh")
        drain()
        explicit = receipt(1, start)
        assert explicit["admitted"] == explicit["connect_calls"] == explicit["opening_calls"] == 1
        assert startup["admitted"] == startup["connect_calls"]
        assert activation["admitted"] == activation["connect_calls"]
        return {"startup_burst": startup, "maintenance_activation": activation, "explicit_reconnect": explicit}


def _navigation_probe():
    from recommendations import UxRecommendationsView, _refresh_on_first_map
    view = object.__new__(UxRecommendationsView)
    view._active_identity_id = "default"
    view._identity_ids = ["default"]
    view._overview_refresh_pending = False
    view._overview_refresh_source_id = 0
    view._busy = False
    view._reload_identities = lambda: set()
    view.selected_identity_id = lambda: "default"
    view._identity_library_signatures = {"default": ("unchanged",)}
    widget, loop = Widget(), Loop()
    view.widget, view.GLib = widget, loop
    calls, invalidations = [], []
    view._library_snapshot_cache = NS(invalidate=invalidations.append)
    def refresh():
        view._clear_overview_refresh()
        calls.append(widget.get_mapped())
    view.refresh = refresh
    start = perf_counter()
    _refresh_on_first_map(view, widget, loop)
    widget.emit_map()
    widget.mapped = False
    loop.drain()
    first_hidden = len(calls)
    widget.emit_map()
    loop.drain()
    first = {"demands": 2, "hidden_refresh": first_hidden,
             "visible_refresh": sum(calls), "ms": _ms(start)}
    calls.clear()
    widget.mapped = False
    start = perf_counter()
    for _ in range(10):
        view._identity_overview_changed()
    loop.drain()
    hidden = len(calls)
    widget.emit_map()
    loop.drain()
    overview = {"demands": 10, "hidden_refresh": hidden,
                "visible_refresh": sum(calls), "ms": _ms(start)}
    calls.clear()
    invalidations.clear()
    start = perf_counter()
    getattr(view, "_refresh_explicit", view.refresh)()
    explicit = {"demands": 1, "refresh": len(calls), "invalidations": len(invalidations),
                "ms": _ms(start)}
    assert explicit["refresh"] == 1
    return {"transient_map": first, "hidden_overview": overview, "explicit_recalculate": explicit}


def _worker(root, data, expected_sha):
    global httpx, MetadataBrokerImpl, CatalogBrokerImpl, library_projection
    global publish_completed_acquisition, persist_exact_public_search_cover, new_source, register, target, rows
    global verified_public, persist
    sys.path[:0] = [str(root / "src"), str(root), str(root / "src/plugins/recommendations")]
    import httpx
    import cifereca
    import recommendation_service
    from cifereca.brokers import MetadataBrokerImpl, CatalogBrokerImpl
    from cifereca.core import library_projection
    from cifereca.core.canonical_publication import publish_completed_acquisition
    from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover
    from tests.test_core_p0_3171_atomic_publication_v14 import new_source, register, target, rows
    from tests.test_core_p0_6366_public_c_sqlite_source_search import persist, verified_public
    from tests.test_sync_state_contract import _service
    assert Path(cifereca.__file__).resolve().is_relative_to(root / "src")
    assert Path(recommendation_service.__file__).resolve().is_relative_to(root / "src")
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip() == expected_sha
    report = {"sha": expected_sha, "python": sys.version.split()[0]}
    report.update(_controller_probe())
    report.update(_navigation_probe())
    data.mkdir()
    service = _service(data)
    try:
        db = service.storage
        artifacts = _populate(service, data)
        _candidate(db, "atlas", "Atlas galactique", "Cosmos")
        before_rows = rows(db)
        report["corpus"] = sha256("\n".join(sorted(artifacts)).encode()).hexdigest()
        metadata, catalog = MetadataBrokerImpl(service), _OfflineCatalogue(service)
        origin_reads = []
        original = library_projection._read_provider_origin_coordinates
        def counted(*args, **kwargs):
            origin_reads.append(kwargs.get("identity_id"))
            return original(*args, **kwargs)
        def forbidden(*args, **kwargs):
            pytest.fail("unexpected scan, supplier or HTTP in offline ranking")
        compute = recommendation_service.compute_recommendations
        options = {}
        if "use_public_documentary" in inspect.signature(compute).parameters:
            options["use_public_documentary"] = True
        assert bool(options) == (expected_sha == CANDIDATE)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(service, "catalog_scan", forbidden)
            patch.setattr(service, "search", forbidden)
            patch.setattr(service, "search_progressive", forbidden)
            patch.setattr(httpx.Client, "send", forbidden)
            patch.setattr(library_projection, "_read_provider_origin_coordinates", counted)
            cache = recommendation_service.LibrarySnapshotCache()
            with ThreadPoolExecutor(max_workers=1) as pool:
                for phase in ("cold", "warm"):
                    before_o, before_c = len(origin_reads), len(catalog.reads)
                    before_g = len(catalog.group_reads)
                    start = perf_counter()
                    result = pool.submit(
                        compute, metadata, catalog, "default",
                        max_queries=8, exploration=0, snapshot_cache=cache, **options,
                    ).result()
                    elapsed = _ms(start)
                    assert result.books_count == BOOKS and not result.cancelled
                    assert len(result.queries) <= 8
                    assert [query for query, _ in catalog.reads[before_c:]] == list(result.queries)
                    assert result.providers == ()
                    assert result.network_batches == result.cache_batches == result.cache_unknown_calls == 0
                    assert {b["artifact_id"] for b in result.profile_books} == artifacts
                    relevant = any(row.item.record_id == "atlas" and row.item.source_provider == "fixture-catalogue"
                                   for row in result.ranked)
                    group_calls = catalog.group_reads[before_g:]
                    assert len({key for key, _ in group_calls}) == len(group_calls)
                    if expected_sha == CANDIDATE:
                        assert group_calls and any(attested for _, attested in group_calls)
                        assert all(row.group_key for row in result.ranked)
                    else:
                        assert group_calls == []
                    report["recommendations_" + phase] = {
                        "demands": 1, "worker_calls": 1, "queries": len(result.queries),
                        "origin_reads": len(origin_reads) - before_o,
                        "local_c_reads": len(catalog.reads) - before_c,
                        "supplier_dispatch": 0, "target_relevant": int(relevant),
                        "group_key_reads": len(group_calls),
                        "attested_group_keys": sum(attested for _, attested in group_calls),
                        "ms": elapsed,
                    }
        assert rows(db) == before_rows and db.entitlements() == [] and db.acquisitions() == []
    finally:
        service.close()
    print(MARK + json.dumps(report, sort_keys=True), flush=True)


def test_temporary_focus_transverse_exact_sha_ab(tmp_path, capsys):
    checkout = Path(__file__).resolve().parents[1]
    worktrees = {}
    samples = defaultdict(list)
    try:
        for name, sha in (("baseline", BASE), ("candidate", CANDIDATE)):
            root = tmp_path / name
            subprocess.run(["git", "worktree", "add", "--detach", "--quiet", str(root), sha],
                           cwd=checkout, check=True, timeout=90)
            worktrees[name] = root
        for pair in range(PAIRS):
            pair_rows = []
            for name in (("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")):
                sha = BASE if name == "baseline" else CANDIDATE
                root = worktrees[name]
                isolated = tmp_path / f"run-{pair}-{name}"
                isolated.mkdir()
                env = os.environ.copy()
                env.update({"PYTHONPATH": os.pathsep.join(map(str, (root / "src", root))),
                            "PYTHONDONTWRITEBYTECODE": "1", "CIFERECA_TRACE": "0",
                            **{"XDG_" + var + "_HOME": str(isolated / var.lower())
                               for var in ("CONFIG", "DATA", "CACHE", "STATE")}})
                completed = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--worker",
                     str(root), str(isolated / "fixture"), sha],
                    cwd=root, env=env, text=True, capture_output=True, timeout=90,
                )
                assert completed.returncode == 0, completed.stdout + completed.stderr
                receipts = [line[len(MARK):] for line in completed.stdout.splitlines() if line.startswith(MARK)]
                assert len(receipts) == 1
                row = json.loads(receipts[0])
                assert row["sha"] == sha
                pair_rows.append(row)
                samples[name].append(row)
            assert pair_rows[0]["corpus"] == pair_rows[1]["corpus"]
            assert pair_rows[0]["python"] == pair_rows[1]["python"]
        summary = {}
        for name, rows_ in samples.items():
            summary[name] = {}
            for scenario, metrics in rows_[0].items():
                if not isinstance(metrics, dict):
                    continue
                observations = [row[scenario] for row in rows_]
                counts = {key: sorted({obs[key] for obs in observations})
                          for key in metrics if key != "ms"}
                summary[name][scenario] = {"counts_per_execution": counts,
                                           "ms": _stats([obs["ms"] for obs in observations])}
        with capsys.disabled():
            print("CIFERECA_8479_TRANSVERSE_AB=" + json.dumps({
                "baseline": BASE, "candidate": CANDIDATE, "pairs": PAIRS,
                "corpus_digest": samples["baseline"][0]["corpus"], "books": BOOKS, "exact_C": ATTESTED,
                "scope": "controller and fake GLib/runner seams; mock HTTP in service doubles; real scoped offline SQLite ranking including final public C group port; no GTK or provider",
                "arms": summary,
            }, sort_keys=True), flush=True)
        for row in samples["candidate"]:
            assert row["startup_burst"]["admitted"] == row["startup_burst"]["opening_calls"] == 1
            assert row["maintenance_activation"]["admitted"] == 0
            assert row["maintenance_activation"]["shell_rebuild"] == 9
            assert row["transient_map"]["hidden_refresh"] == 0
            assert row["transient_map"]["visible_refresh"] == 1
            assert row["hidden_overview"]["hidden_refresh"] == 0
            assert row["hidden_overview"]["visible_refresh"] == 1
            assert row["explicit_recalculate"]["invalidations"] == 1
            assert row["recommendations_cold"]["target_relevant"] == row["recommendations_warm"]["target_relevant"] == 1
    finally:
        for root in worktrees.values():
            subprocess.run(["git", "worktree", "remove", "--force", str(root)],
                           cwd=checkout, check=True, timeout=90)


if __name__ == "__main__":
    assert len(sys.argv) == 5 and sys.argv[1] == "--worker"
    _worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
