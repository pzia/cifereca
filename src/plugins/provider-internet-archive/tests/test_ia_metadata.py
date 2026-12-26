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


def _file(**changes):
    return dict({"name": "sample.pdf", "format": "Text PDF", "source": "derivative",
                 "size": "123", "sha1": "a" * 40, "md5": "b" * 32}, **changes)


def _delivery(**changes):
    from ia_metadata import CC0
    return {
        "metadata": book(licenseurl=CC0),
        "files": [_file(**changes)],
        "d1": "ia903205.us.archive.org",
        "d2": "ia803205.us.archive.org",
        "dir": "/16/items/sample-book",
        "server": "ia903205.us.archive.org",
    }


def test_exact_candidates_remain_evidence_only():
    from ia_metadata import delivery_candidates
    payload = _delivery()
    payload["files"].append(_file(name="sample book.epub", format="EPUB"))
    candidates = delivery_candidates(payload, "sample-book")
    assert len(candidates) == 2
    assert candidates[0]["url"] == "https://archive.org/download/sample-book/sample.pdf"
    assert candidates[0]["allowed_urls"] == (
        "https://archive.org/download/sample-book/sample.pdf",
        "https://ia903205.us.archive.org/16/items/sample-book/sample.pdf",
        "https://ia803205.us.archive.org/16/items/sample-book/sample.pdf",
    )
    assert candidates[1]["url"].endswith("/sample%20book.epub")
    assert {x["format"] for x in candidates} == {"epub", "pdf"}
    assert candidates[0]["evidence_id"] != candidates[1]["evidence_id"]
    assert delivery_candidates(payload, "sample-book") == candidates
    payload["files"][0]["sha1"] = "c" * 40
    assert delivery_candidates(payload, "sample-book")[0]["evidence_id"] != candidates[0]["evidence_id"]


def test_storage_route_change_changes_evidence():
    from ia_metadata import delivery_candidates
    original = delivery_candidates(_delivery(), "sample-book")[0]
    changed = _delivery()
    changed["d1"] = "ia999999.us.archive.org"
    changed["server"] = "ia999999.us.archive.org"
    candidate = delivery_candidates(changed, "sample-book")[0]
    assert candidate["evidence_id"] != original["evidence_id"]
    assert candidate["allowed_urls"][1] == (
        "https://ia999999.us.archive.org/16/items/sample-book/sample.pdf"
    )


def test_server_alias_change_does_not_change_evidence():
    from ia_metadata import delivery_candidates
    original = delivery_candidates(_delivery(), "sample-book")[0]
    changed = _delivery()
    changed["server"] = changed["d2"]
    candidate = delivery_candidates(changed, "sample-book")[0]
    assert candidate["evidence_id"] == original["evidence_id"]
    assert candidate["allowed_urls"] == original["allowed_urls"]
    assert candidate["server"] == changed["d2"]


@pytest.mark.parametrize("changes", [
    {"d2": "ia999999.us.archive.org"},
    {"dir": "/17/items/sample-book"},
])
def test_other_storage_route_changes_change_evidence(changes):
    from ia_metadata import delivery_candidates
    original = delivery_candidates(_delivery(), "sample-book")[0]
    changed = _delivery()
    changed.update(changes)
    candidate = delivery_candidates(changed, "sample-book")[0]
    assert candidate["evidence_id"] != original["evidence_id"]
    assert candidate["allowed_urls"] != original["allowed_urls"]


@pytest.mark.parametrize("changes", [
    {"d1": None}, {"d1": "example.com"}, {"d1": "https://ia903205.us.archive.org"},
    {"d1": "ia903205.us.archive.org:443"}, {"d2": "ia903205.us.archive.org"},
    {"d2": "127.0.0.1"}, {"dir": None}, {"dir": "/16/items/other"},
    {"dir": "/16/items/sample-book/extra"}, {"dir": "/16/items/../sample-book"},
    {"dir": "https://ia903205.us.archive.org/16/items/sample-book"},
    {"server": "example.com"}, {"server": "ia803206.us.archive.org"},
])
def test_storage_route_refusals(changes):
    from ia_metadata import delivery_candidates
    payload = _delivery()
    payload.update(changes)
    assert delivery_candidates(payload, "sample-book") == ()


@pytest.mark.parametrize("changes", [
    {"name": "../sample.pdf"}, {"name": "sample.epub"},
    {"size": "268435457"}, {"size": "0"}, {"sha1": None},
    {"md5": "wrong"}, {"private": "true"}, {"drm": "unknown"},
    {"rights": "all rights reserved"}, {"source": "unknown"},
    {"licenseurl": "https://creativecommons.org/licenses/by/4.0/"},
])
def test_file_refusals(changes):
    from ia_metadata import delivery_candidates
    assert delivery_candidates(_delivery(**changes), "sample-book") == ()


@pytest.mark.parametrize("changes", [
    {"licenseurl": None}, {"licenseurl": ["https://creativecommons.org/publicdomain/zero/1.0/"]},
    {"licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
    {"rights": "US public domain"}, {"territory": "US"},
    {"access-restricted-item": "true"}, {"private": "true"},
])
def test_item_refusals(changes):
    from ia_metadata import delivery_candidates
    payload = _delivery()
    payload["metadata"].update(changes)
    assert delivery_candidates(payload, "sample-book") == ()


def test_absent_license_not_inferred_from_date():
    from ia_metadata import delivery_candidates
    payload = _delivery()
    del payload["metadata"]["licenseurl"]
    payload["metadata"]["date"] = "1850"
    assert delivery_candidates(payload, "sample-book") == ()
