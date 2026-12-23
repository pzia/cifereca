from __future__ import annotations
from typing import Callable, TYPE_CHECKING
import time
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk
from .book_widgets import BookListItem, BookListCell
from .detail_panel import DetailPanel
from .detail_selection_perf import capture_detail_selection
from .library_render_controller import _observe_after_paint
from .action_widgets import add_css, AdaptiveActionBar
from .layout import MASTER_DETAIL_NARROW_WINDOW_WIDTH, master_detail_is_narrow
if TYPE_CHECKING:
    from .main_window import MainWindow


# A producer may omit its private _public_row_content revision token. In
# that case identical SourceKeys alone are not sufficient to reuse a GTK cell:
# the same verified book can acquire a thumbnail, title, author or fallback
# cover in a later snapshot. Compare only bounded, already-built UI fields;
# never fetch suppliers or inspect business rights from this common widget.
_BOOK_ROW_VISIBLE_FIELDS = (
    "title", "subtitle", "meta", "badge", "badge_style", "thumbnail_url",
    "default_thumbnail_url", "cover_provider", "cover_record_id",
    "cover_title", "cover_author", "cover_year",
    "action_label", "action_icon_name",
    # The source's N2 association is part of the row's visual contract even
    # when an old supplier thumbnail URL remains textually unchanged.
    "_cover_document_ref",
)


def _same_book_row_presentation(old: BookListItem, new: BookListItem) -> bool:
    """Preserve append-fast only for unchanged on-screen book presentation."""
    old_revision = getattr(old, "_public_row_content", None)
    new_revision = getattr(new, "_public_row_content", None)
    # Rich adapters may encode additional action/source context, but a
    # mistakenly incomplete revision must never authorize stale visual
    # content. Compare ordinary book fields too, for *every* surface.
    if old_revision != new_revision:
        return False
    # Cache policy is part of the binding contract, not just row text.
    # An equal source key must not retain an earlier network-enabled cell.
    if ((getattr(old, "_search_preferences_cache_only", False) is True)
            != (getattr(new, "_search_preferences_cache_only", False) is True)):
        return False
    if not all(
        getattr(old, field, None) == getattr(new, field, None)
        for field in _BOOK_ROW_VISIBLE_FIELDS
    ):
        return False
    # Facets are rendered and bound to navigation controls as part of the
    # cell. Do not retain an old occurrence after a tag-only change, but
    # allow identical descriptive navigation targets to keep append-fast.
    if getattr(old, "tags", None) is not None or getattr(new, "tags", None) is not None:
        from cifereca.gui.list_facet_controller import same_row_facets
        if not same_row_facets(old, new):
            return False
    # Action callbacks are live, source/identity-scoped capabilities. A new
    # closure may still show the same label/icon but target another account,
    # Placement or selected offer. The old GTK cell must be rebound instead
    # of retaining a previously captured action. Identity, not __eq__, is
    # the appropriate test for an executable callback.
    if getattr(old, "action_callback", None) is not getattr(new, "action_callback", None):
        return False
    # Public C fallback receipts remain tied to one original Core source
    # object. Their immutable values may compare equal across a worker
    # replay, even if the old packet has LOST its current-row authority.
    # The cell's N3 guard (Library/Recent/Loan/History) checks this precise
    # object identity, so append-fast must follow the same contract. A new
    # equal-valued receipt needs a rebind to invalidate already-painted N4.
    for field in (
        "_cover_public_c_link", "_cover_borrower_public_c_receipt",
        # Plugin C source snapshots must not carry a previous N3 image
        # across a rerender even when the opaque C edition is identical.
        "_cover_plugin_c_receipt",
        # Core's Search C-first row is a mutable mapping. Equal content
        # from a new projection cannot inherit the old cell's live witness.
        "_cover_known_public_c_source",
        # Recent's detail and local actions also consume the original
        # occurrence, even when the visible fields and N2 are unchanged.
        "_recent_source_item",
        "_consultation_inventory_observation",
        # Search may have no image packet yet, but its source object still
        # owns the detail request. Do not retain an obsolete occurrence.
        "_canonical_search_source",
    ):
        if getattr(old, field, None) is not getattr(new, field, None):
            return False
    # Exact Core evidence, not just its displayed source URL, determines
    # the N2 cache token. A progressive batch with the same key/title/URL
    # must not retain a cell bound to an older edition, Placement or proof.
    # The ordinary equal (immutable) packet remains on the fast path.
    for field in (
        "_cover_local_evidence", "_cover_search_evidence",
        "_cover_history_evidence", "_cover_loan_supplier_evidence",
    ):
        previous = getattr(old, field, None)
        incoming = getattr(new, field, None)
        if previous != incoming:
            return False
        if (previous is not None and field != "_cover_local_evidence"
                and getattr(previous, "source_item", None)
                    is not getattr(incoming, "source_item", None)):
            # Source-owned widgets use the *original object* as a live
            # admission witness; equal DTO values cannot replace its epoch.
            return False
    return True


class MasterDetailPage(Gtk.Box):
    """Page maître/détail basée sur Gtk.ListView virtualisé."""

    def __init__(self, window: "MainWindow", title: str, subtitle: str, empty_title: str, empty_desc: str):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self.title = title
        self._selected_callbacks: list[Callable[[BookListItem | None], None]] = []
        self._replacing_rows = False

        # Keep headings independent from action controls.  On 1024px-wide
        # windows the previous single horizontal row forced search/filter
        # controls to compete with the page title and description.
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.page_header = header
        header.set_margin_top(16)
        header.set_margin_start(18)
        header.set_margin_end(18)
        headings = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        headings.set_hexpand(True)
        header.append(headings)
        heading = Gtk.Label(label=title, xalign=0); add_css(heading, "page-title"); headings.append(heading)
        self.subtitle_label = None
        if subtitle:
            desc = Gtk.Label(label=subtitle, xalign=0); desc.set_wrap(True); add_css(desc, "dim-label"); headings.append(desc)
            self.subtitle_label = desc
        self.count_label = Gtk.Label(label="", xalign=1)
        self._count_total_only = False
        add_css(self.count_label, "caption", "dim-label")
        header.append(self.count_label)
        self.header_actions = AdaptiveActionBar(source=header)
        self.header_actions.set_halign(Gtk.Align.END); self.header_actions.set_valign(Gtk.Align.START)
        header.append(self.header_actions)
        self.append(header)
        self._documentary_summary = Gtk.Label(label="", xalign=0)
        self._documentary_summary.set_wrap(True)
        self._documentary_summary.set_margin_start(18)
        self._documentary_summary.set_margin_end(18)
        add_css(self._documentary_summary, "caption", "dim-label")
        self._documentary_summary.set_visible(False)
        self.append(self._documentary_summary)

        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.toolbar.set_margin_top(10)
        self.toolbar.set_margin_bottom(12)
        self.toolbar.set_margin_start(18)
        self.toolbar.set_margin_end(18)
        self.toolbar.set_hexpand(True)
        self.append(self.toolbar)

        self.detail_back = Gtk.Button(label="Retour à la liste")
        self.detail_back.set_tooltip_text("Revenir à la liste des documents")
        self.detail_back.set_halign(Gtk.Align.START)
        self.detail_back.set_margin_start(18)
        self.detail_back.set_margin_bottom(8)
        self.detail_back.set_visible(False)
        self.detail_back.connect("clicked", lambda _button: self._show_narrow_list())
        self.append(self.detail_back)

        self.paned = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        self.paned.set_wide_handle(True)
        self.paned.set_position(440)
        self.paned.set_shrink_start_child(True)
        self.paned.set_shrink_end_child(True)
        self.paned.set_vexpand(True)
        self._narrow_master_detail = False
        self._narrow_detail_visible = False
        self._narrow_sidebar_restore_visible: bool | None = None
        self._narrow_breakpoint = MASTER_DETAIL_NARROW_WINDOW_WIDTH

        def adapt_paned_position(paned, _pspec=None) -> None:
            max_position = int(paned.get_property("max-position"))
            if max_position <= 0:
                return
            try:
                window_width = int(self.window.get_width())
            except (AttributeError, TypeError, ValueError):
                window_width = 0
            narrow = master_detail_is_narrow(
                window_width,
                breakpoint=self._narrow_breakpoint,
            )
            if narrow != self._narrow_master_detail:
                self._narrow_master_detail = narrow
                if not narrow:
                    self._narrow_detail_visible = False
                    self._set_narrow_detail_context(False)
                    self.detail_back.set_visible(False)
            if self._narrow_master_detail:
                paned.set_position(0 if self._narrow_detail_visible else max_position)
                self.detail_back.set_visible(self._narrow_detail_visible)
            else:
                paned.set_position(min(440, max(0, max_position - 360)))

        self.paned.connect("notify::max-position", adapt_paned_position)
        self.append(self.paned)

        self.list_stack = Gtk.Stack()
        self.list_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.list_stack.set_hexpand(True)
        self.list_stack.set_vexpand(True)
        self.empty_page = Adw.StatusPage()
        self.empty_page.set_title(empty_title)
        self.empty_page.set_description(empty_desc)
        self.empty_page.set_icon_name("accessories-dictionary-symbolic")
        self.list_stack.add_named(self.empty_page, "empty")

        self.store = Gio.ListStore.new(BookListItem)
        self.selection = Gtk.SingleSelection.new(self.store)
        self.selection.set_autoselect(False)
        self.selection.set_can_unselect(True)
        self.selection.connect("notify::selected-item", self._selection_changed)

        self._notice_priority_cells = {}
        self.factory = Gtk.SignalListItemFactory()
        self.factory.connect("setup", self._factory_setup)
        self.factory.connect("bind", self._factory_bind)
        self.factory.connect("unbind", self._factory_unbind)

        self.listview = Gtk.ListView.new(self.selection, self.factory)
        self.listview.set_single_click_activate(False)
        self.listview.set_hexpand(True)
        self.listview.set_halign(Gtk.Align.FILL)
        self.scroll = Gtk.ScrolledWindow()
        # The list viewport must own horizontal allocation. GTK_POLICY_NEVER
        # lets child natural width drive the scroller, which makes pathological
        # row metadata capable of shifting the whole list outside the viewport.
        self.scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_propagate_natural_width(False)
        self.scroll.set_min_content_width(0)
        self.scroll.set_hexpand(True)
        self.scroll.set_vexpand(True)
        self.scroll.set_child(self.listview)
        self.list_stack.add_named(self.scroll, "list")
        self.paned.set_start_child(self.list_stack)
        self.detail = DetailPanel(window)
        self.paned.set_end_child(self.detail)
        self.listview.connect("activate", self._activate_row)
        keys = Gtk.EventControllerKey()
        def key_pressed(_controller, keyval, _keycode, state):
            if keyval == Gdk.KEY_Escape:
                if self._narrow_master_detail and self._narrow_detail_visible:
                    self._show_narrow_list()
                else:
                    self.selection.set_selected(Gtk.INVALID_LIST_POSITION)
                    self.listview.grab_focus()
                return True
            if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_f, Gdk.KEY_F):
                # Plugins use this same MasterDetailPage, but their local
                # filter is not window.search_controls. Never steal Ctrl+F
                # from a plugin and focus the hidden Core Search field.
                focus = getattr(self, "_local_filter_focus", None)
                if callable(focus):
                    try:
                        return bool(focus())
                    except Exception:
                        return False
                if title not in ("Recherche", "Bibliothèque"):
                    return False
                controls = getattr(
                    window, "library_controls" if title == "Bibliothèque"
                    else "search_controls", None,
                )
                entry = getattr(controls, "entry", None)
                if entry is not None and entry.get_mapped():
                    return bool(entry.grab_focus())
            return False
        keys.connect("key-pressed", key_pressed); self.add_controller(keys)
        self.list_stack.set_visible_child_name("empty")
        # A narrow detail may hide shell navigation. Restore it while this page
        # is unmapped, then re-apply the detail context if the user comes back.
        self.connect("unmap", lambda _widget: self._set_narrow_detail_context(False))
        self.connect("map", lambda _widget: self._set_narrow_detail_context(self._narrow_detail_visible))

    def _factory_setup(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        list_item.set_child(BookListCell(self.window))

    def _factory_bind(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        cell = list_item.get_child()
        item = list_item.get_item()
        if isinstance(cell, BookListCell) and isinstance(item, BookListItem):
            cell.bind(item)
            self._notice_priority_cells[cell] = list_item

    def _factory_unbind(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        cell = list_item.get_child()
        if isinstance(cell, BookListCell):
            self._notice_priority_cells.pop(cell, None)
            cell.unbind()

    def priority_public_document(self, row):
        """Reuse the exact live public C occurrence, not a displayed title."""
        if getattr(row, "_search_preferences_cache_only", False) is True:
            # A strict reprojection is not an implicit request to accelerate
            # supplier work. Explicit detail selection keeps its own guards.
            return None
        from ..core.notice_c_cover_index import is_canonical_cover_document
        from .search_document_cover_bridge import search_document_is_current
        from .search_known_public_c_guard import known_public_c_cell_current
        from .local_public_c_cell_guard import local_public_c_cell_current

        document = getattr(row, "_cover_document_ref", None)
        if not is_canonical_cover_document(document):
            return None
        proof = getattr(row, "_cover_search_evidence", None)
        known = getattr(row, "_cover_known_public_c_receipt", None)
        local = getattr(row, "_cover_public_c_link", None)
        if proof is not None:
            if proof.document == document and search_document_is_current(self.window, proof):
                return document
        elif known is not None:
            if known_public_c_cell_current(self.window, row, known):
                return document
        elif local is not None:
            service = self.window.service
            context = (
                getattr(getattr(service, "current_identity", None), "identity_id", None),
                getattr(service, "_account_context_epoch", None),
                getattr(service, "_source_context_epoch", None),
            )
            if local_public_c_cell_current(self.window, row, service=service, context=context):
                return document
        return None

    def visible_notice_priority_documents(self):
        """Read only currently intersecting virtual cells, not the whole list."""
        if not self.get_mapped():
            return ()
        documents = []
        selected = self.priority_public_document(self.selection.get_selected_item())
        if selected is not None:
            documents.append(selected)
        if not self.scroll.get_mapped():
            return tuple(documents)
        width, height = self.scroll.get_width(), self.scroll.get_height()
        # GTK owns the live bind/unbind set. Limit the advisory snapshot,
        # never walk the full Gio.ListStore or ask a supplier for a ref.
        from itertools import islice
        for cell, list_item in islice(self._notice_priority_cells.items(), 128):
            if len(documents) >= 64:
                break
            if not cell.get_mapped():
                continue
            ok, bounds = cell.compute_bounds(self.scroll)
            if not ok:
                continue
            x, y = bounds.get_x(), bounds.get_y()
            if (x >= width or y >= height or x + bounds.get_width() <= 0
                    or y + bounds.get_height() <= 0):
                continue
            document = self.priority_public_document(list_item.get_item())
            if document is not None and document not in documents:
                documents.append(document)
        return tuple(documents)

    def bind_local_filter_focus(self, callback: Callable[[], bool] | None) -> None:
        """Optional page-local Ctrl+F target, independent of global Search."""
        self._local_filter_focus = callback if callable(callback) else None

    def connect_selected(self, callback: Callable[[BookListItem | None], None]) -> None:
        self._selected_callbacks.append(callback)

    def _selection_changed(self, _selection: Gtk.SingleSelection, _pspec) -> None:
        # One opt-in correlation ID covers synchronous selection work and the
        # first observed GDK after-paint. No snapshot, title or account retained.
        with capture_detail_selection(self.window, clock=time.perf_counter) as trace:
            item = self.selection.get_selected_item()
            selected = item if isinstance(item, BookListItem) else None
            if selected is None:
                self.detail.empty("Aucun document sélectionné", "Sélectionnez un document pour afficher ses détails.")
            for callback in self._selected_callbacks:
                callback(selected)
            if (self._narrow_master_detail and selected is not None
                    and not self._replacing_rows):
                self._show_narrow_detail()
            if selected is None:
                probe = getattr(self.window, "_ui_perf_frame_probe", None)
                cancel = getattr(probe, "cancel", None)
                if callable(cancel):
                    cancel("detail")
            elif trace is not None:
                trace.record("selection", trace.started)
                if trace.current():
                    _observe_after_paint(
                        self.window, "detail", self.detail, time.perf_counter,
                        operation_id=trace.operation_id,
                        selection_started=trace.started,
                    )

    def _activate_row(self, _view, position: int) -> None:
        """Reopen the selected detail on an explicit list activation.

        Returning to the narrow list preserves selection; activating that
        same row does not emit notify::selected-item a second time.
        """
        if position < 0 or position >= self.store.get_n_items():
            return
        row = self.store.get_item(position)
        if not isinstance(row, BookListItem):
            return
        if self.selection.get_selected_item() is not row:
            self.selection.set_selected(position)
        # Do not focus or open an unrelated row if selection was rejected
        # or a synchronous selection callback replaced the model.
        if self.selection.get_selected_item() is not row:
            return
        if self._narrow_master_detail:
            if not self._narrow_detail_visible:
                self._show_narrow_detail()
        else:
            self.detail.child_focus(Gtk.DirectionType.TAB_FORWARD)

    def select_key(self, key: str) -> bool:
        """Select a visible row by stable key and reveal it without changing filters."""
        target = str(key)
        matches = []
        for index in range(self.store.get_n_items()):
            row = self.store.get_item(index)
            if isinstance(row, BookListItem) and row.key == target:
                matches.append(index)
                if len(matches) > 1:
                    return False
        if not matches:
            return False
        index = matches[0]
        row = self.store.get_item(index)
        self.selection.set_selected(index)
        # Selection notifications run synchronously and may replace the model,
        # switch context or introduce a duplicate stable key. Do not report
        # success or focus an index that now belongs to a different row.
        if (self.selection.get_selected_item() is not row
                or index >= self.store.get_n_items()
                or self.store.get_item(index) is not row):
            return False
        for position in range(self.store.get_n_items()):
            if position != index:
                other = self.store.get_item(position)
                if isinstance(other, BookListItem) and other.key == target:
                    return False
        try:
            self.listview.scroll_to(index, Gtk.ListScrollFlags.FOCUS, None)
        except (AttributeError, TypeError):
            pass
        return True

    def _set_narrow_detail_context(self, active: bool) -> None:
        """Reserve the narrow page for the active detail without losing list state."""
        self.page_header.set_visible(not active)
        self.toolbar.set_visible(not active)
        # Search may place the same action bar outside the header. Keep
        # list-only controls out of the narrow detail without rebuilding them.
        if self.header_actions.get_parent() is self:
            self.header_actions.set_visible(not active)
        self._documentary_summary.set_visible(
            not active and bool(self._documentary_summary.get_text())
        )
        sidebar = getattr(self.window, "sidebar", None)
        if sidebar is None:
            return
        if active:
            if self._narrow_sidebar_restore_visible is None:
                self._narrow_sidebar_restore_visible = bool(sidebar.get_visible())
            sidebar.set_visible(False)
            return
        restore = self._narrow_sidebar_restore_visible
        self._narrow_sidebar_restore_visible = None
        if restore is not None:
            sidebar.set_visible(bool(restore))

    def _show_narrow_detail(self) -> None:
        if not self._narrow_master_detail:
            return
        self._narrow_detail_visible = True
        self._set_narrow_detail_context(True)
        self.detail_back.set_visible(True)
        self.paned.set_position(0)
        if not self.detail.child_focus(Gtk.DirectionType.TAB_FORWARD):
            self.detail_back.grab_focus()

    def _show_narrow_list(self) -> None:
        if not self._narrow_master_detail:
            return
        self._narrow_detail_visible = False
        self._set_narrow_detail_context(False)
        self.detail_back.set_visible(False)
        max_position = int(self.paned.get_property("max-position"))
        if max_position > 0:
            self.paned.set_position(max_position)
        self.listview.grab_focus()

    def clear_rows(self) -> None:
        self.selection.set_selected(0xFFFFFFFF)
        try:
            self.store.remove_all()
        except Exception:
            while self.store.get_n_items() > 0:
                self.store.remove(self.store.get_n_items() - 1)
        self.count_label.set_label("")
        if hasattr(self, "_documentary_summary"):
            self.set_documentary_summary("")
        self._total_count = 0
        # Never keep stale metadata from a row that belonged to the previous
        # account/provider/filter. This is especially visible when switching
        # to an anonymous catalogue account with no selected loan.
        self.detail.empty("Aucun document sélectionné", "Sélectionnez un document dans la liste.")
        if self._narrow_detail_visible and not self._replacing_rows:
            self._show_narrow_list()

    def set_documentary_summary(self, text: str) -> None:
        self._documentary_summary.set_label(text)
        # Refreshes may arrive while the narrow detail is active. Store the
        # new text but leave list context hidden until the list returns.
        self._documentary_summary.set_visible(
            bool(text) and self.page_header.get_visible()
        )

    def set_total_only_count(self, enabled: bool = True) -> None:
        self._count_total_only = bool(enabled)
        self._update_count()

    @staticmethod
    def _item_count_label(count: int) -> str:
        return f"{count} élément" if count == 1 else f"{count} éléments"

    def _update_count(self, total_count: int | None = None) -> None:
        displayed = self.store.get_n_items()
        total = int(total_count if total_count is not None else getattr(self, "_total_count", displayed))
        self._total_count = max(total, displayed)
        if not displayed and not self._total_count:
            self.count_label.set_label("")
        elif hasattr(self, "_count_total_only") and self._count_total_only:
            self.count_label.set_label(self._item_count_label(self._total_count))
        elif not displayed:
            # An empty *filtered* list is not an empty source collection.
            # Keep the attested total visible when every row is hidden.
            self.count_label.set_label(f"0 / {self._item_count_label(self._total_count)}")
        elif self._total_count > displayed:
            self.count_label.set_label(f"{displayed} / {self._total_count} élément(s)")
        else:
            self.count_label.set_label(f"{displayed} élément(s)")

    def show_rows(self, rows: list[BookListItem], total_count: int | None = None) -> None:
        started = time.perf_counter()
        selected = self.selection.get_selected_item()
        selected_key = selected.key if isinstance(selected, BookListItem) else None
        existing_count = self.store.get_n_items()
        dirty_search = (self is getattr(self.window, "search_page", None)
                        and getattr(self.window, "_search_local_snapshot_dirty", False))
        # A shrinking list cannot take the append-fast path. Without a
        # selection there is also no old key to restore, so avoid walking
        # the entire native model just to discard every old row.
        needs_old_rows = selected_key is not None or (
            not dirty_search and existing_count <= len(rows)
        )
        existing_rows = ([self.store.get_item(index) for index in range(existing_count)]
                         if needs_old_rows else [])
        existing_keys = [row.key for row in existing_rows]
        new_keys = [row.key for row in rows]

        # Progressive search normally grows by appending provider batches. Keep
        # the already-materialised GTK rows in place instead of splicing the
        # complete ListStore on every batch. Public plugin rows can also
        # update their presentation while keeping the same selection key.
        if (existing_count and existing_keys == new_keys[:existing_count] and len(rows) >= existing_count
                and (selected_key is None or (existing_keys.count(selected_key) == 1
                                              and new_keys.count(selected_key) == 1))
                and all(_same_book_row_presentation(old, new)
                        for old, new in zip(existing_rows, rows))
                and not dirty_search):
            tail = rows[existing_count:]
            if tail:
                try:
                    self.store.splice(existing_count, 0, tail)
                except Exception:
                    for row in tail:
                        self.store.append(row)
            self._update_count(total_count if total_count is not None else len(rows))
            self.list_stack.set_visible_child_name("list" if rows else "empty")
            if hasattr(self.window, "ui_perf"):
                self.window.ui_perf.record("list.append-fast", (time.perf_counter() - started) * 1000.0)
            return

        # For a stable unique local-view key sequence, a localized change
        # does not require replacing the entire model. Reuse only a prefix
        # and suffix of *descriptive* rows already admissible by the normal
        # append-fast predicate. Keep any row carrying cover authority,
        # acquisition callbacks or legacy links on the existing rebind path.
        start, stop = 0, existing_count
        replacement = rows
        if (existing_count and existing_count == len(rows) and not dirty_search
                and (self is getattr(self.window, "library_page", None)
                     or self is getattr(self.window, "recent_page", None))
                and existing_keys == new_keys
                and len(set(new_keys)) == len(new_keys)):
            from cifereca.gui.list_facet_controller import _FacetNavigation

            def reusable(old, new):
                if not _same_book_row_presentation(old, new):
                    return False
                for row in (old, new):
                    if (getattr(row, "tags", None) is None
                            or getattr(row, "action_callback", None) is not None
                            or getattr(row, "source_action", None) is not None
                            or getattr(row, "author_actions", ())
                            or getattr(row, "facet_actions", ())
                            or any(action is not None and type(action) is not _FacetNavigation
                                   for _, action in row.tags)
                            or getattr(row, "thumbnail_url", None)
                            or getattr(row, "default_thumbnail_url", None)
                            or getattr(row, "cover_provider", None)
                            or any(name.startswith("_cover_")
                                   for name in vars(row))):
                        return False
                return True

            while start < stop and reusable(existing_rows[start], rows[start]):
                start += 1
            while stop > start and reusable(existing_rows[stop - 1], rows[stop - 1]):
                stop -= 1
            # If no safe edge can be retained, use precisely the old full
            # replacement. A single splice avoids exposing intermediate rows.
            if start or stop != existing_count:
                replacement = rows[start:stop]

        # Restoring a selection is a data refresh. Keep the current pane
        # until we know whether its selected document is still present.
        replacing_rows = self._replacing_rows
        self._replacing_rows = True
        try:
            self.selection.set_selected(0xFFFFFFFF)
            try:
                # Selection notification can synchronously replace the
                # model. A partial interval is valid only for the snapshot
                # that was inspected above; otherwise keep full replacement.
                if ((start or stop != existing_count)
                        and self.store.get_n_items() == existing_count
                        and (selected_key is None or all(
                            self.store.get_item(index) is old
                            for index, old in enumerate(existing_rows)
                        ))):
                    self.store.splice(start, stop - start, replacement)
                else:
                    self.store.splice(0, self.store.get_n_items(), rows)
            except Exception:
                self.clear_rows()
                for row in rows:
                    self.store.append(row)
            self._update_count(total_count if total_count is not None else len(rows))
            self.list_stack.set_visible_child_name("list" if rows else "empty")
            if (selected_key is not None and existing_keys.count(selected_key) == 1
                    and new_keys.count(selected_key) == 1):
                self.selection.set_selected(new_keys.index(selected_key))
        finally:
            self._replacing_rows = replacing_rows
        if (not self._replacing_rows and self._narrow_detail_visible
                and self.selection.get_selected_item() is None):
            self._show_narrow_list()
        if hasattr(self.window, "ui_perf"):
            self.window.ui_perf.record("list.replace", (time.perf_counter() - started) * 1000.0)

    def append_rows(self, rows: list[BookListItem], total_count: int | None = None) -> None:
        started = time.perf_counter()
        if rows:
            try:
                self.store.splice(self.store.get_n_items(), 0, rows)
            except Exception:
                for row in rows:
                    self.store.append(row)
        self._update_count(total_count)
        if self.store.get_n_items() > 0:
            self.list_stack.set_visible_child_name("list")
        if hasattr(self.window, "ui_perf"):
            self.window.ui_perf.record("list.append", (time.perf_counter() - started) * 1000.0)

