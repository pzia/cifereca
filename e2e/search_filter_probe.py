#!/usr/bin/env python3
"""P0 #660: replay real Search filters in the running CIFERECA GTK window.

The XTEST input targets the actual GTK widgets and Core search service.
The online facet stage uses a synthetic provider response.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import traceback
from time import monotonic
from threading import Event
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "environnements" / "openai-chat-debian"))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gio, Gtk

from PIL import ImageGrab
from x11_input import X11Input
from paired_book_review_fixture import BOOK as PAIRED_BOOK, verified_fixture_receipt
from cifereca.core import CiferecaCore
from cifereca.gui.main_window import MainWindow
from cifereca.models import Account, SearchResult, ItemDetail
from cifereca.providers.base import (
    ProviderSession, ProviderDescriptor, ProviderCapabilities, ManualBorrowPolicy,
)
from cifereca.plugin_api import (
    CatalogSearchFacet, CatalogSearchFacetValue, ProviderSearchResponse,
    PublicSearchNotice,
)


class _OfflineParisSession(ProviderSession):
    """Real ProviderSession shape with zero lender or network dependencies."""

    def __init__(self, credential: str, identity: str):
        super().__init__(
            descriptor=ProviderDescriptor(
                id="paris", display_name="Bibliothèques de Paris",
                description="Fixture GTK sans réseau", state="ready",
                capabilities=ProviderCapabilities(search=True, holdings=True, borrow=True),
                # The real Paris plugin publishes this ABI. Keep synthetic
                # GTK acceptance in parity without granting any new right.
                manual_borrow_policy=ManualBorrowPolicy(
                    docbase="DILICOM", primary_borrower_id="",
                    source_selection_key="primary_paris_connection_id",
                    verification="provider_observed",
                ),
            ),
            credential_id=credential, label="Paris hors ligne",
            credentials={}, options={},
        )
        self.connected = True
        self._accounts = [Account(
            unique_id="", identity_id=identity, provider_id="paris",
            credential_id=credential, display_name="Lecteur fictif",
        )]
        self.search_calls = 0
        self.holdings_calls = 0
        self.borrow_calls = 0
        self.personalization_fixture = False

    def connect(self):
        return list(self._accounts)

    def close(self):
        self.connected = False

    def search(self, query, scope="all", page=0, field="all"):
        self.search_calls += 1
        assert query == "Serpentine"
        base = SearchResult(
            id="paris:" + self.credential_id,
            record_id="edition-" + self.credential_id,
            docbase="DILICOM", medium="digital",
            title="Serpentine", author="Mélanie Fazi", type="ebook",
            format="EPUB", publisher=None, published_at=None,
            description="Notice fictive", thumbnail_url=None,
            friendly_url=None, scenario="EBOOKS",
            source_provider="paris", source_credential=self.credential_id,
            source_collection="catalog",
            # UI presentation hint is bound to this exact notice. It never
            # authorizes borrowing: Core independently checks account,
            # session, source and one-shot claim before permitting an action.
            metadata={"manual_borrow_presentation": {
                "provider_id": "paris",
                "docbase": "DILICOM",
                "record_id": "edition-" + self.credential_id,
            }},
        )
        if not self.personalization_fixture:
            return [base]
        from dataclasses import replace
        return [
            replace(base, id=base.id + ":" + suffix,
                    record_id=base.record_id + "-" + suffix,
                    title=base.title + " " + suffix,
                    thumbnail_url="https://covers.example.test/prefs-" + suffix + ".png",
                    metadata={"language": language} if language else {})
            for suffix, language in (("compatible", "fr"), ("unknown", None),
                                     ("incompatible", "en"))
        ]

    def search_with_response_facets(
        self, query, scope="all", *, field="all", content_types=(),
    ):
        # Offline synthetic catalogue producer: its SearchResult is already
        # a public, non-owned catalogue entry. The notice is explicit and
        # attached only to this response, never inferred by Core from a
        # foreign private library result.
        rows = self.search(query, scope, field=field)
        return ProviderSearchResponse(
            rows, public_notices=tuple(
                PublicSearchNotice(row) for row in rows
            ),
        )

    def holdings(self, item, search_terms=""):
        self.holdings_calls += 1
        assert item.source_credential == self.credential_id
        return ItemDetail(
            record_id=item.record_id, docbase=item.docbase,
            title=item.title, author=item.author, type=item.type,
            year=None, thumbnail_url=None, availability_status="available",
            availability_label="Disponible à l'emprunt", holdings=[],
            source_provider="paris", source_credential=self.credential_id,
        )

    def borrow(self, item, account):
        self.borrow_calls += 1
        raise AssertionError("No loan mutation in GTK acceptance")

    def borrow_explicit_with_claim(self, *args, **kwargs):
        self.borrow_calls += 1
        raise AssertionError("No loan claim/mutation in GTK acceptance")


class _ParisFixtureManager:
    """Add one explicit tested plugin declaration without removing the host."""

    def __init__(self, delegate):
        self.delegate = delegate

    def status(self, plugin_id):
        if plugin_id == "fixture.paris":
            return SimpleNamespace(
                enabled=True, state="ready",
                descriptor=SimpleNamespace(
                    id=plugin_id, type="provider.library",
                    instantiation="multiple",
                    capabilities=("acquisition.borrow",),
                ),
            )
        return self.delegate.status(plugin_id)

    def __getattr__(self, key):
        return getattr(self.delegate, key)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--width", type=int, choices=(1024, 1366, 1600), default=1366)
    # Absence preserves the original P0 1280x1024 screen exactly.
    parser.add_argument("--matched-display", action="store_true")
    parser.add_argument("--appearance", choices=("light", "dark"))
    args = parser.parse_args()
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if not os.environ.get("DISPLAY") or os.environ.get("GDK_BACKEND") != "x11":
        raise SystemExit("GTK/Xvfb X11 requis")

    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=4,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        sha = "unknown"

    core = CiferecaCore.open(no_plugins=True, activate_plugins=False)
    for i in range(36):
        # A loaded local index with two sources, two formats and two identities.
        core.storage.catalog_entry_put({
            "catalog_entry_id": f"p0-camille-{i:03d}",
            "title": f"Camille et les livres {i:03d}",
            "author": "Autrice E2E",
            "identity_id": "camille",
            "provider_id": "gallica" if i % 2 else "local",
            "item_id": f"camille-{i:03d}",
            "local_state": "remote_catalog",
            # The exact #774 paired book (index 003) is EPUB in both
            # Search and Recommendations; keep the other PDF/EPUB variety.
            "media_format": "epub" if i == 3 or i % 3 else "pdf",
            "metadata": {
                "medium": "digital", "language": "fr",
                **({
                    "isbn": PAIRED_BOOK["isbn"],
                    "subjects": [PAIRED_BOOK["subject"]],
                } if i == 3 else {}),
            },
        })
    for i in range(4):
        core.storage.catalog_entry_put({
            "catalog_entry_id": f"p0-alex-{i:03d}",
            "title": f"Camille, livre privé {i}",
            "identity_id": "alex", "provider_id": "local",
            "item_id": f"alex-{i}", "local_state": "remote_catalog",
            "media_format": "epub", "metadata": {"medium": "digital"},
        })

    result = {
        "scenario": (
            f"search-filter-{args.width}" if args.matched_display
            else "search-filter-p0"
        ), "git_sha": sha,
        "backend": "GTK4/X11/Xvfb", "identities": ["camille", "alex"],
        "steps": [], "checks": {"query": True, "rows": True, "count": True,
                               "selection": True, "scroll": True, "search_requests": True},
    }
    result["p1_3687_phase"] = "setup"
    # Private report only; the exporter accepts closed phase/type/AST line.
    result["p0_2311_stage"] = "legacy_scenario"
    capture = None
    window = None
    device = None
    baseline = None
    started = monotonic()
    search_requests = [0]
    delayed_started, delayed_returned, delayed_release = Event(), Event(), Event()
    before_stale_delivery = [None]
    stale_deadline = [0.0]
    rc = [1]
    actions = [
        ("source", lambda: window.search_controls.provider),
        ("format", lambda: window.search_controls.types),
        ("language", lambda: window.search_controls.languages),
        ("field", lambda: window.search_controls.field),
        ("support", lambda: window.search_controls.scope),
    ]

    original_search = core.library.search_known_catalog

    def counted_search(*a, **kw):
        search_requests[0] += 1
        return original_search(*a, **kw)

    core.library.search_known_catalog = counted_search

    def verify_local_facets():
        """#3687: GTK facettes disponibles, sans appel fournisseur ni mutation."""
        from cifereca.gui.query_controls import LocalQueryControls
        from cifereca.gui.master_detail import MasterDetailPage

        # Real Gtk.Label + real shared MasterDetailPage counting method.
        # A filter that hides every loaded item still reports the observed
        # total; a genuinely empty source reports no stale total.
        count_label = Gtk.Label()
        count_page = SimpleNamespace(
            store=SimpleNamespace(get_n_items=lambda: 0),
            count_label=count_label, _total_count=0,
            _count_total_only=False,
            _item_count_label=MasterDetailPage._item_count_label,
        )
        MasterDetailPage._update_count(count_page, 7)
        assert count_label.get_label() == "0 / 7 éléments"
        MasterDetailPage._update_count(count_page, 0)
        assert count_label.get_label() == ""
        result["checks"]["zero_visible_count"] = True

        events = []
        local = LocalQueryControls(lambda: events.append("changed"), "Filtre local")
        assert not local.provider.get_visible()
        assert not local.languages.get_visible()
        assert not local.types.get_visible()
        assert not local.scope.get_visible()

        local.set_choices(
            sources=(("paris", "Paris"), ("gallica", "Gallica")),
            languages=(("fr", "Français"), ("en", "English")),
        )
        assert local.provider.get_visible() and local.languages.get_visible()
        local.provider.set_values(("gallica",))
        local.languages.set_values(("fr",))
        assert local.selected_sources() == ("gallica",)
        assert local.selected_languages() == ("fr",)
        before = len(events)
        local.set_choices(
            sources=(("gallica", "Gallica"), ("kobo", "Kobo")),
            languages=(("fr", "Français"),),
        )
        assert local.selected_sources() == ("gallica",)
        assert local.selected_languages() == ("fr",)
        assert len(events) == before  # Choices updated without a new search.

        local.set_choices(sources=(), languages=())
        assert not local.provider.get_visible() and not local.languages.get_visible()
        assert local.selected_sources() == () and local.selected_languages() == ()
        assert len(events) == before
        local.set_choices(
            sources=(("kobo", "Kobo"),), languages=(("en", "English"),),
        )
        assert local.provider.get_visible() and local.languages.get_visible()
        assert local.selected_sources() == () and local.selected_languages() == ()

        # #3687: real GTK local reset is one user-visible change, not a
        # new recommendation query. Available facet choices must survive.
        local.provider.set_values(("kobo",))
        local.languages.set_values(("en",))
        local.entry.set_text("titre")
        assert local.clear_button.get_sensitive()
        reset_events = len(events)
        local.clear_button.emit("clicked")
        assert local.filter_text() == ""
        assert local.selected_sources() == ()
        assert local.selected_languages() == ()
        assert len(events) == reset_events + 1
        assert not local.clear_button.get_sensitive()
        assert tuple(local.provider.buttons) == ("kobo",)
        assert tuple(local.languages.buttons) == ("en",)
        result["checks"]["local_filter_reset"] = True

        # #3687: one malformed provider's file format must not terminate
        # GTK facet rebuilding or obscure the attested format of another
        # already-loaded document. No provider/LLM call or entitlement.
        class OpaqueFormat:
            def __str__(self):
                raise RuntimeError("invalid supplier format")

            def __repr__(self):
                raise RuntimeError("invalid supplier format")

        valid_epub = {"medium": "digital", "format": "EPUB"}
        invalid = {"medium": "digital", "format": OpaqueFormat()}
        before_documents = len(events)
        local.set_document_choices((invalid, valid_epub))
        assert local.types.get_visible() and local.scope.get_visible()
        assert tuple(local.types.buttons) == ("epub",)
        assert len(events) == before_documents
        local.types.set_values(("epub",))
        assert local.matches_document(valid_epub)
        assert not local.matches_document(invalid)
        local.types.set_values(())
        local.set_document_choices((invalid,))
        assert not local.types.get_visible() and not local.scope.get_visible()
        assert len(events) == before_documents + 2
        result["checks"]["malformed_local_document_facets"] = True

        # Local-only hiding must never change the global Search controls.
        assert window.search_controls.provider.get_visible()
        assert window.search_controls.languages.get_visible()
        result["checks"]["local_facets"] = True

    class Application(Adw.Application):
        def __init__(self):
            super().__init__(application_id="org.cifereca.SearchFiltersP0")

        def do_activate(self):
            nonlocal window, device
            # Explicit per-run mode for real #774 light/dark pairing. The
            # historical P0 probe keeps the host default unless requested.
            if args.appearance is not None:
                Adw.StyleManager.get_default().set_color_scheme(
                    Adw.ColorScheme.FORCE_LIGHT if args.appearance == "light"
                    else Adw.ColorScheme.FORCE_DARK
                )
            window = MainWindow(self, core.config, core.library, core.diagnostics)
            window.set_default_size(args.width - 40, {1024: 700, 1366: 780, 1600: 880}[args.width])
            window.present()
            device = X11Input()
            later(600, start_search)

        def do_shutdown(self):
            if device is not None:
                device.close()
            core.close()
            Gio.Application.do_shutdown(self)

    app = Application()

    def later(ms, callback):
        def run():
            try:
                if args.width == 1024:
                    allowed = {
                        "start_search": "start", "focus_search_entry": "focus",
                        "type_search": "type", "wait_results": "results",
                        "setup_scroll": "scroll", "set_baseline": "baseline",
                        "begin_delayed_search": "post_filters",
                    }
                    result["p1_3687_phase"] = allowed.get(
                        getattr(callback, "__name__", ""), "continuation",
                    )
                callback()
            except Exception as exc:
                if args.matched_display and args.width == 1366 and args.appearance is None:
                    # Never publish a traceback or arbitrary exception message.
                    # The deepest frame in this source locates the failed
                    # assertion or call site even if a dependency raised.
                    lines = [frame.lineno for frame in traceback.extract_tb(exc.__traceback__)
                             if Path(frame.filename).resolve() == Path(__file__).resolve()]
                    if lines:
                        result["p0_2311_probe_line"] = lines[-1]
                    result["p0_2311_failure_kind"] = (
                        "assertion" if isinstance(exc, AssertionError) else
                        "attribute" if isinstance(exc, AttributeError) else
                        "type" if isinstance(exc, TypeError) else
                        "runtime" if isinstance(exc, RuntimeError) else "other")
                if args.width == 1024:
                    try:
                        frames = [
                            frame.lineno for frame in traceback.extract_tb(exc.__traceback__)
                            if Path(frame.filename).name == "search_filter_probe.py"
                            and 1 <= frame.lineno <= 1100
                        ]
                        if frames:
                            result["p1_3687_probe_line"] = frames[-1]
                    except Exception:
                        pass
                fail(f"{type(exc).__name__}: {exc}")
            return False
        GLib.timeout_add(ms, run)

    def capture_stage(stage: str, *, popup: bool = False):
        nonlocal capture
        manager = Adw.StyleManager.get_default()
        # Report GTK's observed appearance at capture time, not a user label.
        appearance = "dark" if manager.get_dark() else "light"
        if args.appearance is not None:
            assert appearance == args.appearance, "GTK appearance mismatch"
        result["appearance"] = appearance
        image = ImageGrab.grab(xdisplay=os.environ["DISPLAY"])
        if args.matched_display:
            # #774: Search/Recommendations are exercised independently on
            # matching *physical* X11 displays, not a requested GTK width
            # inside the historical P0 1280px Xvfb.
            expected_height = {1024: 768, 1366: 900, 1600: 1000}[args.width]
            actual_width, actual_height = window.get_width(), window.get_height()
            assert image.size == (args.width, expected_height), (
                "Search comparison Xvfb display is not physically matched"
            )
            assert args.width - 150 <= actual_width <= args.width, (
                "Search comparison GTK window exceeds its display budget"
            )
            assert 500 <= actual_height <= expected_height
            result["p1_774_matched_geometry"] = {
                "display_width": image.width, "display_height": image.height,
                "window_width": actual_width, "window_height": actual_height,
            }
            result["checks"]["P1_774_search_real_matched_geometry"] = True
        if args.width == 1024:
            result["p1_3687_phase"] = "geometry"
            # An actual 1024x768 Xvfb screen and allocated GTK window, not
            # a requested window size rendered on a larger display.
            allocated_width, allocated_height = window.get_width(), window.get_height()
            result["search_1024_geometry"] = {
                "display_width": image.width, "display_height": image.height,
                "window_width": allocated_width, "window_height": allocated_height,
            }
            if allocated_width > 1024:
                # Closed numerical diagnosis of the true GTK minimum-width
                # contributors. No labels, identities, titles or URLs.
                widgets = {
                    "shell_header": window.shell_header,
                    "header_controls": window._header_controls,
                    "identity_dropdown": window.identity_dropdown,
                    "account_dropdown": window.account_dropdown,
                    "statistics_button": window.statistics_button,
                    "sidebar": window.sidebar,
                    "view_stack": window.view_stack,
                    "search_page": window.search_page,
                    "search_page_header": window.search_page.page_header,
                    "search_page_actions": window.search_page.header_actions,
                    "search_toolbar": window.search_page.toolbar,
                    "search_controls": window.search_controls,
                    "search_primary": window.search_controls.primary,
                    "search_filter_scroller": (
                        window.search_controls.primary.get_next_sibling()
                    ),
                    "search_paned": window.search_page.paned,
                    "search_list_stack": window.search_page.list_stack,
                    "search_list_scroll": window.search_page.scroll,
                    "search_listview": window.search_page.listview,
                    "search_detail": window.search_page.detail,
                }
                measured = {}
                for key, widget in widgets.items():
                    minimum, natural, _min_baseline, _nat_baseline = widget.measure(
                        Gtk.Orientation.HORIZONTAL, -1
                    )
                    measured[key] = (int(minimum), int(natural), int(widget.get_width()))
                result["p1_3687_minimum_widths"] = measured
                print(
                    "P1_3687_GTK_MIN_WIDTHS="
                    + ",".join(
                        f"{key}:{minimum}/{natural}/{allocated}"
                        for key, (minimum, natural, allocated) in measured.items()
                    ), flush=True,
                )
            assert image.size == (1024, 768), (
                "Recette Search 1024: dimensions physiques X11 non conformes"
            )
            assert 924 <= allocated_width <= 1024, (
                "Recette Search 1024: fenêtre réelle hors budget horizontal"
            )
            assert 500 <= allocated_height <= 768, (
                "Recette Search 1024: fenêtre réelle hors budget vertical"
            )
            result["checks"]["P1_3687_search_real_1024_geometry"] = True
        path = output / f"{stage}.png"
        image.save(path)
        capture = path
        state = snapshot()
        result["steps"].append({
            "stage": stage, "popup_expected": popup,
            "appearance": appearance, "screenshot": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            **state,
        })
        if popup and image.convert("RGB").getcolors(maxcolors=2) is not None:
            raise AssertionError("Capture GTK vide après ouverture filtre")

    def snapshot():
        page = window.search_page
        selected = page.selection.get_selected_item()
        adjust = page.scroll.get_vadjustment()
        return {
            "query": window.search_controls.entry.get_text(),
            "count": page.count_label.get_label(),
            "rows": [page.store.get_item(i).key for i in range(page.store.get_n_items())],
            "selected": getattr(selected, "key", None),
            "scroll": round(float(adjust.get_value()), 2),
            "search_requests": search_requests[0],
            "route": window.view_stack.get_visible_child_name(),
        }

    def check(stage):
        state = snapshot()
        if baseline is None:
            raise AssertionError("Recherche non initialisée avant filtre")
        for key in ("query", "rows", "count", "selected", "search_requests", "route"):
            if state[key] != baseline[key]:
                result["checks"][{"query": "query", "rows": "rows", "count": "count",
                                  "selected": "selection", "search_requests": "search_requests",
                                  "route": "route"}.get(key, key)] = False
                raise AssertionError(f"{stage}: {key} modifié par ouverture/fermeture du filtre")
        if abs(state["scroll"] - baseline["scroll"]) > 2:
            result["checks"]["scroll"] = False
            raise AssertionError(f"{stage}: scroll modifié par le filtre")

    def start_search():
        verify_local_facets()
        window.navigate("search")
        # The Stack transition must map Search before computing GTK/X11 bounds.
        later(400, focus_search_entry)

    def focus_search_entry():
        controls = window.search_controls
        coords = device.click_widget(controls.entry)  # real XTEST mouse click
        result["search_click"] = coords
        later(180, type_search)

    def type_search():
        controls = window.search_controls
        result["entry_mapped"] = bool(controls.entry.get_mapped())
        # GtkSearchEntry is a composite widget: its internal text child may
        # own key focus while GtkSearchEntry.has_focus() is false.
        result["search_entry_focus_grab"] = bool(controls.entry.grab_focus())
        if not controls.entry.get_mapped():
            raise AssertionError("Champ Recherche non visible/mappé sous GTK")
        device.type_text("Camille")           # real keyboard events
        device.key("Return", True)
        device.key("Return", False)
        later(220, wait_results)

    def wait_results():
        state = snapshot()
        if monotonic() - started > 12:
            active = core.library.current_identity
            result["preflight"] = {
                "identity": getattr(active, "identity_id", None),
                "catalogue_rows": len(core.library.catalog_entries()),
                "search_state": repr(window.search_controls.state()),
                "loaded_state": state,
            }
            raise AssertionError(
                "Recherche locale non chargée sous GTK : "
                f"query={state['query']!r} rows={len(state['rows'])} "
                f"requests={search_requests[0]} route={state['route']!r}"
            )
        if len(state["rows"]) < 30 or search_requests[0] < 1:
            later(150, wait_results)
            return
        if len(state["rows"]) != 36 or state["query"] != "Camille":
            raise AssertionError(f"Fixture locale inattendue : {len(state['rows'])} résultats")
        page = window.search_page
        page.selection.set_selected(3)
        later(250, setup_scroll)

    def setup_scroll():
        nonlocal baseline
        page = window.search_page
        adjustment = page.scroll.get_vadjustment()
        room = adjustment.get_upper() - adjustment.get_page_size()
        if room <= 20:
            raise AssertionError("Liste trop courte pour valider le scroll GTK")
        adjustment.set_value(min(120, room / 2))
        later(250, set_baseline)

    def set_baseline():
        nonlocal baseline
        baseline = snapshot()
        if (baseline["count"] != "36 résultats · Connu"
                or baseline["selected"] is None
                or baseline["search_requests"] != 1
                or baseline["scroll"] < 5):
            raise AssertionError(f"Avant filtre non probant : {baseline}")
        page = window.search_page
        # #774: the paired review must show an ACTUALLY selected real
        # GTK row whose Core source/record and public bibliography are
        # the same deterministic fixture used by the Recommendations view.
        # No ISBN/title-only merge or user account is involved.
        selected_row = page.selection.get_selected_item()
        assert selected_row is not None
        assert selected_row.title == PAIRED_BOOK["title"]
        assert selected_row.subtitle == PAIRED_BOOK["author"]
        exact = window._search_local_objects.get(selected_row.key)
        assert isinstance(exact, dict)
        assert exact.get("item_id") == PAIRED_BOOK["record_id"]
        assert exact.get("provider_id") == PAIRED_BOOK["source_provider"]
        assert exact.get("metadata", {}).get("isbn") == PAIRED_BOOK["isbn"]
        assert PAIRED_BOOK["subject"] in exact["metadata"]["subjects"]
        # A selected row alone is insufficient for a visual comparison:
        # the real Core DetailPanel must have rendered the SAME book.
        # Read only mapped GTK labels, not backing DTOs or screenshot OCR.
        def mapped_heading(widget, style):
            found = []
            stack = [widget]
            while stack:
                current = stack.pop()
                if (isinstance(current, Gtk.Label)
                        and current.get_mapped()
                        and current.has_css_class(style)):
                    found.append(current.get_text())
                child = current.get_first_child()
                while child is not None:
                    stack.append(child)
                    child = child.get_next_sibling()
            return found
        assert page.detail.get_mapped()
        assert mapped_heading(page.detail.content, "detail-title") == [
            PAIRED_BOOK["title"],
        ]
        # Search's production facet adapter turns the plain author label
        # into a keyboard-accessible Gtk.FlowBox of author chips. The
        # original Gtk.Label is intentionally hidden, not missing/stale.
        subtitle = page.detail._subtitle_label
        assert subtitle is not None and not subtitle.get_visible()
        author_group = getattr(subtitle, "_cifereca_author_facets", None)
        assert isinstance(author_group, Gtk.FlowBox)
        assert author_group.get_mapped()
        assert author_group.has_css_class("detail-subtitle")
        author_buttons = []
        stack = [author_group]
        while stack:
            current = stack.pop()
            if (isinstance(current, Gtk.Button)
                    and current.get_mapped()
                    and current.has_css_class("facet-value")
                    and getattr(current, "_cifereca_facet_field", None) == "author"):
                child = current.get_child()
                assert isinstance(child, Gtk.Label) and child.get_mapped()
                author_buttons.append(child.get_text())
            child = current.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        assert author_buttons == [PAIRED_BOOK["author"]]
        # #4761/#774: compare the real, MAPPED Core compact heading on
        # both surfaces. Previously only Recommendations proved that its
        # source/format/language were actually painted; Search's paired
        # screenshot could silently have an empty or stale compact header.
        # Search has its own honest "Disponibilité non vérifiée" row,
        # which is deliberately NOT inferred by Recommendations.
        compact_heads = []
        stack = [page.detail.content]
        while stack:
            current = stack.pop()
            if (isinstance(current, Gtk.Box)
                    and current.has_css_class("detail-heading")):
                compact_heads.append(current)
            child = current.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        assert len(compact_heads) == 1
        # The real Search facet adapter replaces ActionRow subtitles with
        # keyboard-accessible, mapped Gtk.Button chips for Source, Format
        # and Langue. Assert the *rendered* text in either representation,
        # not only the intentionally emptied ActionRow.get_subtitle().
        # A detached or hidden button does not count as visual evidence.
        def rendered_compact_values(row):
            subtitle = row.get_subtitle()
            if subtitle:
                return [subtitle]
            values = []
            stack = [row]
            while stack:
                current = stack.pop()
                # The enclosing ActionRow already identifies the facet
                # field. PyGObject can return another wrapper for a child,
                # so the Python-only _cifereca_facet_field attribute is NOT
                # durable GTK evidence. Read the mapped native button/label.
                if (isinstance(current, Gtk.Button)
                        and current.get_mapped()
                        and current.has_css_class("facet-value")):
                    label = current.get_child()
                    if isinstance(label, Gtk.Label) and label.get_mapped():
                        values.append(label.get_text())
                child = current.get_first_child()
                while child is not None:
                    stack.append(child)
                    child = child.get_next_sibling()
            return values

        compact_rows = []
        field_names = {"Source", "Format", "Langue"}
        stack = [compact_heads[0]]
        while stack:
            current = stack.pop()
            if (isinstance(current, Adw.ActionRow)
                    and current.get_mapped()
                    and current.has_css_class("detail-compact-value")):
                title = current.get_title()
                if title in field_names:
                    compact_rows.append(
                        (title, rendered_compact_values(current))
                    )
            child = current.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        expected_source = window.service.provider_display_name(
            PAIRED_BOOK["source_provider"]
        )
        actual_sources = [value for label, values in compact_rows
                          if label == "Source" for value in values]
        if actual_sources != [expected_source]:
            # Closed diagnostic counts/booleans only, never private labels.
            print("P1_4761_SAFE_SOURCE_DIAG=" + json.dumps({
                "compact_rows": len(compact_rows),
                "source_values_count": len(actual_sources),
                "source_value_equal": expected_source in actual_sources,
                "expected_source_nonempty": bool(expected_source),
            }, sort_keys=True), flush=True)
        assert actual_sources == [expected_source]
        assert [value for label, values in compact_rows
                if label == "Format" for value in values] == ["EPUB"]
        assert [value for label, values in compact_rows
                if label == "Langue" for value in values] == ["Français"]
        result["checks"]["P1_4761_search_shared_compact_essential_gtk"] = True
        # The same public Subject is already rendered in the canonical
        # Search DetailPanel metadata. Verify its actual GTK ActionRow
        # before comparing with Recommendations' new metadata section.
        detail_expanders = []
        stack = [page.detail.content]
        while stack:
            current = stack.pop()
            if isinstance(current, Adw.ExpanderRow) and current.get_title() == "Détail":
                detail_expanders.append(current)
            child = current.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        assert len(detail_expanders) == 1
        subject_rows = []
        stack = [detail_expanders[0]]
        while stack:
            current = stack.pop()
            if isinstance(current, Adw.ActionRow) and current.get_title() == "Sujet":
                subject_rows.append(current.get_subtitle())
            child = current.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        assert subject_rows == [PAIRED_BOOK["subject"]]
        result["checks"]["P1_4761_search_public_subject_in_real_gtk_detail"] = True
        result["checks"]["P1_774_search_mapped_same_book_detail"] = True
        result["p1_774_paired_book"] = verified_fixture_receipt()
        result["checks"]["P1_774_search_selected_same_synthetic_book"] = True
        capture_stage("00-before")
        next_filter(0)

    def next_filter(index: int):
        if args.width == 1024:
            result["p1_3687_phase"] = "filter_" + str(min(index, 5))
        if index == len(actions):
            begin_delayed_search()
            return
        name, widget_factory = actions[index]
        widget = widget_factory()
        widget.grab_focus()
        # Wait for GTK to scroll the horizontal filter toolbar into view.
        later(170, lambda: open_filter(index, name, widget))

    def open_filter(index, name, widget):
        result["steps"].append({
            "stage": f"{name}-click-open",
            "input": device.click_widget(widget),
        })
        later(220, lambda: observe_open(index, name, widget))

    def observe_open(index, name, widget):
        check(f"{name} ouvert")
        if isinstance(widget, Gtk.MenuButton) and not widget.get_popover().get_mapped():
            raise AssertionError(f"{name}: popover non ouvert via XTEST")
        capture_stage(f"{index+1:02d}-{name}-open", popup=True)
        device.click_widget(widget)
        later(220, lambda: observe_closed(index, name, widget))

    def observe_closed(index, name, widget):
        check(f"{name} fermé")
        if isinstance(widget, Gtk.MenuButton) and widget.get_popover().get_mapped():
            raise AssertionError(f"{name}: popover non fermé via XTEST")
        capture_stage(f"{index+1:02d}-{name}-close")
        next_filter(index + 1)

    def begin_delayed_search():
        # Exercise the REAL search widget/controller and TaskRunner while the
        # existing local service deliberately holds an older response.
        assert snapshot()["query"] == "Camille"
        def delayed_search(*args, **kwargs):
            search_requests[0] += 1
            delayed_started.set()
            if not delayed_release.wait(4):
                raise RuntimeError("local fixture search not released")
            answer = original_search(*args, **kwargs)
            # A bounded subset makes a stale UI commit visibly different
            # from the 36 initial rows, even if the editor keeps old rows.
            assert len(answer) >= 2, "Local fixture unexpectedly empty"
            delayed_returned.set()
            return answer[:1]
        core.library.search_known_catalog = delayed_search
        window.run_search(False)
        stale_deadline[0] = monotonic() + 5
        later(60, edit_while_search_pending)

    def edit_while_search_pending():
        if not delayed_started.is_set():
            if monotonic() > stale_deadline[0]:
                raise AssertionError("Delayed local query did not start")
            later(75, edit_while_search_pending)
            return
        assert not window.search_button.get_sensitive(), "Search did not stay pending"
        # A real GTK SearchEntry edit (signal + filtered view), *without*
        # launching another query: old results may not repopulate this view.
        window.search_controls.entry.set_text("Introuvable après édition")
        # The editor itself schedules a local filter projection through GTK.
        # Comparing the old, not-yet-filtered rows against the eventual view
        # mistakes that legitimate deferred projection for a stale reply.
        # Keep the deliberately delayed provider reply HELD until the edit
        # has settled, then assert that it cannot overwrite this baseline.
        later(180, capture_edited_view_before_stale_delivery)

    def capture_edited_view_before_stale_delivery():
        assert delayed_started.is_set() and not delayed_returned.is_set()
        before_stale_delivery[0] = snapshot()
        assert before_stale_delivery[0]["query"] == "Introuvable après édition"
        delayed_release.set()
        later(90, check_delayed_search)

    def check_delayed_search():
        if not delayed_returned.is_set() or not window.search_button.get_sensitive():
            if monotonic() > stale_deadline[0]:
                raise AssertionError("Delayed local search did not complete")
            later(80, check_delayed_search)
            return
        after = snapshot()
        before = before_stale_delivery[0]
        for key in ("query", "rows", "count", "selected", "route"):
            assert after[key] == before[key], (
                "Stale local result mutated GTK view after query edit", key,
                before[key], after[key],
            )
        assert search_requests[0] == 2, "Unexpected third search after editing"
        result["checks"]["stale_local_reply_ignored_after_query_edit"] = True
        result["stale_local_reply"] = {
            "pending_request_count": search_requests[0],
            "ui_query": after["query"],
            "rows_unchanged": True,
        }
        core.library.search_known_catalog = counted_search
        capture_stage("06-stale-local-reply-ignored")
        begin_loaded_search_volume()

    def begin_loaded_search_volume():
        # #1023: actual GTK list/filter over a several-thousand-entry
        # loaded snapshot. This is not a provider or SQLite throughput test.
        from dataclasses import replace
        page = window.search_page
        original_state = window.search_controls.state()
        original_rows = list(window._search_local_objects.values())
        before_calls = search_requests[0]
        rows = [
            dict(key=f"volume-1023-{i:04d}", item_id=f"edition-{i:04d}",
                 identity_id=core.library.current_identity.identity_id,
                 provider_id="local", title=f"Notice volume {i:04d}",
                 author="Auteur fictif", media_format="epub",
                 local_state="remote_catalog", metadata={"language": "fr"},
                 description="Résumé fictif", thumbnail_url=None)
            for i in range(3000)
        ]
        window.search_controls.set_state(
            replace(original_state, text="Notice volume", field="title",
                    scope="all", providers=(), types=(), languages=()),
            notify=False,
        )
        start = monotonic()
        window._populate_local_search(rows)
        render_ms = round((monotonic() - start) * 1000, 2)
        assert page.store.get_n_items() == 3000

        def verify_volume():
            assert page.listview.get_mapped()
            assert page.store.get_n_items() == 3000
            assert "3000" in page.count_label.get_text()
            # Real GtkSearchEntry signal, not a direct projection call.
            start_filter = monotonic()
            window.search_controls.entry.set_text("Notice volume 2999")
            def verify_filter():
                if page.store.get_n_items() != 1:
                    assert monotonic() - start_filter < 5, "Loaded filter did not settle"
                    later(60, verify_filter)
                    return
                assert page.store.get_item(0).key == "volume-1023-2999"
                assert page.listview.get_mapped()
                assert search_requests[0] == before_calls
                result["loaded_search_volume"] = {
                    "rows": 3000, "render_ms": render_ms,
                    "filter_settle_ms": round((monotonic() - start_filter) * 1000, 2),
                    "implicit_searches": 0,
                }
                result["checks"]["P0_1023_native_loaded_search_3000"] = True
                window.search_controls.set_state(original_state, notify=False)
                window._populate_local_search(original_rows)
                begin_c_isbn()
            later(120, verify_filter)
        later(120, verify_volume)

    def begin_c_isbn():
        # #1023 C1/C7: real GTK Search worker + retained SQLite C, not a
        # mocked cursor or a provider capture. Seed only a synthetic public
        # fixture with the Core's same-call receipt shape. No image URL.
        from dataclasses import replace
        from time import time
        from cifereca.core.notice_search_cover_producer import (
            _CORE_PUBLIC_C_WITNESS, admit_public_search_catalogue,
        )
        from cifereca.core.search_orchestration import (
            _CORE_PUBLIC_COVER_WITNESS, _public_cover_witness_coordinates,
        )
        from cifereca.core.notice_cover_repository import (
            persist_notice_cover, evict_notice_cover,
        )
        from cifereca.core.notice_c_cover_index import persist_exact_public_search_cover

        storage = core.storage
        identity = core.library.current_identity.identity_id
        expected = {}
        for record, isbn in (
            ("e2e-isbn-a", "9780140328721"),
            ("e2e-isbn-b", "0140328726"),
            ("9780140328721", None),
        ):
            metadata = {}
            if isbn is not None:
                metadata = {"isbns": [isbn], "bibliography_evidence": {"isbns": {
                    "source": "bnf.sru", "source_field": "dc.identifier",
                    "scope": "search", "record_id": record,
                    "confidence": "explicit_record_field", "freshness": "search_response",
                    "relationship": "record_identifier",
                }}}
            row = SearchResult(
                id=record, record_id=record, docbase="digital-books",
                medium="digital", title="Notice ISBN E2E", author="Auteur fictif",
                type="book", format="EPUB", publisher=None, published_at=None,
                description=None, thumbnail_url=None, friendly_url=None,
                scenario="search", source_provider="bnf", source_credential="__public__",
                source_collection="public_catalog", source_account_id=None,
                owned=False, downloadable=False, download_url=None, metadata=metadata,
            )
            row._core_notice_c_public_bibliography = _CORE_PUBLIC_C_WITNESS
            row._core_same_call_public_cover_witness = (
                _CORE_PUBLIC_COVER_WITNESS, _public_cover_witness_coordinates(row),
            )
            observation = admit_public_search_catalogue(
                row, identity_id=identity, observed_at=int(time()), public_cover_url=None,
            )
            assert observation is not None and observation.parser_version == "2"
            source = persist_notice_cover(
                storage, observation, field_path=("search_result", "thumbnail_url"),
                cover_inventory_complete=False,
            )
            canonical = persist_exact_public_search_cover(storage, source)
            assert evict_notice_cover(storage, source.document, expected_epoch=source.epoch)
            if isbn is not None:
                expected[record] = canonical.document
        assert len(set(expected.values())) == 2
        before = search_requests[0]
        state = window.search_controls.state()
        window.search_controls.set_state(
            replace(state, text="0-140-32872-6", field="isbn", scope="all",
                    providers=(), types=(), languages=()), notify=False,
        )
        device.click_widget(window.search_button)
        deadline = monotonic() + 5

        def visible_rows():
            page = window.search_page
            return [window._search_local_objects[page.store.get_item(i).key]
                    for i in range(page.store.get_n_items())]

        def check_known():
            if not window.search_button.get_sensitive() or search_requests[0] == before:
                assert monotonic() < deadline, "ISBN known worker did not finish"
                later(70, check_known)
                return
            rows = visible_rows()
            assert {row["item_id"]: row["_cover_document_ref"] for row in rows} == expected
            assert all(row["source"] == "notice_c_public" and row["identity_id"] == identity
                       for row in rows)
            assert window.search_page.listview.get_mapped()
            assert "2 résultats" in window.search_page.count_label.get_text()
            assert "Connu" in window.search_page.count_label.get_text()
            assert search_requests[0] == before + 1
            window.search_controls.entry.set_text("9780140328722")
            edit_deadline[0] = monotonic() + 5
            later(70, check_invalid)

        edit_deadline = [0.0]

        def check_invalid():
            assert search_requests[0] == before + 1
            # GtkSearchEntry emits search-changed after a debounce, not
            # synchronously on set_text. Await the actual rendered state.
            if window.search_page.store.get_n_items() != 0:
                assert monotonic() < edit_deadline[0], "Invalid ISBN filter did not settle"
                later(70, check_invalid)
                return
            assert "incomplet" in window.search_page.count_label.get_tooltip_text()
            window.search_controls.entry.set_text("9780140328721")
            edit_deadline[0] = monotonic() + 5
            later(70, check_alias)

        def check_alias():
            assert search_requests[0] == before + 1
            if window.search_page.store.get_n_items() != 2:
                assert monotonic() < edit_deadline[0], "ISBN alias filter did not settle"
                later(70, check_alias)
                return
            assert {row["item_id"]: row["_cover_document_ref"] for row in visible_rows()} == expected
            assert search_requests[0] == before + 1
            result["checks"]["P0_1023_native_retained_c_isbn"] = True
            result["retained_c_isbn"] = {
                "visible_editions": 2, "known_searches": 1, "implicit_searches": 0,
                "invalid_checksum_rows": 0, "fixture": "synthetic-public",
            }
            begin_response_facets()

        later(100, check_known)

    facet_queries = []

    def begin_response_facets():
        def search_facets(query, _scope, **_options):
            facet_queries.append(query)
            return ProviderSearchResponse([], (
                CatalogSearchFacet("CATALOGUE", 0, "Subj", "Sujets", (
                    CatalogSearchFacetValue("Théâtre", 7, False),
                )),
                CatalogSearchFacet("EBOOKS", 1, "Kind", "Types"),
            ))

        core.library._sessions["synthetic-facets"] = SimpleNamespace(
            provider_id="synthetic-facets", credential_id="fixture", connected=True,
            descriptor=SimpleNamespace(display_name="Catalogue de test"),
            capabilities=SimpleNamespace(search=True),
            search_with_response_facets=search_facets, close=lambda: None,
        )
        # Explicit ownership for the GTK facet fixture: foreign responses
        # cannot publish even descriptive facets without a public notice.
        core.library.storage.provider_connection_put({
            "identity_id": core.library.current_identity.identity_id,
            "provider_id": "synthetic-facets",
            "credential_id": "fixture", "label": "Catalogue de test",
            "enabled": True, "metadata": {},
        })
        window.search_controls.entry.set_text("Facettes")
        assert not window._search_response_facets.get_visible()
        later(100, lambda: (
            device.click_widget(window.search_global_button),
            later(100, wait_response_facets),
        ))

    def wait_response_facets():
        button = window._search_response_facets
        if not button.get_mapped():
            later(100, wait_response_facets)
            return
        assert facet_queries == ["Facettes"]
        assert window.search_page.store.get_n_items() == 0
        device.click_widget(button)
        later(200, check_response_facets)

    def check_response_facets():
        popover = window._search_response_facets.get_popover()
        assert popover.get_mapped(), "Le bouton XTEST n’a pas ouvert les facettes"
        content = popover.get_child().get_child()
        # GtkScrolledWindow wraps a non-scrollable child in a GtkViewport.
        if isinstance(content, Gtk.Viewport):
            content = content.get_child()
        labels = [item.get_label() for item in content if isinstance(item, Gtk.Label)]
        assert any("Filtrage distant non vérifié" in label for label in labels)
        assert "Catalogue de test · CATALOGUE · page 1" in labels
        assert "Catalogue de test · EBOOKS · page 2" in labels
        assert "Types · valeurs non vérifiées" in labels
        expander, = (item for item in content if isinstance(item, Gtk.Expander))
        device.click_widget(expander)
        later(200, lambda: check_response_facet_values(expander))

    def check_response_facet_values(expander):
        assert expander.get_expanded()
        assert expander.get_child().get_label() == "Théâtre · 7"
        assert facet_queries == ["Facettes"]
        capture_stage("07-response-facets", popup=True)
        window.search_controls.entry.set_text("Autre recherche")
        later(200, check_response_facets_cleared)

    def check_response_facets_cleared():
        assert not window._search_response_facets.get_visible()
        assert facet_queries == ["Facettes"]
        result["checks"]["response_facets_descriptive_and_scoped"] = True
        begin_resilience()

    # #1916: actual GTK and Core orchestration; only HTTP is synthetic.
    resilience = {}
    resilience_deadline = [0.0]
    resilience_started = [0.0]
    resilience_calls = []
    # Only the synthetic transport/envelope changes; the existing real Core
    # federation, GTK controller, store and XTEST path remain in use.
    verdict_mode = ["503"]
    verdict_cases = (
        ("401", "Resilience", "authentication_required", "live", 1),
        ("403", "Resilience", "access_denied", "live", 1),
        ("partial", "Partiel", "partial", "live", 1),
        ("zero", "Zerocatalogue", "live", "live", 0),
        ("429", "Ratelimit", "unavailable", "live", 1),
    )

    def begin_resilience():
        import httpx
        from time import time
        from cifereca.gui.query_model import QueryState
        service = core.library
        owner = service.current_identity.identity_id
        service._sessions.pop("synthetic-facets", None)
        service.storage.catalog_entry_put({
            "catalog_entry_id": "resilience-known", "identity_id": owner,
            "provider_id": "synthetic-outage", "item_id": "known-edition",
            "title": "Resilience connue", "author": "Autrice E2E",
            "local_state": "remote_catalog", "media_format": "EPUB",
            "metadata": {"source_collection": "public_catalog",
                         "medium": "digital", "mirrored_at": int(time())},
        })

        def make_session(provider, failure):
            def transport(request):
                resilience_calls.append((provider, request.url.params["q"]))
                mode = verdict_mode[0]
                return httpx.Response(int(mode) if failure and mode.isdigit() else 200, json={})
            client = httpx.Client(transport=httpx.MockTransport(transport),
                                  trust_env=False)
            credential = "fixture-" + provider
            def search(query, scope, **options):
                response = client.get("https://catalogue.invalid/search",
                                      params={"q": query})
                response.raise_for_status()
                if verdict_mode[0] == "zero" or (failure and verdict_mode[0] == "partial"):
                    return []
                return [SearchResult(
                    id=provider + ":live", record_id="live-edition",
                    docbase="TEST", medium="digital", title=query + " en ligne",
                    author="Autrice E2E", type="ebook", format="EPUB",
                    publisher=None, published_at=None, description=None,
                    thumbnail_url=None, friendly_url=None, scenario="TEST",
                    source_provider=provider, source_credential=credential,
                    source_collection="public_catalog", owned=False,
                    downloadable=False, download_url=None,
                )]
            def facets(query, scope, **options):
                return ProviderSearchResponse(search(query, scope, **options),
                    partial=failure and verdict_mode[0] == "partial")
            service.storage.provider_connection_put({
                "identity_id": owner, "provider_id": provider,
                "credential_id": credential, "label": provider,
                "enabled": True, "metadata": {},
            })
            return SimpleNamespace(
                provider_id=provider, credential_id=credential, connected=True,
                descriptor=SimpleNamespace(display_name=provider),
                capabilities=SimpleNamespace(search=True), client=client,
                search=search, search_with_response_facets=facets,
                last_search_warnings=[], close=client.close,
            )
        for provider, failure in (("synthetic-outage", True),
                                  ("synthetic-healthy", False)):
            session = make_session(provider, failure)
            resilience[provider] = session
            service._sessions[provider] = session
        run_resilience("Resilience", True)

    def run_resilience(query, known):
        from cifereca.gui.query_model import QueryState
        resilience_calls.clear()
        window.search_controls.set_state(QueryState(text=query), notify=False)
        resilience_started[0] = monotonic()
        resilience_deadline[0] = resilience_started[0] + 6
        device.click_widget(window.search_global_button)
        later(100, lambda: check_resilience(query, known))

    def check_resilience(query, known):
        expected = {"synthetic-outage": "known_catalog_stale" if known else "unavailable",
                    "synthetic-healthy": "live"}
        statuses = dict(window._online_source_statuses)
        if (not window.search_global_button.get_sensitive()
                or statuses != expected):
            if monotonic() < resilience_deadline[0]:
                later(100, lambda: check_resilience(query, known))
                return
            raise AssertionError("Resilience GTK: missing final source status")
        rows = list(window._remote_search_results)
        assert sorted(resilience_calls) == sorted((key, query) for key in expected)
        assert len(rows) == (2 if known else 1)
        assert {row.source_provider for row in rows} == (
            set(expected) if known else {"synthetic-healthy"})
        label = window.search_page.count_label.get_label()
        tooltip = window.search_page.count_label.get_tooltip_text()
        assert "source en ligne" in label
        assert ("source secours local" if known else "source indisponible") in label
        assert "catalogue.invalid" not in label + (tooltip or "")
        store = window.search_page.store
        assert store.get_n_items() == len(rows)
        items = [store.get_item(i) for i in range(store.get_n_items())]
        if known:
            stale, = (row for row in rows if row.source_provider == "synthetic-outage")
            assert stale.metadata["search_provenance"] == "known_catalog_stale"
            assert not stale.owned and not stale.downloadable
            assert stale.friendly_url is stale.download_url is None
            shown, = (item for item in items if "hors ligne" in item.meta)
            assert "Notice indexée localement le" in shown.meta
        else:
            assert all("hors ligne" not in item.meta for item in items)
        result.setdefault("resilience_1916", {})["known" if known else "empty"] = {
            "statuses": statuses, "count": len(rows),
            "requests": len(resilience_calls),
            "elapsed_ms": round((monotonic() - resilience_started[0]) * 1000),
        }
        capture_stage("07b-resilience-known" if known else "07c-resilience-empty")
        if known:
            later(100, lambda: run_resilience("Introuvable", False))
            return
        result["checks"]["P0_1916_gtk_resilience"] = True
        later(100, lambda: run_federated_verdict(0))

    def run_federated_verdict(index):
        if index == len(verdict_cases):
            for provider, session in resilience.items():
                core.library._sessions.pop(provider, None)
                session.close()
            result["checks"]["P0_1917_federated_verdicts"] = True
            result["p0_4673_stage"] = "fixture_setup"
            begin_paris_profiles()
            return
        from cifereca.gui.query_model import QueryState
        mode, query, _, _, _ = verdict_cases[index]
        verdict_mode[0] = mode
        resilience_calls.clear()
        window.search_controls.set_state(QueryState(text=query), notify=False)
        resilience_deadline[0] = monotonic() + 6
        device.click_widget(window.search_global_button)
        later(100, lambda: check_federated_verdict(index))

    def check_federated_verdict(index):
        mode, query, bad, good, count = verdict_cases[index]
        expected = {"synthetic-outage": bad, "synthetic-healthy": good}
        if (not window.search_global_button.get_sensitive()
                or dict(window._online_source_statuses) != expected):
            if monotonic() < resilience_deadline[0]:
                later(100, lambda: check_federated_verdict(index))
                return
            raise AssertionError("Federated verdict GTK: " + mode)
        rows = list(window._remote_search_results)
        assert len(rows) == count
        assert window.search_page.store.get_n_items() == count
        assert all(row.source_provider == "synthetic-healthy" and not row.owned
                   and not row.downloadable and row.download_url is None for row in rows)
        expected_calls = sorted((provider, query) for provider in expected)
        assert sorted(resilience_calls) == expected_calls, mode
        label = window.search_page.count_label.get_label()
        tooltip = window.search_page.count_label.get_tooltip_text() or ""
        text = label + " " + tooltip
        captions = {"authentication_required": "authentification requise",
                    "access_denied": "accès refusé", "partial": "résultats partiels",
                    "unavailable": "indisponible", "live": "en ligne"}
        assert captions[bad] in text and "en ligne" in text
        assert "catalogue.invalid" not in text and "secours local" not in text
        assert not any(row.metadata.get("search_provenance") == "known_catalog_stale" for row in rows)
        result.setdefault("federated_1917", {})[mode] = {
            "statuses": expected, "count": count, "requests": len(resilience_calls)}
        capture_stage("07d-federated-" + mode)
        later(100, lambda: run_federated_verdict(index + 1))

    # P0 #4673: real GTK Search + Core session routing with two owned Paris
    # accounts. UI clicks and selection are native; all provider I/O is fake.
    paris = {}
    paris_deadline = [0.0]

    def begin_paris_profiles():
        from cifereca.gui.query_model import QueryState
        service = core.library
        saved = [dict(row) for row in core.config.identities()]
        assert {"camille", "alex"} <= {row["id"] for row in saved}
        for row in saved:
            if row["id"] in {"camille", "alex"}:
                row["primary_paris_connection_id"] = "card-" + row["id"]
        core.config.set("identities", saved)
        core.config.set("providers.accounts", [
            {"id": "card-" + identity, "provider": "paris",
             "identity_id": identity, "enabled": True}
            for identity in ("camille", "alex")
        ])
        camille = _OfflineParisSession("card-camille", "camille")
        alex = _OfflineParisSession("card-alex", "alex")
        paris.update(camille=camille, alex=alex)
        service._sessions.pop("synthetic-facets", None)
        # Bob first is essential: a provider-id-first selector would return
        # Alex's credential under Camille, reproducing the original bug.
        service._sessions[service._session_key("paris", "card-alex")] = alex
        service._sessions[service._session_key("paris", "card-camille")] = camille
        service.accounts = [*camille._accounts, *alex._accounts]
        for identity in ("camille", "alex"):
            service.storage.provider_connection_put({
                "identity_id": identity, "provider_id": "paris",
                "credential_id": "card-" + identity,
                "label": "Paris fictif", "enabled": True, "metadata": {},
            })
        service._provider_plugin_ids["paris"] = "fixture.paris"
        service._plugin_manager = _ParisFixtureManager(service._plugin_manager)
        service._mirror_remote_results = lambda *_a, **_kw: 0
        service.refresh_identity_loans = lambda **_kw: []
        window.search_controls.set_state(QueryState(text="Serpentine"), notify=False)
        window.navigate("search")
        assert service.current_identity.identity_id == "camille"
        assert not any(s.search_calls for s in paris.values())
        result["p0_4673_stage"] = "initial_camille"
        search_paris("camille")

    def search_paris(identity):
        # One actual GTK button click, not a direct call to the selector.
        result["p0_4673_stage"] = "query_" + identity
        assert core.library.current_identity.identity_id == identity
        assert window.search_global_button.get_mapped()
        paris_deadline[0] = monotonic() + 6
        device.click_widget(window.search_global_button)
        later(100, lambda: await_paris_results(identity))

    def await_paris_results(identity):
        result["p0_4673_stage"] = "await_" + identity
        credential = "card-" + identity
        rows = list(window._remote_search_results)
        if (len(rows) != 1 or rows[0].source_credential != credential
                or window.search_page.store.get_n_items() != 1):
            if monotonic() < paris_deadline[0]:
                later(80, lambda: await_paris_results(identity))
                return
            raise AssertionError("Paris exact source not visible in real GTK Search")
        assert rows[0].source_provider == "paris"
        window.search_page.selection.set_selected(0)
        later(180, lambda: check_paris_action(identity))

    def check_paris_action(identity):
        result["p0_4673_stage"] = "action_" + identity
        source = paris[identity]
        book = window._remote_search_results[0]
        assert book.source_credential == source.credential_id
        # Read-only, exact Core diagnostic: no supplier GET or POST. Publish
        # only the closed code through a source-reviewed allowlist in runner.
        diagnosis = core.library.manual_borrow_diagnostic(book)
        result["p0_4673_local_reason"] = diagnosis["reason_code"]
        result["p0_4673_stage"] = "admission_" + identity
        assert diagnosis["local_action_possible"] is True
        assert core.library.can_borrow_manual(book) is True
        result["p0_4673_stage"] = "button_" + identity
        actions = [
            button for button in window.search_page.detail._action_buttons
            if getattr(button, "_cifereca_action_label", None) == "Emprunter"
        ]
        if not actions or source.holdings_calls == 0:
            if monotonic() < paris_deadline[0]:
                later(90, lambda: check_paris_action(identity))
                return
            result["p0_4673_stage"] = (
                "holdings_" + identity if source.holdings_calls == 0
                else "button_" + identity
            )
            raise AssertionError("Current Paris account has no GTK borrow action")
        assert len(actions) == 1
        assert source.borrow_calls == 0
        assert paris["alex" if identity == "camille" else "camille"].borrow_calls == 0
        result["checks"]["P0_4673_gtk_" + identity + "_exact_borrow_action"] = True
        capture_stage(
            "10-paris-camille-return"
            if identity == "camille" and paris.get("returned_from_alex")
            else "08-paris-" + identity
        )
        if identity == "alex":
            disconnect_alex()
            return
        if identity == "camille" and not paris.get("returned_from_alex"):
            old_button = actions[0]
            window._activate_identity("alex")
            assert window._remote_search_results == []
            assert window.search_page.store.get_n_items() == 0
            assert old_button.get_mapped() is False
            later(170, begin_alex_search)
        else:
            result["checks"]["P0_4673_gtk_A_B_A_no_cross_account"] = True
            result["p0_4673_stage"] = "complete"
            finish()

    def begin_alex_search():
        result["p0_4673_stage"] = "switch_alex"
        from cifereca.gui.query_model import QueryState
        assert core.library.current_identity.identity_id == "alex"
        window.search_controls.set_state(QueryState(text="Serpentine"), notify=False)
        search_paris("alex")

    def disconnect_alex():
        result["p0_4673_stage"] = "disconnect_alex"
        # Kept read-only: no supplier login/logout or account switch HTTP.
        paris["alex"].connected = False
        before = paris["alex"].search_calls
        paris["alex_prior_queries"] = before
        paris["camille_prior_queries"] = paris["camille"].search_calls
        paris["camille_prior_holdings"] = paris["camille"].holdings_calls
        assert core.library.current_identity.identity_id == "alex"
        # Force a new request with the exact same text. The former result,
        # actions and cache must be cleared BEFORE the worker finishes.
        device.click_widget(window.search_global_button)
        paris_deadline[0] = monotonic() + 6
        # XTEST injects asynchronously: the GTK event loop must first process
        # the physical button click before checking synchronous action removal.
        later(100, check_disconnected_alex_cleared)

    def check_disconnected_alex_cleared():
        result["p0_4673_stage"] = "clear_disconnected"
        # #4909: the old Alex notice must vanish, but the fresh Camille
        # bibliography may already have arrived. Do not mistake the new
        # shared catalogue for an illegal cross-profile loan.
        rows = list(window._remote_search_results)
        assert all(
            row.source_credential == "card-camille"
            and row.metadata.get("catalogue_access") == "shared_read_only"
            for row in rows
        )
        assert window.search_page.store.get_n_items() <= 1
        assert not any(
            getattr(button, "_cifereca_action_label", None) == "Emprunter"
            for button in window.search_page.detail._action_buttons
        )
        later(130, finish_disconnected_alex)

    def finish_disconnected_alex():
        result["p0_4673_stage"] = "finish_disconnected"
        if not window.search_global_button.get_sensitive():
            if monotonic() < paris_deadline[0]:
                later(100, finish_disconnected_alex)
                return
            raise AssertionError("Paris disconnected search did not finish")
        rows = list(window._remote_search_results)
        if len(rows) != 1 or window.search_page.store.get_n_items() != 1:
            if monotonic() < paris_deadline[0]:
                later(100, finish_disconnected_alex)
                return
            raise AssertionError("Paris shared bibliography not visible after disconnect")
        book = rows[0]
        assert book.source_credential == "card-camille"
        assert book.metadata.get("catalogue_access") == "shared_read_only"
        assert book.owned is False and book.downloadable is False
        assert core.library.manual_borrow_diagnostic(book)["local_action_possible"] is False
        assert core.library.can_borrow_manual(book) is False
        assert not any(
            getattr(button, "_cifereca_action_label", None) == "Emprunter"
            for button in window.search_page.detail._action_buttons
        )
        assert paris["alex"].search_calls == paris["alex_prior_queries"]
        assert paris["camille"].search_calls > paris["camille_prior_queries"]
        assert paris["camille"].holdings_calls == paris["camille_prior_holdings"]
        assert paris["camille"].borrow_calls == paris["alex"].borrow_calls == 0
        result["checks"]["P1_4909_gtk_shared_bibliography_no_foreign_rights"] = True
        capture_stage("09-paris-shared-bibliography")
        paris["returned_from_alex"] = True
        window._activate_identity("camille")
        assert window._remote_search_results == []
        later(170, begin_return_to_camille)

    def begin_return_to_camille():
        result["p0_4673_stage"] = "return_camille"
        from cifereca.gui.query_model import QueryState
        window.search_controls.set_state(QueryState(text="Serpentine"), notify=False)
        search_paris("camille")

    # #2311: extend the existing real MainWindow/provider fixture on one
    # matched desktop. Native 760/1366 control probes independently cover
    # geometry, focus, exact row binding and provenance.
    preference_receipt = {}
    # Only closed labels are eligible for the public receipt. Preserve
    # actual counters per session, including calls to the other profile.
    preference_io_phases = ("strict_before_handler", "strict_handler",
                            "strict_deferred", "reversal_before_handler",
                            "reversal_handler", "reversal_deferred")

    def preference_changed(before, after):
        changed = []
        if before[0] != after[0]:
            changed.append("local_search")
        for index, name in enumerate(("provider_search", "holdings", "borrow")):
            if any(a[index] != b[index] for a, b in zip(after[1], before[1])):
                changed.append(name)
        if before[2] != after[2]:
            changed.append("http")
        return changed

    def observe_preference_toggle(original, owner, contribution, strict):
        prefix = "strict" if strict else "reversal"
        # Capture both boundaries of the actual GTK signal handler, not
        # merely the return of XTEST which queues events asynchronously.
        before = preference_counts()
        diagnostics = result.setdefault("p0_2311_io_phases", {})
        diagnostics[prefix + "_before_handler"] = preference_changed(
            preference_receipt["keyboard_counts"], before)
        preference_receipt["io_phase"] = prefix + "_handler"
        try:
            return original(owner, contribution, strict)
        finally:
            after = preference_counts()
            diagnostics[prefix + "_handler"] = preference_changed(before, after)
            preference_receipt["handler_counts"] = after
            preference_receipt["io_phase"] = prefix + "_deferred"

    def record_preference_admission(category):
        phase = preference_receipt.get("io_phase")
        if phase not in preference_io_phases:
            return
        admitted = result.setdefault("p0_2311_io_admissions", {}).setdefault(phase, [])
        if category not in admitted:
            admitted.append(category)

    def install_preference_observers(loader):
        from unittest.mock import patch
        from cifereca.gui import search_personalization_contribution as module
        original_toggle = module.apply_strict_toggle
        original_load = loader.load
        original_submit = window.runner.submit

        def observed_toggle(owner, contribution, strict):
            if owner is window and "keyboard_counts" in preference_receipt:
                return observe_preference_toggle(original_toggle, owner, contribution, strict)
            return original_toggle(owner, contribution, strict)

        def observed_load(url, callback, **kwargs):
            # Observe a potential remote admission, not a network request.
            # Only fixture URLs are inspected; do not retain their values.
            if (type(url) is str and url.startswith("https://covers.example.test/prefs-")
                    and kwargs.get("cache_only", False) is not True
                    and not loader.cache_only_active):
                if kwargs.get("force", False) or not loader._path(url).is_file():
                    record_preference_admission("cold_network_enabled_cover")
                else:
                    record_preference_admission("warm_network_enabled_cover")
            return original_load(url, callback, **kwargs)

        def observed_submit(*args, **kwargs):
            if kwargs.get("kind") == "holdings":
                record_preference_admission("holdings_task")
            return original_submit(*args, **kwargs)

        patches = (
            patch.object(module, "apply_strict_toggle", new=observed_toggle),
            patch.object(loader, "load", new=observed_load),
            patch.object(window.runner, "submit", new=observed_submit),
        )
        for observer in patches:
            observer.start()
        preference_receipt["observers"] = patches

    def begin_personalization_receipt():
        result["p0_2311_stage"] = "fixture_setup"
        from io import BytesIO
        from unittest.mock import patch
        import httpx
        from PIL import Image
        from cifereca.gui.query_model import QueryState
        from cifereca.gui.search_personalization_contribution import mount_personalization
        from cifereca.plugin_api.search_preferences import SEARCH_PREFERENCES_CAPABILITY

        assert core.library.current_identity.identity_id == "camille"
        assert core.library.current_identity.preferences.reading_languages == ("fr",)
        assert core.library.current_identity.preferences.search_target_age is None
        result["p0_2311_stage"] = "capability"
        manager = window.plugin_manager
        original_candidates = manager.candidates
        candidate = SimpleNamespace(
            state="ready", enabled=True,
            descriptor=SimpleNamespace(entrypoint=None,
                                       capabilities=(SEARCH_PREFERENCES_CAPABILITY,)),
        )
        def candidates(category, *, ready_only=True):
            existing = list(original_candidates(category, ready_only=ready_only))
            return existing + [candidate] if category == "meta.bundle" else existing
        capability = patch.object(manager, "candidates", side_effect=candidates)
        capability.start()
        mount_personalization(window, window.search_page, Gtk)
        contribution = window._search_personalization_contribution
        assert contribution is not None
        result["p0_2311_stage"] = "transport"
        loader = window.covers
        image = BytesIO()
        Image.new("RGB", (40, 60), (60, 90, 120)).save(image, format="PNG")
        payload = image.getvalue()
        requests = []
        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(200, content=payload,
                                  headers={"content-type": "image/png"})
        original_client = loader.client
        mock_client = httpx.Client(transport=httpx.MockTransport(handler))
        loader.client = mock_client
        preference_receipt.update(capability=capability, contribution=contribution,
                                  loader=loader, original_client=original_client,
                                  mock_client=mock_client, requests=requests,
                                  deadline=monotonic() + 8,
                                  initial_search=paris["camille"].search_calls)
        install_preference_observers(loader)
        result["p0_2311_stage"] = "submit"
        paris["camille"].personalization_fixture = True
        window.search_controls.set_state(QueryState(text="Serpentine"), notify=False)
        window.run_search(True)
        later(100, wait_personalization_results)

    def preference_counts():
        return (search_requests[0], tuple(
            (paris[key].search_calls, paris[key].holdings_calls, paris[key].borrow_calls)
            for key in ("camille", "alex")
        ), len(preference_receipt["requests"]))

    def preference_keys():
        store = window.search_page.store
        return tuple(store.get_item(i).key for i in range(store.get_n_items()))

    def preference_loader_idle():
        loader = preference_receipt["loader"]
        with loader._lock:
            return not (loader._queued or loader._callbacks or loader._preview_jobs)

    def wait_personalization_results():
        result["p0_2311_stage"] = "wait_results"
        contribution = preference_receipt["contribution"]
        if (not window.search_global_button.get_sensitive()
                or len(window._remote_search_results) != 3
                or len(preference_keys()) != 3
                or not contribution.button.get_sensitive()
                or not preference_loader_idle()
                or not preference_receipt["requests"]):
            assert monotonic() < preference_receipt["deadline"], "Preference search/positive HTTP control"
            later(100, wait_personalization_results)
            return
        result["p0_2311_stage"] = "admitted_results"
        assert paris["camille"].search_calls > preference_receipt["initial_search"]
        assert not contribution.strict
        preference_receipt["keys"] = preference_keys()
        preference_receipt["source_rows"] = tuple(window._remote_search_results)
        assert all(row.thumbnail_url and row.thumbnail_url.startswith(
            "https://covers.example.test/prefs-") for row in window._remote_search_results)
        store = window.search_page.store
        assert "compatible" in store.get_item(0).meta
        # Select a real admitted occurrence first, so strict must clear an
        # actual detail without repeating its provider holdings request.
        preference_receipt["holdings_before"] = paris["camille"].holdings_calls
        window.search_page.selection.set_selected(0)
        later(200, cool_personalization_cache)

    def cool_personalization_cache():
        result["p0_2311_stage"] = "wait_holdings"
        if (paris["camille"].holdings_calls <= preference_receipt["holdings_before"]
                or not preference_loader_idle()):
            assert monotonic() < preference_receipt["deadline"], "Preference initial holdings"
            later(100, cool_personalization_cache)
            return
        # The positive initial HTTP control makes an accidentally disconnected
        # transport detectable. Remove only physical bytes for these three
        # fixture URLs, keeping every documentary N2 receipt unchanged.
        result["p0_2311_stage"] = "cool_cache"
        loader = preference_receipt["loader"]
        urls = tuple(row.thumbnail_url for row in window._remote_search_results)
        assert any(loader._path(url).is_file() for url in urls)
        for url in urls:
            loader.invalidate(loader._path(url))
            assert not loader._path(url).exists()
        result["p0_2311_stage"] = "strict_keyboard"
        preference_receipt["counts"] = preference_counts()
        preference_receipt["keyboard_counts"] = preference_receipt["counts"]
        preference_receipt["io_phase"] = "strict_before_handler"
        contribution = preference_receipt["contribution"]
        assert contribution.button.grab_focus()
        assert contribution.button.has_focus()
        device.key("space", True)
        device.key("space", False)
        later(250, check_personalization_strict)

    def check_personalization_strict():
        result["p0_2311_stage"] = "strict_check"
        contribution = preference_receipt["contribution"]
        assert contribution.strict
        assert len(preference_keys()) == 1
        assert preference_keys() == preference_receipt["keys"][:1]
        assert window.search_page.selection.get_selected_item() is None
        now = preference_counts()
        result["p0_2311_io_phases"]["strict_deferred"] = preference_changed(
            preference_receipt["handler_counts"], now)
        assert now == preference_receipt["counts"]
        assert preference_loader_idle()
        result["p0_2311_stage"] = "reversal_keyboard"
        preference_receipt["keyboard_counts"] = now
        preference_receipt["io_phase"] = "reversal_before_handler"
        assert contribution.button.has_focus()
        device.key("space", True)
        device.key("space", False)
        later(300, check_personalization_reversal)

    def check_personalization_reversal():
        result["p0_2311_stage"] = "reversal_check"
        contribution = preference_receipt["contribution"]
        assert not contribution.strict
        assert preference_keys() == preference_receipt["keys"]
        assert window.search_page.selection.get_selected_item() is None
        assert tuple(window._remote_search_results) == preference_receipt["source_rows"]
        assert all(current is original for current, original in zip(
            window._remote_search_results, preference_receipt["source_rows"]))
        now = preference_counts()
        result["p0_2311_io_phases"]["reversal_deferred"] = preference_changed(
            preference_receipt["handler_counts"], now)
        assert now == preference_receipt["counts"]
        assert preference_loader_idle()
        assert all(not preference_receipt["loader"]._path(row.thumbnail_url).exists()
                   for row in window._remote_search_results)
        assert paris["camille"].borrow_calls == paris["alex"].borrow_calls == 0
        print("SEARCH_PREFERENCES_MAINWINDOW search=0 holdings=0 borrow=0 HTTP=0 cold_reversal=PASS",
              flush=True)
        result["checks"]["P0_2311_mainwindow_cache_only"] = True
        before = preference_receipt["counts"]
        after = preference_counts()
        result["p0_2311_zero_io"] = {
            "local_search": after[0] - before[0],
            "provider_search": sum(a[0] - b[0] for a, b in zip(after[1], before[1])),
            "holdings": sum(a[1] - b[1] for a, b in zip(after[1], before[1])),
            "borrow": sum(a[2] - b[2] for a, b in zip(after[1], before[1])),
            "http": after[2] - before[2],
        }
        result["p0_2311_stage"] = "cleanup"
        preference_receipt["io_phase"] = None
        for observer in reversed(preference_receipt["observers"]):
            observer.stop()
        preference_receipt["loader"].client = preference_receipt["original_client"]
        preference_receipt["mock_client"].close()
        preference_receipt["capability"].stop()
        paris["camille"].personalization_fixture = False
        window.search_page.remove(contribution.button.get_parent())
        window._search_personalization_contribution = None
        window._search_personalization_witness = None
        result["p0_2311_stage"] = "complete"
        finish()

    def finish():
        if args.matched_display and args.width == 1366 and args.appearance is None:
            if not result["checks"].get("P0_2311_mainwindow_cache_only"):
                begin_personalization_receipt()
                return
            from page_lifecycle_witness import verify_page_lifecycle
            verify_page_lifecycle(window, Gtk)
            assert paris["camille"].borrow_calls == paris["alex"].borrow_calls == 0
            result["checks"]["P0_4010_native_page_lifecycle"] = True
        result["status"] = "PASS"
        result["duration_seconds"] = round(monotonic() - started, 2)
        result["before"] = baseline
        if capture is not None:
            shutil.copyfile(capture, output / "screen.png")
        write_report()
        rc[0] = 0
        app.quit()

    def fail(message):
        result["status"] = "FAIL"
        result["error"] = message
        if window is not None:
            try:
                result["failure_state"] = snapshot()
            except Exception:
                pass
        result["duration_seconds"] = round(monotonic() - started, 2)
        if capture is not None:
            shutil.copyfile(capture, output / "screen.png")
        write_report()
        app.quit()

    def write_report():
        (output / "screen.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    GLib.timeout_add_seconds(65, lambda: (fail("timeout GTK P0 (65s)"), False)[1] if rc[0] else False)
    app.run([sys.argv[0]])
    if not (output / "screen.json").is_file():
        result["status"] = "FAIL"
        result["error"] = "application GTK fermée avant preuve"
        write_report()
    return rc[0]


if __name__ == "__main__":
    raise SystemExit(main())
