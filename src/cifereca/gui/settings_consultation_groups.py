"""Local named consultation groups in the canonical Settings draft."""
from __future__ import annotations

from uuid import uuid4

from ..core.consultation_scope import ConsultationGroup
from .settings_draft import SettingsValidationError


def capture_group_editors(editors, identity_editors):
    """Read live widgets, restricting membership to identities in this draft."""
    roster = {
        row["id"].get_text().strip() for row in identity_editors
        if not row.get("deleted")
    }
    groups = {}
    for key, row in editors.items():
        name = row["name"].get_text().strip()
        members = frozenset(
            member for member, check in row["checks"].items()
            if check.get_active() and member in roster
        )
        try:
            groups[key] = ConsultationGroup(name, members)
        except ValueError as exc:
            raise SettingsValidationError(
                "Chaque groupe de consultation doit avoir un nom valide."
            ) from exc
    return groups


def build_consultation_group_editor(*, section, config, identity_editors,
                                    mark_dirty, page_lifetime, Gtk, Adw):
    """Add, rename, delete and select members without an independent writer."""
    reader = getattr(config, "consultation_groups", None)
    if not callable(reader):
        return lambda: None
    container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    section.append(container)
    title = Gtk.Label(label="Groupes de consultation", xalign=0)
    container.append(title)
    info = Gtk.Label(
        label="Filtres de lecture locaux, sans identité ni droits supplémentaires. "
              "Enregistrez avec les autres paramètres.",
        xalign=0, wrap=True,
    )
    container.append(info)
    editors = {}
    dirty = False

    def changed(*_args):
        nonlocal dirty
        if page_lifetime.alive:
            dirty = True
            mark_dirty()

    def roster():
        return {
            row["id"].get_text().strip(): row["label"].get_text().strip()
            for row in identity_editors
            if not row.get("deleted") and row["id"].get_text().strip()
        }

    def rebuild_members(row):
        box = row["members_box"]
        selected = {
            key for key, check in row["checks"].items() if check.get_active()
        }
        selected.update(row.pop("initial_members", ()))
        child = box.get_first_child()
        while child is not None:
            box.remove(child)
            child = box.get_first_child()
        row["checks"] = {}
        for key, label in roster().items():
            check = Gtk.CheckButton(label=f"{label or key} ({key})")
            check.set_active(key in selected)
            check.connect("toggled", changed)
            box.append(check)
            row["checks"][key] = check

    def add_group(key, name, members, *, initial=False):
        if not page_lifetime.alive:
            return
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        preferences = Adw.PreferencesGroup()
        name_row = Adw.EntryRow(title="Nom du groupe")
        name_row.set_text(name)
        preferences.add(name_row)
        frame.append(preferences)
        name_row.connect("notify::text", changed)
        members_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        frame.append(members_box)
        row = {
            "name": name_row, "members_box": members_box,
            "checks": {}, "initial_members": members,
        }
        editors[key] = row
        rebuild_members(row)
        remove = Gtk.Button(label="Supprimer ce groupe")
        def delete(_button):
            if page_lifetime.alive and key in editors:
                del editors[key]
                container.remove(frame)
                changed()
        remove.connect("clicked", delete)
        frame.append(remove)
        container.append(frame)
        if not initial:
            changed()

    for key, group in reader().items():
        add_group(key, group.name, group.members, initial=True)
    add = Gtk.Button(label="Ajouter un groupe")
    add.connect("clicked", lambda _button: add_group(
        uuid4().hex, "Nouveau groupe", frozenset(),
    ))
    container.append(add)
    refresh = Gtk.Button(label="Actualiser les profils disponibles")
    def update_members(_button):
        if page_lifetime.alive:
            for row in editors.values():
                rebuild_members(row)
    refresh.connect("clicked", update_members)
    container.append(refresh)

    def capture():
        if not dirty:
            return None
        return capture_group_editors(editors, identity_editors)
    return capture
