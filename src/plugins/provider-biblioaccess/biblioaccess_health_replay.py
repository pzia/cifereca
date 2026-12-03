"""Descriptive MyLoans replay adapter for an exact, previously admitted archive.

Not registered until the capture producer mapping is qualified. The existing
worker owns scope and exact read matching; this adapter grants no loan rights.
"""
from biblioaccess_loans_page import (
    MY_LOANS_URL, MAX_HTML_BYTES, LoanPageError, inspect_myloans_html,
    myloans_page_complete,
)


def parse_projection(capability, read):
    if capability != "loans":
        return None
    response = read("GET", MY_LOANS_URL)
    if (response.status_code != 200 or len(response.content) > MAX_HTML_BYTES
            or response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            not in ("text/html", "application/xhtml+xml")):
        return None
    try:
        # Match the live CAS reader's strict UTF-8 policy.
        observation = inspect_myloans_html(response.content.decode("utf-8", errors="strict"))
    except (LoanPageError, UnicodeError):
        return None
    rows = observation._loan_rows
    if not myloans_page_complete(observation, status=response.status_code,
                                 row_count=len(rows)):
        return None
    return tuple(("biblioaccess:1409:" + row.product_ref, row.book_id,
                  row.title, "") for row in rows)
