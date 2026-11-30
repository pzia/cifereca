#!/usr/bin/env python3
"""P0 #8195: verified staging, contextual compaction and deferred capitalization."""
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
BASELINE = "8921002d1a5b9e0a4a0f0f592dbb6d669a283f4c"
DOCS = ("AGENTS.md", *(".agents/roles/" + n + ".md" for n in
        ("README", "backlog", "cicd", "core", "focus", "plugins", "ux")),
        "docs/AGENT-DELIVERY-POLICY.md", "docs/CORE-P1-3913-DIAGNOSTIC-TOOLS.md",
        "docs/BACKLOG-COMPACTION.md")
SHA = re.compile(r"[0-9a-f]{40}\Z")
REFERENCE = re.compile(r"https?://[^\s<>()\]\`]+|(?<![\w/])#\d+\b")
MAX_PAGES = 20
STANDARD_CORPUS_LIMIT = 20
LOT_BATCH = 10
LOT_STAGE_LIMIT = 8 * 1024 * 1024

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
        self.opener = urllib.request.build_opener(NoRedirect())

    def get(self, path):
        require(path == "/git/ref/heads/main" or re.fullmatch(
            r"/issues\?state=closed&sort=created&direction=asc&per_page=5&page=[1-9]\d{0,3}", path) or re.fullmatch(
            r"/issues/[1-9]\d*(?:/(?:comments|sub_issues)\?per_page=100&page=[1-9]\d*)?", path),
            "forbidden API path")
        return self._request("GET", path, 200)

    def _request(self, method, path, status, payload=None):
        req = urllib.request.Request(API + path, method=method,
            data=None if payload is None else encode(payload), headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with self.opener.open(req, timeout=30) as response:
                require(response.status == status, "unexpected API status")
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
        require(marker.startswith(("BACKLOG-STAGING-START v1 ", "BACKLOG-STAGING-DONE v1 ", "BACKLOG-STAGING-PURGE-START v1 ", "BACKLOG-STAGING-PURGED v1 ", "BACKLOG-STAGING-PROGRESS v1 ", "BACKLOG-STAGING-UNIT-DONE v2 ", "BACKLOG-STAGING-UNIT-PURGE-START v2 ", "BACKLOG-STAGING-UNIT-PURGED v2 ")), "invalid staging marker")
        return self._request("POST", f"/issues/{number(pilot)}/comments", 201, {"body": marker})

    def replace_body(self, n, body):
        return self._request("PATCH", f"/issues/{number(n)}", 200, {"body": body})

    def replace_comment(self, comment_id, body):
        return self._request("PATCH", f"/issues/comments/{number(comment_id)}", 200, {"body": body})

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
PRIORITIES = {"P0", "P-1", "P1", "P2", "P3"}
SCOPE = re.compile(r"(?m)^<!-- backlog-staging-v1: (none|[1-9]\d*(?:,[1-9]\d*)*) ; public -->$")

def closure_event(env):
    require(all(env.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "issues",
        "GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_ACTOR": "pzia",
        "GITHUB_ACTOR_ID": str(OWNER_ID), "GITHUB_TRIGGERING_ACTOR": "pzia",
        "GITHUB_WORKFLOW_REF": REPO + "/.github/workflows/backlog-compaction.yml@refs/heads/main",
    }.items()), "invalid P0 closure context")
    try:
        with open(env.get("GITHUB_EVENT_PATH", ""), "rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    except OSError:
        raise Refusal("cannot read closure event") from None
    require(len(raw) <= 1024 * 1024, "closure event too large")
    event = strict_json(raw)
    require(event["action"] == "closed" and event["repository"]["full_name"] == REPO
            and event["sender"]["id"] == OWNER_ID and event["sender"]["login"] == "pzia",
            "unauthorized P0 closure")
    issue = event["issue"]
    closed = timestamp(issue["closed_at"])
    now = dt.datetime.now(dt.timezone.utc)
    require(closed <= now < closed + dt.timedelta(hours=24), "closure expired")
    return issue

LOT_TITLE = "Lot consolidation #8195 — "


def closure_identity(issue):
    require(not issue["title"].startswith(LOT_TITLE), "historical lot excluded")
    require("pull_request" not in issue and issue["state"] == "closed"
            and issue["state_reason"] == "completed"
            and {l["name"] for l in issue["labels"]} & PRIORITIES == {"P0"},
            "not a completed closed P0")
    timestamp(issue["closed_at"])
    return {k: issue[k] for k in ("id", "number", "title", "body", "state",
                                  "state_reason", "closed_at", "labels")}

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
    # A heuristic is not a DLP guarantee. Owner's public declaration is mandatory.
    secret = re.compile(r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16}|Bearer\s+[A-Za-z0-9._~+/-]{20,})")
    require(not any(secret.search(x) for x in issue_texts(snap)), "possible secret; staging refused")
    return result

def collect_closure(api, event_issue, current):
    require(bool(SHA.fullmatch(current)), "invalid main SHA")
    identity = closure_identity(event_issue)
    root = number(identity["number"])
    require(root != 8195, "infrastructure issue excluded")
    require("PU" not in {l["name"] for l in identity["labels"]}, "suspended P0")
    matches = SCOPE.findall(identity["body"] or "")
    require(len(matches) == 1, "missing or ambiguous public closure scope")
    children = [] if matches[0] == "none" else [int(n) for n in matches[0].split(",")]
    numbers = issue_numbers([root, *children], STANDARD_CORPUS_LIMIT)
    require(not set(numbers) & {8195, 8200, 8207, 8249, 8418}, "infrastructure issue excluded")
    snapshots = {n: snapshot(api, n) for n in numbers}
    require(closure_identity(snapshots[root]["issue"]) == identity, "closure event drift")
    edges = {}
    for n, snap in snapshots.items():
        require(not any(c["body"].startswith("BACKLOG-XL-CLAIM") for c in snap["comments"]),
                "corpus claimed by XL group")
        # snapshot() already requires closed state, independently of priority/reason.
        require(not any((text or "").startswith("Corpus transféré — P0 #")
                        for text in issue_texts(snap)), "corpus already transferred")
        require(not any(c["body"].startswith("BACKLOG-STAGING-") for c in snap["comments"]), "corpus already consumed")
        subs = api.get(f"/issues/{n}/sub_issues?per_page=100&page=1")
        require(type(subs) is list and len(subs) < 100, "ambiguous native sub-issues")
        ids = sorted(number(child["number"]) for child in subs)
        summary = snap["issue"].get("sub_issues_summary")
        require(type(summary) is dict and summary.get("total") == len(ids)
                and set(ids) <= set(children) - {n}, "unresolved native sub-issue")
        edges[n] = ids
    # The exact owner-attested standard inventory is the explicit attachment.
    # Native edges, if present, must still be fully covered; no reverse mention required.
    for n, snap in snapshots.items():
        require(snapshot(api, n) == snap, "corpus drift")
        subs = api.get(f"/issues/{n}/sub_issues?per_page=100&page=1")
        require(sorted(number(child["number"]) for child in subs) == edges[n], "scope drift")
    ref = api.get("/git/ref/heads/main")
    require(ref.get("ref") == "refs/heads/main" and ref.get("object", {}).get("sha") == current,
            "main changed during collection")
    manifest = {"version": 1, "repository": REPO, "p0": root, "main_sha": current,
                "edges": {str(n): edges[n] for n in sorted(edges)},
                "snapshots": [public_projection(snapshots[n]) for n in sorted(snapshots)]}
    manifest["standard_batches"] = True
    manifest["batch_size"] = standard_batch_size(manifest)
    verify_standard_journal_capacity(manifest)
    require(len(encode(manifest)) <= LOT_STAGE_LIMIT, "staging corpus too large")
    return manifest

STAGE_PREFIX = "refs/heads/staging/backlog/p0-"
START = "BACKLOG-STAGING-START v1 "
DONE = "BACKLOG-STAGING-DONE v1 "
PURGE_START = "BACKLOG-STAGING-PURGE-START v1 "
PURGED = "BACKLOG-STAGING-PURGED v1 "
PROGRESS = "BACKLOG-STAGING-PROGRESS v1 "
CONTINUE_TITLE = "Poursuite consolidation #8195 — "
PURGE_TITLE = "Capitalisation #8195 — "
RECEIVE_TITLE = "Réception consolidation #8195 — "
RECOVER_TITLE = "Nouvelle consolidation #8195 — "

def stage_ref(n):
    if type(n) is str:
        require(n == "cursor-v2" or bool(re.fullmatch(r"issue-[1-9]\d*-[0-9a-f]{64}", n)), "invalid unit staging key")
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
        require(0 < len(raw) <= LOT_STAGE_LIMIT, "staging corpus too large")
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
        require(0 < size <= LOT_STAGE_LIMIT, "invalid staged size")
        raw = self.run("show", commit + ":manifest.json")
        require(0 < len(raw) <= LOT_STAGE_LIMIT, "invalid staged size")
        return raw

    def read_remote(self, n, commit):
        require(self.remote_head(n) == checked_sha(commit), "staging ref drift")
        self.run("fetch", "--no-tags", self.remote, stage_ref(n))
        require(self.run("rev-parse", "FETCH_HEAD").decode().strip() == commit, "staging fetch drift")
        require(self.remote_head(n) == commit, "staging ref drift")
        return self.read_commit(commit)

    def publish(self, n, raw):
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

    def advance_cursor(self, previous, page):
        key = "cursor-v2"
        require(self.remote_head(key) == previous, "cursor ref drift")
        raw = encode({"version": 2, "repository": REPO, "next_page": page})
        commit = self.make_commit(raw)
        ref = stage_ref(key)
        self.run("push", "--force-with-lease=" + ref + ":" + (previous or ""), self.remote, commit + ":" + ref)
        require(self.read_remote(key, commit) == raw, "cursor verification failed")

    def purge(self, n, commit):
        require(self.remote_head(n) == checked_sha(commit), "staging ref drift")
        ref = stage_ref(n)
        self.run("push", "--force-with-lease=" + ref + ":" + commit, self.remote, ":" + ref)
        require(self.remote_head(n) is None, "staging ref still present")

def local_stage_roundtrip(manifest):
    raw = encode(manifest)
    with tempfile.TemporaryDirectory(prefix="backlog-stage-") as directory:
        stage = GitStage(directory)
        commit = stage.make_commit(raw)
        ref = stage_ref(manifest["p0"])
        stage.run("update-ref", ref, commit, "0" * 40)
        require(stage.read_commit(commit) == raw, "staging content mismatch")
        stage.run("update-ref", "-d", ref, commit)
        require(not stage.run("for-each-ref"), "staging ref not purged")
    return {"status": "STAGING_LOCAL_ROUNDTRIP_ONLY", "p0": manifest["p0"],
            "manifest_sha256": sha256(raw), "bytes": len(raw), "destruction_enabled": False}

def main_guard(api, current):
    ref = api.get("/git/ref/heads/main")
    require(ref.get("ref") == "refs/heads/main" and ref.get("object", {}).get("sha") == current,
            "main changed")

def compact_text(text, parent):
    if not text or len(text.encode("utf-8")) < 256:
        return text
    refs = sorted(set(REFERENCE.findall(text)))
    stub = "Corpus transféré — P0 #" + str(parent) + " (consolidation #8195)."
    if refs:
        stub += "\nRéférences : " + " ".join(refs)
    # Both metrics must decrease. Keep short comments and their unique links intact.
    return stub if len(stub) < len(text) and len(stub.encode()) < len(text.encode()) else text

def same_after_write(before, after):
    """Allow only monotonic issue timestamp drift after our verified mutation."""
    if before == after:
        return True
    return (issue_timestamp_only(before["issue"], after["issue"])
            and before["comments"] == after["comments"])

def standard_batch_size(manifest):
    # Stable scan: two issue reads, paginated comments, and native edges.
    # Include the parent journal growth margin. Keep the nominal first run
    # (collection, two staging guards, batch and two final guards) bounded.
    scans = sum(3 + (len(s["comments"]) + (LOT_BATCH + 2 if s["issue"]["number"] == manifest["p0"] else 0)) // 100 + 1
                for s in manifest["snapshots"])
    return min(LOT_BATCH, max(1, 300 // scans))


def batch_size(manifest):
    if manifest.get("standard_batches") is True:
        size = manifest.get("batch_size", LOT_BATCH)
        require(type(size) is int and 1 <= size <= LOT_BATCH, "invalid standard batch size")
        if "batch_size" in manifest:
            require(size == standard_batch_size(manifest), "standard batch size mismatch")
        return size
    return LOT_BATCH


def verify_standard_journal_capacity(manifest):
    """Refuse before staging if START/PROGRESS/DONE and purge exceed pagination."""
    parent = next(s for s in manifest["snapshots"] if s["issue"]["number"] == manifest["p0"])
    mutations = len(lot_plan(manifest))
    progress = max(0, (mutations - 1) // batch_size(manifest))
    # scan_snapshot requires a final short page, even at an exact multiple of 100.
    require(len(parent["comments"]) + progress + 4 < MAX_PAGES * 100,
            "insufficient pagination capacity for standard journals")


def lot_plan(manifest):
    """Stable write order based solely on the verified original manifest."""
    parent = manifest["p0"]
    mutations = []
    for snap in manifest["snapshots"]:
        n = snap["issue"]["number"]
        old = snap["issue"]["body"]
        new = compact_text(old, parent)
        if old != new:
            mutations.append((n, None, new))
        for c in snap["comments"]:
            new = compact_text(c["body"], parent)
            if new != c["body"]:
                mutations.append((n, c["id"], new))
    return mutations

def progress_marker(digest, commit, count):
    return PROGRESS + digest + " " + commit + " " + str(count)

def expected_prefix(manifest, count):
    """Return original public projections with precisely the first count writes applied."""
    result = strict_json(encode(manifest["snapshots"]))
    by_number = {s["issue"]["number"]: s for s in result}
    mutations = lot_plan(manifest)
    require(0 <= count <= len(mutations), "invalid progress cursor")
    for n, cid, body in mutations[:count]:
        snap = by_number[n]
        snap["issue"].pop("updated_at", None)
        if cid is None:
            snap["issue"]["body"] = body
        else:
            c = next(c for c in snap["comments"] if c["id"] == cid)
            c["body"] = body
            c.pop("updated_at", None)
    return result

def standard_manifest(manifest):
    require("master" not in manifest and "xl_controls" not in manifest
            and manifest["p0"] not in (8195, 8200, 8207, 8249, 8418),
            "protected historical staging")


def verify_lot_prefix(api, manifest, digest, commit, count, journal_count=None):
    """Verify the entire real prefix separately from the durable journal cursor."""
    standard_manifest(manifest)
    if journal_count is None:
        journal_count = count
    require(0 <= journal_count <= count <= journal_count + batch_size(manifest),
            "invalid partial prefix")
    parent = manifest["p0"]
    states = {}
    originals = {s["issue"]["number"]: s for s in manifest["snapshots"]}
    for expected in expected_prefix(manifest, count):
        n = expected["issue"]["number"]
        snap = snapshot(api, n)
        states[n] = snap
        observed = public_projection(snap)
        journals = [c for c in observed["comments"] if c["body"].startswith("BACKLOG-STAGING-")]
        if n == parent:
            markers = [START + digest + " " + commit] + [
                progress_marker(digest, commit, i) for i in range(batch_size(manifest), journal_count + 1, batch_size(manifest))]
            require([c["body"] for c in journals] == markers
                    and all(c["author"] == {"login": "github-actions[bot]", "id": 41898282}
                            for c in journals), "lot journal or cursor mismatch")
            observed["comments"] = [c for c in observed["comments"] if c not in journals]
            expected["issue"].pop("updated_at", None)
        else:
            require(not journals, "unexpected child journal")
        original = originals[n]
        if "updated_at" not in expected["issue"]:
            require(timestamp(original["issue"]["updated_at"]) <= timestamp(observed["issue"].pop("updated_at")),
                    "issue timestamp regressed")
        for old, want, seen in zip(original["comments"], expected["comments"], observed["comments"]):
            if "updated_at" not in want:
                require(timestamp(old["updated_at"]) <= timestamp(seen.pop("updated_at")),
                        "comment timestamp regressed")
        require(observed == expected, "incomplete or divergent lot prefix")
        subs = api.get(f"/issues/{n}/sub_issues?per_page=100&page=1")
        require(type(subs) is list and len(subs) < 100
                and snap["issue"].get("sub_issues_summary", {}).get("total") == len(subs)
                and sorted(number(child["number"]) for child in subs) == manifest["edges"][str(n)], "scope drift")
    return states

def consolidate(api, stage, event_issue, current, clock=None, recovery=None):
    clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
    manifest = collect_closure(api, event_issue, current)
    parent = manifest["p0"]
    if recovery is not None:
        control, control_before, expected_digest = recovery
        require(control not in [s["issue"]["number"] for s in manifest["snapshots"]]
                and sha256(encode(manifest)) == expected_digest, "recovery corpus mismatch")
    raw = encode(manifest)
    digest = sha256(raw)
    require(stage.remote_head(parent) is None, "staging already exists")
    states = {s["issue"]["number"]: snapshot(api, s["issue"]["number"]) for s in manifest["snapshots"]}
    require([public_projection(states[n]) for n in sorted(states)] == manifest["snapshots"],
            "corpus changed before staging")
    require(not any(c["body"].startswith("BACKLOG-STAGING-") for snap in states.values()
                    for c in snap["comments"]), "corpus already consumed")
    mutations, projected = [], []
    for n, snap in states.items():
        old = snap["issue"]["body"]
        new = compact_text(old, parent)
        if old != new:
            mutations.append((n, None, new))
        projected.append(new or "")
        for c in snap["comments"]:
            new = compact_text(c["body"], parent)
            if new != c["body"]:
                mutations.append((n, c["id"], new))
            projected.append(new)
    require(mutations == lot_plan(manifest), "unstable mutation plan")
    before = metrics([t for snap in states.values() for t in issue_texts(snap)])
    # Count both persistent journals, even before the commit SHA is known.
    progress = [progress_marker(digest, "0" * 40, i) for i in range(batch_size(manifest), len(mutations), batch_size(manifest))]
    estimate = metrics(projected + [START + digest + " " + "0" * 40, DONE + digest + " " + "0" * 40] + progress)
    require(all(before[k] > estimate[k] for k in ("characters", "bytes")), "no positive contextual gain")
    commit = None
    written = set()
    def guard():
        authorization = event_issue if recovery is None else control_before["issue"]
        require(clock() < timestamp(authorization["closed_at"]) + dt.timedelta(hours=24), "closure expired")
        if recovery is not None:
            require(snapshot(api, control) == control_before, "recovery control changed")
        main_guard(api, current)
        for n, snap in states.items():
            observed = snapshot(api, n)
            require(observed == snap or (n in written and same_after_write(snap, observed)), "corpus drift")
            states[n] = observed
        for n in states:
            subs = api.get(f"/issues/{n}/sub_issues?per_page=100&page=1")
            require(sorted(number(child["number"]) for child in subs) == manifest["edges"][str(n)], "scope drift")
        require(stage.remote_head(parent) == commit, "staging ref drift")
        main_guard(api, current)
    guard()
    commit = stage.publish(parent, raw)
    require(stage.read_remote(parent, commit) == raw, "staging mismatch")
    guard()
    def mark(text):
        marker = api.mark(parent, text)
        require(marker.get("body") == text, "unexpected journal")
        after = snapshot(api, parent)
        expected_change(states[parent], after, marker=marker)
        states[parent] = after
        written.add(parent)
    mark(START + digest + " " + commit)
    batch = mutations[:batch_size(manifest)]
    for n, cid, body in batch:
        guard()
        if cid is None:
            api.replace_body(n, body)
            change = {"body": body}
        else:
            api.replace_comment(cid, body)
            change = {"comment": (cid, body)}
        after = snapshot(api, n)
        expected_change(states[n], after, **change)
        states[n] = after
        written.add(n)
    guard()
    if len(batch) < len(mutations):
        mark(progress_marker(digest, commit, len(batch)))
        guard()
        return {"status": "LOT_PENDING", "p0": parent, "stage_sha": commit,
                "manifest_sha256": digest, "cursor": len(batch), "total": len(mutations)}
    mark(DONE + digest + " " + commit)
    guard()
    after = metrics([t for snap in states.values() for t in issue_texts(snap)])
    return {"status": "STAGED_AND_COMPACTED", "p0": parent, "stage_sha": commit,
            "manifest_sha256": digest, "staging_bytes": len(raw), "before": before, "after": after,
            "context_gain": {k: before[k] - after[k] for k in before}, "capitalized": False,
            "global_gain_proven": False}

def continue_lot(api, stage, event_issue, current):
    require(event_issue["state"] == "closed" and event_issue["state_reason"] == "completed"
            and not event_issue["labels"] and not event_issue["assignees"]
            and event_issue["user"]["id"] == OWNER_ID, "invalid continuation control")
    control = number(event_issue["number"])
    control_before = snapshot(api, control)
    require(all(control_before["issue"].get(k) == event_issue.get(k) for k in
                ("id", "number", "body", "title", "state", "state_reason", "closed_at", "labels", "assignees")),
            "continuation control changed")
    data = strict_json(event_issue["body"].encode())
    keys = ("version", "p0", "stage_sha", "manifest_sha256", "main_sha", "cursor")
    require(type(data.get("version")) is int and data["version"] in (1, 2), "invalid continuation version")
    recovery = data["version"] == 2
    exact_keys(data, keys + ("applied",) if recovery else keys)
    require(data["main_sha"] == current, "stale continuation")
    parent = number(data["p0"])
    require(parent not in (8195, control) and event_issue["title"] == CONTINUE_TITLE + str(parent),
            "invalid continuation parent")
    commit = checked_sha(data["stage_sha"])
    raw = stage.read_remote(parent, commit)
    digest = sha256(raw)
    require(digest == data["manifest_sha256"], "staging digest mismatch")
    manifest = strict_json(raw)
    require(manifest["version"] == 1 and manifest["repository"] == REPO and manifest["p0"] == parent
            and manifest.get("standard_batches") is True, "invalid lot manifest")
    standard_manifest(manifest)
    numbers = issue_numbers([x["issue"]["number"] for x in manifest["snapshots"]],
                            STANDARD_CORPUS_LIMIT)
    require(parent in numbers and control not in numbers and 8195 not in numbers, "invalid staged corpus")
    mutations = lot_plan(manifest)
    cursor = data["cursor"]
    require(type(cursor) is int and 0 <= cursor < len(mutations) and cursor % batch_size(manifest) == 0
            and (recovery or cursor > 0), "invalid progress cursor")
    end = min(cursor + batch_size(manifest), len(mutations))
    applied = data["applied"] if recovery else cursor
    require(type(applied) is int and cursor <= applied <= end
            and (not recovery or cursor == 0 or applied > cursor), "invalid applied prefix")
    states = verify_lot_prefix(api, manifest, digest, commit, applied, journal_count=cursor)
    written = set()
    def guard():
        main_guard(api, current)
        require(snapshot(api, control) == control_before, "continuation control changed")
        for n, snap in states.items():
            observed = snapshot(api, n)
            require(observed == snap or (n in written and same_after_write(snap, observed)), "corpus drift")
            states[n] = observed
            subs = api.get(f"/issues/{n}/sub_issues?per_page=100&page=1")
            require(sorted(number(child["number"]) for child in subs) == manifest["edges"][str(n)], "scope drift")
        require(stage.remote_head(parent) == commit, "staging ref drift")
        main_guard(api, current)
    guard()
    for n, cid, body in mutations[applied:end]:
        guard()
        if cid is None:
            api.replace_body(n, body)
            change = {"body": body}
        else:
            api.replace_comment(cid, body)
            change = {"comment": (cid, body)}
        after = snapshot(api, n)
        expected_change(states[n], after, **change)
        states[n] = after
        written.add(n)
    guard()
    marker = DONE + digest + " " + commit if end == len(mutations) else progress_marker(digest, commit, end)
    response = api.mark(parent, marker)
    require(response.get("body") == marker, "continuation journal mismatch")
    after = snapshot(api, parent)
    expected_change(states[parent], after, marker=response)
    states[parent] = after
    written.add(parent)
    guard()
    result = {"status": "STAGED_AND_COMPACTED" if end == len(mutations) else "LOT_PENDING",
              "p0": parent, "stage_sha": commit, "manifest_sha256": digest, "cursor": end, "total": len(mutations)}
    if end == len(mutations):
        before = metrics([t for snap in manifest["snapshots"] for t in
                          [snap["issue"]["body"] or "", *(c["body"] for c in snap["comments"])]])
        after = metrics([t for snap in states.values() for t in issue_texts(snap)])
        result.update(before=before, after=after, staging_bytes=len(raw),
                      context_gain={k: before[k] - after[k] for k in before},
                      capitalized=False, global_gain_proven=False)
    return result

def recovery_preview(api, stage, parent, current):
    """Read-only authorization input; no staging creation or corpus mutation."""
    require(number(parent) not in (8195, 8207), "historical recovery excluded")
    target = snapshot(api, parent)["issue"]
    require(not target["title"].startswith(LOT_TITLE), "historical recovery excluded")
    require(stage.remote_head(parent) is None, "staging already exists")
    manifest = collect_closure(api, target, current)
    require("master" not in manifest, "historical recovery excluded")
    raw = encode(manifest)
    require(stage.remote_head(parent) is None, "staging already exists")
    main_guard(api, current)
    return {"status": "READ_ONLY_RECOVERY_PREVIEW", "p0": parent,
            "main_sha": current, "manifest_sha256": sha256(raw),
            "issues": [s["issue"]["number"] for s in manifest["snapshots"]],
            "staging_bytes": len(raw), "mutations": len(lot_plan(manifest)),
            "batch_size": batch_size(manifest),
            "destruction_enabled": False}


def recover_unstarted(api, stage, event_issue, current, clock=None):
    """Fresh owner control, never a rerun; bind the reviewed untouched corpus."""
    require(event_issue["state"] == "closed" and event_issue["state_reason"] == "completed"
            and not event_issue["labels"] and not event_issue["assignees"]
            and event_issue["user"]["id"] == OWNER_ID, "invalid recovery control")
    control = number(event_issue["number"])
    before = snapshot(api, control)
    require(all(before["issue"].get(k) == event_issue.get(k) for k in
                ("id", "number", "body", "title", "state", "state_reason", "closed_at", "labels", "assignees")),
            "recovery control changed")
    data = strict_json(event_issue["body"].encode())
    exact_keys(data, ("version", "p0", "main_sha", "manifest_sha256", "unstarted_review"))
    parent = number(data["p0"])
    require(type(data["version"]) is int and data["version"] == 1
            and data["main_sha"] == current and data["unstarted_review"] is True
            and parent not in (8195, 8207, control)
            and event_issue["title"] == RECOVER_TITLE + str(parent), "invalid recovery authorization")
    target = snapshot(api, parent)["issue"]
    require(not target["title"].startswith(LOT_TITLE), "historical recovery excluded")
    require(stage.remote_head(parent) is None, "staging already exists")
    return consolidate(api, stage, target, current, clock=clock,
                       recovery=(control, before, data["manifest_sha256"]))


def canonical_evidence(ref, path):
    checked_sha(ref)
    require(type(path) is str and (path == "AGENTS.md" or
            bool(re.fullmatch(r"(?:docs|\.agents/roles|\.agents/skills)/[A-Za-z0-9_./-]+\.md", path)))
            and all(part not in ("", ".", "..") for part in path.split("/")), "invalid evidence path")
    return git("show", ref + ":" + path)

def verify_compacted_corpus(api, manifest, digest, commit, control, completed=False):
    """Verify the complete compacted projection and exact bot journals."""
    standard_manifest(manifest)
    parent = manifest["p0"]
    originals = manifest["snapshots"]
    numbers = issue_numbers([x["issue"]["number"] for x in originals],
                            STANDARD_CORPUS_LIMIT)
    require(parent in numbers and control not in numbers and 8195 not in numbers,
            "invalid staged corpus")
    states = {}
    start = START + digest + " " + commit
    for original in originals:
        n = original["issue"]["number"]
        snap = snapshot(api, n)
        states[n] = snap
        projected = public_projection(snap)
        journals = [c for c in projected["comments"] if c["body"].startswith("BACKLOG-STAGING-")]
        if n == parent:
            expected_journals = [start]
            if manifest.get("standard_batches") is True:
                expected_journals += [progress_marker(digest, commit, i) for i in range(batch_size(manifest), len(lot_plan(manifest)), batch_size(manifest))]
            if completed:
                expected_journals.append(DONE + digest + " " + commit)
            require([c["body"] for c in journals] == expected_journals
                    and all(c["author"] == {"login": "github-actions[bot]", "id": 41898282}
                            for c in journals), "missing exact START or progress")
        else:
            require(not journals, "unexpected child journal")
        projected["comments"] = [c for c in projected["comments"] if c not in journals]
        expected = strict_json(encode(original))
        expected["issue"]["body"] = compact_text(expected["issue"]["body"], parent)
        # Compare preserved public provenance; server timestamps are allowed to change
        # only for items which were compacted (parent also received the journal).
        if (n == parent or expected["issue"]["body"] != original["issue"]["body"]
                or any(compact_text(c["body"], parent) != c["body"] for c in original["comments"])):
            require(timestamp(expected["issue"].pop("updated_at")) <= timestamp(projected["issue"].pop("updated_at")),
                    "issue timestamp regressed")
        for old, want, seen in zip(original["comments"], expected["comments"], projected["comments"]):
            want["body"] = compact_text(old["body"], parent)
            if want["body"] != old["body"]:
                require(timestamp(want.pop("updated_at")) <= timestamp(seen.pop("updated_at")),
                        "comment timestamp regressed")
        require(expected == projected, "incomplete or divergent compacted corpus")
        subs = api.get(f"/issues/{n}/sub_issues?per_page=100&page=1")
        require(sorted(number(child["number"]) for child in subs) == manifest["edges"][str(n)], "scope drift")
    return states


def receive_completed(api, stage, event_issue, current):
    """Finalize only an already completed deterministic transfer; never edit targets."""
    require(event_issue["state"] == "closed" and event_issue["state_reason"] == "completed"
            and not event_issue["labels"] and not event_issue["assignees"]
            and event_issue["user"]["id"] == OWNER_ID, "invalid reception control")
    control = number(event_issue["number"])
    control_before = snapshot(api, control)
    require(all(control_before["issue"].get(k) == event_issue.get(k) for k in
                ("id", "number", "body", "title", "state", "state_reason", "closed_at", "labels", "assignees")),
            "reception control changed")
    data = strict_json(event_issue["body"].encode())
    exact_keys(data, ("version", "p0", "stage_sha", "manifest_sha256", "main_sha", "reviewed"))
    require(type(data["version"]) is int and data["version"] == 1 and data["main_sha"] == current
            and data["reviewed"] is True, "reception review missing or stale")
    parent = number(data["p0"])
    require(parent not in (8195, control) and event_issue["title"] == RECEIVE_TITLE + str(parent),
            "invalid reception parent")
    commit = checked_sha(data["stage_sha"])
    raw = stage.read_remote(parent, commit)
    digest = sha256(raw)
    require(digest == data["manifest_sha256"], "staging digest mismatch")
    manifest = strict_json(raw)
    require(manifest["version"] == 1 and manifest["repository"] == REPO and manifest["p0"] == parent,
            "invalid staged manifest")
    states = verify_compacted_corpus(api, manifest, digest, commit, control)
    main_guard(api, current)
    require(snapshot(api, control) == control_before and all(snapshot(api, n) == snap for n, snap in states.items()),
            "reception corpus drift")
    require(stage.read_remote(parent, commit) == raw, "staging changed")
    main_guard(api, current)
    marker = DONE + digest + " " + commit
    response = api.mark(parent, marker)
    require(response.get("body") == marker, "reception journal mismatch")
    expected_change(states[parent], snapshot(api, parent), marker=response)
    return {"status": "RECEIVED_ALREADY_COMPACTED", "p0": parent, "stage_sha": commit,
            "manifest_sha256": digest, "destructive_mutations": 0, "capitalized": False}

def purge_capitalized(api, stage, event_issue, current, evidence_at=canonical_evidence):
    require(event_issue["state"] == "closed" and event_issue["state_reason"] == "completed"
            and event_issue["title"].startswith(PURGE_TITLE) and not event_issue["labels"]
            and not event_issue["assignees"] and event_issue["user"]["id"] == OWNER_ID,
            "invalid capitalization control")
    control = number(event_issue["number"])
    control_before = snapshot(api, control)
    require(all(control_before["issue"].get(k) == event_issue.get(k) for k in
                ("id", "number", "body", "title", "state", "state_reason", "closed_at", "labels", "assignees")),
            "capitalization control changed")
    data = strict_json(event_issue["body"].encode())
    exact_keys(data, ("version", "p0", "stage_sha", "manifest_sha256", "main_sha", "evidence", "semantic_review"))
    require(type(data["version"]) is int and data["version"] == 1 and data["main_sha"] == current
            and data["semantic_review"] is True, "capitalization review missing or stale")
    parent = number(data["p0"])
    require(parent not in (8195, control), "invalid capitalization parent")
    require(event_issue["title"] == PURGE_TITLE + str(parent), "capitalization control title mismatch")
    commit = checked_sha(data["stage_sha"])
    raw = stage.read_remote(parent, commit)
    digest = sha256(raw)
    require(digest == data["manifest_sha256"], "staging digest mismatch")
    manifest = strict_json(raw)
    require(manifest["version"] == 1 and manifest["repository"] == REPO and manifest["p0"] == parent,
            "invalid staged manifest")
    standard_manifest(manifest)
    evidence = data["evidence"]
    require(type(evidence) is list and 1 <= len(evidence) <= 30, "missing canonical evidence")
    paths = set()
    for entry in evidence:
        exact_keys(entry, ("path", "sha256"))
        path = entry["path"]
        require(path not in paths and sha256(evidence_at(current, path)) == entry["sha256"],
                "canonical evidence changed")
        paths.add(path)
    states = verify_compacted_corpus(api, manifest, digest, commit, control, completed=True)
    snap = states[parent]
    main_guard(api, current)
    require(snapshot(api, control) == control_before and all(snapshot(api, n) == original for n, original in states.items()),
            "capitalization corpus drift")
    require(stage.read_remote(parent, commit) == raw, "staging changed")
    marker = PURGE_START + digest + " " + commit + " review #" + str(control)
    response = api.mark(parent, marker)
    require(response.get("body") == marker, "purge journal mismatch")
    after_start = snapshot(api, parent)
    expected_change(snap, after_start, marker=response)
    main_guard(api, current)
    require(snapshot(api, control) == control_before, "capitalization control changed")
    require(snapshot(api, parent) == after_start and all(snapshot(api, n) == original for n, original in states.items() if n != parent), "capitalization corpus drift")
    stage.purge(parent, commit)
    marker = PURGED + digest + " " + commit + " review #" + str(control)
    response = api.mark(parent, marker)
    require(response.get("body") == marker, "purge completion journal mismatch")
    expected_change(after_start, snapshot(api, parent), marker=response)
    return {"status": "STAGING_REFERENCE_PURGED", "p0": parent, "stage_sha": commit,
            "physical_erasure_proven": False, "semantic_equivalence_proven_by_cli": False}


# #8564: unitary plan/reconciliation primitives. Read-only until the legacy
# writer has completed its active corpus and the new policy is authorized.
UNIT_EXCLUDED = frozenset({8195, 8200, 8207, 8249, 8418, 3205, 8460, 8524, 8564})
UNIT_PREFIX = "Corpus transféré — issue #"

def unit_eligible(snap, excluded=()):
    issue = snap["issue"]
    n = number(issue["number"])
    require(n not in UNIT_EXCLUDED and n not in excluded, "protected issue")
    require(issue["state"] == "closed" and "pull_request" not in issue,
            "not a closed repository issue")
    require("PU" not in {label["name"] for label in issue["labels"]}, "suspended issue")
    require(not issue["title"].startswith((LOT_TITLE, CONTINUE_TITLE, PURGE_TITLE,
            RECEIVE_TITLE, RECOVER_TITLE)), "legacy control excluded")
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

def unit_plan(snap, excluded=()):
    n = unit_eligible(snap, excluded)
    projection = public_projection(snap)
    originals = issue_texts(snap)
    targets = [unit_replacement(t, n) for t in originals]
    manifest = {"version": 2, "repository": REPO, "number": n,
                "generation": snap["issue"]["closed_at"],
                "metadata_sha256": unit_metadata(snap), "snapshot": projection}
    require(len(encode(manifest)) <= LOT_STAGE_LIMIT, "staging issue too large")
    # Count durable DONE and purge receipts; temporary staging is reported separately.
    journal_overhead = 560
    require(all(metrics(originals)[k] - metrics(targets)[k] > journal_overhead
                for k in ("bytes", "characters")), "no unit gain")
    return manifest

def unit_reconcile(manifest, snap):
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
        if old["body"] == seen["body"]:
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
        if actual == target:
            applied += 1
        else:
            pending.append((cid, target))
    return pending, applied

def unit_preview(api, n, excluded=()):
    first = snapshot(api, n)
    manifest = unit_plan(first, excluded)
    require(snapshot(api, n) == first, "unit snapshot drift")
    pending, applied = unit_reconcile(manifest, first)
    before = metrics(issue_texts(first))
    after = metrics([unit_replacement(t, n) for t in issue_texts(first)])
    return {"status": "UNIT_READ_ONLY_PREVIEW", "number": n,
            "manifest_sha256": sha256(encode(manifest)), "before": before,
            "after": after, "pending": len(pending), "applied": applied,
            "stage_bytes": len(encode(manifest)), "destruction_enabled": False,
            "authorization_verified": False}


def unit_legacy_exclusions(api, stage):
    """Read existing v1 manifests without modifying a ref or legacy journal."""
    excluded = set(UNIT_EXCLUDED)
    refs = stage.run("ls-remote", "--refs", stage.remote, STAGE_PREFIX + "*").splitlines()
    require(len(refs) <= 100, "legacy staging inventory limit")
    for line in refs:
        fields = line.decode("ascii").split("\t")
        require(len(fields) == 2 and fields[1].startswith(STAGE_PREFIX),
                "invalid legacy staging ref")
        n = number(int(fields[1][len(STAGE_PREFIX):]))
        commit = checked_sha(fields[0])
        manifest = strict_json(stage.read_remote(n, commit))
        require(manifest["version"] == 1 and manifest["repository"] == REPO
                and manifest["p0"] == n, "invalid legacy manifest")
        excluded.add(n)
        excluded.update(number(item["issue"]["number"]) for item in manifest["snapshots"])
    # The abandoned master retains the full inventory, including untransferred members.
    master = issue_data(api, 8249)
    declarations = re.findall(r"(?m)^<!-- backlog-master-lot-v1: ([1-9]\d*) ; ([1-9]\d*(?:,[1-9]\d*)*) ; public -->$",
                              master["body"] or "")
    require(0 < len(declarations) <= 100, "legacy master inventory unavailable")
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


UNIT_DONE = "BACKLOG-STAGING-UNIT-DONE v2 "
UNIT_PURGE_START = "BACKLOG-STAGING-UNIT-PURGE-START v2 "
UNIT_PURGED = "BACKLOG-STAGING-UNIT-PURGED v2 "
UNIT_BOT = {"login": "github-actions[bot]", "id": 41898282}
UNIT_BATCH = 5

def unit_key(issue):
    n = number(issue["number"])
    timestamp(issue["closed_at"])
    return f"issue-{n}-{sha256(encode([number(issue['id']), issue['closed_at']]))}"

def unit_split(snap):
    """Separate authenticated technical journal from the original comments."""
    journals = [c for c in snap["comments"] if c["body"].startswith("BACKLOG-STAGING-")]
    require(all(c["body"].startswith((UNIT_DONE, UNIT_PURGE_START, UNIT_PURGED))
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

def unit_apply(api, stage, n, approval, excluded=()):
    """Bounded writer for the exact Backlog-approved public, quiescent snapshot.
    The immutable ref is the durable START. No new control issue or cursor journal.
    Production admission belongs to the workflow; this function is tested offline.
    """
    unit_authorized(n, approval, excluded)
    live = snapshot(api, n)
    key = unit_key(live["issue"])
    # Never begin a second generation while any earlier generation exists.
    refs = stage.run("ls-remote", "--refs", stage.remote,
                     "refs/heads/staging/backlog/issue-" + str(n) + "-*").splitlines()
    require(len(refs) <= 1, "ambiguous unit staging")
    commit = stage.remote_head(key)
    require(len(refs) == int(commit is not None), "other generation or ref drift")
    if commit is None:
        manifest = unit_plan(live, excluded)
        raw = encode(manifest)
        require(sha256(raw) == approval["manifest_sha256"], "unit approval drift")
        require(snapshot(api, n) == live, "unit snapshot drift")
        commit = stage.publish(key, raw)
    else:
        raw, manifest = unit_bound_stage(stage, key, commit)
    require(sha256(raw) == approval["manifest_sha256"], "unit approval drift")
    require(stage.read_remote(key, commit) == raw, "unit staging drift")
    receipt = sha256(raw) + " " + commit
    def guard(before=None):
        require(stage.remote_head(key) == commit, "unit staging drift")
        seen = snapshot(api, n)
        require(before is None or same_after_write(before, seen), "unit concurrent edit")
        clean, journals = unit_split(seen)
        pending, applied = unit_reconcile(manifest, clean)
        require(journals in ([], [UNIT_DONE + receipt]), "unit journal state conflict")
        require(not journals or not pending, "unit incomplete with DONE")
        return seen, pending, applied, journals
    live, pending, applied, journals = guard()
    for cid, target in pending[:UNIT_BATCH]:
        live, remaining, applied, journals = guard(live)
        require(remaining and remaining[0] == (cid, target) and not journals, "unit plan drift")
        if cid is None:
            api.replace_body(n, target)
            change = {"body": target}
        else:
            api.replace_comment(cid, target)
            change = {"comment": (cid, target)}
        after = snapshot(api, n)
        expected_change(live, after, **change)
        live = after
    live, pending, applied, journals = guard(live)
    if not pending and not journals:
        live = unit_mark(api, n, live, UNIT_DONE + receipt)
        live, pending, applied, journals = guard(live)
    return {"status": "UNIT_PARTIAL" if pending else "UNIT_DONE",
            "number": n, "stage_sha": commit, "manifest_sha256": sha256(raw),
            "pending": len(pending), "applied": applied, "staging_bytes": len(raw)}

def unit_compacted_digest(clean):
    # Issue timestamp changes on journal writes; all other fields remain bound.
    issue = dict(clean["issue"])
    issue.pop("updated_at", None)
    return fingerprint({"issue": issue, "comments": clean["comments"]})

def unit_purge(api, stage, review, current, excluded=(), evidence_at=canonical_evidence):
    """Purge only after exact Backlog review, even without new documents."""
    exact_keys(review, ("number", "generation", "stage_sha", "manifest_sha256",
                        "main_sha", "reviewed", "reason", "evidence"))
    n = number(review["number"])
    require(n not in UNIT_EXCLUDED and n not in excluded, "protected issue")
    require(review["reviewed"] is True and review["main_sha"] == current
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
    main_guard(api, current)
    live = snapshot(api, n)
    require(live["issue"]["closed_at"] == review["generation"], "review generation drift")
    key = unit_key(live["issue"])
    clean, journals = unit_split(live)
    receipt = review["manifest_sha256"] + " " + commit
    start = UNIT_PURGE_START + receipt + " " + sha256(encode(review)) + " " + unit_compacted_digest(clean)
    done = UNIT_DONE + receipt
    purged = UNIT_PURGED + receipt
    observed = stage.remote_head(key)
    if observed is not None:
        require(observed == commit, "purge ref drift")
        raw, manifest = unit_bound_stage(stage, key, commit)
        require(sha256(raw) == review["manifest_sha256"], "purge manifest drift")
        pending, _ = unit_reconcile(manifest, clean)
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
    require(unit_compacted_digest(clean) == start.rsplit(" ", 1)[1]
            and journals in ([done, start], [done, start, purged]), "purge receipt drift")
    if journals == [done, start]:
        unit_mark(api, n, after, purged)
    return {"status": "UNIT_PURGED", "number": n, "physical_erasure_proven": False}


# Qualification only. Changing this constant is a distinct, reviewed activation.
UNIT_WRITES_ENABLED = False

def unit_workflow_context(env, current, *, manual=False):
    require(UNIT_WRITES_ENABLED, "unit mutations not activated")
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

def unit_cycle(api, stage, approvals, excluded, closure=None):
    """One bounded page, durable CAS cursor; the same writer handles close and sweep."""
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
    candidates = api.get("/issues?state=closed&sort=created&direction=asc&per_page=5&page=" + str(page))
    require(type(candidates) is list and len(candidates) <= 5, "invalid closed issue page")
    ids = [number(item["number"]) for item in candidates]
    require(len(ids) == len(set(ids)), "duplicate issue candidate")
    results = []
    for item in candidates:
        n = item["number"]
        if "pull_request" in item or n not in approvals or n in excluded:
            continue
        try:
            results.append(unit_apply(api, stage, n, approvals[n], excluded))
        except Refusal as exc:
            if str(exc) not in UNIT_SCAN_REFUSALS | {"unit approval drift",
                    "unit identity or generation drift", "other generation or ref drift",
                    "unit metadata drift", "unit text divergence", "unit journal state conflict"}:
                raise
            results.append({"number": n, "status": "REFUSED", "reason": str(exc)})
    next_page = page + 1 if len(candidates) == 5 and page < 9999 else 1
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
    parser.add_argument("mode", choices=("audit", "stage-preview", "closure", "unit-preview", "unit-scan", "unit-cycle", "unit-purge"))
    parser.add_argument("--issues", default="")
    args = parser.parse_args(argv)
    try:
        event_issue = closure_event(os.environ) if args.mode in ("stage-preview", "closure") else None
        current = head()
        token = os.environ.get("GITHUB_TOKEN", "")
        api = (WriteAPI if args.mode in ("closure", "unit-cycle", "unit-purge") else ReadOnlyAPI)(token)
        if args.mode in ("stage-preview", "closure"):
            require(current == os.environ.get("GITHUB_SHA"), "checkout mismatch")
            if args.mode == "stage-preview":
                result = local_stage_roundtrip(collect_closure(api, event_issue, current))
            else:
                with tempfile.TemporaryDirectory(prefix="backlog-stage-") as directory:
                    stage = GitStage(directory, token)
                    operation = (purge_capitalized if event_issue["title"].startswith(PURGE_TITLE)
                                 else receive_completed if event_issue["title"].startswith(RECEIVE_TITLE)
                                 else recover_unstarted if event_issue["title"].startswith(RECOVER_TITLE)
                                 else continue_lot if event_issue["title"].startswith(CONTINUE_TITLE)
                                 else consolidate)
                    result = operation(api, stage, event_issue, current)
        elif args.mode in ("unit-cycle", "unit-purge"):
            unit_workflow_context(os.environ, current, manual=args.mode == "unit-purge")
            with tempfile.TemporaryDirectory(prefix="backlog-unit-") as directory:
                stage = GitStage(directory, token)
                excluded = unit_legacy_exclusions(api, stage)
                if args.mode == "unit-purge":
                    result = unit_purge(api, stage, strict_json(os.environ.get("BACKLOG_UNIT_REVIEW", "")), current, excluded)
                else:
                    approvals = unit_policy(os.environ.get("BACKLOG_UNIT_APPROVALS", "[]"))
                    closure = unit_event_number(os.environ) if os.environ.get("GITHUB_EVENT_NAME") == "issues" else None
                    result = unit_cycle(api, stage, approvals, excluded, closure)
        elif args.mode in ("unit-preview", "unit-scan"):
            require(bool(re.fullmatch(r"[1-9]\d*", args.issues)), "invalid unit number or page")
            with tempfile.TemporaryDirectory(prefix="backlog-unit-preview-") as directory:
                excluded = unit_legacy_exclusions(api, GitStage(directory, token))
                value = int(args.issues)
                result = (unit_preview(api, value, excluded) if args.mode == "unit-preview"
                          else unit_scan(api, value, excluded))
        elif re.fullmatch(r"recovery:[1-9]\d*", args.issues):
            with tempfile.TemporaryDirectory(prefix="backlog-preview-") as directory:
                stage = GitStage(directory, token)
                result = recovery_preview(api, stage, int(args.issues.split(":")[1]), current)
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
