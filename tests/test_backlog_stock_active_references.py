"""STOCK uses the common active-reference guard before mutations."""
from unittest.mock import Mock, patch
import pytest
from scripts import backlog_compaction as c

HEAD = "a" * 40


def test_stock_guard_observed_reserve_and_revalidation():
    api = Mock()
    api.get.return_value = {"full_name": c.REPO, "private": False, "visibility": "public"}
    target = {"issue": {"number": 1010}, "comments": [{}] * 14}
    with patch.object(c, "main_guard") as main, patch.object(c, "snapshot", return_value=target) as snap, \
            patch.object(c, "active_reference_guard") as refs:
        c.stock_reference_guard(api, 1010, HEAD)
    assert snap.call_count == 2 and main.call_count == 2
    refs.assert_called_once_with(api, 1010, reserve=69)


@pytest.mark.parametrize("reason", ["active incoming reference", "active reference budget insufficient"])
def test_stock_guard_refusal_precedes_cursor_and_writer(reason):
    stage, api = Mock(), Mock()
    stage.remote_head.return_value = None
    api.get.return_value = {"full_name": c.REPO, "private": False, "visibility": "public"}
    target = {"issue": {"number": 1010}, "comments": [{}] * 14}
    approval = {1010: {"number": 1010, "manifest_sha256": "a" * 64, "public_and_inactive": True}}
    with patch.object(c, "main_guard"), patch.object(c, "snapshot", return_value=target), \
            patch.object(c, "active_reference_guard", side_effect=c.Refusal(reason)), \
            patch.object(c, "unit_apply") as writer:
        with pytest.raises(c.Refusal, match=reason):
            c.unit_cycle(api, stage, approval, (), stock=(c.STOCK_CUTOFF, "diffuse"), current=HEAD)
    stage.advance_cursor.assert_not_called()
    writer.assert_not_called()


def test_stock_guard_rejects_target_drift():
    api = Mock()
    api.get.return_value = {"full_name": c.REPO, "private": False, "visibility": "public"}
    a = {"issue": {"number": 1010}, "comments": []}
    b = {"issue": {"number": 1010}, "comments": [{}]}
    with patch.object(c, "main_guard"), patch.object(c, "snapshot", side_effect=[a, b]), \
            patch.object(c, "active_reference_guard"):
        with pytest.raises(c.Refusal, match="stock reference target drift"):
            c.stock_reference_guard(api, 1010, HEAD)


def test_stock_guard_refuses_private_repository():
    api = Mock()
    api.get.return_value = {"full_name": c.REPO, "private": True, "visibility": "private"}
    with patch.object(c, "main_guard"), patch.object(c, "snapshot") as snap, \
            patch.object(c, "active_reference_guard") as refs:
        with pytest.raises(c.Refusal, match="stock public repository not attested"):
            c.stock_reference_guard(api, 1010, HEAD)
    snap.assert_not_called()
    refs.assert_not_called()
