"""Aggregate marked backlog syntheses into budgeted domain-document PRs."""
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

try:
    from . import backlog_compaction as core
    from . import backlog_capitalization as capitalization
except ImportError:
    import backlog_compaction as core
    import backlog_capitalization as capitalization

Refusal = core.Refusal
require = core.require
MAX_ISSUES = 20
MAX_DOMAIN_TOKENS = 4_000


class DocsAPI(core.ReadOnlyAPI):
    def get(self, path):
        if path.startswith("https://api.github.com/search/issues?"):
            parsed = urllib.parse.urlsplit(path)
            query = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
            require(parsed.scheme == "https" and parsed.netloc == "api.github.com"
                    and parsed.path == "/search/issues" and set(query) == {"q", "sort", "order", "per_page", "page"},
                    "forbidden documentation search path")
            require(query.get("sort") == ["updated"] and query.get("order") == ["asc"]
                    and query.get("per_page") == ["100"] and query.get("page") == ["1"],
                    "invalid documentation search bounds")
            q = query.get("q", [""])[0]
            require(q.startswith("repo:" + core.REPO + " is:issue in:comments ")
                    and '"backlog-capitalization-synthesis-v1"' in q
                    and bool(re.search(r" updated:>=\d{4}-\d\d-\d\d(?: |$)", q)),
                    "invalid documentation search query")
            return self._request("GET", path, 200)
        return super().get(path)


def parse_synthesis(body, *, issue=None, comment_id=None):
    require(type(body) is str and len(body) <= capitalization.MAX_SYNTHESIS_CHARS,
            "invalid documented synthesis size")
    lines = body.splitlines()
    match = re.fullmatch(r"<!-- backlog-capitalization-synthesis-v1:([1-9]\d*):([0-9a-f]{64}) -->",
                         lines[0] if lines else "")
    require(match is not None, "invalid documented synthesis marker")
    n = int(match.group(1))
    require(issue is None or issue == n, "documented synthesis issue drift")
    domain = re.search(r"^- Domaine : `([a-z]+)`$", body, re.MULTILINE)
    status = re.search(r"^- Statut : `(active|historical|superseded)`$", body, re.MULTILINE)
    require(domain is not None and domain.group(1) in capitalization.DOMAINS and status is not None,
            "invalid documented synthesis domain or status")
    return {"issue": n, "comment_id": comment_id, "domain": domain.group(1),
            "status": status.group(1), "manifest_sha256": match.group(2),
            "marker": lines[0], "body": body}


def comment_pages(api, n):
    comments = []
    for page in range(1, core.MAX_PAGES + 1):
        batch = api.get(f"/issues/{n}/comments?per_page=100&page={page}")
        require(type(batch) is list and len(batch) <= 100, "invalid documented comments page")
        comments.extend(batch)
        if len(batch) < 100:
            return comments
    raise Refusal("documented comments pagination incomplete")


def collect_syntheses(api, since, *, issues=None):
    if issues is None:
        core.timestamp(since + "T00:00:00Z")
        q = (f"repo:{core.REPO} is:issue in:comments "
             f"\"backlog-capitalization-synthesis-v1\" updated:>={since}")
        path = "https://api.github.com/search/issues?" + urllib.parse.urlencode({
            "q": q, "sort": "updated", "order": "asc", "per_page": 100, "page": 1})
        response = api.get(path)
        require(type(response) is dict and type(response.get("total_count")) is int
                and 0 <= response["total_count"] <= 100
                and type(response.get("items")) is list
                and len(response["items"]) == response["total_count"],
                "documentation search incomplete or too broad")
        rows = response["items"]
    else:
        require(1 <= len(issues) <= MAX_ISSUES and len(set(issues)) == len(issues),
                "invalid documentation issue scope")
        rows = [{"number": n} for n in issues]
    rows = sorted(rows, key=lambda row: (row.get("updated_at", ""), row["number"]))[:MAX_ISSUES]
    entries = []
    seen = set()
    for row in rows:
        n = core.number(row["number"])
        for comment in comment_pages(api, n):
            body = comment.get("body")
            if not type(body) is str or not body.startswith(capitalization.SYNTHESIS_MARKER):
                continue
            require({key: comment.get("user", {}).get(key) for key in core.UNIT_BOT} == core.UNIT_BOT,
                    "unauthenticated documented synthesis")
            entry = parse_synthesis(body, issue=n, comment_id=core.number(comment.get("id")))
            require(comment["id"] not in seen, "duplicate documented synthesis")
            seen.add(comment["id"])
            entry["url"] = comment.get("html_url")
            require(type(entry["url"]) is str and entry["url"].startswith("https://"),
                    "invalid documented synthesis URL")
            entries.append(entry)
    return entries


def update_documents(root, entries):
    require(type(entries) is list and len(entries) <= MAX_ISSUES * 20,
            "invalid documentation entry count")
    require(len({entry["comment_id"] for entry in entries}) == len(entries),
            "duplicate documentation entry")
    grouped = {}
    for entry in entries:
        grouped.setdefault(entry["domain"], []).append(entry)
    updated = {}
    for domain, items in grouped.items():
        require(domain in capitalization.DOMAINS, "invalid documentation domain")
        path = root / f"{domain}.md"
        body = path.read_text() if path.exists() else f"# Capitalisations {domain}\n"
        changed = []
        for entry in sorted(items, key=lambda item: (item["issue"], item["comment_id"])):
            if entry["marker"] in body:
                continue
            body = body.rstrip() + "\n\n" + entry["body"].strip() + "\n"
            changed.append(entry["issue"])
        require(capitalization.estimated_tokens(body) <= MAX_DOMAIN_TOKENS,
                "documentation domain budget exceeded: " + domain)
        if changed:
            updated[path] = (body, changed)
    if updated:
        index_path = root.parent / "index.md"
        require(index_path.exists(), "documentation index missing")
        index = index_path.read_text()
        lines = index.splitlines()
        separators = [index for index, line in enumerate(lines) if line.startswith("| ---")]
        require(len(separators) == 1, "documentation index table drift")
        insertion = separators[0] + 1
        domains = sorted({path.stem for path in updated})
        for domain in reversed(domains):
            link = f"capitalizations/{domain}.md"
            if link not in index:
                lines.insert(insertion, f"| {domain} | [{domain}.md]({link}) | Synthèses automatiques |")
        index = "\n".join(lines) + "\n"
        require(capitalization.estimated_tokens(index) <= 2_000, "documentation index budget exceeded")
        updated[index_path] = (index, [])
    for path, (body, _) in updated.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return [{"path": str(path), "issues": changed} for path, (_, changed) in sorted(updated.items())]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since-days", type=int, default=35)
    parser.add_argument("--issues", default="")
    parser.add_argument("--root", default="docs/backlog/capitalizations")
    args = parser.parse_args(argv)
    try:
        require(1 <= args.since_days <= 90, "invalid documentation lookback")
        issues = None
        if args.issues:
            require(bool(re.fullmatch(r"[1-9]\d*(?:,[1-9]\d*){0,19}", args.issues)),
                    "invalid documentation issue list")
            issues = [int(value) for value in args.issues.split(",")]
        since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=args.since_days)).strftime("%Y-%m-%d")
        api = DocsAPI(os.environ.get("GITHUB_TOKEN", ""))
        api.remaining = capitalization.MAX_API_REQUESTS
        entries = collect_syntheses(api, since, issues=issues)
        files = update_documents(Path(args.root), entries)
        value = {"status": "DOCUMENTATION_UPDATED" if files else "DOCUMENTATION_UNCHANGED",
                 "changed": bool(files), "files": files,
                 "syntheses": sum(len(file["issues"]) for file in files),
                 "github_requests": capitalization.MAX_API_REQUESTS - api.remaining,
                 "github_rate_limit": api.rate_limit, "github_rate_remaining": api.rate_remaining}
        print(json.dumps(value, ensure_ascii=False, sort_keys=True))
        return 0
    except Refusal as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError, RecursionError, OSError):
        print("REFUSED: malformed input or response", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
