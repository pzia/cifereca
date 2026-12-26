"""Pure descriptive parsing for Internet Archive, never an acquisition grant."""
import re
from datetime import date
from hashlib import sha256
import json
from urllib.parse import quote
from unicodedata import category

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
EDITION = re.compile(r"OL[1-9][0-9]*M\Z")
COLLECTION = "internetarchivebooks"
PAGE_SIZE = 20
MAX_PAGES = 100
FIELDS = ("identifier", "title", "creator", "publisher", "date", "language",
          "mediatype", "collection", "openlibrary_edition", "rights", "licenseurl",
          "access-restricted-item", "format")
LANGUAGES = {"en": "eng", "english": "eng", "fr": "fre", "french": "fre",
             "de": "ger", "german": "ger", "es": "spa", "spanish": "spa"}
SEARCH_FIELDS = {"all": None, "title": "title", "author": "creator",
                 "subject": "subject", "language": "language"}


def strings(value, limit=1024):
    values = value if type(value) is list else [value]
    return [v.strip() for v in values[:32] if type(v) is str and 0 < len(v) <= limit
            and v.strip() and not any(category(c) in {"Cc", "Cf", "Cs"} for c in v)]


def single(value, limit=1024):
    values = strings(value, limit)
    if type(value) is list and len(value) != 1:
        return None
    return values[0] if len(values) == 1 else None


def valid_id(value):
    return type(value) is str and ID.fullmatch(value) is not None


def search_params(query, field, page, english_only):
    if type(page) is not int or not 0 <= page < MAX_PAGES:
        raise ValueError("invalid_page")
    if type(field) is not str or field not in SEARCH_FIELDS:
        raise ValueError("unsupported_field")
    if (type(query) is not str or len(query) > 512
            or any(category(c) in {"Cc", "Cf", "Cs"} for c in query)):
        raise ValueError("invalid_query")
    query = query.strip()
    if len(query) < 2:
        raise ValueError("query_too_short")
    if field == "language":
        query = LANGUAGES.get(query.casefold(), query.casefold())
    literal = '"' + query.replace('\\', '\\\\').replace('"', '\\"') + '"'
    selector = SEARCH_FIELDS[field]
    clause = f"{selector}:{literal}" if selector else literal
    q = f"mediatype:texts AND collection:{COLLECTION} AND ({clause})"
    if english_only and field != "language":
        q += ' AND (language:eng OR language:en OR language:English)'
    return [("q", q), ("output", "json"), ("rows", str(PAGE_SIZE)),
            ("page", str(page + 1)), ("sort[]", "identifier asc"),
            *(("fl[]", name) for name in FIELDS)]


def publication(value):
    raw = single(value, 10)
    if raw is None:
        return None
    try:
        if re.fullmatch(r"[0-9]{4}", raw):
            date(int(raw), 1, 1)
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}", raw):
            date.fromisoformat(raw + "-01")
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
            date.fromisoformat(raw)
        else:
            return None
    except ValueError:
        return None
    return raw


def restriction(record):
    for key in ("access-restricted-item", "private", "nodownload", "is_dark"):
        if key in record and record[key] not in (False, "false", "0", 0):
            return True
    return False


def bibliography(record):
    if type(record) is not dict or not valid_id(record.get("identifier")):
        return None
    title = single(record.get("title"))
    if not title or record.get("mediatype") != "texts":
        return None
    if COLLECTION not in strings(record.get("collection")):
        return None
    edition = single(record.get("openlibrary_edition"), 40)
    return {"identifier": record["identifier"], "title": title,
            "author": "; ".join(strings(record.get("creator"))) or None,
            "publisher": "; ".join(strings(record.get("publisher"))) or None,
            "date": publication(record.get("date")),
            "languages": strings(record.get("language"), 80),
            "rights": strings(record.get("rights")),
            "licenses": strings(record.get("licenseurl")),
            "restricted": restriction(record),
            "edition": edition if edition and EDITION.fullmatch(edition) else None}


def inventory(payload, identifier):
    if type(payload) is not dict or "error" in payload:
        raise ValueError("metadata_unavailable")
    meta = payload.get("metadata")
    row = bibliography(meta)
    if row is None or row["identifier"] != identifier:
        raise ValueError("metadata_identity_mismatch")
    restricted = row["restricted"] or restriction(payload)
    files = payload.get("files")
    if type(files) is not list or len(files) > 2000:
        raise ValueError("file_inventory_unavailable")
    result = []
    seen = set()
    for entry in files:
        if type(entry) is not dict:
            raise ValueError("invalid_file_inventory")
        name = single(entry.get("name"), 256)
        if not name or name in seen:
            raise ValueError("ambiguous_file_inventory")
        seen.add(name)
        fmt = single(entry.get("format"), 80)
        if fmt not in {"EPUB", "Text PDF", "Image Container PDF", "PDF"}:
            continue
        size = entry.get("size")
        size = int(size) if type(size) is str and re.fullmatch(r"[0-9]{1,12}", size) else size
        size = size if type(size) is int and 0 < size <= 10**12 else None
        sha1 = entry.get("sha1")
        md5 = entry.get("md5")
        result.append({"name": name, "format": fmt, "size": size,
                       "sha1": sha1.lower() if type(sha1) is str and re.fullmatch(r"[0-9a-fA-F]{40}", sha1) else None,
                       "md5": md5.lower() if type(md5) is str and re.fullmatch(r"[0-9a-fA-F]{32}", md5) else None,
                       "source": single(entry.get("source"), 80),
                       "restricted": restricted or restriction(entry),
                       "safe_name": bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,255}", name)),
                       })
    return row, restricted, result


def edition_evidence(payload, edition, identifier):
    if (type(payload) is not dict or payload.get("key") != f"/books/{edition}"
            or payload.get("ocaid") != identifier):
        raise ValueError("edition_identity_unverified")
    return {"key": payload["key"], "title": single(payload.get("title")),
            "publish_date": single(payload.get("publish_date"), 100),
            "publishers": strings(payload.get("publishers")),
            "isbn_13": strings(payload.get("isbn_13"), 32),
            "isbn_10": strings(payload.get("isbn_10"), 32)}


# Initial, deliberately narrow evidence policy: the source explicitly claims
# CC0 worldwide. This does not certify uploader authority, file accessibility,
# absence of DRM or a Core acquisition admission.
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
_CC0_SPELLINGS = {CC0, CC0.rstrip("/"), CC0.replace("https:", "http:"),
                  CC0.replace("https:", "http:").rstrip("/")}
_MAX_FILE = 256 * 1024 * 1024


def _cc0_only(record, *, required):
    for key in ("licenseurl", "rights"):
        if key not in record:
            if key == "licenseurl" and required:
                return False
            continue
        value = record[key]
        if type(value) is not str or value not in _CC0_SPELLINGS:
            return False
    # Unknown territorial/access terms are not permissions.
    return not any(key in record for key in (
        "rightsstatement", "rightsstatements", "license", "territory",
        "territories", "access", "access-restrictions", "restricted",
        "encrypted", "drm"))


def _storage_host(value):
    host = single(value, 253)
    if host is None or host != host.lower():
        return None
    labels = host.split(".")
    if len(labels) < 3 or labels[-2:] != ["archive", "org"]:
        return None
    if any(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
           for label in labels):
        return None
    return host


def _delivery_routes(payload, identifier, name):
    d1 = _storage_host(payload.get("d1"))
    d2 = _storage_host(payload.get("d2"))
    directory = single(payload.get("dir"), 1024)
    server = _storage_host(payload.get("server")) if "server" in payload else None
    if (d1 is None or d2 is None or d1 == d2 or directory is None
            or re.fullmatch(r"/[0-9]{1,10}/items/" + re.escape(identifier), directory) is None
            or ("server" in payload and server not in (d1, d2))):
        return None
    quoted = quote(name, safe="")
    canonical = f"https://archive.org/download/{identifier}/{quoted}"
    allowed = (
        canonical,
        f"https://{d1}{directory}/{quoted}",
        f"https://{d2}{directory}/{quoted}",
    )
    if len(set(allowed)) != len(allowed):
        return None
    return canonical, allowed, {"d1": d1, "d2": d2, "dir": directory}, server


def delivery_candidates(payload, identifier):
    """Bind one exact file and its finite HTTPS routes to fresh MDAPI evidence."""
    _, restricted, files = inventory(payload, identifier)
    metadata = payload["metadata"]
    if restricted or not _cc0_only(metadata, required=True) or not _cc0_only(payload, required=False):
        return ()
    raw_by_name = {single(entry.get("name"), 256): entry for entry in payload["files"]}
    candidates = []
    for row in files:
        entry = raw_by_name[row["name"]]
        fmt = "epub" if row["format"] == "EPUB" else "pdf"
        if (row["restricted"] or not row["safe_name"]
                or not row["name"].lower().endswith("." + fmt)
                or row["size"] is None or row["size"] > _MAX_FILE
                or row["sha1"] is None or row["md5"] is None
                or row["source"] not in ("original", "derivative")
                or not _cc0_only(entry, required=False)):
            continue
        routes = _delivery_routes(payload, identifier, row["name"])
        if routes is None:
            continue
        canonical, allowed, route_evidence, server = routes
        evidence = {
            "identifier": identifier, "name": row["name"],
            "format": fmt, "upstream_format": row["format"],
            "source": row["source"], "size": row["size"],
            "sha1": row["sha1"], "md5": row["md5"], "declared_license": CC0,
            "url": canonical, "allowed_urls": allowed, **route_evidence,
        }
        token = sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=True).encode()).hexdigest()
        candidates.append(dict(evidence, server=server, evidence_id=token))
    return tuple(candidates)
