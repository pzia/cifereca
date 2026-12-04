"""Deterministic ListLoans envelope and pagination inspection.

This does not authenticate the response, verify identity, admit rights,
normalize loans, or make HTTP calls. The caller validates the HTTP/JSON
success envelope first and retains the exact account/branch scope.
"""


class LoanEnvelopeError(ValueError):
    """Closed structural failure reason; no payload content."""


def inspect_loan_rows(data: dict) -> list[dict]:
    # A malformed/partial ListLoans response is NOT evidence of zero
    # loans. Preserve earlier rights instead of silently dropping rows.
    envelope = data.get("d")
    if type(envelope) is not dict or "Loans" not in envelope:
        raise LoanEnvelopeError("paris_loans_inventory_shape_invalid")
    rows = envelope["Loans"]
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise LoanEnvelopeError("paris_loans_inventory_shape_invalid")
    # The active-loan list is authoritative only after the actual
    # read finishes. Do not promote an explicitly unfinished page to
    # complete rights coverage (including an empty first page).
    # This reader has no attested continuation protocol: refuse the
    # branch instead of guessing another URL or replaying a request.
    for paging in (data, envelope):
        unfinished = any(
            key in paging and paging[key] is not None
            and paging[key] is not False
            for key in ("HasMore", "HasMorePages")
        ) or any(
            key in paging and paging[key] not in (None, "", 0)
            for key in ("NextPage", "Next", "ContinuationToken")
        )
        total = paging.get("TotalCount")
        if (unfinished or ("TotalCount" in paging and (
                type(total) is not int or total < 0 or total != len(rows)))):
            raise LoanEnvelopeError("paris_loans_pagination_incomplete")
    return rows
