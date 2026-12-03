"""#4325: GTK group editor lifecycle and staged local configuration receipt."""
import os
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from cifereca.config import Config
from cifereca.core.consultation_scope import ConsultationGroup
from cifereca.gui.settings_consultation_groups import build_consultation_group_editor
from cifereca.gui.settings_draft import _stage_consultation_groups
from cifereca.gui.settings_model import SettingsCommitController


class _Widget:
    def __init__(self, *, label="", **_kwargs):
        self.label = label
        self.children = []
        self.signals = {}
        self.text = ""
        self.active = False

    def append(self, child):
        self.children.append(child)

    add = append

    def remove(self, child):
        self.children.remove(child)

    def get_first_child(self):
        return self.children[0] if self.children else None

    def connect(self, signal, callback, *args):
        self.signals.setdefault(signal, []).append((callback, args))

    def emit(self, signal, *args):
        for callback, extra in self.signals.get(signal, []):
            callback(self, *args, *extra)

    def get_label(self):
        return self.label

    def set_text(self, text):
        self.text = text
        self.emit("notify::text", None)

    def get_text(self):
        return self.text

    def set_active(self, active):
        self.active = active
        self.emit("toggled")

    def get_active(self):
        return self.active


class _Button(_Widget):
    pass


class _CheckButton(_Widget):
    pass


class _EntryRow(_Widget):
    pass


@pytest.fixture(params=["headless", "native"])
def widgets(request):
    if request.param == "headless":
        return NS(
            Gtk=NS(Box=_Widget, Label=_Widget, Button=_Button,
                   CheckButton=_CheckButton, Orientation=NS(VERTICAL=0)),
            Adw=NS(PreferencesGroup=_Widget, EntryRow=_EntryRow),
            children=lambda widget: widget.children,
        )
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("native GTK display required")
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw
    if not Gtk.init_check():
        pytest.skip("native GTK display unavailable")
    Adw.init()

    def children(widget):
        child = widget.get_first_child()
        while child is not None:
            yield child
            child = child.get_next_sibling()
    return NS(Gtk=Gtk, Adw=Adw, children=children)


def _descendants(widget, children):
    for child in children(widget):
        yield child
        yield from _descendants(child, children)


def test_editor_add_rename_members_delete_and_save_snapshot(tmp_path, widgets, monkeypatch):
    from cifereca import services
    from cifereca.diagnostics import Diagnostics
    from cifereca.storage import Storage
    monkeypatch.setattr(services, "acquisition_lock_file", lambda: tmp_path / "acquisition.lock")
    Gtk, Adw = widgets.Gtk, widgets.Adw
    config = Config(tmp_path / "config.json")
    library = tmp_path / "library"
    library.mkdir()
    config.set("library.directory", str(library))
    config.set("identities", [
        {"id": "a", "label": "Alice"},
        {"id": "b", "label": "Bob"},
    ])
    config.set_consultation_groups({
        "initial": ConsultationGroup("Initial", frozenset({"a"})),
    })
    config.save()
    initial_bytes = config.path.read_bytes()
    identities = [
        {"id": NS(get_text=lambda: "a"), "label": NS(get_text=lambda: "Alice")},
        {"id": NS(get_text=lambda: "b"), "label": NS(get_text=lambda: "Bob")},
    ]
    section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    dirty = Mock()
    lifetime = NS(alive=True)
    capture = build_consultation_group_editor(
        section=section, config=config, identity_editors=identities,
        mark_dirty=dirty, page_lifetime=lifetime, Gtk=Gtk, Adw=Adw,
    )

    def find(kind, label=None):
        return [w for w in _descendants(section, widgets.children)
                if isinstance(w, kind) and (label is None or w.get_label() == label)]

    assert capture() is None
    dirty.assert_not_called()
    find(Gtk.Button, "Ajouter un groupe")[0].emit("clicked")
    find(Gtk.Button, "Supprimer ce groupe")[0].emit("clicked")
    name, = find(Adw.EntryRow)
    name.set_text("Famille")
    check, = find(Gtk.CheckButton, "Bob (b)")
    check.set_active(True)
    captured = capture()
    assert len(captured) == 1
    key, = captured
    assert key != "initial"
    assert captured[key] == ConsultationGroup("Famille", frozenset({"b"}))
    assert config.path.read_bytes() == initial_bytes

    draft = Config(config.path)
    _stage_consultation_groups(draft, {"consultation_groups": captured}, set())
    scheduled = []
    outcomes = []

    storage = Storage(tmp_path / "library.sqlite")
    try:
        service = services.LibraryService(config, storage, Diagnostics())
        active = service.current_identity.identity_id
        epoch = service._source_context_epoch
        controller = SettingsCommitController(
            service.save_configuration,
            lambda _label, work, ok, err, **kw: scheduled.append((work, ok, err)),
            Mock(),
        )
        assert controller.submit("Configuration", draft.data, outcomes.append)
        # A later edit must not change the already admitted immutable snapshot.
        name.set_text("Après admission")
        work, ok, _err = scheduled[0]
        assert config.path.read_bytes() == initial_bytes
        ok(work())
        assert len(outcomes) == 1 and outcomes[0]["migrated"] == 0
        assert service.current_identity.identity_id == active
        assert service._source_context_epoch > epoch
        assert service.config.consultation_groups() == captured
    finally:
        storage.close()
    assert Config(config.path).consultation_groups() == captured
    assert capture()[key].name == "Après admission"
    assert Config(config.path).identities() == draft.identities()

    lifetime.alive = False
    count = dirty.call_count
    find(Gtk.Button, "Ajouter un groupe")[0].emit("clicked")
    assert dirty.call_count == count
    assert len(capture()) == 1


def test_editor_rebuild_after_removing_profile_keeps_only_real_members(tmp_path, widgets):
    Gtk, Adw = widgets.Gtk, widgets.Adw
    config = Config(tmp_path / "config.json")
    config.set("identities", [{"id": "a", "label": "Alice"}, {"id": "b", "label": "Bob"}])
    config.set_consultation_groups({
        "g": ConsultationGroup("Famille", frozenset({"a", "b"})),
    })
    identities = [
        {"id": NS(get_text=lambda: "a"), "label": NS(get_text=lambda: "Alice")},
        {"id": NS(get_text=lambda: "b"), "label": NS(get_text=lambda: "Bob")},
    ]
    section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    capture = build_consultation_group_editor(
        section=section, config=config, identity_editors=identities,
        mark_dirty=Mock(), page_lifetime=NS(alive=True), Gtk=Gtk, Adw=Adw,
    )
    identities[1]["deleted"] = True
    button, = [w for w in _descendants(section, widgets.children)
               if isinstance(w, Gtk.Button)
               and w.get_label() == "Actualiser les profils disponibles"]
    button.emit("clicked")
    name, = [w for w in _descendants(section, widgets.children)
             if isinstance(w, Adw.EntryRow)]
    name.set_text("Famille actualisée")
    assert capture() == {
        "g": ConsultationGroup("Famille actualisée", frozenset({"a"})),
    }
    assert config.consultation_groups()["g"].members == {"a", "b"}
