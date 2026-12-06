"""Offline editorial scenario qualification against the real plugin engines."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SIM = Path(__file__).resolve().parents[1]
REPO = SIM.parent
for path in (SIM, REPO / "src/plugins/literary-criticism",
             REPO / "src/plugins/constellations"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import plugin_scenarios
from criticism_feeds import parse_feed
from literary_criticism import CriticismIndex
from constellations import ConstellationService, normalize_book


class EditorialScenariosTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        plugin_scenarios.create(self.root)

    def load(self, name):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def test_criticism_matches_and_source_replacement(self):
        data = self.load("criticism.json")
        sources, book = data["sources"], data["book"]
        index = CriticismIndex()
        self.assertEqual(index.matches_for(book), ())
        first = index.ingest("ux-critique-a", sources["ux-critique-a"]["items"],
                             replace_source=True, fresh_for_seconds=3600)
        self.assertEqual(first.accepted, 3)
        matches = index.matches_for(book)
        self.assertEqual([m.status for m in matches], ["confirmed", "suggested"])
        self.assertIn("different-edition", matches[1].reasons)
        duplicate = index.ingest("ux-critique-b", sources["ux-critique-b"]["items"],
                                 replace_source=True)
        self.assertEqual(duplicate.duplicates, 1)
        self.assertEqual(len(index.articles()), 3)
        self.assertEqual(set(index.matches_for(book)[0].article.provenance),
                         {"ux-critique-a", "ux-critique-b"})
        before = index.articles()
        failure = index.ingest("ux-critique-a", [{}], replace_source=True)
        self.assertTrue(failure.errors)
        self.assertEqual(index.articles(), before)
        self.assertEqual(index.fresh_until("ux-critique-a"), first.fresh_until)
        empty = sources["ux-critique-empty"]["items"]
        index.ingest("ux-critique-a", empty, replace_source=True)
        matches = index.matches_for(book)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].article.provenance, ("ux-critique-b",))
        index.ingest("ux-critique-b", empty, replace_source=True)
        self.assertEqual(index.matches_for(book), ())

    def test_criticism_cross_format_dedup_and_ambiguous_editions(self):
        index = CriticismIndex()
        for name in ("criticism.rss.xml", "criticism.jsonfeed.json"):
            rows = parse_feed((self.root / name).read_bytes(),
                              "https://editorial-fixtures.test/" + name)
            index.ingest(name, rows, replace_source=True)
        book = self.load("criticism.json")["book"]
        matches = index.matches_for(book)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].status, "confirmed")
        self.assertEqual(len(matches[0].article.provenance), 2)
        ranked = index.ranked_books(matches[0].article,
                                    [dict(book, book_id="a"), dict(book, book_id="b")])
        self.assertEqual(len(ranked), 2)
        self.assertTrue(all(match.status == "suggested" and "ambiguous" in match.reasons
                            for _, match in ranked))

    def test_constellation_identity_scope_and_walks(self):
        data = self.load("constellations.json")
        rows = data["records"]
        a, b = "ux-camille", "ux-alexandre"
        scoped = {identity: [rows[i] for i in data["identities"][identity]]
                  for identity in (a, b)}
        # The legacy ten rows all share French; a genuine isolated book must
        # share no relation facet, including language or length.
        detached = {"book_id": "ux-detached", "title": "Detached synthetic book",
                    "authors": ["Unique Synthetic Author"],
                    "metadata": {"language": "ja", "subjects": ["unique-topic"]}}
        scoped[a].append(detached)
        service = ConstellationService()
        ga = service.graph_for(a, scoped[a], freshness_token="same-generation")
        gb = service.graph_for(b, scoped[b], freshness_token="same-generation")
        for identity, graph in ((a, ga), (b, gb)):
            self.assertEqual(set(graph.books),
                             {normalize_book(row).key for row in scoped[identity]})
        self.assertIsNot(ga, gb)
        detached_key = normalize_book(detached).key
        self.assertEqual(ga.neighbors(detached_key), ())
        self.assertNotIn(detached_key, gb.books)
        start, end = (normalize_book(rows[i]).key for i in (0, 4))
        self.assertIsNone(ga.promenade(start, detached_key))
        for mode in ("comfort", "explorer", "project", "mood"):
            ranked = ga.rank(start, mode=mode, mood="serein")
            self.assertTrue(ranked)
            self.assertTrue(all(item.book.key in ga.books and item.book.key != start
                                for item in ranked))
            self.assertEqual(ranked, ga.rank(start, mode=mode, mood="serein"))
        for variant in ("short", "balanced", "surprising"):
            walk = ga.promenade(start, end, variant=variant)
            self.assertIsNotNone(walk)
            keys = [step.book.key for step in walk.steps]
            self.assertEqual((keys[0], keys[-1]), (start, end))
            self.assertTrue(4 <= len(keys) <= 8)
            self.assertEqual(len(keys), len(set(keys)))
            self.assertTrue(all(ga.edge(x, y) for x, y in zip(keys, keys[1:])))
        self.assertIs(service.graph_for(a, scoped[a], freshness_token="same-generation"), ga)
        service.invalidate(a)
        self.assertIsNot(service.graph_for(a, scoped[a], freshness_token="same-generation"), ga)
        self.assertIs(service.graph_for(b, scoped[b], freshness_token="same-generation"), gb)


if __name__ == "__main__":
    unittest.main()
