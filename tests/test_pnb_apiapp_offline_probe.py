import json
import pytest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location("pnb_apiapp_offline_probe", Path(__file__).resolve().parents[1] / "scripts/pnb_apiapp_offline_probe.py")
probe_module = module_from_spec(spec)
spec.loader.exec_module(probe_module)
inspect_response = probe_module.inspect_response
MAX_BYTES = probe_module.MAX_BYTES


def probe(kind, rows):
    return inspect_response(json.dumps({"begin" if kind == "libraries" else "loans": rows}).encode(), kind)


def library(url="https://library.invalid/api"):
    return {"libraryGLN": "1234567890123", "libraryName": "Synthetic",
            "libraryWebServiceOperator": "PROVIDER", "libraryWebServiceURL": url}


def test_library_structural_observation_and_duplicate():
    result = probe("libraries", [library()])
    assert result == {"kind": "libraries", "status": "structurally_observed",
                      "coverage": "unknown", "accepted": 1, "rejected": 0}
    result = probe("libraries", [library(), library()])
    assert result["status"] == "unqualified" and result["rejected"] == 1


@pytest.mark.parametrize("url", ("http://library.invalid/api", "https://u:p@library.invalid/api",
                                  "https://library.invalid:8443/api", "https://library.invalid/a#x",
                                  "https://library.invalid/a\n", "file:///etc/passwd"))
def test_reject_unsafe_coordinates(url):
    assert probe("libraries", [library(url)])["rejected"] == 1


@pytest.mark.parametrize("kind", ("libraries", "loans"))
def test_empty_is_not_absence(kind):
    result = probe(kind, [])
    assert result["accepted"] == 0 and result["coverage"] == "unknown"


def test_signed_loan_observation_no_secret_or_rights():
    result = probe("loans", [{"standardTitle": "Private Title",
                              "loanhLink": "https://library.invalid/loan?token=SYNTHETIC"}])
    assert result["accepted"] == 1 and result["coverage"] == "unknown"
    assert "SYNTHETIC" not in repr(result) and "Private Title" not in repr(result)


@pytest.mark.parametrize("data", (b"{}", b"{", b"\xff", b"x" * (MAX_BYTES + 1)))
def test_bad_response_is_unqualified(data):
    result = inspect_response(data, "loans")
    assert result["status"] == "unqualified" and result["coverage"] == "unknown"
