from types import SimpleNamespace as NS
from unittest.mock import Mock

from cifereca.core.consultation_scope import ConsultationScope, ConsultationKind
from cifereca.gui import consultation_search_batch as batch


def _window(monkeypatch):
    service = object()
    scope = (service, 0, "a", 0, 1, ConsultationScope(ConsultationKind.ALL),
             frozenset({"a", "b"}))
    state = NS(text="Livre", field="title", scope="all")
    host = NS(service=service, _search_mode="local", _search_generation=7,
              _search_consultation_witness=scope,
              _search_local_objects={"visible": {"local": True, "_consultation_foreign": True},
                                     "hidden": {"local": True, "_consultation_foreign": True}},
              search_controls=NS(state=lambda: state),
              _consultation_search_batch_button=NS(set_sensitive=Mock()))
    monkeypatch.setattr("cifereca.gui.consultation_search.capture_consultation_search", lambda _: scope)
    return host, scope, state


def test_publication_not_admission_and_only_rendered_keys(monkeypatch):
    host, scope, _ = _window(monkeypatch)
    assert batch.current_search_batch(host, scope) is None
    batch.publish_search_batch(host)
    batch.render_search_batch(host, [NS(key="visible")])
    receipt = batch.current_search_batch(host, scope)
    assert receipt.visible == {"visible": host._search_local_objects["visible"]}
    batch.render_search_batch(host, [NS(key="visible"), NS(key="visible")])
    assert receipt.visible == {}


def test_query_service_scope_and_generation_revoke_old_receipt(monkeypatch):
    host, scope, state = _window(monkeypatch)
    batch.publish_search_batch(host)
    batch.render_search_batch(host, [NS(key="visible")])
    assert batch.current_search_batch(host, scope) is not None
    state.text = "Autre"
    assert batch.current_search_batch(host, scope) is None
    state.text = "Livre"
    assert batch.current_search_batch(host, (*scope[:4], 3, *scope[5:])) is None
    host._search_generation += 2
    assert batch.current_search_batch(host, scope) is None
    batch.retire_search_batch(host)
    assert host._consultation_search_batch_receipt is None


def test_online_never_publishes_local_copy_candidates(monkeypatch):
    host, scope, _ = _window(monkeypatch)
    host._search_mode = "global"
    batch.publish_search_batch(host)
    assert batch.current_search_batch(host, scope) is None
