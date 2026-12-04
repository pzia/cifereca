"""Native #2311 control receipt with synthetic loaded rows, not a full app E2E.

No provider or storage port is supplied. Exercise the actual contribution,
projection, GTK focus/activation and selection model on two physical screens.
"""
from __future__ import annotations

import argparse
import os
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter
from statistics import median
from types import SimpleNamespace as NS
from unittest.mock import patch

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Gdk, Gio, GLib

from cifereca.core.consultation_scope import ConsultationKind, ConsultationScope
from cifereca.gui.book_widgets import BookListItem, BookListCell
from cifereca.gui.cover_loader import CoverLoader
from cifereca.gui.master_detail import MasterDetailPage, _same_book_row_presentation
from cifereca.gui.search_personalization_contribution import (
    mount_personalization, begin_personalization, admit_personalization,
)
from cifereca.gui.search_personalization_view import personalize_visible_rows
from cifereca.identities.models import IdentityPreferences
from cifereca.plugin_api.search_preferences import SEARCH_PREFERENCES_CAPABILITY


class Owner(NS):
    """Weak-referenceable fixture for the actual recycled cell registry."""


def verify_cache_only_cells(owner, store, context):
    """Real GTK binding through N3; cold synthetic HTTP must never enqueue."""
    import httpx
    requests = []
    with TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
        loader = CoverLoader(max_workers=1)
        original = loader.client
        def handler(request):
            requests.append(request.url)
            return httpx.Response(503)
        loader.client = httpx.Client(transport=httpx.MockTransport(handler))
        original.close()
        owner.covers = loader
        cell = BookListCell(owner)
        try:
            for index in range(store.get_n_items()):
                row = store.get_item(index)
                assert row._search_preferences_cache_only is True
                # A cold distinct URL on each occurrence, including the
                # rows made visible again by explicit strict reversal.
                row.thumbnail_url = f"https://covers.example.test/strict-{index}.png"
                assert not loader._path(row.thumbnail_url).exists()
                cell.bind(row)
                assert not loader._queued and not loader._callbacks
                assert MasterDetailPage.priority_public_document(None, row) is None
                # Exercise a thumbnail notification after materialization.
                row.set_thumbnail_url(row.thumbnail_url + "?new=1")
                assert not loader._queued and not loader._callbacks
                while context.pending():
                    context.iteration(False)
                assert requests == []
                cell.unbind()
            assert requests == []
        finally:
            cell.unbind()
            loader.close()
            del owner.covers
    # Equal metadata and key cannot keep the previously network-enabled row.
    old, new = BookListItem("same", "Notice"), BookListItem("same", "Notice")
    new._search_preferences_cache_only = True
    assert not _same_book_row_presentation(old, new)
    assert not _same_book_row_presentation(new, old)
    print("SEARCH_PREFERENCES_COLD_BIND HTTP=0")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--width", type=int, choices=(760, 1366), required=True)
    args = parser.parse_args()
    assert Gtk.init_check()
    display = Gdk.Display.get_default()
    assert display is not None
    monitor = display.get_monitors().get_item(0)
    assert monitor.get_geometry().width == args.width

    shell = Gtk.Window()
    shell.set_default_size(args.width - 40, 500)
    page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    shell.set_child(page)
    page.header_actions = Gtk.Box()
    before = Gtk.Button(label="Recherche")
    page.header_actions.append(before)
    page.append(page.header_actions)
    store = Gio.ListStore.new(BookListItem)
    page.selection = Gtk.SingleSelection.new(store)
    page.selection.set_autoselect(False)
    page.selection.set_can_unselect(True)
    rows = [BookListItem(key, "Notice") for key in ("unknown", "match", "wrong")]
    objects = {
        row.key: {"provider_id": "fixture", "item_id": row.key,
                  "metadata": {"language": language, "youth_age_ranges": ranges}}
        for row, language, ranges in zip(rows, (None, "fr", "en"), (
            [], [{"age_min": 8, "age_max": 12, "age_kind": "publisher", "source_label": "8–12"}],
            [{"age_min": 1, "age_max": 3, "age_kind": "publisher", "source_label": "1–3"}],
        ))
    }
    candidate = NS(state="ready", enabled=True,
                   descriptor=NS(entrypoint=None, capabilities=(SEARCH_PREFERENCES_CAPABILITY,)))
    manager = NS(registry_generation=1, candidates=lambda category: [candidate])
    service = NS(current_identity=NS(identity_id="a", preferences=IdentityPreferences(
        reading_languages=("fr",), search_target_age=9)))
    owner = Owner(plugin_manager=manager, service=service, search_page=page, _search_generation=1)
    witness = (service, 1, "a", 1, 1, ConsultationScope(ConsultationKind.PROFILE, "a"), frozenset({"a"}))
    selections = []
    page.selection.connect("notify::selected-item",
                           lambda *_: selections.append(page.selection.get_selected_item()))
    def render():
        projected = personalize_visible_rows(owner, rows, objects)
        store.splice(0, store.get_n_items(), projected)
    owner._render_search_results = render
    owner._sync_search_detail_after_results = lambda: None
    mount_personalization(owner, page, Gtk)
    contribution = owner._search_personalization_contribution
    assert contribution is not None
    button = contribution.button
    context = GLib.MainContext.default()
    with patch("cifereca.gui.library_refresh._library_scope", return_value=witness):
        receipt = begin_personalization(owner)
        admit_personalization(owner, receipt)
        render()
        shell.present()
        deadline = monotonic() + 5
        # Mapping can precede the first GTK allocation. Keep all geometry
        # assertions, but wait for an actual frame/allocation, bounded by 5s.
        while monotonic() < deadline and not (
            button.get_mapped() and button.get_width() > 0
            and contribution.label.get_width() > 0 and shell.get_width() > 0
        ):
            context.iteration(False)
        assert button.get_mapped() and button.get_sensitive()
        assert button.get_width() > 0 and contribution.label.get_width() > 0
        assert shell.get_width() <= args.width
        assert before.grab_focus()
        assert page.child_focus(Gtk.DirectionType.TAB_FORWARD)
        assert button.has_focus()
        assert [store.get_item(i).key for i in range(store.get_n_items())] == ["match", "unknown", "wrong"]
        page.selection.set_selected(0)
        selections.clear()
        # GTK's native activation path is shared by keyboard activation.
        assert button.activate()
        assert contribution.strict and store.get_n_items() == 1
        assert page.selection.get_selected_item() is None
        assert all(item is None for item in selections)
        assert "1/3 occurrences" in contribution.label.get_label()
        assert "éditeur 8–12 ans (« 8–12 »)" in store.get_item(0).meta
        verify_cache_only_cells(owner, store, context)
        assert button.activate()
        assert not contribution.strict and store.get_n_items() == 3
        assert page.selection.get_selected_item() is None
        verify_cache_only_cells(owner, store, context)
        # Same actual UI projection with representative loaded batches.
        # Informational timings only: no new perf threshold or provider I/O.
        for count in (1000, 10000):
            batch = [NS(key=str(i), meta="") for i in range(count)]
            mapping = {row.key: objects["match" if i % 2 else "unknown"]
                       for i, row in enumerate(batch)}
            timings = []
            for _ in range(3):
                start = perf_counter()
                projected = personalize_visible_rows(owner, batch, mapping)
                timings.append((perf_counter() - start) * 1000)
                assert len(projected) == count
            print(f"SEARCH_PREFERENCES_PROJECTION width={args.width} count={count} median_ms={median(timings):.3f}")
        owner._search_generation += 1
        assert personalize_visible_rows(owner, rows, objects) == rows
        assert not button.get_sensitive()
    shell.destroy()
    print(f"SEARCH_PREFERENCES_NATIVE width={args.width} PASS")


if __name__ == "__main__":
    main()
