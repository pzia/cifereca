#!/usr/bin/env python3
"""#8564: unitary verified staging, reconciliation and deferred review."""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections import Counter

REPO = "pzia/cifereca"
API = "https://api.github.com/repos/" + REPO
DOCS = ("AGENTS.md", "BACKLOG.md", *(".agents/roles/" + n + ".md" for n in
        ("README", "backlog", "cicd", "core", "focus", "plugins", "ux")),
        "docs/AGENT-DELIVERY-POLICY.md", "docs/CORE-P1-3913-DIAGNOSTIC-TOOLS.md",
        "docs/TEST-ORGANIZATION.md", "docs/BACKLOG-COMPACTION.md")
SHA = re.compile(r"[0-9a-f]{40}\Z")
REFERENCE = re.compile(r"https?://[^\s<>()\]\`]+|(?<![\w/])#\d+\b")
MAX_PAGES = 20
MAX_API_REQUESTS = 300
STAGE_LIMIT = 8 * 1024 * 1024

class Refusal(Exception):
    """Fixed diagnostic only; never include issue or plan contents."""

def require(condition, reason):
    if not condition:
        raise Refusal(reason)

def sha256(data):
    return hashlib.sha256(data).hexdigest()

def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")

def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: require(False, "invalid JSON constant"))
    except (ValueError, UnicodeError, RecursionError):
        raise Refusal("invalid JSON") from None

def exact_keys(obj, keys):
    require(type(obj) is dict and set(obj) == set(keys), "unknown or missing plan field")

def number(value):
    require(type(value) is int and 0 < value < 2**53, "invalid issue/comment id")
    return value

def issue_numbers(values, limit=3):
    require(type(values) is list and 1 <= len(values) <= limit,
            "corpus issue limit exceeded")
    for value in values:
        number(value)
    require(len(set(values)) == len(values), "duplicate issue")
    return values

def metrics(texts):
    chars = sum(len(t) for t in texts)
    size = sum(len(t.encode("utf-8")) for t in texts)
    return {"characters": chars, "bytes": size, "tokens_estimated": (size + 3) // 4}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Refusal("unexpected API redirect")

class ReadOnlyAPI:
    def __init__(self, token):
        require(bool(token), "missing read token")
        self.token = token
        self.remaining = MAX_API_REQUESTS
        self.rate_remaining = None  # Reported by GitHub; separate from the local safety budget.
        self.rate_limit = None
        self.rate_reset_at = None
        self.opener = urllib.request.build_opener(NoRedirect())

    def get(self, path):
        flow = re.fullmatch(r"/issues\?state=closed&sort=updated&direction=asc&per_page=5&since=(\d{4}-\d\d-\d\dT\d\d%3A\d\d%3A\d\dZ)&page=[1-9]\d{0,3}", path)
        if flow:
            timestamp(flow.group(1).replace("%3A", ":"))
        active = re.fullmatch(r"/issues\?state=open&sort=created&direction=asc&per_page=100&page=[1-9]\d{0,3}", path)
        require(bool(flow) or bool(active) or path in ("", "/git/ref/heads/main") or re.fullmatch(
            r"/issues\?state=closed&sort=created&direction=asc&per_page=5&page=[1-9]\d{0,3}", path) or re.fullmatch(
            r"/issues/[1-9]\d*(?:/(?:comments|sub_issues)\?per_page=100&page=[1-9]\d*)?", path),
            "forbidden API path")
        return self._request("GET", path, 200)

    def _request(self, method, path, status, payload=None):
        require(self.remaining > 0, "API request budget exhausted")
        self.remaining -= 1
        url = path if path.startswith("https://api.github.com/") else API + path
        req = urllib.request.Request(url, method=method,
            data=None if payload is None else encode(payload), headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with self.opener.open(req, timeout=30) as response:
                require(response.status == status, "unexpected API status")
                headers = getattr(response, "headers", {})
                available = headers.get("X-RateLimit-Remaining")
                self.rate_remaining = int(available) if (
                    isinstance(available, str) and re.fullmatch(r"[0-9]{1,9}", available)) else None
                limit = headers.get("X-RateLimit-Limit")
                self.rate_limit = int(limit) if (
                    isinstance(limit, str) and re.fullmatch(r"[0-9]{1,9}", limit)) else None
                reset = headers.get("X-RateLimit-Reset")
                self.rate_reset_at = int(reset) if (
                    isinstance(reset, str) and re.fullmatch(r"[0-9]{1,12}", reset)) else None
                raw = response.read(16 * 1024 * 1024 + 1)
            require(len(raw) <= 16 * 1024 * 1024, "API response too large")
            if status == 204:
                require(not raw, "unexpected delete response")
                return None
            return strict_json(raw)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise Refusal("GitHub request failed; do not retry mutations") from None

class WriteAPI(ReadOnlyAPI):
    """Fixed issue mutation endpoints; staging must be verified first."""
    def mark(self, pilot, marker):
        require(marker.startswith((UNIT_ADMITTED, UNIT_DONE, UNIT_PURGE_START, UNIT_PURGED, UNIT_RESTORE_START, UNIT_RESTORED))
                or (pilot == 3205 and LEGACY_3205_PURGE_ENABLED
                    and marker.startswith((LEGACY_3205_START, LEGACY_3205_PURGED))),
                "invalid staging marker")
        return self._request("POST", f"/issues/{number(pilot)}/comments", 201, {"body": marker})

    def replace_body(self, n, body):
        return self._request("PATCH", f"/issues/{number(n)}", 200, {"body": body})

    def replace_comment(self, comment_id, body):
        return self._request("PATCH", f"/issues/comments/{number(comment_id)}", 200, {"body": body})

def active_reference_guard(api, target, *, reserve=0, review=None, current=None):
    """Fail closed on active issue/PR conversation references before FLUX writes.

    Two complete bounded observations, including native children and comments.
    No search-index dependency, no logs of source text. Not an atomic REST lock:
    procedural quiescence remains necessary through the subsequent writer.
    """
    target = number(target)
    require(type(reserve) is int and reserve >= 0, "invalid active reference reserve")
    # V1 only: exact, reviewed textual references with durable canonical evidence.
    # Native relations remain non-waivable. No review means the original refusal.
    expected = None
    if review is not None:
        exact_keys(review, ("main_sha", "reviewed", "references", "evidence"))
        checked_sha(current)
        require(review["main_sha"] == current and review["reviewed"] is True,
                "active reference review main or authorization drift")
        evidence = review["evidence"]
        require(type(evidence) is list and 0 < len(evidence) <= 30,
                "active reference evidence missing")
        paths = set()
        for entry in evidence:
            exact_keys(entry, ("path", "sha256"))
            path = entry["path"]
            require(type(path) is str and path not in paths
                    and sha256(canonical_evidence(current, path)) == entry["sha256"],
                    "active reference evidence drift")
            paths.add(path)
        refs = review["references"]
        require(type(refs) is list and 0 < len(refs) <= 100,
                "invalid active reference review scope")
        expected = {}
        for entry in refs:
            exact_keys(entry, ("number", "comment_id", "body_sha256", "evidence_paths"))
            source = number(entry["number"])
            cid = entry["comment_id"]
            if cid is not None:
                number(cid)
            key = (source, cid)
            digest = entry["body_sha256"]
            linked = entry["evidence_paths"]
            require(source != target and key not in expected and type(digest) is str
                    and bool(re.fullmatch(r"[0-9a-f]{64}", digest))
                    and type(linked) is list and bool(linked)
                    and all(type(p) is str and p in paths for p in linked),
                    "invalid active reference review entry")
            expected[key] = digest

    def on_match(key, digest):
        require(expected is not None and key in expected, "active incoming reference")
        require(digest == expected[key], "active reference review source drift")

    def finish(matched):
        require(expected is None or set(matched) == set(expected), "active reference review scope drift")

    _active_reference_observations(api, target, reserve=reserve, on_match=on_match, finish=finish)
    if expected is not None:
        require(type(api.remaining) is int and api.remaining > reserve,
                "active reference budget insufficient")
        ref = api.get("/git/ref/heads/main")
        require(ref.get("ref") == "refs/heads/main" and ref.get("object", {}).get("sha") == current,
                "active reference review main or authorization drift")


def _active_reference_observations(api, target, *, reserve, on_match, finish):
    """Single scanner for the writer guard and the non-authorizing inventory."""
    target = number(target)
    require(type(reserve) is int and reserve >= 0, "invalid active reference reserve")
    pattern = re.compile(r"(?:#|/issues/)" + str(target) + r"(?!\d)", re.IGNORECASE)
    def get(path):
        require(type(api.remaining) is int and api.remaining > reserve,
                "active reference budget insufficient")
        return api.get(path)

    def pages(path):
        rows = []
        for page in range(1, MAX_PAGES + 1):
            batch = get(path + str(page))
            require(type(batch) is list and len(batch) <= 100,
                    "invalid active reference page")
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise Refusal("active reference pagination incomplete")

    def unique(rows, key):
        require(all(type(row) is dict for row in rows), "invalid active reference row")
        ids = [number(row.get(key)) for row in rows]
        require(len(ids) == len(set(ids)), "active reference pagination drift")
        return ids

    def check_text(body, key, matched):
        require(body is None or type(body) is str, "invalid active reference text")
        if pattern.search(body or ""):
            digest = sha256(body.encode("utf-8"))
            on_match(key, digest)
            require(len(matched) < 100 and key not in matched,
                    "active reference inventory limit or duplicate")
            matched[key] = digest

    def scan():
        matched = {}
        rows = pages("/issues?state=open&sort=created&direction=asc&per_page=100&page=")
        unique(rows, "number")
        observed = []
        comment_count = 0
        native_count = 0
        for row in rows:
            n = number(row["number"])
            require(row.get("state") == "open" and n != target,
                    "active reference scope drift")
            check_text(row.get("body"), (n, None), matched)
            count = row.get("comments")
            require(type(count) is int and count >= 0, "invalid active comment count")
            # Both independent inventories attest the comment count. A zero
            # count needs no empty comments request; a new comment changes the
            # observed inventory, and nonzero counts still require full reads.
            comments = pages(f"/issues/{n}/comments?per_page=100&page=") if count else []
            unique(comments, "id")
            require(len(comments) == count, "active reference pagination drift")
            comment_count += len(comments)
            for comment in comments:
                require(type(comment.get("body")) is str, "invalid active reference text")
                check_text(comment["body"], (n, comment["id"]), matched)
            children = []
            if "pull_request" not in row:
                summary = row.get("sub_issues_summary")
                require(type(summary) is dict and type(summary.get("total")) is int
                        and summary["total"] >= 0, "active relation metadata missing")
                if summary["total"]:
                    children = pages(f"/issues/{n}/sub_issues?per_page=100&page=")
                    child_ids = unique(children, "number")
                    require(len(children) == summary["total"], "active relation pagination drift")
                    require(target not in child_ids, "active incoming reference")
            native_count += len(children)
            observed.append((row, sorted(comments, key=lambda x: x["id"]),
                             sorted(children, key=lambda x: x["number"])))
        finish(matched)
        references = [{"number": n, "comment_id": cid, "body_sha256": digest}
                      for (n, cid), digest in sorted(matched.items(),
                          key=lambda item: (item[0][0], item[0][1] or 0))]
        return {"inventory_sha256": fingerprint(observed), "objects": len(rows),
                "comments": comment_count, "native_children": native_count,
                "references": references}

    first = scan()
    require(first == scan(), "active reference observation drift")
    return first


def active_reference_inventory(api, target, *, reserve=0):
    """Read-only bounded observation; returns hashes and IDs, never authorization or text."""
    require(type(api) is ReadOnlyAPI, "active reference inventory requires read-only port")
    return _active_reference_observations(api, target, reserve=reserve,
                                          on_match=lambda key, digest: None,
                                          finish=lambda matched: None)


def issue_data(api, n, closed=True):
    path = "/issues/" + str(number(n))
    issue = api.get(path)
    require(type(issue) is dict and issue.get("number") == n
            and "pull_request" not in issue, "not a repository issue")
    states = ("open", "closed") if closed is None else (("closed",) if closed else ("open",))
    require(issue.get("state") in states, "unexpected issue state")
    require(type(issue.get("body")) is str or issue.get("body") is None, "invalid issue body")
    return issue

def scan_snapshot(api, n, closed=True):
    first = issue_data(api, n, closed=closed)
    comments = []
    for page in range(1, MAX_PAGES + 1):
        batch = api.get("/issues/%d/comments?per_page=100&page=%d" % (n, page))
        require(type(batch) is list and len(batch) <= 100, "invalid comments page")
        comments.extend(batch)
        if len(batch) < 100:
            break
    else:
        raise Refusal("pagination limit reached")
    ids = []
    for c in comments:
        require(type(c) is dict and type(c.get("body")) is str, "invalid comment")
        ids.append(number(c.get("id")))
    require(len(set(ids)) == len(ids), "duplicate comment during pagination")
    last = issue_data(api, n, closed=closed)
    require(len(comments) == first.get("comments"), "issue changed during scan")
    return first, last, sorted(comments, key=lambda c: c["id"])

def issue_timestamp_only(before, after):
    left, right = dict(before), dict(after)
    old, new = left.pop("updated_at", None), right.pop("updated_at", None)
    return (left == right and old is not None and new is not None
            and timestamp(old) <= timestamp(new))

def snapshot(api, n, closed=True):
    # A bounded full reread handles delayed issue updated_at after comment writes.
    # Never normalize the returned snapshot or retry substantive drift.
    prior_issue = prior_comments = None
    for _ in range(3):
        first, last, comments = scan_snapshot(api, n, closed)
        if prior_issue is not None:
            require((first == prior_issue or issue_timestamp_only(prior_issue, first))
                    and comments == prior_comments, "issue changed during scan")
        if first == last:
            return {"issue": last, "comments": comments}
        require(issue_timestamp_only(first, last), "issue changed during scan")
        prior_issue, prior_comments = last, comments
    raise Refusal("unstable issue timestamp during scan")

def fingerprint(snap):
    return sha256(encode(snap))

def issue_texts(snap):
    return [snap["issue"]["body"] or "", *(c["body"] for c in snap["comments"])]

def audit_issue(snap):
    return {"number": snap["issue"]["number"], "snapshot_sha256": fingerprint(snap),
            "metrics": metrics(issue_texts(snap)),
            "body_sha256": sha256((snap["issue"]["body"] or "").encode("utf-8")),
            "comments": [{"id": c["id"], "body_sha256": sha256(c["body"].encode("utf-8")),
                          "metrics": metrics([c["body"]])} for c in snap["comments"]]}

def git(*args):
    try:
        return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        raise Refusal("Git read failed") from None

def head():
    ref = git("rev-parse", "HEAD").decode("ascii").strip()
    require(bool(SHA.fullmatch(ref)), "invalid checkout HEAD")
    return ref

def doc_texts(ref):
    require(type(ref) is str and bool(SHA.fullmatch(ref)), "invalid document SHA")
    result = {}
    for path in DOCS:
        # Only the new runbook may be absent from the pre-project baseline.
        if path == DOCS[-1] and not git("ls-tree", ref, "--", path):
            result[path] = ""
        else:
            result[path] = git("show", ref + ":" + path).decode("utf-8")
    return result

def doc_report(docs):
    duplicates = Counter()
    for body in docs.values():
        duplicates.update(set(p.strip() for p in re.split(r"\n\s*\n", body)
                              if len(p.strip()) >= 100))
    return {"metrics": metrics(list(docs.values())),
            "files": {p: {"sha256": sha256(t.encode("utf-8")), "metrics": metrics([t])}
                      for p, t in docs.items()},
            "duplicate_paragraph_candidates": [
                {"sha256": sha256(p.encode("utf-8")), "copies": n, "characters": len(p)}
                for p, n in sorted(duplicates.items()) if n > 1]}

def timestamp(value):
    require(type(value) is str and bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value)),
            "invalid UTC time")
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Refusal("invalid UTC time") from None

def expected_change(before, after, *, body=None, comment=None, marker=None):
    """Only permit our expected body/comment mutation and server timestamps."""
    wanted = dict(before["issue"])
    observed = dict(after["issue"])
    wanted.pop("updated_at", None)
    observed.pop("updated_at", None)
    comments = [dict(c) for c in before["comments"]]
    actual = [dict(c) for c in after["comments"]]
    if body is not None:
        wanted["body"] = body
    if comment is not None:
        cid, replacement = comment
        target = next(c for c in comments if c["id"] == cid)
        target["body"] = replacement
        target.pop("updated_at", None)
        next(c for c in actual if c["id"] == cid).pop("updated_at", None)
    if marker is not None:
        matches = [c for c in after["comments"] if c["id"] == marker["id"]]
        require(len(matches) == 1 and matches[0]["body"] == marker["body"]
                and all(c["id"] != marker["id"] for c in comments), "consumption marker not verified")
        comments.append(matches[0])
        wanted["comments"] += 1
    require(wanted == observed and sorted(comments, key=lambda c: c["id"]) == actual,
            "unexpected post-mutation state; stop")


OWNER_ID = 11092036
def public_projection(snap):
    """Public text and provenance, not a raw REST dump."""
    issue = snap["issue"]
    def author(obj):
        user = obj.get("user")
        require(type(user) is dict and type(user.get("login")) is str, "unknown author")
        return {"login": user["login"], "id": number(user["id"])}
    result = {"issue": {k: issue[k] for k in ("id", "number", "title", "body",
              "state", "state_reason", "created_at", "updated_at", "closed_at", "html_url")},
              "comments": []}
    result["issue"]["author"] = author(issue)
    result["issue"]["labels"] = sorted(label["name"] for label in issue["labels"])
    for c in snap["comments"]:
        result["comments"].append({**{k: c[k] for k in
            ("id", "body", "html_url", "created_at", "updated_at")}, "author": author(c)})
    # A heuristic is not a DLP guarantee. Exact Backlog public-scope approval is mandatory.
    secret = re.compile(r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16}|Bearer\s+[A-Za-z0-9._~+/-]{20,})")
    require(not any(secret.search(x) for x in [issue["title"], *issue_texts(snap)]),
            "possible secret; staging refused")
    return result

STAGE_PREFIX = "refs/heads/staging/backlog/p0-"
def stage_ref(n):
    if type(n) is str:
        require(n in ("cursor-v2", "flow-cursor-v1", "nightly-cursor-v1", "nightly-flux-admission-v1", "capitalization-cursor-v1") or bool(re.fullmatch(r"issue-[1-9]\d*-[0-9a-f]{64}", n)), "invalid unit staging key")
        return "refs/heads/staging/backlog/" + n
    return STAGE_PREFIX + str(number(n))

def checked_sha(value):
    require(type(value) is str and bool(SHA.fullmatch(value)), "invalid Git SHA")
    return value

class GitStage:
    """Isolated bare repo, fixed remote, no credentials in argv, leases on both writes."""
    def __init__(self, directory, token=None):
        self.directory = directory
        self.remote = "https://github.com/" + REPO + ".git"
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": directory,
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                    "GIT_AUTHOR_NAME": "Backlog staging", "GIT_AUTHOR_EMAIL": "staging@invalid",
                    "GIT_COMMITTER_NAME": "Backlog staging", "GIT_COMMITTER_EMAIL": "staging@invalid"}
        if token:
            auth = base64.b64encode(("x-access-token:" + token).encode()).decode("ascii")
            self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                            GIT_CONFIG_VALUE_0="Authorization: Basic " + auth)
        self.run("init", "--bare", "--quiet")

    def run(self, *args, data=None):
        try:
            return subprocess.run(["git", "-C", self.directory, *args], input=data,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                env=self.env, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            raise Refusal("Git staging operation failed; do not retry mutations") from None

    def remote_head(self, n):
        ref = stage_ref(n)
        lines = self.run("ls-remote", "--refs", self.remote, ref).splitlines()
        if not lines:
            return None
        require(len(lines) == 1, "ambiguous staging ref")
        digest, name = lines[0].decode("ascii").split("\t")
        require(name == ref, "wrong staging ref")
        return checked_sha(digest)

    def make_commit(self, raw):
        require(0 < len(raw) <= STAGE_LIMIT, "staging corpus too large")
        blob = self.run("hash-object", "-w", "--stdin", data=raw).strip()
        tree = self.run("mktree", data=b"100644 blob " + blob + b"\tmanifest.json\n").strip()
        return checked_sha(self.run("commit-tree", tree.decode("ascii"),
                           data=b"Temporary backlog staging\n").decode("ascii").strip())

    def read_commit(self, commit):
        checked_sha(commit)
        require(self.run("rev-list", "--count", commit).strip() == b"1", "staging has ancestry")
        tree = self.run("ls-tree", commit).strip()
        require(bool(re.fullmatch(rb"100644 blob [0-9a-f]{40}\tmanifest\.json", tree)), "unexpected staging tree")
        size = int(self.run("cat-file", "-s", commit + ":manifest.json").strip())
        require(0 < size <= STAGE_LIMIT, "invalid staged size")
        raw = self.run("show", commit + ":manifest.json")
        require(0 < len(raw) <= STAGE_LIMIT, "invalid staged size")
        return raw

    def read_remote(self, n, commit):
        require(self.remote_head(n) == checked_sha(commit), "staging ref drift")
        self.run("fetch", "--no-tags", self.remote, stage_ref(n))
        require(self.run("rev-parse", "FETCH_HEAD").decode().strip() == commit, "staging fetch drift")
        require(self.remote_head(n) == commit, "staging ref drift")
        return self.read_commit(commit)

    def publish(self, n, raw):
        require(type(n) is str and n.startswith("issue-"), "legacy staging is read-only")
        require(self.remote_head(n) is None, "staging already exists")
        commit = self.make_commit(raw)
        ref = stage_ref(n)
        self.run("push", "--force-with-lease=" + ref + ":", self.remote, commit + ":" + ref)
        # Fetch in a distinct empty object store: verification cannot use local cached content.
        with tempfile.TemporaryDirectory(prefix="backlog-verify-") as directory:
            verifier = GitStage(directory)
            verifier.remote = self.remote
            require(verifier.read_remote(n, commit) == raw, "remote staging verification failed")
        return commit

    def _replace_cursor(self, key, previous, raw):
        require(key in ("cursor-v2", "flow-cursor-v1", "nightly-cursor-v1", "nightly-flux-admission-v1", "capitalization-cursor-v1"), "invalid cursor key")
        if previous is not None:
            checked_sha(previous)
        require(self.remote_head(key) == previous, "cursor ref drift")
        commit = self.make_commit(raw)
        ref = stage_ref(key)
        self.run("push", "--force-with-lease=" + ref + ":" + (previous or ""), self.remote, commit + ":" + ref)
        return commit

    def advance_cursor(self, previous, page, *, campaign=None, stock_total=None, stock_ids=None):
        key = "cursor-v2"
        require(type(page) is int and 1 <= page <= 9999, "invalid scan page")
        raw = encode({"version": 2, "repository": REPO, "next_page": page,
                      **({"campaign": campaign, "stock_total": stock_total, "stock_ids": stock_ids}
                         if campaign is not None else {})})
        commit = self._replace_cursor(key, previous, raw)
        require(self.read_remote(key, commit) == raw, "cursor verification failed")

    def replace_flow_cursor(self, previous, raw):
        require(type(raw) is bytes and 0 < len(raw) <= 4096, "invalid flow cursor size")
        # Admission and canonical cursor validation are in backlog_flow.receive_cursor.
        # Its caller verifies the exact remote payload; no second push on lost acknowledgement.
        return self._replace_cursor("flow-cursor-v1", previous, raw)

    def replace_nightly_cursor(self, previous, raw):
        require(type(raw) is bytes and 0 < len(raw) <= 4096, "invalid nightly cursor size")
        return self._replace_cursor("nightly-cursor-v1", previous, raw)

    def replace_nightly_flux_admission(self, previous, raw):
        require(type(raw) is bytes and 0 < len(raw) <= 4096, "invalid nightly admission size")
        return self._replace_cursor("nightly-flux-admission-v1", previous, raw)

    def purge(self, n, commit):
        require(type(n) is str and n.startswith("issue-"), "legacy staging is read-only")
        self._purge_exact(n, commit)

    def purge_3205(self, commit):
        require(LEGACY_3205_PURGE_ENABLED and commit == LEGACY_3205_COMMIT,
                "legacy 3205 purge closed")
        self._purge_exact(3205, commit)

    def _purge_exact(self, n, commit):
        require(self.remote_head(n) == checked_sha(commit), "staging ref drift")
        ref = stage_ref(n)
        self.run("push", "--force-with-lease=" + ref + ":" + commit, self.remote, ":" + ref)
        require(self.remote_head(n) is None, "staging ref still present")

def main_guard(api, current):
    ref = api.get("/git/ref/heads/main")
    require(ref.get("ref") == "refs/heads/main" and ref.get("object", {}).get("sha") == current,
            "main changed")

def same_after_write(before, after):
    """Allow only monotonic issue timestamp drift after our verified mutation."""
    if before == after:
        return True
    return (issue_timestamp_only(before["issue"], after["issue"])
            and before["comments"] == after["comments"])

def canonical_evidence(ref, path):
    checked_sha(ref)
    require(type(path) is str and (path == "AGENTS.md" or
            bool(re.fullmatch(r"(?:docs|\.agents/roles|\.agents/skills)/[A-Za-z0-9_./-]+\.md", path)))
            and all(part not in ("", ".", "..") for part in path.split("/")), "invalid evidence path")
    return git("show", ref + ":" + path)

LEGACY_3205_MEMBERS = frozenset({3205, 8534, 8535, 8536, 8537})
LEGACY_3205_COMMIT = "da766c3972202064e7ca9cf9c3ba6c6f76184245"
LEGACY_3205_DIGEST = "5a04d6d5a322c1369f87793447b808f4039e2da4959ab80e40d5b7736b67f482"
LEGACY_8418_COMMIT = "1523236e24d474ab50d8d37808a0d6a7458d9843"
LEGACY_8418_DIGEST = "fd175c4944366101f0b0ea0c37686e659a79b838939eae1fd37c1c8badf1e568"
# Separate owner authorization required; never enabled by the #874 pilot.
LEGACY_3205_PURGE_ENABLED = False
LEGACY_3205_START = "BACKLOG-STAGING-3205-PURGE-START v1 "
LEGACY_3205_PURGED = "BACKLOG-STAGING-3205-PURGED v1 "
UNIT_EXCLUDED = frozenset({8195, 8200, 8207, 8249, 8418, 8460, 8524, 8564}) | LEGACY_3205_MEMBERS
UNIT_PREFIX = "Corpus transféré — issue #"

# Stock campaign only: conservative boundary preceding its authorization.
# No event/scheduled writer is introduced here.
STOCK_CUTOFF = "2026-12-01T00:00:00Z"
STOCK_CATEGORIES = frozenset({"dense", "intermediate", "diffuse"})
STOCK_PROTECTED = frozenset({874, 3205, 8418}) | UNIT_EXCLUDED
STOCK_874_KEY = "issue-874-832e03ae9203ae87160797c78661c19d800a01f1b94db9bdcc519fad8e881229"
STOCK_874_COMMIT = "d77641481579c17b8a1e26d554abd2a00cbf3630"
STOCK_874_DIGEST = "105b9cf62cd829b7ace200a883494313391bd8c651e666601b533ffdb9f67496"

def stock_category(count):
    require(type(count) is int and count >= 0, "invalid stock comment count")
    return "dense" if count >= 140 else "intermediate" if count >= 50 else "diffuse"

def stock_scope(snap, cutoff, category, excluded=()):
    """Category is a selection filter, never a write or public-scope authorization."""
    require(category in STOCK_CATEGORIES, "invalid stock category")
    limit = timestamp(cutoff)
    require(limit <= timestamp(STOCK_CUTOFF), "stock cutoff exceeds campaign boundary")
    issue = snap["issue"]
    n = number(issue["number"])
    require(n not in STOCK_PROTECTED and n not in excluded, "protected stock issue")
    require(issue["state"] == "closed" and "pull_request" not in issue,
            "not a closed repository issue")
    require(timestamp(issue["closed_at"]) <= limit, "outside historical stock")
    require(stock_category(len(snap["comments"])) == category, "stock category drift")
    return n

def stock_exclusions(api, stage):
    """The stock campaign cannot rely on a terminal legacy-purge receipt."""
    excluded = unit_legacy_exclusions(api, stage) | STOCK_PROTECTED
    require(stage.remote_head(3205) == LEGACY_3205_COMMIT, "protected stock staging drift")
    require(stage.remote_head(8418) == LEGACY_8418_COMMIT, "protected stock staging drift")
    require(stage.remote_head(STOCK_874_KEY) == STOCK_874_COMMIT
            and sha256(stage.read_remote(STOCK_874_KEY, STOCK_874_COMMIT)) == STOCK_874_DIGEST,
            "protected pilot staging drift")
    return excluded

def stock_reference_guard(api, target, current):
    """Shared preflight for STOCK compact/purge; never authorize from a scan."""
    main_guard(api, current)
    repo = api.get("")
    require(type(repo) is dict and repo.get("full_name") == REPO and repo.get("private") is False
            and repo.get("visibility") == "public", "stock public repository not attested")
    before = snapshot(api, target)
    scan_cost = 3 * (3 + (len(before["comments"]) + 2) // 100)
    reserve = 7 * scan_cost + 6
    active_reference_guard(api, target, reserve=reserve)
    require(snapshot(api, target) == before, "stock reference target drift")
    main_guard(api, current)


def unit_eligible(snap, excluded=()):
    issue = snap["issue"]
    n = number(issue["number"])
    require(n not in UNIT_EXCLUDED and n not in excluded, "protected issue")
    require(issue["state"] == "closed" and "pull_request" not in issue,
            "not a closed repository issue")
    require("PU" not in {label["name"] for label in issue["labels"]}, "suspended issue")
    require(not issue["title"].startswith(("Lot consolidation #8195 — ",
            "Poursuite consolidation #8195 — ", "Capitalisation #8195 — ",
            "Réception consolidation #8195 — ", "Nouvelle consolidation #8195 — ")),
            "legacy control excluded")
    timestamp(issue["closed_at"])
    require(not any(text.startswith(("Corpus transféré — P0 #", UNIT_PREFIX,
                    "BACKLOG-STAGING-", "BACKLOG-XL-CLAIM")) or
                    "<!-- backlog-" in text for text in issue_texts(snap)),
            "existing staging, claim or declaration")
    require(issue.get("sub_issues_summary", {}).get("total") == 0,
            "unresolved native sub-issues")
    return n

def unit_metadata(snap):
    """Fingerprint immutable fields without exporting raw REST metadata."""
    issue = {k: v for k, v in snap["issue"].items()
             if k not in ("body", "updated_at")}
    comments = [{k: v for k, v in c.items() if k not in ("body", "updated_at")}
                for c in snap["comments"]]
    return fingerprint({"issue": issue, "comments": comments})

def unit_replacement(text, n):
    if not text or len(text.encode("utf-8")) < 256:
        return text
    refs = sorted(set(REFERENCE.findall(text)))
    stub = UNIT_PREFIX + str(n) + " (consolidation #8564)."
    if refs:
        stub += "\nRéférences : " + " ".join(refs)
    return stub if len(stub) < len(text) and len(stub.encode()) < len(text.encode()) else text

def unit_plan(snap, excluded=(), *, journal_overhead=560):
    n = unit_eligible(snap, excluded)
    projection = public_projection(snap)
    originals = issue_texts(snap)
    targets = [unit_replacement(t, n) for t in originals]
    manifest = {"version": 2, "repository": REPO, "number": n,
                "generation": snap["issue"]["closed_at"],
                "metadata_sha256": unit_metadata(snap), "snapshot": projection}
    require(len(encode(manifest)) <= STAGE_LIMIT, "staging issue too large")
    # Count durable DONE and purge receipts; temporary staging is reported separately.
    require(all(metrics(originals)[k] - metrics(targets)[k] > journal_overhead
                for k in ("bytes", "characters")), "no unit gain")
    return manifest

def unit_reconcile(manifest, snap, *, restoring=False):
    """Compare every original/target, not just a journal cursor.
    Never returns a write authorization; callers must verify staging and policy.
    """
    exact_keys(manifest, ("version", "repository", "number", "generation",
                          "metadata_sha256", "snapshot"))
    issue = snap["issue"]
    n = number(manifest["number"])
    require(manifest["version"] == 2 and manifest["repository"] == REPO
            and issue["number"] == n and issue["state"] == "closed"
            and issue["closed_at"] == manifest["generation"],
            "unit identity or generation drift")
    require(unit_metadata(snap) == manifest["metadata_sha256"], "unit metadata drift")
    original = manifest["snapshot"]
    require(original["issue"]["id"] == issue["id"]
            and original["issue"]["number"] == n
            and original["issue"]["closed_at"] == manifest["generation"],
            "unit manifest identity drift")
    require([c["id"] for c in original["comments"]] ==
            [c["id"] for c in snap["comments"]], "unit comment identity drift")
    require(timestamp(original["issue"]["updated_at"]) <= timestamp(issue["updated_at"]),
            "unit issue timestamp regressed")
    for old, seen in zip(original["comments"], snap["comments"]):
        if old["body"] == seen["body"] and not restoring:
            require(old["updated_at"] == seen["updated_at"], "unit untouched comment changed")
        else:
            require(timestamp(old["updated_at"]) <= timestamp(seen["updated_at"]),
                    "unit comment timestamp regressed")
    texts = issue_texts(original)
    live = issue_texts(snap)
    pending = []
    applied = 0
    for cid, before, actual in zip([None, *(c["id"] for c in original["comments"])],
                                   texts, live):
        target = unit_replacement(before, n)
        require(actual == before or actual == target, "unit text divergence")
        if before == target:
            continue
        if restoring:
            before, target = target, before
        if actual == target:
            applied += 1
        else:
            pending.append((cid, target))
    return pending, applied

def unit_preview(api, n, excluded=(), *, stock=None):
    first = snapshot(api, n)
    if stock is not None:
        stock_scope(first, stock[0], stock[1], excluded)
    manifest = unit_plan(first, excluded)
    require(snapshot(api, n) == first, "unit snapshot drift")
    pending, applied = unit_reconcile(manifest, first)
    before = metrics(issue_texts(first))
    after = metrics([unit_replacement(t, n) for t in issue_texts(first)])
    return {"status": "UNIT_READ_ONLY_PREVIEW", "number": n,
            "manifest_sha256": sha256(encode(manifest)), "before": before,
            "after": after, "pending": len(pending), "applied": applied,
            "stage_bytes": len(encode(manifest)), "destruction_enabled": False,
            "authorization_verified": False,
            **({"stock_cutoff": stock[0], "stock_category": stock[1],
                "generation": manifest["generation"]} if stock is not None else {})}


def legacy_3205_receipt():
    return LEGACY_3205_DIGEST + " " + LEGACY_3205_COMMIT


def legacy_3205_journals(snap):
    """Authenticate the fixed v1 completion and any terminal extension."""
    issue = snap["issue"]
    require(issue["number"] == 3205 and issue["id"] == 6028807045
            and issue["state"] == "closed" and issue["state_reason"] == "completed"
            and issue["closed_at"] == "2026-11-30T17:45:48Z", "legacy 3205 identity drift")
    receipt = legacy_3205_receipt()
    base = ["BACKLOG-STAGING-START v1 " + receipt]
    base += ["BACKLOG-STAGING-PROGRESS v1 " + receipt + " " + str(i)
             for i in (10, 20, 30)]
    base.append("BACKLOG-STAGING-DONE v1 " + receipt)
    journals = [c for c in snap["comments"] if c["body"].startswith("BACKLOG-STAGING-")]
    require(all({k: c["user"].get(k) for k in UNIT_BOT} == UNIT_BOT for c in journals),
            "legacy 3205 unauthenticated journal")
    markers = [c["body"] for c in journals]
    require(markers[:5] == base, "legacy 3205 DONE mismatch")
    tail = markers[5:]
    if tail:
        prefix = LEGACY_3205_START + receipt + " "
        require(len(tail) in (1, 2) and tail[0].startswith(prefix)
                and re.fullmatch(r"[0-9a-f]{64} [0-9a-f]{64}", tail[0][len(prefix):]),
                "legacy 3205 invalid terminal journal")
        if len(tail) == 2:
            require(tail[1] == LEGACY_3205_PURGED + tail[0][len(LEGACY_3205_START):],
                    "legacy 3205 terminal mismatch")
    return journals, tail


def legacy_3205_state(api):
    """Bind the physical five-ticket state, excluding only our terminal markers."""
    states = {n: snapshot(api, n) for n in sorted(LEGACY_3205_MEMBERS)}
    journals, tail = legacy_3205_journals(states[3205])
    clean = strict_json(encode(states))
    anchor = clean["3205"]
    terminal = {c["id"] for c in journals[5:]}
    anchor["comments"] = [c for c in anchor["comments"] if c["id"] not in terminal]
    anchor["issue"]["comments"] -= len(terminal)
    anchor["issue"].pop("updated_at", None)
    for n in states:
        require(api.get(f"/issues/{n}/sub_issues?per_page=100&page=1") == []
                and states[n]["issue"].get("sub_issues_summary", {}).get("total") == 0,
                "legacy 3205 native relation drift")
    return states, tail, sha256(encode(clean))


def legacy_3205_target(text):
    """Only the fixed, already-completed v1 corpus; no v1 writer or planner."""
    if not text or len(text.encode("utf-8")) < 256:
        return text
    refs = sorted(set(REFERENCE.findall(text)))
    stub = "Corpus transféré — P0 #3205 (consolidation #8195)."
    if refs:
        stub += "\nRéférences : " + " ".join(refs)
    return stub if len(stub) < len(text) and len(stub.encode()) < len(text.encode()) else text


def legacy_3205_verify(raw, states):
    require(sha256(raw) == LEGACY_3205_DIGEST, "legacy 3205 manifest drift")
    manifest = strict_json(raw)
    require(manifest["version"] == 1 and manifest["repository"] == REPO
            and manifest["p0"] == 3205 and len(manifest["snapshots"]) == 5
            and {s["issue"]["number"] for s in manifest["snapshots"]} == LEGACY_3205_MEMBERS
            and manifest["edges"] == {str(n): [] for n in LEGACY_3205_MEMBERS},
            "legacy 3205 manifest scope")
    mutations = 0
    for original in manifest["snapshots"]:
        n = original["issue"]["number"]
        live = states[n]
        seen = public_projection(live)
        if n == 3205:
            journals, _ = legacy_3205_journals(live)
            journal_ids = {c["id"] for c in journals}
            seen["comments"] = [c for c in seen["comments"] if c["id"] not in journal_ids]
        require(len(seen["comments"]) == len(original["comments"]), "legacy 3205 comment count drift")
        expected = strict_json(encode(original))
        for before, after in zip([expected["issue"], *expected["comments"]],
                                 [seen["issue"], *seen["comments"]]):
            old = before["body"]
            target = legacy_3205_target(old)
            mutations += old != target
            before["body"] = target
            if before is expected["issue"] or target != old:
                require(timestamp(before.pop("updated_at")) <= timestamp(after.pop("updated_at")),
                        "legacy 3205 timestamp drift")
        require(seen == expected, "legacy 3205 compacted state drift")
    require(mutations == 31, "legacy 3205 mutation count mismatch")


def legacy_3205_mark(api, before, marker):
    response = api.mark(3205, marker)
    require(response.get("body") == marker, "legacy 3205 journal mismatch")
    after = snapshot(api, 3205)
    expected_change(before, after, marker=response)
    legacy_3205_journals(after)


def legacy_3205_authorize(env, current, review):
    require(LEGACY_3205_PURGE_ENABLED and env.get("BACKLOG_LEGACY_3205_ENABLED") == "true"
            and env.get("BACKLOG_UNIT_ENABLED") != "true", "legacy 3205 purge closed")
    unit_workflow_context(env, current, manual=True, legacy=True)
    exact_keys(review, ("action", "number", "stage_sha", "manifest_sha256",
                        "main_sha", "reviewed", "authorized", "reason"))
    require(review["action"] == "legacy-3205-purge" and review["number"] == 3205
            and review["stage_sha"] == LEGACY_3205_COMMIT
            and review["manifest_sha256"] == LEGACY_3205_DIGEST
            and review["main_sha"] == current and review["reviewed"] is True
            and review["authorized"] is True and type(review["reason"]) is str
            and 0 < len(review["reason"].strip()) <= 500, "legacy 3205 review mismatch")
    # Bind the immutable authorization; current main is rechecked on every dispatch,
    # including a terminal-only recovery after an unrelated main advancement.
    return sha256(encode({k: v for k, v in review.items() if k != "main_sha"}))


def legacy_3205_purge(api, stage, review, current, env):
    auth = legacy_3205_authorize(env, current, review)
    main_guard(api, current)
    unit_legacy_exclusions(api, stage, terminal=True)
    states, tail, digest = legacy_3205_state(api)
    commit = stage.remote_head(3205)
    receipt = legacy_3205_receipt() + " " + auth + " " + digest
    start, done = LEGACY_3205_START + receipt, LEGACY_3205_PURGED + receipt
    if commit is not None:
        require(commit == LEGACY_3205_COMMIT and tail in ([], [start]),
                "legacy 3205 ref or authorization drift")
        legacy_3205_verify(stage.read_remote(3205, commit), states)
        if not tail:
            legacy_3205_mark(api, states[3205], start)
        main_guard(api, current)
        unit_legacy_exclusions(api, stage, terminal=True)
        _, markers, after = legacy_3205_state(api)
        require(markers == [start] and after == digest
                and stage.remote_head(3205) == commit, "legacy 3205 concurrent edit")
        stage.purge_3205(commit)
    else:
        require(tail in ([start], [start, done]), "legacy 3205 missing purge authorization")
    require(stage.remote_head(3205) is None, "legacy 3205 ref remains")
    main_guard(api, current)
    unit_legacy_exclusions(api, stage, terminal=True)
    states, markers, after = legacy_3205_state(api)
    require(after == digest and markers in ([start], [start, done]),
            "legacy 3205 terminal state drift")
    if markers == [start]:
        legacy_3205_mark(api, states[3205], done)
    require(stage.remote_head(3205) is None, "legacy 3205 ref resurrected")
    unit_legacy_exclusions(api, stage)
    return {"status": "LEGACY_3205_PURGED", "number": 3205,
            "staging_bytes": 0, "physical_erasure_proven": False}


def unit_legacy_exclusions(api, stage, *, terminal=False):
    """Read protected v1 manifests; absence of #3205 requires a terminal receipt."""
    excluded = set(UNIT_EXCLUDED)
    refs = stage.run("ls-remote", "--refs", stage.remote, STAGE_PREFIX + "*").splitlines()
    protected = {
        3205: (LEGACY_3205_COMMIT, LEGACY_3205_DIGEST),
        8418: (LEGACY_8418_COMMIT, LEGACY_8418_DIGEST),
    }
    seen = set()
    require(len(refs) <= 100, "legacy staging inventory limit")
    for line in refs:
        fields = line.decode("ascii").split("\t")
        require(len(fields) == 2 and fields[1].startswith(STAGE_PREFIX),
                "invalid legacy staging ref")
        n = number(int(fields[1][len(STAGE_PREFIX):]))
        commit = checked_sha(fields[0])
        raw = stage.read_remote(n, commit)
        require(n not in seen and (n not in protected or protected[n] == (commit, sha256(raw))),
                "protected legacy staging drift")
        seen.add(n)
        manifest = strict_json(raw)
        require(manifest["version"] == 1 and manifest["repository"] == REPO
                and manifest["p0"] == n, "invalid legacy manifest")
        excluded.add(n)
        excluded.update(number(item["issue"]["number"]) for item in manifest["snapshots"])
    require(8418 in seen, "protected legacy staging missing")
    _, tail = legacy_3205_journals(snapshot(api, 3205))
    if 3205 in seen:
        require(not tail or (terminal and len(tail) == 1),
                "legacy 3205 terminal journal conflict")
    else:
        require(len(tail) == 2 or (terminal and len(tail) == 1),
                "protected legacy staging missing")
    # The abandoned master retains the full inventory, including untransferred members.
    master = issue_data(api, 8249)
    require(master["id"] == 6653848355 and master["updated_at"] == "2026-11-27T20:46:26Z",
            "protected master drift")
    declarations = re.findall(r"(?m)^<!-- backlog-master-lot-v1: ([1-9]\d*) ; ([1-9]\d*(?:,[1-9]\d*)*) ; public -->$",
                              master["body"] or "")
    require(len(declarations) == 100, "legacy master inventory unavailable")
    for control, members in declarations:
        excluded.add(number(int(control)))
        excluded.update(number(int(member)) for member in members.split(","))
    return excluded

UNIT_SCAN_REFUSALS = frozenset({
    "protected issue", "not a closed repository issue", "suspended issue",
    "legacy control excluded", "existing staging, claim or declaration",
    "unresolved native sub-issues", "possible secret; staging refused",
    "staging issue too large", "no unit gain", "unexpected issue state",
})

def unit_scan(api, page, excluded=()):
    """Bounded single-page read-only reconciliation input, no cursor persistence."""
    require(type(page) is int and 1 <= page <= 9999, "invalid scan page")
    candidates = api.get("/issues?state=closed&sort=created&direction=asc&per_page=5&page=" + str(page))
    require(type(candidates) is list and len(candidates) <= 5, "invalid closed issue page")
    ids = [number(item["number"]) for item in candidates]
    require(len(ids) == len(set(ids)), "duplicate issue candidate")
    results = []
    for item in candidates:
        n = item["number"]
        if "pull_request" in item or n in UNIT_EXCLUDED or n in excluded:
            results.append({"number": n, "status": "EXCLUDED"})
            continue
        try:
            results.append(unit_preview(api, n, excluded))
        except Refusal as exc:
            if str(exc) not in UNIT_SCAN_REFUSALS:
                raise
            results.append({"number": n, "status": "REFUSED", "reason": str(exc)})
    return {"status": "UNIT_READ_ONLY_SCAN", "page": page,
            "next_page": page + 1 if len(candidates) == 5 and page < 9999 else 1,
            "results": results, "destruction_enabled": False}


UNIT_ADMITTED = "BACKLOG-STAGING-UNIT-ADMITTED v2 "
UNIT_ADMISSION_BYTES = len(UNIT_ADMITTED) + 105  # digest, separator, commit


def unit_admission_tail(journals, receipt):
    """Only an authenticated, exact first admission may precede the usual journal."""
    marker = UNIT_ADMITTED + receipt
    if journals and journals[0].startswith(UNIT_ADMITTED):
        require(journals[0] == marker, "unit admission receipt drift")
        return True, journals[1:]
    return False, journals


UNIT_DONE = "BACKLOG-STAGING-UNIT-DONE v2 "
UNIT_PURGE_START = "BACKLOG-STAGING-UNIT-PURGE-START v2 "
UNIT_PURGED = "BACKLOG-STAGING-UNIT-PURGED v2 "
UNIT_RESTORE_START = "BACKLOG-STAGING-UNIT-RESTORE-START v2 "
UNIT_RESTORED = "BACKLOG-STAGING-UNIT-RESTORED v2 "
UNIT_BOT = {"login": "github-actions[bot]", "id": 41898282}
UNIT_BATCH = 5

def unit_key(issue):
    n = number(issue["number"])
    timestamp(issue["closed_at"])
    return f"issue-{n}-{sha256(encode([number(issue['id']), issue['closed_at']]))}"

def unit_split(snap):
    """Separate authenticated technical journal from the original comments."""
    journals = [c for c in snap["comments"] if c["body"].startswith("BACKLOG-STAGING-")]
    require(all(c["body"].startswith((UNIT_ADMITTED, UNIT_DONE, UNIT_PURGE_START, UNIT_PURGED, UNIT_RESTORE_START, UNIT_RESTORED))
                and {k: c["user"].get(k) for k in UNIT_BOT} == UNIT_BOT
                for c in journals), "foreign or unauthenticated journal")
    original = {"issue": dict(snap["issue"]),
                "comments": [c for c in snap["comments"] if c not in journals]}
    original["issue"]["comments"] -= len(journals)
    return original, [c["body"] for c in journals]

def unit_mark(api, n, before, marker):
    response = api.mark(n, marker)
    require(response.get("body") == marker, "unit journal mismatch")
    after = snapshot(api, n)
    expected_change(before, after, marker=response)
    unit_split(after)
    return after

def unit_bound_stage(stage, key, commit):
    raw = stage.read_remote(key, commit)
    manifest = strict_json(raw)
    require(encode(manifest) == raw and manifest["version"] == 2
            and manifest["repository"] == REPO
            and unit_key(manifest["snapshot"]["issue"]) == key,
            "invalid unit staging")
    return raw, manifest

def unit_authorized(n, approval, excluded):
    require(number(n) not in UNIT_EXCLUDED and n not in excluded, "protected issue")
    exact_keys(approval, ("number", "manifest_sha256", "public_and_inactive"))
    require(approval["number"] == n and approval["public_and_inactive"] is True
            and type(approval["manifest_sha256"]) is str
            and bool(re.fullmatch(r"[0-9a-f]{64}", approval["manifest_sha256"])),
            "unit authorization missing")

def unit_apply(api, stage, n, approval, excluded=(), *, stock=None, flow_generation=None, flow_admit=None):
    """Bounded writer for the exact Backlog-approved public, quiescent snapshot.
    The immutable ref is the durable START. No new control issue or cursor journal.
    Production admission belongs to the workflow; this function is tested offline.
    """
    if flow_admit is None:
        unit_authorized(n, approval, excluded)
    else:
        require(approval is None and flow_generation is None and callable(flow_admit)
                and number(n) not in UNIT_EXCLUDED and n not in excluded, "invalid standing flow admission")
    flow_cost = 0
    if flow_generation is not None or flow_admit is not None:
        require(n not in STOCK_PROTECTED, "protected flow issue")
        require(stock is None and (flow_generation is None or timestamp(flow_generation) > timestamp(STOCK_CUTOFF)),
                "invalid flow writer scope")
        flow_cost = 3 * (2 + MAX_PAGES)
        require(api.remaining >= 3 * flow_cost, "flow API budget insufficient for staging")
    live = snapshot(api, n)
    if flow_cost:
        require(timestamp(live["issue"]["closed_at"]) > timestamp(STOCK_CUTOFF)
                and (flow_generation is None or live["issue"]["closed_at"] == flow_generation), "flow generation drift")
        require("PU" not in {label["name"] for label in live["issue"]["labels"]}, "suspended issue")
    key = unit_key(live["issue"])
    # Never begin a second generation while any earlier generation exists.
    refs = stage.run("ls-remote", "--refs", stage.remote,
                     "refs/heads/staging/backlog/issue-" + str(n) + "-*").splitlines()
    require(len(refs) <= 1, "ambiguous unit staging")
    commit = stage.remote_head(key)
    require(len(refs) == int(commit is not None), "other generation or ref drift")
    admitted = False
    if flow_cost:
        terminal = flow_purge_terminal(live, commit)
        if terminal is not None:
            require(snapshot(api, n) == live and stage.remote_head(key) == commit,
                    "flow terminal observation drift")
            return terminal
    if commit is None:
        if stock is not None:
            stock_scope(live, stock[0], stock[1], excluded)
        manifest = (unit_plan(live, excluded, journal_overhead=560 + UNIT_ADMISSION_BYTES)
                    if flow_admit is not None else unit_plan(live, excluded))
        raw = encode(manifest)
        if flow_admit is not None:
            approval = flow_admit(live, manifest, raw, False)
            unit_authorized(n, approval, excluded)
        require(sha256(raw) == approval["manifest_sha256"], "unit approval drift")
        require(snapshot(api, n) == live, "unit snapshot drift")
        commit = stage.publish(key, raw)
    else:
        raw, manifest = unit_bound_stage(stage, key, commit)
        if flow_cost:
            _, markers = unit_split(live)
            admitted, _ = unit_admission_tail(markers, sha256(raw) + " " + commit)
        if flow_admit is not None:
            if not admitted:
                # Crash after publish but before admission: only a pristine, exact re-plan is safe.
                require(not markers and encode(unit_plan(live, excluded,
                        journal_overhead=560 + UNIT_ADMISSION_BYTES)) == raw,
                        "flow staging admission missing")
            approval = flow_admit(live, manifest, raw, admitted)
            unit_authorized(n, approval, excluded)
    require(sha256(raw) == approval["manifest_sha256"], "unit approval drift")
    if stock is not None:
        stock_scope(manifest["snapshot"], stock[0], stock[1], excluded)
    require(stage.read_remote(key, commit) == raw, "unit staging drift")
    receipt = sha256(raw) + " " + commit
    def guard(before=None, change=None):
        require(stage.remote_head(key) == commit, "unit staging drift")
        seen = snapshot(api, n)
        if change is not None:
            expected_change(before, seen, **change)
        else:
            require(before is None or same_after_write(before, seen), "unit concurrent edit")
        clean, journals = unit_split(seen)
        seen_admitted, journals = unit_admission_tail(journals, receipt)
        require(seen_admitted == admitted, "unit admission receipt drift")
        pending, applied = unit_reconcile(manifest, clean)
        require(journals in ([], [UNIT_DONE + receipt]), "unit journal state conflict")
        require(not journals or not pending, "unit incomplete with DONE")
        return seen, pending, applied, journals
    live, pending, applied, journals = guard(live if flow_admit is not None and not admitted else None)
    if flow_admit is not None and not admitted:
        require(not journals and not applied, "flow staging admission missing")
    if flow_admit is not None and not admitted and api.remaining >= 2 * flow_cost + 1:
        require(stage.remote_head(key) == commit, "unit staging drift")
        live = unit_mark(api, n, live, UNIT_ADMITTED + receipt)
        admitted = True
        live, pending, applied, journals = guard(live)
    # The full post-mutation snapshot is also the next pre-mutation snapshot.
    # No extra transport or unrelated work between them; retain the exact ref
    # check before every write and verify every field after it. GitHub has no
    # atomic issue/comment compare-and-swap; this does not claim one.
    batch = UNIT_BATCH
    if stock is not None:
        # Budget for up to three complete scans per snapshot, plus DONE checks.
        scan_cost = 3 * (3 + len(live["comments"]) // 100)
        remaining = getattr(api, "remaining", MAX_API_REQUESTS)
        batch = min(25, max(0, (remaining - 2 * scan_cost - 1) // (scan_cost + 1)))
        require(not pending or batch > 0, "stock API budget insufficient for safe batch")
    for cid, target in pending[:batch]:
        if (flow_admit is not None and not admitted) or (flow_cost and api.remaining < flow_cost + 1):
            break  # Leave the verified staging and resume on a later cycle.
        require(pending and pending[0] == (cid, target) and not journals, "unit plan drift")
        require(stage.remote_head(key) == commit, "unit staging drift")
        if cid is None:
            api.replace_body(n, target)
            change = {"body": target}
        else:
            api.replace_comment(cid, target)
            change = {"comment": (cid, target)}
        live, pending, applied, journals = guard(live, change)
    if (not pending and not journals and (flow_admit is None or admitted)
            and (not flow_cost or api.remaining >= 2 * flow_cost + 1)):
        require(stage.remote_head(key) == commit, "unit staging drift")
        live = unit_mark(api, n, live, UNIT_DONE + receipt)
        live, pending, applied, journals = guard(live)
    return {"status": "UNIT_PARTIAL" if pending or (flow_cost and not journals) else "UNIT_DONE",
            "number": n, "stage_sha": commit, "manifest_sha256": sha256(raw),
            "pending": len(pending), "applied": applied, "staging_bytes": len(raw),
            "before": metrics(issue_texts(manifest["snapshot"])),
            "after": metrics(issue_texts(live)), "global_gain_proven": False}

def unit_compacted_digest(clean):
    # Issue timestamp changes on journal writes; all other fields remain bound.
    issue = dict(clean["issue"])
    issue.pop("updated_at", None)
    return fingerprint({"issue": issue, "comments": clean["comments"]})

def flow_purge_terminal(live, observed):
    """Recognize exact authenticated purge journals without reopening the writer."""
    clean, journals = unit_split(live)
    if not any(j.startswith((UNIT_PURGE_START, UNIT_PURGED)) for j in journals):
        return None
    markers = journals[1:] if journals and journals[0].startswith(UNIT_ADMITTED) else journals
    require(len(markers) in (2, 3) and markers[0].startswith(UNIT_DONE),
            "unit journal state conflict")
    receipt = markers[0][len(UNIT_DONE):]
    require(bool(re.fullmatch(r"[0-9a-f]{64} [0-9a-f]{40}", receipt)),
            "unit journal state conflict")
    digest, commit = receipt.split(" ")
    admitted, markers = unit_admission_tail(journals, receipt)
    prefix = UNIT_PURGE_START + receipt + " "
    require(markers[1].startswith(prefix), "unit journal state conflict")
    binding = markers[1][len(prefix):]
    require(bool(re.fullmatch(r"[0-9a-f]{64} [0-9a-f]{64}", binding))
            and binding.split(" ")[1] == unit_compacted_digest(clean),
            "unit journal state conflict")
    require(observed in (None, commit), "other generation or ref drift")
    if len(markers) == 3:
        require(markers[2] == UNIT_PURGED + receipt and observed is None,
                "unit journal state conflict")
    return {"number": number(live["issue"]["number"]), "generation": live["issue"]["closed_at"],
            "status": "FLOW_PURGED" if len(markers) == 3 else "FLOW_PURGE_PENDING",
            "manifest_sha256": digest, "stage_sha": commit,
            "staging_retained": observed is not None,
            "admission_receipt_verified": admitted, "destruction_enabled": False}


def unit_review(review, current, excluded, action, evidence_at, *, allow_prior_main=False):
    exact_keys(review, ("action", "number", "generation", "stage_sha", "manifest_sha256",
                        "main_sha", "reviewed", "reason", "evidence"))
    n = number(review["number"])
    require(n not in UNIT_EXCLUDED and n not in excluded, "protected issue")
    checked_sha(review["main_sha"])
    require(review["action"] == action and review["reviewed"] is True
            and (review["main_sha"] == current or (action == "purge" and allow_prior_main))
            and type(review["reason"]) is str and 0 < len(review["reason"].strip()) <= 500
            and type(review["evidence"]) is list and len(review["evidence"]) <= 30
            and type(review["manifest_sha256"]) is str
            and bool(re.fullmatch(r"[0-9a-f]{64}", review["manifest_sha256"])),
            "invalid Backlog review")
    commit = checked_sha(review["stage_sha"])
    paths = set()
    for entry in review["evidence"]:
        exact_keys(entry, ("path", "sha256"))
        path = entry["path"]
        require(path not in paths and sha256(evidence_at(current, path)) == entry["sha256"],
                "canonical evidence changed")
        paths.add(path)
    return n, commit

def purge_review_digest(review, reference_review=None):
    """Bind the complete reviewed FLUX request; preserve legacy journal bytes."""
    if reference_review is not None:
        review = {**review, "reference_review": reference_review}
    return sha256(encode(review))


def unit_purge(api, stage, review, current, excluded=(), evidence_at=canonical_evidence,
               *, reference_review=None):
    """Purge only after exact Backlog review, even without new documents."""
    n, commit = unit_review(review, current, excluded, "purge", evidence_at, allow_prior_main=True)
    main_guard(api, current)
    live = snapshot(api, n)
    require(live["issue"]["closed_at"] == review["generation"], "review generation drift")
    key = unit_key(live["issue"])
    clean, journals = unit_split(live)
    receipt = review["manifest_sha256"] + " " + commit
    admitted, journals = unit_admission_tail(journals, receipt)
    start = UNIT_PURGE_START + receipt + " " + purge_review_digest(review, reference_review) + " " + unit_compacted_digest(clean)
    done = UNIT_DONE + receipt
    purged = UNIT_PURGED + receipt
    observed = stage.remote_head(key)
    # An old review is usable only to resume its exact authenticated START.
    # Evidence is checked at current main by unit_review, not just at the old SHA.
    require(review["main_sha"] == current or journals in ([done, start], [done, start, purged]),
            "prior-main review has no matching purge authorization journal")
    before = None
    if observed is not None:
        require(observed == commit, "purge ref drift")
        raw, manifest = unit_bound_stage(stage, key, commit)
        require(sha256(raw) == review["manifest_sha256"], "purge manifest drift")
        pending, _ = unit_reconcile(manifest, clean)
        before = metrics(issue_texts(manifest["snapshot"]))
        require(not pending and journals in ([done], [done, start]), "unit not received")
        if journals == [done]:
            live = unit_mark(api, n, live, start)
        main_guard(api, current)
        require(snapshot(api, n) == live and stage.remote_head(key) == commit, "purge concurrent edit")
        stage.purge(key, commit)
    else:
        require(journals in ([done, start], [done, start, purged]), "missing purge authorization journal")
    require(stage.remote_head(key) is None, "purge ref remains")
    main_guard(api, current)
    after = snapshot(api, n)
    clean, journals = unit_split(after)
    after_admitted, journals = unit_admission_tail(journals, receipt)
    require(after_admitted == admitted and unit_compacted_digest(clean) == start.rsplit(" ", 1)[1]
            and journals in ([done, start], [done, start, purged]), "purge receipt drift")
    if journals == [done, start]:
        after = unit_mark(api, n, after, purged)
    result = {"status": "UNIT_PURGED", "number": n, "physical_erasure_proven": False}
    if before is not None:
        final = metrics(issue_texts(after))
        result.update(before=before, after=final, staging_bytes=0,
                      text_gain={k: before[k] - final[k] for k in before})
    return result



def unit_restore(api, stage, review, current, excluded=(), evidence_at=canonical_evidence):
    """Bounded restoration of exact target texts, retaining the stage on every exit."""
    n, commit = unit_review(review, current, excluded, "restore", evidence_at)
    main_guard(api, current)
    live = snapshot(api, n)
    require(live["issue"]["closed_at"] == review["generation"], "review generation drift")
    key = unit_key(live["issue"])
    raw, manifest = unit_bound_stage(stage, key, commit)
    require(sha256(raw) == review["manifest_sha256"], "restore manifest drift")
    receipt = sha256(raw) + " " + commit
    start = UNIT_RESTORE_START + receipt + " " + sha256(encode(review))
    restored = UNIT_RESTORED + receipt
    clean, journals = unit_split(live)
    admitted, journals = unit_admission_tail(journals, receipt)
    base = [UNIT_DONE + receipt] if journals[:1] == [UNIT_DONE + receipt] else []
    require(journals in (base, base + [start], base + [start, restored]), "restore journal conflict")
    if journals == base:
        unit_reconcile(manifest, clean)
        live = unit_mark(api, n, live, start)
    def guard(before):
        main_guard(api, current)
        require(stage.remote_head(key) == commit, "restore ref drift")
        seen = snapshot(api, n)
        require(same_after_write(before, seen), "restore concurrent edit")
        clean, markers = unit_split(seen)
        seen_admitted, markers = unit_admission_tail(markers, receipt)
        require(seen_admitted == admitted and markers in (base + [start], base + [start, restored]), "restore journal drift")
        pending, _ = unit_reconcile(manifest, clean, restoring=True)
        require(markers[-1] != restored or not pending, "restored receipt divergence")
        return seen, pending, markers
    live, pending, markers = guard(live)
    for cid, target in pending[:UNIT_BATCH]:
        live, remaining, markers = guard(live)
        require(remaining and remaining[0] == (cid, target), "restore plan drift")
        if cid is None:
            api.replace_body(n, target)
            change = {"body": target}
        else:
            api.replace_comment(cid, target)
            change = {"comment": (cid, target)}
        after = snapshot(api, n)
        expected_change(live, after, **change)
        live = after
    live, pending, markers = guard(live)
    if not pending and markers[-1] != restored:
        unit_mark(api, n, live, restored)
    return {"status": "UNIT_RESTORE_PARTIAL" if pending else "UNIT_RESTORED",
            "number": n, "pending": len(pending), "staging_retained": True}

# General unit writer and STOCK purge remain closed. STOCK cycle requires separate authority.
UNIT_WRITES_ENABLED = False
STOCK_WRITES_ENABLED = True
STOCK_PURGE_ENABLED = True
UNIT_PILOT_ENABLED = True
UNIT_PILOT_APPROVAL = {"number": 874,
                       "manifest_sha256": "105b9cf62cd829b7ace200a883494313391bd8c651e666601b533ffdb9f67496",
                       "public_and_inactive": True}

def unit_workflow_context(env, current, *, manual=False, pilot=False, legacy=False, stock=False, stock_purge=False):
    require((STOCK_WRITES_ENABLED and stock and manual) or
            (STOCK_PURGE_ENABLED and stock_purge and manual) or
            (not stock and not stock_purge and UNIT_WRITES_ENABLED) or (UNIT_PILOT_ENABLED and pilot and manual)
            or (LEGACY_3205_PURGE_ENABLED and legacy and manual),
            "unit mutations not activated")
    require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
        "GITHUB_SHA": current,
    }.items()), "invalid unit workflow context")
    if manual:
        require(env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
                and env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == "pzia"
                and env.get("GITHUB_ACTOR_ID") == str(OWNER_ID), "unauthorized unit review")
    else:
        require(env.get("GITHUB_EVENT_NAME") in ("schedule", "issues", "workflow_dispatch"),
                "invalid unit event")
        if env.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            unit_workflow_context(env, current, manual=True)

def unit_policy(raw):
    value = strict_json(raw)
    require(type(value) is list and len(value) <= 100, "invalid pilot approval list")
    result = {}
    for entry in value:
        n = number(entry["number"])
        unit_authorized(n, entry, ())
        require(n not in result, "duplicate pilot approval")
        result[n] = entry
    return result

def unit_pilot_admission(env, current, mode):
    require(mode == "unit-cycle", "pilot mode refused")
    require(env.get("BACKLOG_UNIT_ENABLED") == "true", "pilot switch closed")
    unit_workflow_context(env, current, manual=True, pilot=True)
    approvals = unit_policy(env.get("BACKLOG_UNIT_APPROVALS", "[]"))
    require(approvals == {874: UNIT_PILOT_APPROVAL}, "pilot approval mismatch")
    return approvals[874]


def stock_admission(env, current):
    require(STOCK_WRITES_ENABLED, "stock writes not activated")
    unit_workflow_context(env, current, manual=True, stock=True)
    require(env.get("BACKLOG_STOCK_ENABLED") == "true"
            and env.get("BACKLOG_FLOW_V1_8542_ENABLED") != "true"
            and env.get("BACKLOG_UNIT_ENABLED") != "true"
            and env.get("BACKLOG_LEGACY_3205_ENABLED") != "true"
            and env.get("BACKLOG_STOCK_PURGE_ENABLED") != "true", "stock switch closed or conflicting")
    return stock_policy(env.get("BACKLOG_STOCK_POLICY", "{}"))


def stock_policy(raw):
    """Shared bounded campaign parser; workflow authority is checked by the caller."""
    policy = strict_json(raw)
    exact_keys(policy, ("cutoff", "category", "approvals", "predecessor")
               if isinstance(policy, dict) and "predecessor" in policy else ("cutoff", "category", "approvals"))
    predecessor = policy.get("predecessor")
    require(predecessor is None or (type(predecessor) is str and
            bool(re.fullmatch(r"[0-9a-f]{64}", predecessor))), "invalid stock predecessor")
    require(policy["category"] in STOCK_CATEGORIES, "invalid stock category")
    require(timestamp(policy["cutoff"]) <= timestamp(STOCK_CUTOFF), "stock cutoff exceeds campaign boundary")
    approvals = unit_policy(encode(policy["approvals"]))
    require(bool(approvals) and not (set(approvals) & STOCK_PROTECTED), "invalid stock admissions")
    return policy, approvals


def stock_cursor(stage, previous):
    raw = stage.read_remote("cursor-v2", previous)
    cursor = strict_json(raw)
    exact_keys(cursor, ("version", "repository", "next_page", "campaign", "stock_total", "stock_ids"))
    require(encode(cursor) == raw and cursor["version"] == 2 and cursor["repository"] == REPO
            and type(cursor["campaign"]) is str and bool(re.fullmatch(r"[0-9a-f]{64}", cursor["campaign"])),
            "invalid stock cursor")
    ids = cursor["stock_ids"]
    total, page = cursor["stock_total"], cursor["next_page"]
    require(type(ids) is list and 1 <= len(ids) <= 10000 and
            all(type(n) is int and n > 0 and n not in STOCK_PROTECTED for n in ids)
            and ids == sorted(set(ids)) and type(total) is int and 1 <= total <= min(100, len(ids))
            and type(page) is int and 1 <= page <= total + 1, "invalid stock cursor")
    return cursor


def stock_purge_admission(env, current):
    require(STOCK_PURGE_ENABLED, "stock purge not activated")
    unit_workflow_context(env, current, manual=True, stock_purge=True)
    require(env.get("BACKLOG_STOCK_PURGE_ENABLED") == "true"
            and all(env.get(k) != "true" for k in ("BACKLOG_STOCK_ENABLED",
                "BACKLOG_UNIT_ENABLED", "BACKLOG_LEGACY_3205_ENABLED")), "stock purge switch closed or conflicting")
    return strict_json(env.get("BACKLOG_STOCK_REVIEW", "{}"))


def stock_purge(api, stage, review, current, excluded):
    n, _ = unit_review(review, current, excluded, "purge", canonical_evidence, allow_prior_main=True)
    require(n not in STOCK_PROTECTED and timestamp(review["generation"]) <= timestamp(STOCK_CUTOFF),
            "outside historical stock")
    previous = stage.remote_head("cursor-v2")
    require(previous is not None, "stock campaign missing")
    cursor = stock_cursor(stage, previous)
    require(cursor["next_page"] == cursor["stock_total"] + 1 and n in cursor["stock_ids"],
            "stock campaign not received")
    stock_reference_guard(api, n, current)
    return unit_purge(api, stage, review, current, excluded)


def stock_gain(report, document_reader=doc_texts):
    """Aggregate a fixed declared scope; imported measurements are not independently certified."""
    exact_keys(report, ("scope", "before", "after", "before_main", "after_main", "cursor_bytes"))
    scope = report["scope"]
    require(type(scope) is list and 1 <= len(scope) <= 10000 and
            all(type(n) is int and n > 0 and n not in STOCK_PROTECTED for n in scope)
            and len(set(scope)) == len(scope), "invalid stock gain scope")
    def count(value):
        require(type(value) is int and 0 <= value < 2**63, "invalid stock byte count")
        return value
    def totals(rows, after):
        require(type(rows) is list and len(rows) == len(scope), "incomplete stock gain scope")
        seen, ticket_bytes, stage_bytes = set(), 0, 0
        for row in rows:
            exact_keys(row, ("number", "bytes", "staging_bytes"))
            n = number(row["number"])
            require(n not in seen, "duplicate stock gain row")
            seen.add(n)
            ticket_bytes += count(row["bytes"])
            stage_bytes += count(row["staging_bytes"])
        require(seen == set(scope), "stock gain scope drift")
        return ticket_bytes, stage_bytes
    before_tickets, before_stage = totals(report["before"], False)
    after_tickets, after_stage = totals(report["after"], True)
    before_docs = metrics(list(document_reader(checked_sha(report["before_main"])).values()))["bytes"]
    after_docs = metrics(list(document_reader(checked_sha(report["after_main"])).values()))["bytes"]
    cursor = count(report["cursor_bytes"])
    before = before_tickets + before_stage + before_docs
    after = after_tickets + after_stage + after_docs + cursor
    require(before > 0, "empty stock gain baseline")
    return {"status": "STOCK_REPORTED_GAIN", "scope_sha256": sha256(encode(sorted(scope))),
            "issues": len(scope), "before_bytes": before, "after_bytes": after,
            "net_gain_bytes": before - after, "target_met_on_reported_scope": 10 * (before - after) >= 3 * before,
            "document_before_bytes": before_docs, "document_after_bytes": after_docs,
            "staging_before_bytes": before_stage, "staging_after_bytes": after_stage,
            "cursor_bytes": cursor, "global_gain_proven": False}


def unit_cycle(api, stage, approvals, excluded, closure=None, *, stock=None, current=None):
    if stock is not None:
        require(closure is None and bool(approvals), "stock campaign requires manual bounded admissions")
        require(not (set(approvals) & (STOCK_PROTECTED | set(excluded))), "protected stock admission")
        checked_sha(current)
        predecessor = stock[2] if len(stock) == 3 else None
        campaign = sha256(encode({"cutoff": stock[0], "category": stock[1], "predecessor": predecessor,
                                  "approvals": [approvals[n] for n in sorted(approvals)]}))
        ids = sorted(approvals)
        previous = stage.remote_head("cursor-v2")
        page, admitted, start = 1, ids, previous is None
        if previous:
            cursor = stock_cursor(stage, previous)
            if cursor["campaign"] == campaign:
                page, admitted = cursor["next_page"], cursor["stock_ids"]
                require(cursor["stock_total"] == len(ids) and set(ids) <= set(admitted), "stock cursor scope drift")
            else:
                require(cursor["next_page"] == cursor["stock_total"] + 1
                        and predecessor == cursor["campaign"], "stock cursor campaign drift")
                require(not (set(ids) & set(cursor["stock_ids"])), "stock admission already recorded")
                admitted = sorted(set(ids) | set(cursor["stock_ids"]))
                start = True
        else:
            require(predecessor is None, "stock predecessor missing")
        require(len(admitted) <= 10000, "stock campaign limit")
        if page == len(ids) + 1:
            return {"status": "STOCK_DONE", "campaign": campaign, "next_page": page}
        n = ids[page - 1]
        stock_reference_guard(api, n, current)
        if start:
            # Bind the whole cohort before any issue or staging mutation.
            stage.advance_cursor(previous, 1, campaign=campaign, stock_total=len(ids), stock_ids=admitted)
            previous = stage.remote_head("cursor-v2")
            require(previous is not None and stock_cursor(stage, previous)["campaign"] == campaign,
                    "stock cursor start not verified")
        result = unit_apply(api, stage, n, approvals[n], excluded, stock=stock)
        require(result["status"] in ("UNIT_DONE", "UNIT_PARTIAL"), "unexpected stock result")
        next_page = page + int(result["status"] == "UNIT_DONE")
        if next_page != page:
            stage.advance_cursor(previous, next_page, campaign=campaign, stock_total=len(ids), stock_ids=admitted)
        return {"status": "STOCK_DONE" if next_page == len(ids) + 1 else "STOCK_PROGRESS",
                "campaign": campaign, "page": page, "next_page": next_page, "results": [result]}
    if not approvals:
        return {"status": "UNIT_NO_APPROVALS"}
    if closure is not None:
        n = number(closure)
        return (unit_apply(api, stage, n, approvals[n], excluded)
                if n in approvals and n not in excluded else
                {"status": "UNIT_NOT_AUTHORIZED", "number": n})
    previous = stage.remote_head("cursor-v2")
    page = 1
    if previous:
        raw = stage.read_remote("cursor-v2", previous)
        cursor = strict_json(raw)
        exact_keys(cursor, ("version", "repository", "next_page"))
        require(encode(cursor) == raw and cursor["version"] == 2
                and cursor["repository"] == REPO, "invalid unit cursor")
        page = cursor["next_page"]
    require(type(page) is int and 1 <= page <= 9999, "invalid scan page")
    # For the pilot, the reviewed scope itself is the durable candidate set.
    # Cycle the bounded approvals, not thousands of unrelated closed issues.
    ids = sorted(approvals)
    pages = (len(ids) + 4) // 5
    page = (page - 1) % pages + 1
    results = []
    for n in ids[(page - 1)*5:page*5]:
        if n in excluded:
            continue
        try:
            results.append(unit_apply(api, stage, n, approvals[n], excluded))
        except Refusal as exc:
            if str(exc) not in UNIT_SCAN_REFUSALS | {"unit approval drift",
                    "unit identity or generation drift", "other generation or ref drift",
                    "unit metadata drift", "unit text divergence", "unit journal state conflict"}:
                raise
            results.append({"number": n, "status": "REFUSED", "reason": str(exc)})
    next_page = page + 1 if page < pages else 1
    stage.advance_cursor(previous, next_page)
    return {"status": "UNIT_CYCLE", "page": page, "next_page": next_page, "results": results}

def unit_event_number(env):
    with open(env.get("GITHUB_EVENT_PATH", ""), "rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    require(len(raw) <= 1024 * 1024, "closure event too large")
    event = strict_json(raw)
    require(event["action"] == "closed" and event["repository"]["full_name"] == REPO
            and "pull_request" not in event["issue"], "invalid unit closure event")
    return number(event["issue"]["number"])

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("flow-cycle", "audit", "unit-preview", "unit-scan", "stock-preview", "stock-cycle", "stock-purge", "stock-report", "unit-cycle", "unit-purge", "unit-restore", "legacy-3205-purge"))
    parser.add_argument("--issues", default="")
    parser.add_argument("--stock-cutoff", default=STOCK_CUTOFF)
    parser.add_argument("--stock-category", choices=sorted(STOCK_CATEGORIES))
    args = parser.parse_args(argv)
    try:
        if args.mode == "flow-cycle":
            if __package__:
                from . import backlog_flow as flow
            else:
                import backlog_flow as flow
            current = head()
            engine = sys.modules[__name__]
            # Refuse before instantiating any remote-capable port.
            flow.workflow_context(os.environ, current, engine)
            writing = os.environ.get("BACKLOG_FLOW_COMPACTION_ENABLED") == "true"
            require(not writing or flow.FLOW_COMPACTION_ENABLED, "flow compaction not activated")
            if writing:
                flow.nominal_policy(os.environ, engine)
            token = os.environ.get("GITHUB_TOKEN", "")
            def accept(results):
                print(json.dumps({"status": "FLOW_OBSERVATIONS", "results": results},
                                 ensure_ascii=False, sort_keys=True), flush=True)
                return True
            with tempfile.TemporaryDirectory(prefix="backlog-flow-") as directory:
                result = flow.run_flow(os.environ, current, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                       engine=engine, api=(WriteAPI if writing else ReadOnlyAPI)(token), stage=GitStage(directory, token), accept=accept)
            if result["status"] == "FLOW_CURSOR_PROPOSAL":
                result.pop("results", None)  # Already emitted before cursor CAS.
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.mode == "stock-report":
            raw = sys.stdin.buffer.read(STAGE_LIMIT + 1)
            require(len(raw) <= STAGE_LIMIT, "stock report too large")
            print(json.dumps(stock_gain(strict_json(raw)), ensure_ascii=False, sort_keys=True))
            return 0
        current = head()
        token = os.environ.get("GITHUB_TOKEN", "")
        api = (WriteAPI if args.mode in ("unit-cycle", "stock-cycle", "stock-purge", "unit-purge", "unit-restore", "legacy-3205-purge") else ReadOnlyAPI)(token)
        if args.mode == "stock-cycle":
            policy, approvals = stock_admission(os.environ, current)
            with tempfile.TemporaryDirectory(prefix="backlog-stock-cycle-") as directory:
                stage = GitStage(directory, token)
                excluded = stock_exclusions(api, stage)
                result = unit_cycle(api, stage, approvals, excluded,
                                    stock=(policy["cutoff"], policy["category"], policy.get("predecessor")),
                                    current=current)
        elif args.mode == "stock-purge":
            review = stock_purge_admission(os.environ, current)
            with tempfile.TemporaryDirectory(prefix="backlog-stock-purge-") as directory:
                stage = GitStage(directory, token)
                result = stock_purge(api, stage, review, current, stock_exclusions(api, stage))
        elif args.mode == "legacy-3205-purge":
            review = strict_json(os.environ.get("BACKLOG_LEGACY_3205_REVIEW", "{}"))
            legacy_3205_authorize(os.environ, current, review)
            with tempfile.TemporaryDirectory(prefix="backlog-legacy-3205-") as directory:
                result = legacy_3205_purge(api, GitStage(directory, token), review, current, os.environ)
        elif args.mode in ("unit-cycle", "unit-purge", "unit-restore"):
            approval = unit_pilot_admission(os.environ, current, args.mode)
            with tempfile.TemporaryDirectory(prefix="backlog-unit-") as directory:
                stage = GitStage(directory, token)
                excluded = unit_legacy_exclusions(api, stage)
                # No scheduler cursor, purge, restore, or other issue in the pilot.
                result = unit_apply(api, stage, 874, approval, excluded)
        elif args.mode == "stock-preview":
            require(bool(re.fullmatch(r"[1-9]\d*", args.issues))
                    and args.stock_category is not None, "invalid stock preview arguments")
            with tempfile.TemporaryDirectory(prefix="backlog-stock-preview-") as directory:
                excluded = stock_exclusions(api, GitStage(directory, token))
                result = unit_preview(api, int(args.issues), excluded,
                                      stock=(args.stock_cutoff, args.stock_category))
        elif args.mode in ("unit-preview", "unit-scan"):
            require(bool(re.fullmatch(r"[1-9]\d*", args.issues)), "invalid unit number or page")
            with tempfile.TemporaryDirectory(prefix="backlog-unit-preview-") as directory:
                excluded = unit_legacy_exclusions(api, GitStage(directory, token))
                value = int(args.issues)
                result = (unit_preview(api, value, excluded) if args.mode == "unit-preview"
                          else unit_scan(api, value, excluded))
        else:
            require(bool(re.fullmatch(r"[1-9]\d*(?:,[1-9]\d*){0,2}", args.issues)), "invalid audit list")
            numbers = issue_numbers([int(n) for n in args.issues.split(",")])
            result = {"status": "READ_ONLY_AUDIT", "main_sha": current,
                      "issues": [audit_issue(snapshot(api, n)) for n in numbers],
                      "documents": doc_report(doc_texts(current)), "destruction_enabled": False}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except Refusal as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError, RecursionError, OSError, StopIteration):
        print("REFUSED: malformed input or response", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
