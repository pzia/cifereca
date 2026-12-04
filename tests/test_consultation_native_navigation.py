"""#4325: native focus, narrow menu and real-profile/account handoff."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest


def _gtk():
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Gdk, GLib
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("native GTK display unavailable")
    return Gtk, GLib


def _until(GLib, predicate):
    from time import monotonic, sleep
    deadline = monotonic() + 3
    context = GLib.MainContext.default()
    while monotonic() < deadline:
        for _ in range(20):
            if not context.pending():
                break
            context.iteration(False)
        if predicate():
            return
        sleep(0.01)
    assert predicate(), "native GTK condition not reached"


def test_native_narrow_scope_menu_focus_and_revocation(monkeypatch):
    Gtk, GLib = _gtk()
    from cifereca.core.consultation_scope import ConsultationGroup
    from cifereca.gui import library_page_controller as controller
    window = Gtk.Window()
    window.set_default_size(320, 420)
    control = Gtk.Button(label="Vue : profil")
    window.set_child(control)
    window.present()
    try:
        _until(GLib, control.get_mapped)
        groups = {"g": ConsultationGroup("Famille " + "longue " * 12,
                                          frozenset({"b"}))}
        host = NS(config=NS(consultation_groups=lambda: dict(groups)),
                  _library_scope_button=control, _library_scope_generation=1,
                  _route_display_token=object(), service=object())
        chosen = []
        monkeypatch.setattr(controller, "select_library_consultation",
                            lambda host, control, **kw: chosen.append(kw))
        popovers = []
        def create_popover():
            popover = Gtk.Popover()
            popovers.append(popover)
            return popover
        port = NS(Popover=create_popover, Box=Gtk.Box, Button=Gtk.Button,
                  ScrolledWindow=Gtk.ScrolledWindow, PolicyType=Gtk.PolicyType,
                  Orientation=Gtk.Orientation)
        controller.open_library_consultation(host, control, Gtk=port)
        popover = popovers[-1]
        _until(GLib, popover.get_mapped)
        scroller = popover.get_child()
        assert scroller.get_max_content_height() == 300
        box = scroller.get_child()
        if isinstance(box, Gtk.Viewport):
            box = box.get_child()
        first = box.get_first_child()
        second = first.get_next_sibling()
        third = second.get_next_sibling()
        assert third.get_child().get_wrap()
        assert third.get_child().get_max_width_chars() == 32
        assert first.grab_focus()
        assert box.child_focus(Gtk.DirectionType.TAB_FORWARD)
        assert second.has_focus()
        assert box.child_focus(Gtk.DirectionType.TAB_FORWARD)
        assert third.has_focus()
        assert third.activate()
        _until(GLib, lambda: bool(chosen))
        assert chosen == [{"all_profiles": True, "group_key": "g"}]
        _until(GLib, lambda: not popover.get_mapped())
        controller.open_library_consultation(host, control, Gtk=port)
        popover = popovers[-1]
        _until(GLib, popover.get_mapped)
        box = popover.get_child().get_child()
        if isinstance(box, Gtk.Viewport):
            box = box.get_child()
        stale = box.get_first_child().get_next_sibling()
        host._library_scope_generation += 2
        stale.emit("clicked")
        assert len(chosen) == 1
    finally:
        window.destroy()


def test_native_profile_handoff_uses_real_service_and_exact_account(tmp_path, monkeypatch):
    Gtk, GLib = _gtk()
    from cifereca.config import Config
    from cifereca.diagnostics import Diagnostics
    from cifereca.models import Account
    from cifereca.services import LibraryService
    from cifereca.storage import Storage
    from cifereca.gui import library_page_controller as scope_controller
    from cifereca.gui.consultation_profile_navigation import profile_navigation
    from cifereca.gui.shell_account_selection_controller import account_changed
    from cifereca.gui.shell_identity_selector_controller import (
        populate_account_dropdown, replace_dropdown_labels,
    )
    from cifereca.gui.shell_model import delegated_accounts

    config = Config(tmp_path / "config.json")
    config.set("identities", [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}])
    config.save()
    storage = Storage(tmp_path / "library.sqlite")
    try:
        service = LibraryService(config, storage, Diagnostics())
        a = Account(unique_id="same", credential_id="cred-a", identity_id="a")
        b = Account(unique_id="same", credential_id="cred-b", identity_id="b")
        delegate = Account(unique_id="same", credential_id="cred-delegate",
                           identity_id="b", is_primary=False)
        service.accounts = [a, b, delegate]
        service.select_identity("a")
        monkeypatch.setattr(service, "_provider_plugin_status", lambda _: None)
        host = NS(service=service, config=config, _library_all_profiles=True,
                  _library_scope_generation=1, _library_consultation_group=None,
                  _route_display_token=object(), _account_changing=False,
                  _account_context_generation=0, _library_scope_button=Gtk.Button(),
                  account_dropdown=Gtk.DropDown(), navigate=Mock(), toast=Mock())
        host._replace_dropdown_labels = lambda widget, labels: replace_dropdown_labels(widget, labels, Gtk=Gtk)
        host.account_dropdown.connect("notify::selected", lambda widget, pspec: account_changed(host, widget, pspec))
        def activate(owner):
            service.select_identity(owner)
            populate_account_dropdown(host, owner, Gtk=Gtk, delegated_accounts=delegated_accounts)
        host._activate_identity = activate
        # The real scope selector owns the transition; unrelated page
        # refresh ports are replaced with a generation-only sink.
        monkeypatch.setattr(scope_controller, "invalidate_library_consultation",
                            lambda window, **kw: setattr(window, "_library_scope_generation",
                                                        window._library_scope_generation + 1))
        button = Gtk.Button(label="Ouvrir le profil B")
        action = profile_navigation(host, "b", route="loans")
        assert action is not None
        button.connect("clicked", action)
        button.emit("clicked")
        assert service.current_identity.identity_id == "b"
        assert not host._library_all_profiles
        host.navigate.assert_called_once_with("loans")
        assert host._visible_accounts == [b, delegate]
        assert service.current_account is b
        host.account_dropdown.set_selected(1)
        assert service.current_account is delegate
        assert service.current_identity.identity_id == "b"
        generation = host._account_context_generation
        # Stale/ambiguous row must not cause Core's first-match lookup
        # to rebind the profile or accept another owner's credential.
        host._visible_accounts = [a, delegate]
        host.account_dropdown.set_selected(0)
        assert service.current_account is delegate
        assert host._account_context_generation == generation
        duplicate = Account(unique_id=b.unique_id, provider_id=b.provider_id,
                            credential_id=b.credential_id, identity_id="a")
        service.accounts.insert(0, duplicate)
        host._visible_accounts = [b, delegate]
        host.account_dropdown.set_selected(1)
        host.account_dropdown.set_selected(0)
        assert service.current_account is delegate
        assert service.current_identity.identity_id == "b"
        assert host._account_context_generation == generation
        assert storage.entitlements() == [] and storage.acquisitions() == []
    finally:
        storage.close()
