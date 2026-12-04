"""Cold and warm physical cover cache without provider traffic (#2311)."""
import httpx

from cifereca.gui.cover_loader import CoverLoader
from tests.test_cover_loader import PNG_HEAD


def test_cold_cache_only_cover_and_preview_never_enqueue_http(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    loader = CoverLoader(max_workers=1)
    original = loader.client
    requests = []
    def handler(request):
        requests.append(request.url)
        return httpx.Response(200, content=PNG_HEAD, headers={"content-type": "image/png"})
    loader.client = httpx.Client(transport=httpx.MockTransport(handler))
    original.close()
    url = "https://covers.example.test/cold.png"
    try:
        values = []
        loader.load(url, values.append, cache_only=True)
        loader.load_preview(url, values.append, width=60, height=90, cache_only=True)
        loader.load(url, values.append, cache_only=True, force=True)
        assert values == [None, None, None]
        assert url not in loader._queued and url not in loader._callbacks
        assert requests == []
        # Warm physical bytes are still validated. No source receipt is
        # manufactured by N3: the caller retains its existing N2 guard.
        path = loader._path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PNG_HEAD)
        loader.load(url, values.append, cache_only=True)
        assert values[-1] == path
        assert requests == []
    finally:
        loader.close()


def test_transition_scope_is_nested_exception_safe_and_isolated(tmp_path, monkeypatch):
    from threading import Event, Thread
    import pytest

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    loader = CoverLoader(max_workers=1)
    other = CoverLoader(max_workers=1)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, content=PNG_HEAD, headers={"content-type": "image/png"})

    for candidate in (loader, other):
        original = candidate.client
        candidate.client = httpx.Client(transport=httpx.MockTransport(handler))
        original.close()
    cold = "https://covers.example.test/transition-cold.png"
    warm = "https://covers.example.test/transition-warm.png"
    worker_url = "https://covers.example.test/transition-worker.png"
    other_url = "https://covers.example.test/transition-other.png"
    try:
        path = loader._path(warm)
        path.write_bytes(PNG_HEAD)
        values = []
        assert not loader.cache_only_active
        with pytest.raises(RuntimeError, match="fixture"):
            with loader.cache_only_transition():
                assert loader.cache_only_active
                assert not other.cache_only_active
                loader.load(cold, values.append)
                loader.load_preview(cold, values.append, width=60, height=90)
                with loader.cache_only_transition():
                    loader.load(cold, values.append, force=True)
                    assert loader.cache_only_active
                assert loader.cache_only_active
                loader.load(warm, values.append)
                assert values == [None, None, None, path]
                assert not loader._queued and not loader._callbacks
                assert requests == []

                thread_done, other_done = Event(), Event()
                thread_values, other_values = [], []
                thread = Thread(target=lambda: loader.load(
                    worker_url, lambda value: (thread_values.append(value), thread_done.set())))
                thread.start()
                thread.join(timeout=2)
                assert not thread.is_alive()
                other.load(other_url, lambda value: (other_values.append(value), other_done.set()))
                assert thread_done.wait(5) and other_done.wait(5)
                assert thread_values == [loader._path(worker_url)]
                assert other_values == [other._path(other_url)]
                assert set(requests) == {worker_url, other_url}
                assert loader.cache_only_active
                raise RuntimeError("fixture")
        assert not loader.cache_only_active
        done, restored = Event(), []
        loader.load(cold, lambda value: (restored.append(value), done.set()))
        assert done.wait(5)
        assert restored == [loader._path(cold)]
        assert set(requests) == {worker_url, other_url, cold}
        with loader.cache_only_transition():
            assert loader.cache_only_active
        assert not loader.cache_only_active
    finally:
        loader.close()
        other.close()


def test_strict_transition_guards_selection_render_and_sync_in_both_directions(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from cifereca.gui import search_personalization_contribution as contribution_module

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    loader = CoverLoader(max_workers=1)
    contribution = SimpleNamespace(strict=False)
    observed = []
    values = []
    url = "https://covers.example.test/selection-rebind.png"

    def stage(name):
        observed.append((name, contribution.strict, loader.cache_only_active))
        loader.load(url, values.append)

    page = SimpleNamespace(selection=SimpleNamespace(set_selected=lambda _: stage("selection")))
    owner = SimpleNamespace(
        covers=loader, search_page=page,
        _render_search_results=lambda: stage("render"),
        _sync_search_detail_after_results=lambda: stage("sync"),
    )
    monkeypatch.setattr(contribution_module, "personalization_current", lambda *_: True)
    try:
        for strict in (True, False):
            contribution_module.apply_strict_toggle(owner, contribution, strict)
            assert contribution.strict is strict
            assert not loader.cache_only_active
        assert observed == [
            ("selection", False, True), ("render", True, True), ("sync", True, True),
            ("selection", True, True), ("render", False, True), ("sync", False, True),
        ]
        assert values == [None] * 6
        assert not loader._queued and not loader._callbacks
    finally:
        loader.close()
