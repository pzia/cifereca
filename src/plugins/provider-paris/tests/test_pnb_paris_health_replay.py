"""Pure exact-coordinate Paris replay; no live account or network."""
import json
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from cifereca_paris_health_replay import parse_projection


BASE = "https://bibliotheques.paris.fr/numerique/Portal/Services/UserAccountService.svc/ListLoans"


def coordinate(branch, borrower="", timestamp="1796300000000"):
    return ("GET", BASE + "?" + urlencode({"serviceCode": branch, "token": timestamp,
                                           "userUniqueIdentifier": borrower, "timestamp": timestamp}))


def project(digital, physical, *, coordinates=None, account="", status=200):
    coords = coordinates if coordinates is not None else (coordinate("DILICOM"), coordinate("SYRACUSE"))
    calls = []
    data = iter((digital, physical))
    def read(method, url):
        calls.append((method, url))
        return SimpleNamespace(status_code=status, headers={"content-type": "application/json"},
                               content=json.dumps({"success": True, "d": {"Loans": next(data)}}).encode())
    result = parse_projection("loans", read, coordinates=coords, account_id=account)
    return result, calls


@pytest.mark.parametrize("count", (0, 1, 3))
def test_full_digest_physical_only(count):
    rows = [{"Id": str(i+1), "RecordId": i+10, "Title": f"Title {i}"} for i in range(count)]
    result, calls = project([], rows)
    assert result == tuple((str(i+1), str(i+10), f"Title {i}", "") for i in range(count))
    assert calls == [coordinate("DILICOM"), coordinate("SYRACUSE")]


def test_digital_never_attests_author_parity():
    assert project([{"Id": "1", "RecordId": "2", "Title": "Digital"}], [])[0] is None


def test_linked_reader_exact():
    coords = (coordinate("DILICOM", "borrower"), coordinate("SYRACUSE", "borrower"))
    assert project([], [], coordinates=coords, account="borrower")[0] == ()
    assert project([], [], coordinates=coords, account="other") == (None, [])


@pytest.mark.parametrize("bad", (
    (coordinate("SYRACUSE"), coordinate("DILICOM")),
    (coordinate("DILICOM"), coordinate("SYRACUSE", "other")),
    (coordinate("DILICOM"), coordinate("SYRACUSE"), coordinate("SYRACUSE")),
    (("POST", coordinate("DILICOM")[1]), coordinate("SYRACUSE")),
    (("GET", coordinate("DILICOM")[1].replace("bibliotheques.paris.fr", "example.invalid")), coordinate("SYRACUSE")),
    (("GET", coordinate("DILICOM")[1] + "&token=1796300000000"), coordinate("SYRACUSE")),
    (("GET", coordinate("DILICOM")[1].replace("token=1796300000000", "token=1796300000001")), coordinate("SYRACUSE")),
))
def test_coordinate_refused_before_any_read(bad):
    assert project([], [], coordinates=bad) == (None, [])


@pytest.mark.parametrize("rows", ([{}], [{"Id": "1", "RecordId": "2"}, {"Id": "1", "RecordId": "3"}],
                                  [{"Id": True, "RecordId": "2"}]))
def test_ambiguous_physical_rows_refused(rows):
    assert project([], rows)[0] is None


@pytest.mark.parametrize("status", (302, 401, 403, 429, 500))
def test_http_error_is_unknown(status):
    assert project([], [], status=status)[0] is None


def test_literal_primary_is_not_empty_borrower():
    empty = (coordinate("DILICOM"), coordinate("SYRACUSE"))
    literal = (coordinate("DILICOM", "primary"), coordinate("SYRACUSE", "primary"))
    assert project([], [], coordinates=empty, account="primary") == (None, [])
    assert project([], [], coordinates=literal, account="")[0] is None
    assert project([], [], coordinates=literal, account="primary")[0] == ()
