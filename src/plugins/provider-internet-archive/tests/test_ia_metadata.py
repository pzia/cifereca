import pytest
from ia_metadata import bibliography, edition_evidence, inventory, publication, search_params


def book(**kwargs):
    return dict(identifier="sample-book", title="A sample", mediatype="texts",
                collection=["internetarchivebooks"], **kwargs)


@pytest.mark.parametrize("page", [-1, 100, True, 1.0, "1"])
def test_bad_page(page):
    with pytest.raises(ValueError, match="invalid_page"):
        search_params("sample", "all", page, True)


def test_literal_and_page():
    params = dict(search_params('x" OR *:*', "title", 2, True))
    assert params["page"] == "3"
    assert 'title:"x\\" OR *:*"' in params["q"]
    assert "language:eng" in params["q"]
    assert "language:eng" in dict(search_params("en", "language", 0, True))["q"].replace('"', '')


@pytest.mark.parametrize("value", ["0000", "2020-02-30", "2020-13", "2020-01-01T00:00:00Z", ["1900", "1901"]])
def test_invalid_date(value):
    assert publication(value) is None


def test_edition_and_restriction():
    row = bibliography(book(openlibrary_edition="OL123M", language=["eng"],
                            rights="Public domain claimed", **{"access-restricted-item": "true"}))
    assert row["edition"] == "OL123M" and row["restricted"]
    assert row["languages"] == ["eng"]
    assert bibliography(dict(book(), identifier="../evil")) is None
    assert bibliography(dict(book(), collection=["other"])) is None


def test_file_evidence_is_not_grant():
    _, restricted, files = inventory({"metadata": book(), "files": [
        {"name": "a.pdf", "format": "Text PDF", "size": "1024", "sha1": "a"*40},
        {"name": "../b.epub", "format": "EPUB", "private": "true"},
        {"name": "c.pdf", "format": "ACS Encrypted PDF"}]}, "sample-book")
    assert not restricted and len(files) == 2
    assert files[0]["size"] == 1024 and files[0]["sha1"] == "a"*40
    assert files[1]["restricted"] and not files[1]["safe_name"]
    assert "url" not in files[0]


def test_ambiguous_or_mismatched_metadata():
    with pytest.raises(ValueError, match="identity"):
        inventory({"metadata": book(), "files": []}, "another")
    with pytest.raises(ValueError, match="ambiguous"):
        inventory({"metadata": book(), "files": [{"name": "a"}, {"name": "a"}]}, "sample-book")


def test_openlibrary_reciprocal_binding():
    data = {"key": "/books/OL123M", "ocaid": "sample-book", "title": "Original edition"}
    assert edition_evidence(data, "OL123M", "sample-book")["title"] == "Original edition"
    with pytest.raises(ValueError, match="identity"):
        edition_evidence(data, "OL123M", "other")
