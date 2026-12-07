"""#8658 trusted assistant controller on the real GTK-free page dispatcher."""
import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from cifereca.core.capture_vault import VaultError
from cifereca.core.source_context import revoke_source_context
from cifereca.gui.agent_dossier_controller import AgentDossierController
from cifereca.gui.agent_dossier_dialog import open_agent_dossier, dismiss_agent_dossier
from cifereca.gui.page_lifecycle_controller import PageLifecycleDispatcher
from cifereca.plugin_api.page_lifecycle import PageLifecycleV1
from cifereca.plugin_api.status import StatusSnapshot


@pytest.fixture
def host(monkeypatch):
    from cifereca import startup_revision
    from cifereca.core import capture_devkit

    monkeypatch.setattr(startup_revision, "build_identity", lambda: {"status": "known"})
    monkeypatch.setattr(capture_devkit, "core_contract_kit", lambda: {"fixture.txt": b"contract"})
    reads = []
    service = SimpleNamespace(current_identity=SimpleNamespace(identity_id="A"),
                              current_account=None, _source_context_epoch=0, _account_context_epoch=0)
    manager = SimpleNamespace(registry_generation=0)

    def snapshot(identity):
        return StatusSnapshot(identity, ("runtime", service._source_context_epoch,
                              service._account_context_epoch, 0, manager.registry_generation), (), (), False)

    def raw():
        reads.append("journal")
        return json.dumps({"format": "cifereca-raw-journal-events", "schema_version": 1,
                           "coverage": "available", "atomic": False, "events": [{"message": "fixture"}],
                           "rotation_gaps": [], "active_log_missing": False}).encode()

    ports = {"status": SimpleNamespace(snapshot=snapshot), "diagnostics": SimpleNamespace(export_raw_journal=raw)}

    def broker(name):
        reads.append(name)
        return ports[name]

    manager.broker = broker
    window = SimpleNamespace(_closed=False, _shell_page_rebuild_token=object(),
                             service=service, plugin_manager=manager)
    dispatcher = PageLifecycleDispatcher(lambda: not window._closed, lambda code: pytest.fail(code))
    window._page_lifecycle_dispatcher = dispatcher
    dispatcher.context_changed("A", None)
    for route in ("status", "diagnostics"):
        assert dispatcher.mount(route, SimpleNamespace(cifereca_page_lifecycle_v1=PageLifecycleV1(
            lambda event: None, lambda event: None)))
    dispatcher.show("status")
    return window, dispatcher, reads


def publish(controller, review, **changes):
    args = dict(review_id=review["review_id"], destination=review["destination"],
                sha256_hex=review["sha256"], confirmed=True)
    args.update(changes)
    return controller.publish(**args)


def test_assistant_all_is_not_global_admission(host, tmp_path):
    window, _, reads = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(preset="all", destination=tmp_path / "agents.zip")
    assert {row["id"] for row in review["manifest"]["sections"]} == {"contracts", "versions"}
    assert reads == []
    assert not list(tmp_path.iterdir())
    publish(controller, review)
    with ZipFile(tmp_path / "agents.zip") as archive:
        assert not any("journal" in name for name in archive.namelist())
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)


def test_assistant_scope_explicit_and_exact(host, tmp_path):
    window, _, reads = host
    controller = AgentDossierController(window, "status")
    destination = tmp_path / "agents.zip"
    with pytest.raises(VaultError):
        controller.prepare(selected=("journal",), destination=destination)
    assert reads == []
    review = controller.prepare(preset="investigation", destination=destination,
                                identity_wide_confirmed=True, global_journal_confirmed=True)
    assert reads.count("journal") == 1
    assert set(reads) == {"status", "diagnostics", "journal"}
    assert "global (toutes les identités)" in review["warning"]
    publish(controller, review)
    with ZipFile(destination) as archive:
        assert json.loads(archive.read("sections/context/identity-status.json"))["identity_id"] == "A"


@pytest.mark.parametrize("change", ["navigation", "identity", "account_epoch", "source_epoch",
                                    "registry", "shell", "detach", "dispose", "closed", "deferred"])
def test_assistant_real_view_or_epoch_invalidation(host, tmp_path, change):
    window, dispatcher, _ = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    if change == "navigation":
        dispatcher.show("diagnostics")
        dispatcher.show("status")
    elif change == "identity":
        dispatcher.context_changed("B", None)
        dispatcher.context_changed("A", None)
    elif change == "account_epoch":
        window.service._account_context_epoch += 2
    elif change == "source_epoch":
        revoke_source_context(window.service)
    elif change == "registry":
        window.plugin_manager.registry_generation += 1
    elif change == "shell":
        window._shell_page_rebuild_token = object()
    elif change == "detach":
        dispatcher.detach("status")
    elif change == "dispose":
        dispatcher.dispose()
    elif change == "closed":
        window._closed = True
    else:
        dispatcher.context_changed("A", None, defer=True)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)
    assert not list(tmp_path.iterdir())


def test_assistant_edit_invalidates_review_and_late_callback(host, tmp_path):
    window, _, _ = host
    controller = AgentDossierController(window, "status")
    first = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    controller.invalidate()
    second = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    assert first["sha256"] == second["sha256"] and first["review_id"] != second["review_id"]
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, first)
    assert not list(tmp_path.iterdir())
    publish(controller, second)


def test_assistant_close_and_wrong_destination_fail_closed(host, tmp_path):
    window, _, _ = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    with pytest.raises(VaultError, match="agent_dossier_confirmation_required"):
        publish(controller, review, destination=str(tmp_path / "other.zip"))
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)
    controller.close()
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    assert not list(tmp_path.iterdir())


def test_assistant_reentrant_scope_change_before_publication(host, tmp_path, monkeypatch):
    import os

    window, dispatcher, _ = host
    controller = AgentDossierController(window, "status")
    review = controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
    original = os.fsync

    def change(fd):
        original(fd)
        dispatcher.show("diagnostics")

    monkeypatch.setattr(os, "fsync", change)
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        publish(controller, review)
    assert not list(tmp_path.iterdir())


def test_assistant_requires_live_mounted_page(host):
    window, _, _ = host
    with pytest.raises(VaultError, match="agent_dossier_stale"):
        AgentDossierController(window, "diagnostics")
    with pytest.raises(VaultError, match="agent_dossier_invalid_scope"):
        AgentDossierController(window, "library")




def test_diagnostics_host_only_admits_its_current_view(host, monkeypatch):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pytest.skip("GTK4 or libadwaita unavailable")
    from cifereca.gui import agent_dossier_dialog
    from cifereca.gui.plugin_ui_host import _UiHost

    window, dispatcher, _ = host
    diagnostics = _UiHost(window)
    diagnostics._agent_dossier_route = "diagnostics"
    shared = _UiHost(window)
    assert not diagnostics.open_agent_dossier(dispatcher.current_view("status"))
    assert not diagnostics.confirm_status_recipe(None, None, None)

    presented, closed = [], []

    def dialog(_window, view, **_widgets):
        return SimpleNamespace(view=view, present=lambda: presented.append(view),
                               close=lambda: closed.append(view))

    monkeypatch.setattr(agent_dossier_dialog, "_DossierDialog", dialog)
    dispatcher.show("diagnostics")
    stale = dispatcher.current_view("diagnostics")
    dispatcher.show("status")
    dispatcher.show("diagnostics")
    view = dispatcher.current_view("diagnostics")
    assert not diagnostics.open_agent_dossier(stale)
    assert not shared.open_agent_dossier(view)
    assert diagnostics.open_agent_dossier(view)
    assert presented == [view]

    window._shell_page_rebuild_token = object()
    diagnostics.dismiss_agent_dossier(stale)
    assert not closed
    diagnostics.dismiss_agent_dossier(view)
    assert closed == [view]
    window._agent_dossier_dialog = None
    assert not diagnostics.open_agent_dossier(view)


class Widget:
    def __init__(self, **kwargs):
        self.handlers = {}
        self.children = []
        self.label = kwargs.get("label", "")
        self.active = False
        self.sensitive = True
        self.closed = False

    def connect(self, event, callback, *args):
        self.handlers[event] = (callback, args)
        return event

    def disconnect(self, event):
        del self.handlers[event]

    def emit(self, event, *args):
        callback, extra = self.handlers[event]
        return callback(self, *args, *extra)

    def append(self, child):
        self.children.append(child)

    def set_active(self, value):
        if self.active != value:
            self.active = value
            if "toggled" in self.handlers:
                self.emit("toggled")

    def get_active(self):
        return self.active

    def set_sensitive(self, value):
        self.sensitive = value

    def get_sensitive(self):
        return self.sensitive

    def set_expanded(self, value):
        self.expanded = value

    def set_min_content_height(self, height):
        self.height = height

    def close(self):
        self.closed = True
        if "response" in self.handlers:
            self.emit("response", "cancel")

    def present(self):
        pass

    def set_child(self, child):
        self.children = [child]

    set_extra_child = set_child

    def add_response(self, *_):
        pass

    def set_default_response(self, response):
        assert response == "cancel"

    set_close_response = set_default_response

    def get_buffer(self):
        return self

    def set_text(self, text):
        self.text = text
        if "changed" in self.handlers:
            self.emit("changed")

    def get_bounds(self):
        return 0, len(self.text)

    def get_text(self, start, end, _hidden):
        return self.text[start:end]


class Chooser(Widget):
    path = None

    @classmethod
    def new(cls, *_):
        return cls()

    def set_modal(self, value):
        assert value is True

    def set_current_name(self, name):
        assert name.endswith(".zip")

    def get_file(self):
        return SimpleNamespace(get_path=lambda: self.path)

    def destroy(self):
        self.closed = True

    show = Widget.present


Gtk = SimpleNamespace(Box=Widget, CheckButton=Widget, Button=Widget, TextView=Widget, Label=Widget, Expander=Widget,
    ScrolledWindow=Widget, FileChooserNative=Chooser, Orientation=SimpleNamespace(VERTICAL=1),
    WrapMode=SimpleNamespace(WORD_CHAR=1), FileChooserAction=SimpleNamespace(SAVE=1),
    ResponseType=SimpleNamespace(ACCEPT=1))
Adw = SimpleNamespace(MessageDialog=Widget)


class Control:
    def __init__(self):
        self.stopped = False

    def cancelled(self):
        return self.stopped


class InlineHandle:
    def __init__(self, work):
        self.control = Control()
        try:
            self.value = work(self.control)
            self.error = None
        except Exception as exc:
            self.error = exc

    def result(self):
        if self.error is not None:
            raise self.error
        return self.value

    def add_done_callback(self, callback):
        callback(self)

    def cancel(self):
        self.control.stopped = True


def task_port(window, submit):
    old = window.plugin_manager.broker
    window.plugin_manager.broker = lambda name: (
        SimpleNamespace(submit=submit) if name == "tasks" else old(name))


def start(host, *, submit=lambda work, **_: InlineHandle(work),
          glib=SimpleNamespace(idle_add=lambda callback: callback())):
    window, dispatcher, reads = host
    task_port(window, submit)
    messages = []
    window.toast = messages.append
    view = dispatcher.current_view("status")
    assert open_agent_dossier(window, view, Adw=Adw, Gtk=Gtk, GLib=glib)
    session = window._agent_dossier_dialog
    assert not open_agent_dossier(window, view, Adw=Adw, Gtk=Gtk, GLib=glib)
    dialog = session.widget
    controls = {child.label: child for child in dialog.children[0].children}
    return session, dialog, controls, messages, reads


def choose(session, dialog, path):
    dialog.emit("response", "continue")
    chooser = session.widget
    chooser.path = path
    chooser.emit("response", Gtk.ResponseType.ACCEPT)
    return chooser


def test_dialog_review_precedes_write_and_presets_do_not_grant_scope(host, tmp_path):
    session, dialog, controls, messages, reads = start(host)
    controls["Tout inclure autorisé"].emit("clicked")
    assert not controls["Journal brut global : toutes les identités"].active
    assert not controls["Status : profil entier, tous ses comptes"].active
    assert not controls["Source locale installée du Core observabilité"].active
    assert reads == []
    dest = tmp_path / "agents.zip"
    choose(session, dialog, str(dest))
    assert not dest.exists() and reads == []
    review = session.widget
    document = json.loads(review.children[0].children[0].text)
    assert document["destination"] == str(dest)
    assert {row["id"] for row in document["manifest"]["sections"]} == {"versions", "contracts"}
    review.emit("response", "continue")
    assert session.closed and dest.exists()
    assert messages == ["Dossier agents enregistré localement."]
    assert dest.stat().st_mode & 0o777 == 0o600
    with ZipFile(dest) as archive:
        assert not any("journal" in name for name in archive.namelist())
    review.emit("response", "continue")
    assert len(list(tmp_path.iterdir())) == 1


def test_dialog_global_scope_explicit_then_revocable(host, tmp_path):
    session, dialog, controls, _, reads = start(host)
    grant = controls["J’autorise la lecture du journal global non expurgé"]
    grant.set_active(True)
    controls["Investigation"].emit("clicked")
    assert controls["Journal brut global : toutes les identités"].active
    grant.set_active(False)
    assert not controls["Journal brut global : toutes les identités"].active
    grant.set_active(True)
    controls["Investigation"].emit("clicked")
    assert reads == []
    choose(session, dialog, str(tmp_path / "agents.zip"))
    assert reads.count("journal") == 1
    review = session.widget
    review.emit("response", "cancel")
    assert not list(tmp_path.iterdir())
    review.emit("response", "continue")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("stage", ["selection", "chooser", "remote", "review", "navigation", "dispose"])
def test_dialog_cancel_or_stale_response_never_writes(host, tmp_path, stage):
    session, dialog, _, _, reads = start(host)
    if stage == "selection":
        dialog.emit("response", "cancel")
        dialog.emit("response", "continue")
    elif stage == "chooser":
        dialog.emit("response", "continue")
        native = session.widget
        native.emit("response", -1)
        native.path = str(tmp_path / "agents.zip")
        native.emit("response", 1)
    elif stage == "remote":
        choose(session, dialog, None)
    else:
        choose(session, dialog, str(tmp_path / "agents.zip"))
        review = session.widget
        if stage == "review":
            review.emit("response", "cancel")
        elif stage == "navigation":
            host[1].show("diagnostics")
            host[1].show("status")
        else:
            dismiss_agent_dossier(host[0], session.view)
        review.emit("response", "continue")
    assert session.closed and host[0]._agent_dossier_dialog is None
    assert reads == [] and not list(tmp_path.iterdir())


def test_dialog_late_selection_signals_do_not_consume_review(host, tmp_path):
    session, dialog, controls, _, _ = start(host)
    dest = tmp_path / "agents.zip"
    choose(session, dialog, str(dest))
    controls["Versions Core installées"].set_active(False)
    controls["Tout inclure autorisé"].emit("clicked")
    session.widget.emit("response", "continue")
    assert dest.exists()


def test_dialog_gtk_widgets_and_real_response_when_display_available(host, tmp_path):
    import os

    gi = pytest.importorskip("gi")
    if not os.environ.get("DISPLAY"):
        pytest.skip("display unavailable")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    Adw.init()
    fake, dispatcher, _ = host
    window = Gtk.Window()
    for key, value in vars(fake).items():
        setattr(window, key, value)
    window.toast = lambda *_: None
    task_port(window, lambda work, **_: InlineHandle(work))
    window.present()
    try:
        assert open_agent_dossier(window, dispatcher.current_view("status"))
        session = window._agent_dossier_dialog
        assert isinstance(session.widget, Adw.MessageDialog)
        session.widget.response("continue")
        native = session.widget
        assert isinstance(native, Gtk.FileChooserNative)
        # Do not automate a platform file chooser in a headless unit test;
        # exercise its cancellation and then the actual GTK review response.
        native.emit("response", Gtk.ResponseType.CANCEL)
        assert session.closed
        assert open_agent_dossier(window, dispatcher.current_view("status"))
        session = window._agent_dossier_dialog
        review = session.controller.prepare(selected=("versions",), destination=tmp_path / "agents.zip")
        selection = session.widget
        session.widget = None
        selection.close()
        session.review(review)
        assert isinstance(session.widget, Adw.MessageDialog)
        assert not (tmp_path / "agents.zip").exists()
        session.widget.response("continue")
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
        assert (tmp_path / "agents.zip").exists()
    finally:
        session = getattr(window, "_agent_dossier_dialog", None)
        if session is not None:
            session.close()
        window.destroy()


def test_diagnostics_dialog_loads_metadata_then_requires_exact_archive_choice(host):
    import os
    from cifereca.plugin_api.capture_vault import CaptureScope, CaptureSummary

    gi = pytest.importorskip("gi")
    if not os.environ.get("DISPLAY"):
        pytest.skip("display unavailable")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    Adw.init()
    fake, dispatcher, calls = host
    dispatcher.show("diagnostics")
    manual = CaptureScope()
    first = CaptureSummary("a" * 32, manual, "first", "completed", "2026-12-05T10:00:00Z", 100)
    second = CaptureSummary("b" * 32, manual, "second", "completed", "2026-12-05T11:00:00Z", 250)

    def sessions(scope):
        assert scope == manual
        calls.append("listed")
        return (first, second)

    port = SimpleNamespace(sessions=sessions, read=lambda *_: pytest.fail("premature payload read"))
    vault = SimpleNamespace(for_plugin=lambda producer: port if producer == "ui.page.diagnostics" else None)
    broker = fake.plugin_manager.broker
    fake.plugin_manager.broker = lambda name: vault if name == "capture.vault" else broker(name)
    window = Gtk.Window()
    for key, value in vars(fake).items():
        setattr(window, key, value)
    window.toast = lambda *_: None
    task_port(window, lambda work, **_: InlineHandle(work))
    window.present()

    def children(dialog):
        child = dialog.get_extra_child().get_first_child()
        while child is not None:
            yield child
            child = child.get_next_sibling()

    try:
        assert open_agent_dossier(window, dispatcher.current_view("diagnostics"))
        session = window._agent_dossier_dialog
        group = next(child for child in children(session.widget) if isinstance(child, Gtk.Expander)
                     and child.get_label() == "Notes de reproduction")
        group.set_expanded(True)
        notes_box = group.get_child()
        notes_check = notes_box.get_last_child()
        notes_scroll = notes_box.get_first_child().get_next_sibling()
        assert not notes_check.get_sensitive()
        notes_scroll.get_child().get_buffer().set_text("Étape 1\nÉtape 2")
        notes_check.set_active(True)
        load = next(child for child in children(session.widget) if isinstance(child, Gtk.Button)
                    and child.get_label() == "Lister les archives HTTP manuelles")
        assert calls == []
        load.emit("clicked")
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
        assert calls == ["listed"]
        nodes = list(children(session.widget))
        picker = next(child for child in nodes if isinstance(child, Gtk.DropDown))
        assert picker.get_model().get_n_items() == 3
        checkboxes = {child.get_label(): child for child in nodes if isinstance(child, Gtk.CheckButton)}
        consent = checkboxes["J’autorise l’inclusion de cette archive brute globale"]
        choice = checkboxes["Archive HTTP manuelle choisie"]
        assert not consent.get_sensitive() and not choice.get_sensitive()
        picker.set_selected(1)
        consent.set_active(True)
        choice.set_active(True)
        picker.set_selected(2)
        assert not consent.get_active() and not choice.get_active()
        consent.set_active(True)
        choice.set_active(True)
        admissions = []
        session.choose = lambda *args, **kwargs: admissions.append((args, kwargs))
        session.widget.response("continue")
        assert admissions[0][1] == {
            "manual_http_capture_id": second.capture_id, "configuration_confirmed": False,
            "performance_confirmed": False, "source_confirmed": False,
            "reproduction_notes": "Étape 1\nÉtape 2",
        }
        assert {"captures", "reproduction"} <= set(admissions[0][0][0]) and calls == ["listed"]
    finally:
        session = getattr(window, "_agent_dossier_dialog", None)
        if session is not None:
            session.close()
        window.destroy()


def test_dialog_worker_bridge_keeps_gtk_on_owner_thread(host, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue, Empty
    from threading import get_ident
    from time import monotonic

    owner = get_ident()
    queue = Queue()
    worker_threads, owner_checks = [], []
    window, dispatcher, _ = host
    original_view = dispatcher.current_view

    def current_view(route):
        assert get_ident() == owner
        owner_checks.append(route)
        return original_view(route)

    dispatcher.current_view = current_view
    original_broker = window.plugin_manager.broker

    def broker(name):
        port = original_broker(name)
        if name == "diagnostics":
            def raw():
                assert get_ident() != owner
                worker_threads.append(get_ident())
                return port.export_raw_journal()
            return SimpleNamespace(export_raw_journal=raw)
        return port

    window.plugin_manager.broker = broker

    class Handle:
        def __init__(self, work, pool):
            self.control = Control()
            self.future = pool.submit(work, self.control)

        def result(self):
            return self.future.result()

        def add_done_callback(self, callback):
            self.future.add_done_callback(lambda _: callback(self))

        def cancel(self):
            self.control.stopped = True
            self.future.cancel()

    def pump(until):
        deadline = monotonic() + 5
        while not until():
            assert monotonic() < deadline
            try:
                callback = queue.get(timeout=0.05)
            except Empty:
                continue
            callback()

    with ThreadPoolExecutor(max_workers=1) as pool:
        session, dialog, controls, _, reads = start(host,
            submit=lambda work, **_: Handle(work, pool), glib=SimpleNamespace(idle_add=queue.put))
        controls["J’autorise la lecture du journal global non expurgé"].set_active(True)
        controls["Investigation"].emit("clicked")
        dest = tmp_path / "agents.zip"
        choose(session, dialog, str(dest))
        assert session.pending is not None and not dest.exists()
        pump(lambda: session.pending is None)
        assert session.widget is not None and worker_threads and owner_checks
        assert reads.count("journal") == 1 and not dest.exists()
        session.widget.emit("response", "continue")
        pump(lambda: session.closed)
        assert dest.exists()


def test_worker_guard_timeout_and_cancellation_are_closed():
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from cifereca.gui.agent_dossier_task import DossierTaskGuard

    queue = Queue()
    checked = []
    guard = DossierTaskGuard(queue.put, timeout=0.02)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(guard.run, Control(), lambda: guard.check(lambda: checked.append(True) or True))
        assert future.result(timeout=1) is False
        queue.get_nowait()()
        assert not checked
        guard.cancel()
        future = pool.submit(guard.run, Control(), lambda: guard.check(lambda: True))
        assert future.result(timeout=1) is False
        assert queue.empty()


def test_dialog_worker_cancel_during_journal_read(host, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue, Empty
    from threading import Event
    from time import monotonic

    window, _, _ = host
    entered, release = Event(), Event()
    queue = Queue()
    old = window.plugin_manager.broker

    def broker(name):
        port = old(name)
        if name != "diagnostics":
            return port

        def raw():
            entered.set()
            assert release.wait(3)
            return port.export_raw_journal()

        return SimpleNamespace(export_raw_journal=raw)

    window.plugin_manager.broker = broker

    class Handle:
        def __init__(self, work, pool):
            self.control = Control()
            self.future = pool.submit(work, self.control)

        def result(self):
            return self.future.result()

        def add_done_callback(self, callback):
            self.future.add_done_callback(lambda _: callback(self))

        def cancel(self):
            self.control.stopped = True
            self.future.cancel()

    with ThreadPoolExecutor(max_workers=1) as pool:
        session, dialog, controls, _, _ = start(host,
            submit=lambda work, **_: Handle(work, pool), glib=SimpleNamespace(idle_add=queue.put))
        controls["J’autorise la lecture du journal global non expurgé"].set_active(True)
        controls["Investigation"].emit("clicked")
        choose(session, dialog, str(tmp_path / "agents.zip"))
        handle = session.pending
        deadline = monotonic() + 3
        try:
            while not entered.is_set():
                assert monotonic() < deadline
                try:
                    queue.get(timeout=0.05)()
                except Empty:
                    pass
            session.widget.emit("response", "cancel")
            assert session.closed and handle.control.cancelled()
        finally:
            release.set()
        with pytest.raises(Exception):
            handle.future.result(timeout=3)
        queue.get(timeout=3)()
        assert not list(tmp_path.iterdir())


def test_dialog_real_core_task_broker(host, tmp_path):
    from queue import Queue, Empty
    from time import monotonic
    from cifereca.task_runtime import TaskBrokerImpl

    queue = Queue()
    tasks = TaskBrokerImpl(None, max_workers=1)

    def pump(until):
        deadline = monotonic() + 5
        while not until():
            assert monotonic() < deadline
            try:
                queue.get(timeout=0.05)()
            except Empty:
                pass

    try:
        session, dialog, _, _, _ = start(host, submit=tasks.submit,
                                        glib=SimpleNamespace(idle_add=queue.put))
        dest = tmp_path / "agents.zip"
        choose(session, dialog, str(dest))
        pump(lambda: session.pending is None)
        assert not dest.exists()
        session.widget.emit("response", "continue")
        pump(lambda: session.closed)
        assert dest.exists()
    finally:
        tasks.close()


def test_worker_publication_revoked_while_fsync_waits(host, tmp_path, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue, Empty
    from threading import Event
    from time import monotonic
    from cifereca.gui.agent_dossier_task import DossierTaskGuard

    window, _, _ = host
    controller = AgentDossierController(window, "status")
    queue = Queue()
    guard = DossierTaskGuard(queue.put)
    serial, prepare = controller.begin_prepare(selected=("versions",),
        destination=tmp_path / "agents.zip", owner_guard=guard.check)
    review = controller.accept_prepared(serial, prepare())
    work = controller.begin_publish(review_id=review["review_id"], destination=review["destination"],
                                    sha256_hex=review["sha256"], confirmed=True)
    entered, release = Event(), Event()
    fsync = os.fsync

    def hold(fd):
        fsync(fd)
        entered.set()
        assert release.wait(3)

    monkeypatch.setattr(os, "fsync", hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        control = Control()
        future = pool.submit(guard.run, control, work)
        try:
            deadline = monotonic() + 3
            while not entered.is_set():
                assert monotonic() < deadline
                try:
                    queue.get(timeout=0.05)()
                except Empty:
                    pass
            guard.cancel()
            control.stopped = True
            controller.close()
        finally:
            release.set()
        with pytest.raises(VaultError, match="agent_dossier_stale"):
            future.result(timeout=3)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("stage", ["before_admission", "after_admission"])
def test_dialog_final_commit_order_with_cancel(host, tmp_path, monkeypatch, stage):
    """B9 counterexample: order cancellation against owner commit, not link visibility."""
    import os
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from threading import Event
    from cifereca.gui.agent_dossier_task import DossierTaskGuard

    window, _, _ = host
    q = Queue()
    guard = DossierTaskGuard(q.put)
    controller = AgentDossierController(window, "status")
    dest = tmp_path / "agents.zip"
    entered, release = Event(), Event()
    original = os.link
    serial, work = controller.begin_prepare(selected=("versions",), destination=dest,
                                            owner_guard=guard.check)
    result = work()
    review = controller.accept_prepared(serial, result)
    plan = result[0]
    original_commit = plan._commit_guard

    def commit_guard(admit):
        if stage == "before_admission":
            entered.set()
            assert release.wait(3)
        return original_commit(admit)

    monkeypatch.setattr(plan, "_commit_guard", commit_guard)
    publish = controller.begin_publish(review_id=review["review_id"], destination=review["destination"],
                                       sha256_hex=review["sha256"], confirmed=True)

    def link(*args, **kwargs):
        if stage == "after_admission":
            entered.set()
            assert release.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(os, "link", link)
    control = Control()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(guard.run, control, publish)
        try:
            from queue import Empty
            from time import monotonic
            deadline = monotonic() + 3
            while not entered.is_set():
                assert monotonic() < deadline
                try:
                    q.get(timeout=0.01)()
                except Empty:
                    pass
            assert not dest.exists()
            guard.cancel()
            control.stopped = True
            assert controller.close() is (stage == "before_admission")
            assert not dest.exists()
        finally:
            release.set()
        if stage == "before_admission":
            with pytest.raises(VaultError, match="agent_dossier_stale"):
                future.result(timeout=3)
            assert not dest.exists()
        else:
            assert future.result(timeout=3) == review["bytes"]
            assert dest.exists() and dest.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".cifereca-export-*"))


def test_dialog_reports_cancellation_after_commit_as_engaged(host, tmp_path, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue, Empty
    from threading import Event
    from time import monotonic

    q = Queue()
    entered, release = Event(), Event()
    original_link = os.link
    dest = tmp_path / "agents.zip"

    class Handle:
        def __init__(self, work, pool):
            self.control = Control()
            self.future = pool.submit(work, self.control)

        def result(self):
            return self.future.result()

        def add_done_callback(self, callback):
            self.future.add_done_callback(lambda _: callback(self))

        def cancel(self):
            self.control.stopped = True
            self.future.cancel()

    def pump(until):
        deadline = monotonic() + 3
        while not until():
            assert monotonic() < deadline
            try:
                q.get(timeout=0.01)()
            except Empty:
                pass

    def link(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original_link(*args, **kwargs)

    monkeypatch.setattr(os, "link", link)
    with ThreadPoolExecutor(max_workers=1) as pool:
        session, dialog, _, messages, _ = start(host,
            submit=lambda work, **_: Handle(work, pool), glib=SimpleNamespace(idle_add=q.put))
        choose(session, dialog, str(dest))
        pump(lambda: session.pending is None)
        session.widget.emit("response", "continue")
        handle = session.pending
        try:
            pump(entered.is_set)
            assert not dest.exists()
            session.widget.emit("response", "cancel")
            assert session.closed and not dest.exists()
            assert messages == ["Publication déjà engagée ; le ZIP peut être enregistré."]
        finally:
            release.set()
        assert handle.future.result(timeout=3) > 0
        q.get(timeout=3)()
        assert dest.exists()
        assert len(messages) == 1
    assert not list(tmp_path.glob(".cifereca-export-*"))


def test_assistant_performance_requires_opt_in_and_same_monitor(host, tmp_path):
    window, _, reads = host
    calls = []
    def report():
        calls.append(1)
        return {"schema": "cifereca.performance.phases/1", "detailed_capture_enabled": False,
                "remote_upload": False, "no_samples": True}
    window.ui_perf = SimpleNamespace(performance_report=report)
    controller = AgentDossierController(window, "status")
    dest = tmp_path / "agents.zip"
    with pytest.raises(VaultError):
        controller.prepare(selected=("data",), destination=dest)
    controller.prepare(preset="all", destination=dest)
    assert not calls and not reads
    review = controller.prepare(selected=("data",), destination=dest, performance_confirmed=True)
    assert calls == [1] and not reads
    window.ui_perf = SimpleNamespace(performance_report=report)
    with pytest.raises(VaultError):
        publish(controller, review)
    assert not dest.exists()


def test_source_scope_is_explicit_and_does_not_read_on_selection(host, tmp_path, monkeypatch):
    from cifereca.core import capture_devkit

    reads = []
    def source():
        reads.append(True)
        return {"core/status.py": b"fixture", "source-coverage.json": b"{}"}
    monkeypatch.setattr(capture_devkit, "diagnostics_source_kit", source)
    session, dialog, controls, _, _ = start(host)
    section = controls["Source locale installée du Core observabilité"]
    consent = controls["J’autorise la lecture du code Core observabilité installé"]
    assert not section.active and not consent.active
    consent.set_active(True)
    controls["Tout inclure autorisé"].emit("clicked")
    assert section.active and reads == []
    consent.set_active(False)
    assert not section.active and reads == []
    consent.set_active(True)
    section.set_active(True)
    dest = tmp_path / "source.zip"
    choose(session, dialog, str(dest))
    assert reads == [True] and not dest.exists()
    document = json.loads(session.widget.children[0].children[0].text)
    assert {row["id"]: row["coverage"] for row in document["manifest"]["sections"]}["source"] == "partial"
    session.close()
    assert not dest.exists()


def test_passive_stats_share_existing_producers_and_invalidate_replaced_owner(host, tmp_path):
    from cifereca.gui.passive_diagnostic_statistics import passive_statistics

    window, _, reads = host
    calls = []
    cover, history, perf = {"requested": 3}, {"matched": 2}, {}
    window.covers = SimpleNamespace(stats=lambda: (calls.append("covers"), dict(cover))[1])
    window.history_cover_resolver = SimpleNamespace(stats=lambda: (calls.append("history"), dict(history))[1])
    window.ui_perf = SimpleNamespace(snapshot=lambda: (calls.append("passive"), dict(perf))[1])
    assert passive_statistics(window.covers, window.history_cover_resolver, window.ui_perf) == {
        "cover_pipeline": cover, "history_cover_search": history, "ui_performance": perf}
    calls.clear()
    controller = AgentDossierController(window, "status")
    dest = tmp_path / "agents.zip"
    controller.prepare(preset="all", destination=dest)
    assert calls == [] and reads == []
    review = controller.prepare(selected=("data",), destination=dest, performance_confirmed=True)
    assert calls == ["covers", "history", "passive"]
    assert not reads and not dest.exists()
    window.covers = SimpleNamespace(stats=lambda: {})
    with pytest.raises(VaultError):
        publish(controller, review)
    assert not dest.exists()
