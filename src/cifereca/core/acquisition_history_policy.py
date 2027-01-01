"""Historical acquisition references under the #8776 deduplication arbitration."""
from __future__ import annotations

CANONICAL_COMPLETED_DELIVERY = "canonical.completed-delivery.v1"
TERMINAL_HISTORY_STATUSES = frozenset({
    "complete", "error", "failed", "refused", "cancelled", "canceled",
    "undone", "returned",
})


def classify_ledger_reference(status, payload) -> str:
    """Return relink, historical or blocked for one path-mentioning journal row."""
    if type(payload) is not dict:
        return "blocked"
    if (status == "complete"
            and payload.get("schema") == CANONICAL_COMPLETED_DELIVERY):
        return "relink"
    if (status in TERMINAL_HISTORY_STATUSES
            and ("legacy_status" in payload
                 or payload.get("imported_from") == "backup_items")):
        return "historical"
    return "blocked"


def classify_backup_projection(
    db, row, *, identity_id, artifact_id, sha256, size,
) -> str:
    """Classify a backup_items row without turning it into rights evidence."""
    provider, credential, item, owner, account, status, digest, count = row
    if status not in TERMINAL_HISTORY_STATUSES:
        return "blocked"
    if status != "complete":
        return "historical"
    if (owner != identity_id or type(account) is not str
            or type(provider) is not str or not provider
            or type(credential) is not str or not credential
            or type(item) is not str or not item
            or digest != sha256 or count != size):
        return "historical"
    connection = db.execute(
        "SELECT connection_id,identity_id,enabled FROM provider_connections "
        "WHERE provider_id=? AND credential_id=?",
        (provider, credential),
    ).fetchone()
    account_connections = db.execute(
        "SELECT connection_id FROM provider_accounts "
        "WHERE identity_id=? AND provider_id=? AND credential_id=? "
        "AND account_id=? LIMIT 2",
        (identity_id, provider, credential, account),
    ).fetchall()
    if (connection is None or connection[1:] != (identity_id, 1)
            or account_connections != [(connection[0],)]):
        return "historical"
    published = db.execute(
        "SELECT COUNT(*) FROM source_references AS s "
        "JOIN origin_links AS o ON o.source_reference_id=s.source_reference_id "
        "WHERE s.identity_id=? AND s.provider_id=? AND s.credential_id=? "
        "AND s.account_id=? AND s.edition_id=? "
        "AND s.evidence_kind='provider_response' AND o.origin_kind='provider' "
        "AND o.identity_id=? AND o.artifact_id=? "
        "AND o.evidence_ref IS NOT NULL AND o.evidence_ref!=''",
        (identity_id, provider, credential, account, item,
         identity_id, artifact_id),
    ).fetchone()
    return "relink" if published and published[0] > 0 else "historical"


__all__ = [
    "CANONICAL_COMPLETED_DELIVERY", "TERMINAL_HISTORY_STATUSES",
    "classify_backup_projection", "classify_ledger_reference",
]
