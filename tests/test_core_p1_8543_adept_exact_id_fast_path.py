"""#8543: exact ADEPT loan ID precedence avoids unnecessary path resolution."""
from types import SimpleNamespace as NS

import pytest

from cifereca.core.adept_inventory_reconciliation import reconcile_adept_acquisition


@pytest.mark.parametrize("recorded,ids,complete,expected,path_calls", [
    ("known", ("known",), True, "resolved", 0),
    ("known", ("known", "known"), True, "ambiguous", 0),
    ("known", ("known",), False, "inventory_error", 0),
    ("missing", ("other",), True, "binding_conflict", 1),
    (None, ("other",), True, "resolved", 1),
    ("missing", (), True, "unresolved", 1),
])
def test_exact_id_dominates_path_matching_without_skipping_lease(
    tmp_path, recorded, ids, complete, expected, path_calls,
):
    path = tmp_path / "synthetic.epub"
    path.write_bytes(b"synthetic")
    calls = []
    writes = []
    groups = [
        {"profile": "p" + str(i), "loans": [
            {"id": loan_id, "returned": False, "expired": False,
             "token_present": True, "local_book": str(path)}
        ]}
        for i, loan_id in enumerate(ids)
    ]
    inventory = {"complete": complete, "profiles": groups}
    names = tuple(group["profile"] for group in groups) or ("p0",)

    def lease(*args, **kwargs):
        calls.append("lease")
        return read

    def read(requested):
        calls.append("inventory")
        assert tuple(requested) == names
        return inventory

    def match(candidate, observed):
        calls.append("path")
        assert candidate == path and observed is inventory
        return [{"profile": group["profile"], "loan": loan}
                for group in groups for loan in group["loans"]]

    service = NS(
        _adept_acquisition_path=lambda row: path,
        adept_inventory_candidates_for_acquisition=lambda *a, **k: names,
        _adept_profile_name=lambda p: p, _adept_profile_ref=lambda p: p,
        adept_inventory_reader_for_acquisition=lease,
        storage=NS(acquisition_put=writes.append),
        diagnostics=NS(add=lambda *a, **k: None),
    )
    row = {"acquisition_id": "a", "identity_id": "identity",
           "provider_id": "provider", "credential_id": "credential",
           "account_id": "account", "metadata": {
               "adept_binding": {"adept_loan_id": recorded} if recorded else {}}}
    result = reconcile_adept_acquisition(
        service, row, match_local_book=match, AttentionRequired=RuntimeError,
        time=NS(time=lambda: 1), cache={},
    )
    assert result["status"] == expected
    assert calls == ["lease", "inventory"] + ["path"] * path_calls
    assert len(writes) == 1
    binding = writes[0]["metadata"]["adept_binding"]
    assert binding["inventory_status"] == expected
    assert binding["return_available"] is False
    if recorded:
        assert binding["adept_loan_id"] == recorded
    assert path.read_bytes() == b"synthetic"
