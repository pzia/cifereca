from types import SimpleNamespace as NS

from cifereca.gui.canonical_occurrence_cover import (
    CanonicalCoverProjection, canonical_cover_for_occurrence, projection_context,
)


def test_projection_epoch_is_not_recreated_at_bind():
    service = NS(current_identity=NS(identity_id="alice"),
                 _account_context_epoch=1, _source_context_epoch=2)
    window = NS(service=service, _identity_context_generation=3)
    captured = projection_context(window)
    assert captured == ("alice", 3, 1, 2)
    window._canonical_cover_projection = CanonicalCoverProjection(captured, ())
    service._source_context_epoch += 1
    assert projection_context(window) != captured
    assert canonical_cover_for_occurrence(window, object()) is None


def test_identity_aba_requires_new_projection():
    service = NS(current_identity=NS(identity_id="alice"),
                 _account_context_epoch=1, _source_context_epoch=2)
    window = NS(service=service, _identity_context_generation=3)
    captured = projection_context(window)
    service.current_identity.identity_id = "bob"
    window._identity_context_generation += 1
    service.current_identity.identity_id = "alice"
    window._identity_context_generation += 1
    assert projection_context(window) != captured
    window._closed = True
    assert projection_context(window) is None
