"""#8154: canonical OriginLink production and cold N2 handoff."""
from dataclasses import replace
from types import SimpleNamespace as NS

from cifereca.core.loan_cover_evidence import exact_attested_loan_epub_cover
from cifereca.core.loan_cover_fallback import (
    canonical_loan_document_matches, canonical_loan_document_proof,
)
from cifereca.gui.loan_cover_n2_bridge import loan_embedded_cover_for_host
from tests.test_core_p0_2797_originlink_library_projection import (
    _local_artifact, _source_origin,
)
from tests.test_core_library_placement_identity_scope import _service
from tests.test_core_p1_4979_exact_loan_cover import loan
from tests.test_core_p1_6168_loan_epub_n2_handoff import linked


def test_canonical_packet_is_produced_from_real_originlink_without_loan_receipt(tmp_path):
    service = _service(tmp_path)
    try:
        artifact_id, pid = _local_artifact(service, tmp_path, owner="alice")
        _local_artifact(service, tmp_path, owner="bob")
        current = loan()
        _source_origin(
            service, identity=current.identity_id, provider=current.source_provider,
            credential=current.source_credential, account=current.source_account_id,
            edition=current.record_id, artifact_id=artifact_id,
            token="canonical-loan", kind="loan",
        )
        rows = service.library_entries(identity_id="alice", scan=False)
        row = next(r for r in rows if r.get("placement_id") == pid)
        assert canonical_loan_document_matches(current, row)
        assert canonical_loan_document_matches(loan(identifier="renewed"), row)
        assert not canonical_loan_document_matches(loan(account="other"), row)
        assert not canonical_loan_document_matches(loan(credential="other"), row)
        assert not any(canonical_loan_document_matches(loan(identity="bob"), r)
                       for r in service.library_entries(identity_id="bob", scan=False))
        assert not any(p.get("loan_id") for p in row["_exact_loan_cover_proofs"])
    finally:
        service.close()


def test_canonical_epub_n2_cold_reentry_and_epoch_revocation(linked):
    from cifereca import epub_metadata

    current, row, facts = linked
    proof = canonical_loan_document_proof((
        current.identity_id, current.source_provider, current.source_credential,
        current.source_account_id, current.record_id, "loan",
    ), row)
    assert proof is not None
    row = {**row, "thumbnail_url": None, "metadata": {},
           "_exact_loan_cover_proofs": [proof]}
    renewed = replace(current, id="renewed")
    image = epub_metadata.cover_cache_dir() / facts.embedded.resource.cache_name
    image.unlink(missing_ok=True)
    assert exact_attested_loan_epub_cover(renewed, (row,)) is facts
    assert not image.exists()
    for _ in range(2):
        host = NS(service=NS(current_identity=NS(identity_id="alice"),
                             _account_context_epoch=4),
                  _loan_cover_projection=(4, "alice", (row,)))
        assert loan_embedded_cover_for_host(host, renewed) is facts
        assert loan_embedded_cover_for_host(host, renewed) is facts
        host.service._account_context_epoch = 5
        assert loan_embedded_cover_for_host(host, renewed) is None
        host._loan_cover_projection = (5, "alice", (
            {**row, "_exact_loan_cover_proofs": []},
        ))
        assert loan_embedded_cover_for_host(host, renewed) is None
    assert not image.exists()
