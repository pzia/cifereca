"""#8154: occurrence gateway must never revive a retired projection."""
from types import SimpleNamespace as NS
from unittest.mock import patch

from cifereca.models import SearchResult, HistoryItem
from cifereca.gui import canonical_occurrence_cover as gateway


def test_search_exact_occurrence_and_aba():
    item = SearchResult(
        id="row", record_id="edition", docbase="db", medium="digital",
        title="title", author=None, type=None, format=None, publisher=None,
        published_at=None, description=None, thumbnail_url=None,
        friendly_url=None, scenario="", source_provider="provider",
        source_credential="credential", source_account_id="account",
    )
    service = NS(current_identity=NS(identity_id="alice"),
                 _account_context_epoch=1, _source_context_epoch=2)
    window = NS(service=service, _identity_context_generation=3)
    rows = ({"key": "local"},)
    window._canonical_cover_projection = gateway.CanonicalCoverProjection(
        gateway.projection_context(window), rows)
    facts = object()
    with patch.object(gateway, "_current", return_value=object()), \
            patch.object(gateway, "exact_canonical_local_cover",
                         return_value=facts) as resolve:
        assert gateway.canonical_cover_for_occurrence(window, item, "row") is facts
        resolve.assert_called_once_with(
            ("alice", "provider", "credential", "account", "edition"), rows)
        service.current_identity.identity_id = "bob"
        window._identity_context_generation += 1
        service.current_identity.identity_id = "alice"
        window._identity_context_generation += 1
        assert gateway.canonical_cover_for_occurrence(window, item, "row") is None
        assert resolve.call_count == 1


def test_history_exact_owner_and_retired_snapshot():
    item = HistoryItem(id="history", provider="paris", medium="digital",
                       record_id="edition", title="title",
                       source_provider="provider", source_credential="credential",
                       source_account_id="account", identity_id="alice")
    service = NS(current_identity=NS(identity_id="alice"),
                 _account_context_epoch=1, _source_context_epoch=2)
    window = NS(service=service, _identity_context_generation=3)
    rows = ({"key": "local"},)
    window._canonical_cover_projection = gateway.CanonicalCoverProjection(
        gateway.projection_context(window), rows)
    facts = object()
    with patch.object(gateway, "_context", return_value=object()), \
            patch.object(gateway, "exact_canonical_local_cover",
                         return_value=facts) as resolve:
        assert gateway.canonical_cover_for_occurrence(window, item) is facts
        item.identity_id = "bob"
        assert gateway.canonical_cover_for_occurrence(window, item) is None
        item.identity_id = "alice"
        window._canonical_cover_projection = None
        assert gateway.canonical_cover_for_occurrence(window, item) is None
        assert resolve.call_count == 1
