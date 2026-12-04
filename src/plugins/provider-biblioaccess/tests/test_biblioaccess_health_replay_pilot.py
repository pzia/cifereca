"""Offline adapter contract: no HTTP client, credentials or new authority."""
from types import SimpleNamespace
import pytest

from biblioaccess_loans_page import MY_LOANS_URL
from biblioaccess_health_replay import parse_projection


LOGOUT = '<form id="logoutForm" method="post" action="/1409/Account/LogOff"></form>'


def row(i):
    return (f'<div class="JSProductRow-{i}"><a href="/1409/Catalog/Book/{i+100}">Book</a>'
            f'<p class="titleLoans">Title {i}</p>'
            '<span class="jsDateEnd">08/11/2026 12:30:00</span></div>')


def replay(body, status=200, media="text/html", capability="loans"):
    calls = []
    def read(method, url):
        calls.append((method, url))
        return SimpleNamespace(status_code=status, content=body,
                               headers={"content-type": media})
    result = parse_projection(capability, read)
    assert calls == ([("GET", MY_LOANS_URL)] if capability == "loans" else [])
    return result


@pytest.mark.parametrize("count", (0, 1, 3))
def test_exact_projection(count):
    body = (LOGOUT + "".join(row(i) for i in range(1, count+1))).encode()
    assert replay(body) == tuple(("biblioaccess:1409:" + str(i), str(i+100),
                                  f"Title {i}", "") for i in range(1, count+1))


@pytest.mark.parametrize("body", (
    "",
    '<form id="logoutForm" method="post" action="/1717/Account/LogOff"></form>',
    LOGOUT + '<nav class="pagination"></nav>',
    LOGOUT + '<div class="JSProductRow-1"></div>',
    LOGOUT + row(1) + row(1),
    LOGOUT + '<div class="JSProductRow-1">',
))
def test_incomplete_is_not_empty(body):
    assert replay(body.encode()) is None


@pytest.mark.parametrize("status", (302, 401, 403, 429, 500))
def test_http_error_is_unknown(status):
    assert replay(LOGOUT.encode(), status=status) is None


def test_wrong_media_or_encoding_or_capability():
    assert replay(LOGOUT.encode(), media="application/json") is None
    assert replay(b"\xff") is None
    assert replay(LOGOUT.encode(), capability="search") is None
