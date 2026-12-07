"""One trusted local export dialogue shared by CoreUI entry points (#8658)."""
from __future__ import annotations

import json
from pathlib import Path

from ..core.agent_dossier import _MAX_REPRODUCTION_BYTES, select_agent_dossier_sections
from ..core.capture_vault import VaultError
from ..plugin_api.page_lifecycle import PageViewContext
from .agent_dossier_controller import AgentDossierController
from .agent_dossier_task import DossierTaskGuard


class _DossierDialog:
    def __init__(self, window, view, *, Adw, Gtk, GLib):
        self.window, self.view = window, view
        self.Adw, self.Gtk, self.GLib = Adw, Gtk, GLib
        self.guard = DossierTaskGuard(GLib.idle_add)
        self.pending = None
        self.controller = AgentDossierController(window, view.route)
        self.widget = None
        self.closed = False
        self.stack = getattr(window, "view_stack", None)
        self.stack_signal = None

    def current(self):
        return (not self.closed and getattr(self.window, "_agent_dossier_dialog", None) is self
                and self.controller._current())

    def close(self):
        if self.closed:
            return
        self.closed = True
        if getattr(self.window, "_agent_dossier_dialog", None) is self:
            self.window._agent_dossier_dialog = None
        self.guard.cancel()
        cancelled = self.controller.close()
        pending, self.pending = self.pending, None
        if pending is not None:
            pending.cancel()
        if self.stack_signal is not None:
            self.stack.disconnect(self.stack_signal)
            self.stack_signal = None
        widget, self.widget = self.widget, None
        if widget is not None:
            if isinstance(widget, self.Gtk.FileChooserNative):
                widget.destroy()
            else:
                widget.close()
        return cancelled

    def finish(self, message=None):
        live = self.current()
        self.close()
        if live and message:
            self.window.toast(message)

    def _accept(self, widget, response, expected):
        if self.closed or self.widget is not widget:
            return False
        self.widget = None
        if not self.current() or response != expected:
            self.close()
            return False
        return True

    def _dialog(self, heading, body, accept, callback, child):
        dialog = self.Adw.MessageDialog(transient_for=self.window, modal=True,
            destroy_with_parent=True, heading=heading, body=body)
        dialog.set_extra_child(child)
        dialog.add_response("cancel", "Annuler")
        dialog.add_response("continue", accept)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        self.widget = dialog
        dialog.connect("response", callback)
        return dialog

    def present(self, *, archives=None, selected_names=("versions", "contracts"), permitted=(),
                reproduction=""):
        Gtk = self.Gtk
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        choices = {}
        sections = [("versions", "Versions Core installées"),
                    ("contracts", "Contrats et code public Core"),
                    ("context", "Status : profil entier, tous ses comptes"),
                    ("journal", "Journal brut global : toutes les identités"),
                    ("configuration", "Réglages techniques de Diagnostics"),
                    ("data", "PERF et statistiques passives locales"),
                    ("source", "Source locale installée du Core observabilité")]
        scopes = [("context", "J’autorise la lecture du Status du profil entier"),
                  ("journal", "J’autorise la lecture du journal global non expurgé"),
                  ("configuration", "J’autorise la lecture des réglages Diagnostics"),
                  ("data", "J’autorise les mesures PERF et compteurs passifs locaux (tous comptes)"),
                  ("source", "J’autorise la lecture du code Core observabilité installé")]
        picker = None
        if archives:
            sections.append(("captures", "Archive HTTP manuelle choisie"))
            scopes.append(("captures", "J’autorise l’inclusion de cette archive brute globale"))
            picker = Gtk.DropDown.new_from_strings([
                "Choisir une archive HTTP",
                *(f"{row.saved_at} · {self.GLib.format_size(row.payload_bytes)}" for row in archives),
            ])
        for name, label in sections:
            choices[name] = Gtk.CheckButton(label=label)
            choices[name].set_active(name in selected_names)
            box.append(choices[name])
        # Sensitive scopes require independent opt-in, not a preset.
        scope = {}
        for name, label in scopes:
            check = scope[name] = Gtk.CheckButton(label=label)
            check.set_active(name in permitted)
            box.append(check)
            choices[name].set_sensitive(check.get_active())
            if name == "context" and not self.view.identity_id:
                check.set_sensitive(False)

            def toggled(button, section=name):
                if self.widget is not dialog or not self.current():
                    return
                self.controller.invalidate()
                choices[section].set_sensitive(button.get_active())
                if not button.get_active():
                    choices[section].set_active(False)

            check.connect("toggled", toggled)

        load_archives = None
        if self.view.route == "diagnostics":
            if picker is not None:
                box.append(picker)
                scope["captures"].set_sensitive(False)

                def archive_changed(*_):
                    self.controller.invalidate()
                    scope["captures"].set_active(False)
                    scope["captures"].set_sensitive(1 <= picker.get_selected() <= len(archives))

                picker.connect("notify::selected", archive_changed)
            elif archives is None:
                load_archives = Gtk.Button(label="Lister les archives HTTP manuelles")
                box.append(load_archives)
            else:
                box.append(Gtk.Label(label="Aucune archive HTTP terminée de 16 Mio au plus", xalign=0))

        notes_group = Gtk.Expander(label="Notes de reproduction")
        notes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        notes_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
        notes_buffer = notes_view.get_buffer()
        notes_buffer.set_text(reproduction)
        notes_scroll = Gtk.ScrolledWindow()
        notes_scroll.set_min_content_height(72)
        notes_scroll.set_child(notes_view)
        choices["reproduction"] = notes_check = Gtk.CheckButton(label="Inclure les notes saisies")
        notes_hint = Gtk.Label(label="Étapes, résultat attendu et observé · 16 Kio maximum", xalign=0, wrap=True)
        for child in (notes_hint, notes_scroll, notes_check):
            notes_box.append(child)
        notes_group.set_child(notes_box)
        notes_group.set_expanded(bool(reproduction))
        box.append(notes_group)

        def notes_text():
            return notes_buffer.get_text(*notes_buffer.get_bounds(), False)

        def valid_notes(text):
            return bool(text.strip()) and len(text.encode("utf-8")) <= _MAX_REPRODUCTION_BYTES

        notes_check.set_sensitive(valid_notes(reproduction))
        notes_check.set_active(notes_check.get_sensitive() and "reproduction" in selected_names)

        def changed(*_):
            if self.widget is dialog and self.current():
                self.controller.invalidate()

        def notes_changed(*_):
            changed()
            admitted = valid_notes(notes_text())
            notes_check.set_sensitive(admitted)
            if not admitted:
                notes_check.set_active(False)

        notes_buffer.connect("changed", notes_changed)
        for check in choices.values():
            check.connect("toggled", changed)

        def apply_preset(_button, preset):
            if self.widget is not dialog or not self.current():
                return
            self.controller.invalidate()
            allowed = {"versions", "contracts"} | {name for name, check in scope.items() if check.get_active()}
            if notes_check.get_sensitive():
                allowed.add("reproduction")
            chosen = select_agent_dossier_sections(tuple(sorted(allowed)), preset=preset)
            for name, check in choices.items():
                check.set_active(name in chosen)

        for label, preset in (("Technique", "technical"), ("Investigation", "investigation"),
                              ("Tout inclure autorisé", "all")):
            button = Gtk.Button(label=label)
            button.connect("clicked", apply_preset, preset)
            box.append(button)

        def selected(dialog, response):
            if not self._accept(dialog, response, "continue"):
                return
            names = tuple(name for name, check in choices.items() if check.get_active())
            if not names:
                self.finish("Aucune section sélectionnée.")
                return
            try:
                archive_id = None
                if "captures" in names:
                    index = picker.get_selected()
                    if not scope["captures"].get_active() or not 1 <= index <= len(archives):
                        raise VaultError("agent_dossier_invalid_scope")
                    archive_id = archives[index - 1].capture_id
                self.choose(names, scope["context"].get_active(), scope["journal"].get_active(),
                            manual_http_capture_id=archive_id,
                            configuration_confirmed=scope["configuration"].get_active(),
                            performance_confirmed=scope["data"].get_active(),
                            source_confirmed=scope["source"].get_active(),
                            reproduction_notes=notes_text() if "reproduction" in names else None)
            except Exception:
                self.finish("Sélecteur de destination indisponible.")

        dialog = self._dialog("Dossier agents", "Export local uniquement. Les données brutes peuvent "
            "contenir des identifiants et mots de passe. Choisissez les portées et sections avant lecture.",
            "Choisir la destination", selected, box)
        if load_archives is not None:
            def list_archives(_button):
                if self.widget is not dialog or not self.current():
                    return
                selected_now = tuple(name for name, item in choices.items() if item.get_active())
                permitted_now = tuple(name for name, item in scope.items() if item.get_active())
                reproduction_now = notes_text()
                try:
                    work = self.controller.begin_manual_http_list(owner_guard=self.guard.check)
                    self.widget = None
                    dialog.close()
                    self._submit(work, "Lecture des archives locales…", lambda rows: self.present(
                        archives=rows, selected_names=selected_now, permitted=permitted_now,
                        reproduction=reproduction_now,
                    ))
                except Exception:
                    self.finish("Catalogue des archives indisponible.")

            load_archives.connect("clicked", list_archives)
        if self.stack is not None and self.stack_signal is None:
            self.stack_signal = self.stack.connect("notify::visible-child-name", self._navigation)
        dialog.present()

    def _navigation(self, *_):
        if self.stack.get_visible_child_name() != self.view.route or not self.current():
            self.close()

    def choose(self, selected, identity_wide, global_journal, *, manual_http_capture_id=None,
               configuration_confirmed=False, reproduction_notes=None, performance_confirmed=False,
               source_confirmed=False):
        Gtk = self.Gtk
        self.controller.invalidate()
        chooser = Gtk.FileChooserNative.new("Enregistrer le dossier agents", self.window,
            Gtk.FileChooserAction.SAVE, "Préparer la revue", "Annuler")
        chooser.set_modal(True)
        chooser.set_current_name("dossier-agents.zip")
        self.widget = chooser

        def chosen(native, response):
            if self.widget is not native:
                return
            accepted = self._accept(native, response, Gtk.ResponseType.ACCEPT)
            path = None
            try:
                if accepted:
                    file = native.get_file()
                    path = file.get_path() if file is not None else None
            except Exception:
                pass
            finally:
                native.destroy()
            if not accepted:
                return
            if not path or not Path(path).is_absolute():
                self.finish("Destination locale requise.")
                return
            try:
                serial, work = self.controller.begin_prepare(destination=Path(path), selected=selected,
                    identity_wide_confirmed=identity_wide, global_journal_confirmed=global_journal,
                    manual_http_capture_id=manual_http_capture_id,
                    configuration_confirmed=configuration_confirmed, reproduction_notes=reproduction_notes,
                    performance_confirmed=performance_confirmed, source_confirmed=source_confirmed,
                    owner_guard=self.guard.check)
                self._submit(work, "Préparation du dossier…",
                    lambda result: self.review(self.controller.accept_prepared(serial, result)),
                    discard=lambda result: result[0].revoke())
            except Exception:
                self.finish("Préparation du dossier indisponible.")

        chooser.connect("response", chosen)
        chooser.show()

    def _submit(self, work, heading, completed, *, discard=lambda _result: None):
        """Existing Core broker; no worker touches GTK or blocks the GUI."""
        if not self.current() or self.pending is not None:
            raise VaultError("agent_dossier_stale")
        tasks = self.window.plugin_manager.broker("tasks")
        if tasks is None:
            raise VaultError("agent_dossier_stale")
        dialog = self.Adw.MessageDialog(transient_for=self.window, modal=True,
            destroy_with_parent=True, heading=heading,
            body="Opération locale. Annuler avant l’engagement final révoque le plan. "
                 "Après engagement, l’écriture peut se terminer ; aucun ZIP publié n’est supprimé.")
        dialog.add_response("cancel", "Annuler")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        self.widget = dialog

        def cancelled(widget, _response):
            if self.widget is widget:
                cancelled_before_commit = self.close()
                if cancelled_before_commit is False and not getattr(self.window, "_closed", True):
                    self.window.toast("Publication déjà engagée ; le ZIP peut être enregistré.")

        dialog.connect("response", cancelled)
        dialog.present()
        if not self.current() or self.widget is not dialog:
            raise VaultError("agent_dossier_stale")
        try:
            handle = tasks.submit(lambda control: self.guard.run(control, work),
                                  label="Dossier agents", kind="core")
        except Exception:
            self.close()
            raise
        if not self.current() or self.widget is not dialog:
            handle.cancel()
            raise VaultError("agent_dossier_stale")
        self.pending = handle

        def done(task):
            try:
                result = task.result()
            except Exception:
                result, success = None, False
            else:
                success = True

            def deliver():
                if self.pending is not handle or not self.current():
                    if success:
                        discard(result)
                    self.close()
                    return False
                self.pending = None
                self.widget = None
                dialog.close()
                if not success:
                    self.finish("Opération d’export indisponible.")
                    return False
                try:
                    completed(result)
                except Exception:
                    discard(result)
                    self.finish("Opération d’export indisponible.")
                return False

            try:
                self.GLib.idle_add(deliver)
            except Exception:
                if success:
                    discard(result)

        handle.add_done_callback(done)

    def review(self, review):
        if not self.current():
            self.close()
            return
        Gtk = self.Gtk
        text = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR)
        text.get_buffer().set_text(json.dumps(review, ensure_ascii=False, indent=2))
        scroll = Gtk.ScrolledWindow(min_content_height=240, min_content_width=360)
        scroll.set_child(text)

        def confirmed(dialog, response):
            if not self._accept(dialog, response, "continue"):
                return
            try:
                work = self.controller.begin_publish(review_id=review["review_id"],
                    destination=review["destination"], sha256_hex=review["sha256"], confirmed=True)
                self._submit(work, "Écriture du dossier…",
                    lambda _size: self.finish("Dossier agents enregistré localement."))
            except Exception:
                self.finish("Export du dossier indisponible.")

        dialog = self._dialog("Confirmer l’export privé ?", "Vérifiez la destination, les sections, "
            "la couverture et les empreintes. Aucun transfert automatique. Un nouveau fichier privé "
            "sera créé uniquement après confirmation.", "Enregistrer le ZIP", confirmed, scroll)
        dialog.present()


def open_agent_dossier(window, view, *, Adw=None, Gtk=None, GLib=None):
    """Trusted shell entry. A plugin cannot supply authorization or bytes."""
    if type(view) is not PageViewContext or view.route not in ("status", "diagnostics"):
        return False
    if getattr(window, "_agent_dossier_dialog", None) is not None:
        return False
    dispatcher = getattr(window, "_page_lifecycle_dispatcher", None)
    mounted = dispatcher.current_view(view.route) if dispatcher is not None else None
    if (mounted is None or mounted.generation != view.generation
            or mounted.identity_id != view.identity_id or mounted.account_scope != view.account_scope
            or view.is_current() is not True):
        return False
    if Adw is None or Gtk is None or GLib is None:
        from gi.repository import Adw, Gtk, GLib
    session = None
    try:
        session = _DossierDialog(window, view, Adw=Adw, Gtk=Gtk, GLib=GLib)
        window._agent_dossier_dialog = session
        session.present()
        return True
    except Exception:
        if session is not None:
            session.close()
        return False


def dismiss_agent_dossier(window, view):
    session = getattr(window, "_agent_dossier_dialog", None)
    if session is not None and session.view is view:
        session.close()
