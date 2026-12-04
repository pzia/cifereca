"""PNB actual subprocess worker matrix; no simulated confinement."""
from base64 import b64encode
import json
from pathlib import Path
from urllib.parse import urlencode

import pytest

from cifereca.core.provider_health_replay import (
    _run_isolated_replay, projection_digest, ReplayUnavailable,
)

ROOT = Path(__file__).resolve().parents[1] / "src/plugins"
PARIS = ("cifereca_paris_scraping_loans", "cifereca_paris_health_replay")
BIBLIO = ("biblioaccess_scraping_coordinates", "biblioaccess_delivery_url",
          "biblioaccess_loans_page", "biblioaccess_health_replay")
PARIS_BASE = "https://bibliotheques.paris.fr/numerique/Portal/Services/UserAccountService.svc/ListLoans"
MYLOANS = "https://www.biblioaccess.com/1409/Catalog/MyLoans"
LOGOUT = '<form id="logoutForm" method="post" action="/1409/Account/LogOff"></form>'


def modules(provider, names):
    return tuple((name, (ROOT / provider / (name + ".py")).read_text(encoding="utf-8"))
                 for name in names)


def entry(url, body, status=200, media="application/json", method="GET"):
    return (method, url, status, media, b64encode(body.encode()).decode())


def paris_entry(branch, rows=(), *, borrower="", status=200, paging=False):
    url = PARIS_BASE + "?" + urlencode({"serviceCode": branch, "token": "1796300000000",
                                        "userUniqueIdentifier": borrower, "timestamp": "1796300000000"})
    return entry(url, json.dumps({"success": True, "d": {"Loans": list(rows),
                        "HasMore": paging}}), status)


def paris_rows(count, prefix):
    return [{"Id": prefix + str(i), "RecordId": str(i+100), "Title": f"Title {i}"}
            for i in range(count)]


def biblio_row(i):
    return (f'<div class="JSProductRow-{i}"><a href="/1409/Catalog/Book/{i+100}">Book</a>'
            f'<p class="titleLoans">Title {i}</p>'
            '<span class="jsDateEnd">08/11/2026 12:30:00</span></div>')


def assert_worker(mods, tape, rows, **options):
    if rows is None:
        with pytest.raises(ReplayUnavailable):
            _run_isolated_replay(mods, tape, "loans", **options)
    else:
        assert _run_isolated_replay(mods, tape, "loans", **options) == {
            "digest": projection_digest(rows), "rows": len(rows)}


@pytest.mark.parametrize("count", (0, 1, 3))
def test_paris_legacy_physical(count):
    rows = paris_rows(count, "p")
    tape = [paris_entry("DILICOM"), paris_entry("SYRACUSE", rows)]
    expected = tuple((r["Id"], r["RecordId"], r["Title"], "") for r in rows)
    assert_worker(modules("provider-paris", PARIS), tape, expected, recorded_account="primary")


@pytest.mark.parametrize("digital,physical", ((0, 0), (1, 0), (3, 0), (1, 1), (3, 2)))
def test_paris_inventory_distinct(digital, physical):
    d, p = paris_rows(digital, "d"), paris_rows(physical, "p")
    tape = [paris_entry("DILICOM", d), paris_entry("SYRACUSE", p)]
    expected = tuple((r["Id"], r["RecordId"], r["Title"], medium)
                     for rows, medium in ((d, "digital"), (p, "physical")) for r in rows)
    assert_worker(modules("provider-paris", PARIS), tape, expected,
                  recorded_account="primary", projection_kind="loan_inventory_v1")


@pytest.mark.parametrize("case", ("digital_legacy", "swapped", "borrower", "extra", "missing",
                                  "pagination", "duplicate", "bad_row", "status403", "status429",
                                  "redirect", "wrong_origin"))
def test_paris_fail_closed(case):
    d, p = paris_entry("DILICOM"), paris_entry("SYRACUSE")
    tape = [d, p]
    options = {"recorded_account": "primary", "projection_kind": "loan_inventory_v1"}
    if case == "digital_legacy":
        tape[0] = paris_entry("DILICOM", paris_rows(1, "d"))
        options.pop("projection_kind")
    elif case == "swapped":
        tape.reverse()
    elif case == "borrower":
        tape[1] = paris_entry("SYRACUSE", borrower="other")
    elif case == "extra":
        tape.append(p)
    elif case == "missing":
        tape.pop()
    elif case == "pagination":
        tape[0] = paris_entry("DILICOM", paging=True)
    elif case == "duplicate":
        tape = [paris_entry("DILICOM", paris_rows(1, "x")),
                paris_entry("SYRACUSE", paris_rows(1, "x"))]
    elif case == "bad_row":
        tape[1] = paris_entry("SYRACUSE", [{}])
    elif case in ("status403", "status429", "redirect"):
        tape[0] = paris_entry("DILICOM", status={"status403":403, "status429":429, "redirect":302}[case])
    elif case == "wrong_origin":
        tape[0] = (d[0], d[1].replace("bibliotheques.paris.fr", "example.invalid"), *d[2:])
    assert_worker(modules("provider-paris", PARIS), tape, None, **options)


@pytest.mark.parametrize("count", (0, 1, 3))
def test_biblioaccess_complete(count):
    body = LOGOUT + "".join(biblio_row(i) for i in range(1, count+1))
    rows = tuple(("biblioaccess:1409:" + str(i), str(i+100), f"Title {i}", "")
                 for i in range(1, count+1))
    assert_worker(modules("provider-biblioaccess", BIBLIO),
                  [entry(MYLOANS, body, media="text/html")], rows)


@pytest.mark.parametrize("case", ("public", "tenant", "pagination", "partial", "duplicate",
                                  "status403", "extra", "wrong_media"))
def test_biblioaccess_fail_closed(case):
    body = LOGOUT + biblio_row(1)
    if case == "public":
        body = biblio_row(1)
    elif case == "tenant":
        body = body.replace("/1409/", "/1717/")
    elif case == "pagination":
        body += '<nav class="pagination"></nav>'
    elif case == "partial":
        body += '<div class="JSProductRow-2">'
    elif case == "duplicate":
        body += biblio_row(1)
    tape = [entry(MYLOANS, body, status=403 if case == "status403" else 200,
                  media="application/json" if case == "wrong_media" else "text/html")]
    if case == "extra":
        tape.append(tape[0])
    assert_worker(modules("provider-biblioaccess", BIBLIO), tape, None)


@pytest.mark.parametrize("source", (
    "def parse_projection(capability, read):\n    open('/etc/passwd').read()\n    return ()",
    "import socket\ndef parse_projection(capability, read):\n    return ()",
))
def test_worker_no_files_or_network(source):
    assert_worker((("fixture_pnb_forbidden", source),), [entry(MYLOANS, "")], None)
