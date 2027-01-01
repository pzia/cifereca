import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import backlog_capitalization as c
from scripts import backlog_capitalization_docs as d
from scripts import backlog_compaction as core


def synthesis(n, domain="core", digest="a"):
    return "\n".join([
        f"{c.SYNTHESIS_MARKER}{n}:{digest * 64} -->",
        f"## Capitalisation automatique — issue #{n}",
        "",
        f"- Domaine : `{domain}`",
        "- Statut : `historical`",
        "- Décision : Conserver la décision.",
        "",
        "### Preuves",
        "- Preuve sourcée.",
    ])


def comment(n, body, bot=True):
    return {"id": 1000 + n, "body": body,
            "html_url": f"https://github.com/pzia/cifereca/issues/{n}#issuecomment-{1000 + n}",
            "user": {"login": "github-actions[bot]" if bot else "pzia",
                     "id": 41898282 if bot else 11092036}}


class API:
    def __init__(self, rows, comments):
        self.rows = rows
        self.comments = comments
        self.remaining = c.MAX_API_REQUESTS
        self.rate_limit = 5000
        self.rate_remaining = 4999
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        self.remaining -= 1
        if path.startswith("https://api.github.com/search/issues?"):
            return {"total_count": len(self.rows), "items": self.rows}
        if "/comments?" in path:
            n = int(path.split("/issues/", 1)[1].split("/", 1)[0])
            page = int(path.rsplit("=", 1)[1])
            return self.comments.get(n, []) if page == 1 else []
        raise AssertionError(path)


class CollectionTests(unittest.TestCase):
    def test_collects_only_marked_authenticated_syntheses(self):
        rows = [{"number": 123, "updated_at": "2026-12-27T00:00:00Z"}]
        api = API(rows, {123: [comment(123, "ordinary"), comment(123, synthesis(123))]})
        entries = d.collect_syntheses(api, "2026-12-01")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["domain"], "core")
        self.assertEqual(entries[0]["issue"], 123)
        self.assertIn("search/issues?", api.calls[0])

    def test_explicit_scope_does_not_search(self):
        api = API([], {123: [comment(123, synthesis(123))]})
        entries = d.collect_syntheses(api, "2026-12-01", issues=[123])
        self.assertEqual(len(entries), 1)
        self.assertFalse(any("search/issues" in path for path in api.calls))

    def test_broad_search_and_forged_comment_are_refused(self):
        api = API([{"number": n} for n in range(101)], {})
        with self.assertRaisesRegex(core.Refusal, "incomplete or too broad"):
            d.collect_syntheses(api, "2026-12-01")
        api = API([{"number": 123}], {123: [comment(123, synthesis(123), bot=False)]})
        with self.assertRaisesRegex(core.Refusal, "unauthenticated documented synthesis"):
            d.collect_syntheses(api, "2026-12-01")

    def test_parser_rejects_invalid_domain_and_marker(self):
        with self.assertRaisesRegex(core.Refusal, "invalid documented synthesis marker"):
            d.parse_synthesis("not a synthesis")
        with self.assertRaisesRegex(core.Refusal, "invalid documented synthesis domain or status"):
            d.parse_synthesis(synthesis(123, domain="unknown"))

    def test_search_path_injection_is_refused(self):
        api = d.DocsAPI("synthetic")
        with self.assertRaisesRegex(core.Refusal, "forbidden API path"):
            api.get("https://example.test/search/issues?q=secret")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "docs/backlog/capitalizations"
        self.root.mkdir(parents=True)
        self.index = self.root.parent / "index.md"
        self.index.write_text("# Index\n\n| Domaine | Document | Contenu |\n| --- | --- | --- |\n")

    def entry(self, n, domain="core"):
        body = synthesis(n, domain=domain, digest="a" if n == 123 else "b")
        return d.parse_synthesis(body, issue=n, comment_id=1000 + n)

    def test_update_is_idempotent_and_updates_index(self):
        entries = [self.entry(123), self.entry(124, domain="ux")]
        files = d.update_documents(self.root, entries)
        self.assertEqual(len(files), 3)
        core_body = (self.root / "core.md").read_text()
        self.assertIn(synthesis(123).splitlines()[0], core_body)
        index = self.index.read_text()
        self.assertIn("capitalizations/core.md", index)
        self.assertIn("capitalizations/ux.md", index)
        before = {path: path.read_text() for path in self.root.glob("*.md")}
        self.assertEqual(d.update_documents(self.root, entries), [])
        self.assertEqual({path: path.read_text() for path in self.root.glob("*.md")}, before)

    def test_budget_refusal_writes_nothing(self):
        path = self.root / "core.md"
        path.write_text("# Existant\n")
        original = path.read_text()
        index = self.index.read_text()
        with patch.object(d, "MAX_DOMAIN_TOKENS", 1):
            with self.assertRaisesRegex(core.Refusal, "domain budget exceeded"):
                d.update_documents(self.root, [self.entry(123)])
        self.assertEqual(path.read_text(), original)
        self.assertEqual(self.index.read_text(), index)


if __name__ == "__main__":
    unittest.main()
