"""Opt-in, structural API App prototype; no network, authentication or rights.

Input is one existing local JSON response. Output is counts only, never
URLs, tokens, titles or borrower data. Coverage is deliberately unknown.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

MAX_BYTES = 2_000_000
MAX_ROWS = 1000


def _https_url(value: object) -> bool:
    if (type(value) is not str or not 1 <= len(value) <= 8192
            or any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in value)):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and bool(url.hostname)
                and url.username is None and url.password is None
                and url.port in (None, 443) and not url.fragment)
    except ValueError:
        return False


def _text(value: object) -> bool:
    return type(value) is str and 0 < len(value.strip()) <= 1024


def inspect_response(data: bytes, kind: str) -> dict:
    result = {"kind": kind, "status": "unqualified", "coverage": "unknown",
              "accepted": 0, "rejected": 0}
    if kind not in ("libraries", "loans"):
        raise ValueError("unsupported_probe_kind")
    if type(data) is not bytes or not 0 < len(data) <= MAX_BYTES:
        return result
    try:
        payload = json.loads(data.decode("utf-8", errors="strict"))
    except (ValueError, RecursionError):
        return result
    key = "begin" if kind == "libraries" else "loans"
    rows = payload.get(key) if type(payload) is dict else None
    if type(rows) is not list or len(rows) > MAX_ROWS:
        return result
    seen = set()
    for row in rows:
        accepted = False
        if type(row) is dict:
            if kind == "libraries":
                gln = row.get("libraryGLN")
                accepted = (type(gln) is str and re.fullmatch(r"[0-9]{13}", gln) is not None
                            and gln not in seen and _text(row.get("libraryName"))
                            and row.get("libraryWebServiceOperator") == "PROVIDER"
                            and _https_url(row.get("libraryWebServiceURL")))
                if accepted:
                    seen.add(gln)
            else:
                accepted = (_text(row.get("standardTitle"))
                            and _https_url(row.get("loanhLink")))
        result["accepted" if accepted else "rejected"] += 1
    result["status"] = "structurally_observed" if not result["rejected"] else "unqualified"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("libraries", "loans"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    with args.file.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    print(json.dumps(inspect_response(data, args.kind), sort_keys=True))


if __name__ == "__main__":
    main()
