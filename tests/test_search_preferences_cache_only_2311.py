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
