"""Exact archived Paris two-branch ListLoans replay, conservative full digest.

Digital loans may have authors added from cache/catalogue; their historical
business digest is not reproducible from ListLoans alone. Return unknown in
that case for historical digests. The distinct loan_inventory_v1 projection
uses identifiers/title/medium only. No rights or I/O.
"""
import json
import re
from urllib.parse import parse_qsl, urlsplit

from cifereca_paris_scraping_loans import LoanEnvelopeError, inspect_loan_rows

_PATH = "/numerique/Portal/Services/UserAccountService.svc/ListLoans"
_BRANCHES = ("DILICOM", "SYRACUSE")
_KEYS = {"serviceCode", "token", "userUniqueIdentifier", "timestamp"}


def _coordinate(method, url, branch, account_id):
    if (method != "GET" or type(url) is not str or len(url) > 8192
            or any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in url)):
        return False
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.netloc != "bibliotheques.paris.fr"
                or parts.path != _PATH or parts.fragment):
            return False
        pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True,
                          max_num_fields=4, encoding="utf-8", errors="strict")
        params = dict(pairs)
        if len(pairs) != 4 or set(params) != _KEYS:
            return False
        timestamp = params["timestamp"]
        borrower = params["userUniqueIdentifier"]
        # The primary account is represented by the explicit Core alias;
        # linked accounts must match exactly, never a different borrower.
        expected = "" if account_id == "primary" else account_id
        return (params["serviceCode"] == branch and borrower == expected
                and params["token"] == timestamp
                and re.fullmatch(r"[0-9]{13}", timestamp) is not None)
    except (ValueError, UnicodeError):
        return False


def _branch_projection(rows, medium=""):
    result = []
    seen = set()
    for row in rows:
        identifiers = (row.get("Id") or row.get("HoldingId"), row.get("RecordId"))
        if any(type(value) not in (str, int) or not 1 <= len(str(value)) <= 1024
               or any(c in str(value) for c in ("\x00", "\r", "\n"))
               for value in identifiers):
            return None
        loan_id, record_id = map(str, identifiers)
        if loan_id in seen:
            return None
        seen.add(loan_id)
        result.append((loan_id, record_id, str(row.get("Title") or "Sans titre"), medium))
    return tuple(result)


def parse_projection(capability, read, *, coordinates, account_id, projection_kind=None):
    if (projection_kind not in (None, "loan_inventory_v1")
            or capability != "loans" or type(account_id) is not str
            or not 1 <= len(account_id) <= 256
            or type(coordinates) is not tuple or len(coordinates) != 2):
        return None
    if not all(_coordinate(method, url, branch, account_id)
               for (method, url), branch in zip(coordinates, _BRANCHES)):
        return None
    branches = []
    try:
        for method, url in coordinates:
            response = read(method, url)
            if (response.status_code != 200 or len(response.content) > 2_000_000
                    or response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    != "application/json"):
                return None
            data = json.loads(response.content)
            if type(data) is not dict or data.get("success") is not True:
                return None
            branches.append(inspect_loan_rows(data))
    except (LoanEnvelopeError, ValueError, UnicodeError, RecursionError):
        return None
    if projection_kind == "loan_inventory_v1":
        digital = _branch_projection(branches[0], "digital")
        physical = _branch_projection(branches[1], "physical")
        if digital is None or physical is None:
            return None
        combined = digital + physical
        if len({row[0] for row in combined}) != len(combined):
            return None
        return combined
    if branches[0]:
        return None
    return _branch_projection(branches[1])
