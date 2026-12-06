"""HTTP Trace private export controller, using only the public broker."""
from __future__ import annotations

from datetime import datetime
from dataclasses import dataclass
import hmac
import json
import logging
import secrets



@dataclass(frozen=True, repr=False)
class ScopedHTTPArchive:
    capture_id: str | None
    scope: object
    capability: str
    evidence_ref: str
    generation: tuple | None = None


@dataclass(frozen=True, repr=False)
class ScopedHealthBundle:
    scope: object
    selections: tuple


class HTTPTraceExport:
    """Own a button, confirmation and native chooser for one page lifetime."""

    LABEL = "Exporter les échanges HTTP…"
    CONFIRM = "Confirmer l’export HTTP non masqué"

    def __init__(self, button, *, broker, tasks, host, current, folder,
                 gtk=None, gio=None, glib=None, include_binary=None,
                 vault=None, archive_source=None, archive_current=None, bundle=False):
        if gtk is None:
            from gi.repository import Gtk, Gio, GLib
            gtk, gio, glib = Gtk, Gio, GLib
        self.gtk, self.gio, self.glib = gtk, gio, glib
        self.button, self.broker, self.tasks, self.host = button, broker, tasks, host
        self.current, self.folder = current, folder
        self.closed = self.armed = False
        self.chooser = self.handle = None
        self.timer = None
        self.include_binary = include_binary
        self.vault, self.archive_source = vault, archive_source
        self.archive_current = archive_current
        self.bundle = bundle
        self._submission = None
        self._armed_source = self._chosen_source = None
        if bundle:
            self.LABEL = "Exporter le dossier LLM du compte sélectionné…"
        elif archive_source is not None:
            self.LABEL = "Exporter l’archive HTTP sélectionnée…"
        self.button.set_label(self.LABEL)
        self._updating_policy = False
        if include_binary is not None:
            include_binary.connect("toggled", self.policy_toggled)
        button.connect("clicked", self.clicked)
        self.refresh()
        self.timer = glib.timeout_add(500, self.refresh)

    def _status(self):
        if self.closed or not self.current():
            return {}
        try:
            status = self.broker.http_trace_status()
            return status if isinstance(status, dict) else {}
        except Exception:
            return {}

    def _source(self):
        if self.archive_source is None:
            return None
        sid = self.archive_source()
        policy = self._status().get("include_binary")
        if type(policy) is not bool:
            return None
        if self.bundle:
            from cifereca.plugin_api.capture_vault import CaptureScope
            if (type(sid) is ScopedHealthBundle and type(sid.scope) is CaptureScope
                    and type(sid.selections) is tuple and 1 <= len(sid.selections) <= 25
                    and callable(self.archive_current)):
                return sid, policy
            return None
        if type(sid) is str and sid:
            return sid, policy
        if type(sid) is ScopedHTTPArchive:
            from cifereca.plugin_api.capture_vault import CaptureScope
            if (type(sid.scope) is CaptureScope
                    and all(type(value) is str and bool(value) for value in (
                        sid.capture_id, sid.evidence_ref, sid.scope.provider_id,
                        sid.scope.instance_id, sid.scope.account_id, sid.scope.identity_id))
                    and type(sid.capability) is str
                    and sid.capability in ("search", "detail", "rights", "loans", "personal_library", "pagination", "availability")
                    and callable(self.archive_current)):
                return sid, policy
        return None

    def _archive_still_current(self, source):
        if source is None or self._status().get("include_binary") != source[1]:
            return False
        if type(source[0]) in (ScopedHTTPArchive, ScopedHealthBundle):
            try:
                return self.archive_current(source[0]) is True
            except Exception:
                return False
        return True

    def invalidate(self):
        self.armed = False
        self._armed_source = self._chosen_source = self._submission = None
        self.button.set_label(self.LABEL)
        if self.chooser is not None:
            chooser, self.chooser = self.chooser, None
            chooser.destroy()

    def active(self):
        if self.archive_source is not None:
            return (not self.closed and self.current() and self._source() is not None
                    and callable(getattr(self.vault, "export_provider_health_bundle"
                                         if self.bundle else "export_http_archive", None)))
        return (callable(getattr(self.broker, 'export_http_trace', None))
                and self._status().get('active') is True)

    def _sync_policy(self, status):
        widget = self.include_binary
        if widget is None:
            return
        value = status.get("include_binary")
        available = (type(value) is bool
                     and callable(getattr(self.broker, "set_http_trace_include_binary", None)))
        self._updating_policy = True
        try:
            widget.set_sensitive(available)
            widget.set_active(value if type(value) is bool else True)
            widget.set_tooltip_text(
                "S’applique à la capture et aux exports HTTP, y compris --capture. "
                "Les corps omis ne peuvent pas être récupérés."
                if available else "Préférence HTTP indisponible sur ce Core."
            )
        finally:
            self._updating_policy = False

    def policy_toggled(self, widget):
        if self._updating_policy or self.closed or not self.current():
            return
        status = self._status()
        setter = getattr(self.broker, "set_http_trace_include_binary", None)
        if type(status.get("include_binary")) is not bool or not callable(setter):
            self._sync_policy(status)
            return
        value = widget.get_active()
        if value == status["include_binary"]:
            return
        self.invalidate()
        try:
            setter(value)
        except Exception:
            self.host.toast("Impossible de modifier la préférence de capture HTTP")
        self.refresh()

    def refresh(self):
        if self.closed or not self.current():
            self.timer = None
            return False
        status = self._status()
        self._sync_policy(status)
        active = (self.active() if self.archive_source is not None else
                  callable(getattr(self.broker, 'export_http_trace', None))
                  and status.get('active') is True)
        if self.archive_source is not None:
            source = self._source()
            if ((self.armed and source != self._armed_source)
                    or ((self.chooser is not None or self._submission is not None)
                        and source != self._chosen_source)):
                self.invalidate()
        self.button.set_sensitive(active)
        self.button.set_tooltip_text(
            "Export local brut : mots de passe, cookies, tokens et URLs signées "
            "peuvent être présents. Ne pas partager sans vérification."
            if active else ("Sélectionnez une archive HTTP locale." if self.archive_source is not None else
                            "Trace inactif ou Core incompatible : activez le niveau "
                            "Trace pour exporter les échanges HTTP de cette session.")
        )
        if not active:
            self.armed = False
            self.button.set_label(self.LABEL)
        return True

    def clicked(self, button):
        if not self.active():
            self.refresh()
            return
        if self.handle is not None and self._submission is not None:
            return
        if not self.armed:
            self._armed_source = self._source()
            if self.archive_source is not None and not self._archive_still_current(self._armed_source):
                self.invalidate()
                return
            self.armed = True
            button.set_label(self.CONFIRM)
            self.host.toast(
                "L’archive HTTP brute peut contenir des credentials : mots de "
                "passe, cookies, tokens et URLs signées. Cliquez à nouveau pour "
                "choisir une destination locale."
            )
            return
        if self.archive_source is not None and (
                self._source() != self._armed_source
                or not self._archive_still_current(self._armed_source)):
            self.invalidate()
            return
        if self.chooser is not None:
            self.host.toast("Un sélecteur d’export HTTP est déjà ouvert")
            return
        self.armed = False
        self._chosen_source = self._armed_source
        button.set_label(self.LABEL)
        root = button.get_root()
        parent = root if isinstance(root, self.gtk.Window) else None
        chooser = self.gtk.FileChooserNative.new(
            self.LABEL, parent, self.gtk.FileChooserAction.SAVE, "Exporter", "Annuler",
        )
        chooser.set_modal(parent is not None)
        folder = self.folder()
        if folder is not None:
            try:
                chooser.set_current_folder(self.gio.File.new_for_path(folder))
            except Exception:
                pass
        chooser.set_current_name(
            "cifereca-echanges-http-" + datetime.now().strftime("%Y%m%d-%H%M%S")
            + ".zip"
        )
        self.chooser = chooser
        chooser.connect("response", self.chose_file)
        chooser.show()

    def chose_file(self, dialog, response):
        try:
            if (self.closed or not self.current() or dialog is not self.chooser
                    or response != self.gtk.ResponseType.ACCEPT):
                return
            if not self.active():
                self.host.toast("Export HTTP indisponible : Trace est désactivé")
                return
            source = self._chosen_source
            if self.archive_source is not None and (
                    self._source() != source or not self._archive_still_current(source)):
                self.invalidate()
                return
            output = dialog.get_file()
            destination = output.get_path() if output is not None else None
            if not destination:
                self.host.toast("Destination locale requise")
                return

            submission = object()
            self._submission = submission

            def write(control):
                if control.cancelled() or self.closed or not self.current():
                    return False
                if self.archive_source is None:
                    self.broker.export_http_trace(destination)
                else:
                    # The worker must not read GTK selection widgets.
                    # Selection changes invalidate the immutable source token
                    # on the GTK thread; the broker reports current policy.
                    if (self._submission is not submission
                            or self._chosen_source != source
                            or not self._archive_still_current(source)):
                        return False
                    selected = source[0]
                    if type(selected) is ScopedHealthBundle:
                        self.vault.export_provider_health_bundle(
                            selected.scope, selected.selections, destination,
                            confirmed=True, expected_binary=source[1])
                    elif type(selected) is ScopedHTTPArchive:
                        self.vault.export_http_archive(
                            selected.capture_id, destination, confirmed=True, scope=selected.scope,
                            capability=selected.capability, evidence_ref=selected.evidence_ref,
                            generation=selected.generation)
                    else:
                        self.vault.export_http_archive(selected, destination, confirmed=True)
                return True

            try:
                self.handle = self.tasks.submit(
                    write, label="Export local des échanges HTTP", kind="diagnostics",
                )
            except Exception:
                self._submission = None
                self.host.toast("Export HTTP indisponible")
                return
            self.handle.add_done_callback(self.completed)
        finally:
            if self.chooser is dialog:
                self.chooser = None
            dialog.destroy()

    def completed(self, handle):
        try:
            okay = handle.result() is True
            error = None
        except FileExistsError:
            okay, error = False, "Ce fichier existe déjà : choisissez un nouveau nom"
        except Exception as exc:
            from cifereca.plugin_api.capture_vault import VaultError
            code = exc.args[0] if type(exc) is VaultError and exc.args else None
            okay, error = False, ("Ce fichier existe déjà : choisissez un nouveau nom"
                                  if code == "private_zip_exists" else "Export HTTP impossible")

        def show_status():
            if self.handle is handle:
                self.handle = None
                self._submission = None
            if not self.closed and self.current():
                self.host.toast("Échanges HTTP exportés localement" if okay
                                else error or "Export HTTP annulé")
            return False

        self.glib.idle_add(show_status)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.armed = False
        self._submission = None
        if self.include_binary is not None:
            self.include_binary.set_sensitive(False)
        if self.timer is not None:
            self.glib.source_remove(self.timer)
            self.timer = None
        if self.chooser is not None:
            self.chooser.destroy()
            self.chooser = None
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None


class HTTPVaultArchive:
    """Explicit local archiving; reuse the existing raw export consent controller."""

    def __init__(self, container, *, vault, broker, tasks, host, current, folder,
                 gtk, gio, glib):
        from cifereca.plugin_api.capture_vault import CaptureScope
        self.vault, self.broker, self.tasks, self.host = vault, broker, tasks, host
        self.current, self.glib, self.scope = current, glib, CaptureScope()
        self.closed = False
        self.handle = None
        self.rows = gtk.ComboBoxText()
        self.consent = gtk.CheckButton(
            label="J’autorise le stockage local chiffré des échanges HTTP de cette session."
        )
        self.save = gtk.Button(label="Archiver les échanges HTTP dans le coffre commun")
        self.list = gtk.Button(label="Actualiser les archives HTTP")
        self.export = gtk.Button(label="Exporter l’archive HTTP sélectionnée…")
        self.pin = gtk.Button(label="Épingler l’archive HTTP (30 jours)")
        self.unpin = gtk.Button(label="Retirer l’épingle de l’archive HTTP")
        self.delete_confirm = gtk.CheckButton(label="Je confirme la suppression de l’archive HTTP choisie.")
        self.delete = gtk.Button(label="Supprimer l’archive HTTP")
        self.status = gtk.Label(label="Coffre commun chiffré · archivage volontaire, Trace actif requis.",
                                xalign=0, wrap=True)
        for widget in (self.status, self.consent, self.save, self.list, self.rows,
                       self.export, self.pin, self.unpin, self.delete_confirm, self.delete):
            container.append(widget)
        self.exporter = HTTPTraceExport(
            self.export, broker=broker, tasks=tasks, host=host, current=current, folder=folder,
            gtk=gtk, gio=gio, glib=glib, vault=vault, archive_source=self._selected,
        )
        self.consent.connect("toggled", lambda *_: self._controls())
        self.delete_confirm.connect("toggled", lambda *_: self._controls())
        self.rows.connect("changed", self._selection_changed)
        self.save.connect("clicked", self._archive)
        self.list.connect("clicked", lambda *_: self._list())
        self.pin.connect("clicked", lambda *_: self._pin(True))
        self.unpin.connect("clicked", lambda *_: self._pin(False))
        self.delete.connect("clicked", self._delete)
        self.retention_days = self.retention_mib = self.retention_apply = None
        if (callable(getattr(broker, "capture_retention_policy", None))
                and callable(getattr(broker, "set_capture_retention_policy", None))):
            try:
                policy = broker.capture_retention_policy()
                self.retention_days = gtk.SpinButton.new_with_range(1, 365, 1)
                self.retention_mib = gtk.SpinButton.new_with_range(8, 128, 1)
                self.retention_days.set_value(policy["days"])
                self.retention_mib.set_value(policy["volume_bytes"] / (1024 * 1024))
                self.retention_apply = gtk.Button(label="Appliquer les limites de rétention du coffre")
                for widget in (
                    gtk.Label(label="Rétention automatique : durée en jours", xalign=0),
                    self.retention_days,
                    gtk.Label(label="Volume du coffre en Mio (les épingles restent bornées)", xalign=0),
                    self.retention_mib,
                    self.retention_apply,
                ):
                    container.append(widget)
                self.retention_apply.connect("clicked", self._apply_retention)
            except Exception:
                self.retention_days = self.retention_mib = self.retention_apply = None
        self.private = None
        if all(callable(getattr(broker, name, None)) for name in (
                "provider_health_active_observations", "provider_health_selection_current")
                ) and callable(getattr(vault, "archive_provider_trace", None)):
            self.private = ProviderEvidenceArchive(
                container, vault=vault, broker=broker, tasks=tasks, host=host,
                current=current, folder=folder, gtk=gtk, gio=gio, glib=glib)
        self._controls()

    def _selected(self):
        if self.closed or self.handle is not None:
            return None
        return self.rows.get_active_id()

    def _controls(self):
        idle = not self.closed and self.current() and self.handle is None
        selected = idle and bool(self._selected())
        self.save.set_sensitive(idle and self.consent.get_active())
        self.consent.set_sensitive(idle)
        self.list.set_sensitive(idle)
        self.rows.set_sensitive(idle)
        self.pin.set_sensitive(selected)
        self.unpin.set_sensitive(selected)
        self.delete_confirm.set_sensitive(selected)
        self.delete.set_sensitive(selected and self.delete_confirm.get_active())
        if self.retention_apply is not None:
            self.retention_days.set_sensitive(idle)
            self.retention_mib.set_sensitive(idle)
            self.retention_apply.set_sensitive(idle)
        self.exporter.refresh()

    def _selection_changed(self, *_):
        self.exporter.invalidate()
        self.delete_confirm.set_active(False)
        self._controls()

    def _submit(self, label, work, done):
        if self.closed or not self.current() or self.handle is not None:
            return
        self.exporter.invalidate()
        def execute(control):
            if control.cancelled() or self.closed or not self.current():
                raise RuntimeError("cancelled")
            return work()
        try:
            self.handle = self.tasks.submit(execute, label=label, kind="diagnostics")
        except Exception:
            self.status.set_label("Opération du coffre indisponible.")
            self._controls()
            return
        self._controls()

        def completed(handle):
            try:
                result, okay = handle.result(), True
            except Exception:
                result, okay = None, False
            def deliver():
                if self.closed or not self.current() or self.handle is not handle:
                    return False
                self.handle = None
                if okay:
                    done(result)
                else:
                    self.status.set_label("Opération du coffre refusée : clé, limites ou capture indisponible.")
                self._controls()
                return False
            self.glib.idle_add(deliver)
        self.handle.add_done_callback(completed)

    def _archive(self, *_):
        if not self.consent.get_active():
            return
        self.consent.set_active(False)
        self._submit("Archivage HTTP chiffré",
                     lambda: self.vault.archive_http_trace(consented=True),
                     lambda sid: self._list(preferred=sid))

    def _list(self, *, preferred=None):
        old = self.rows.get_active_id()
        def done(rows):
            self.rows.remove_all()
            ids = []
            for row in rows:
                ids.append(row.capture_id)
                self.rows.append(row.capture_id,
                                 f"{row.saved_at[:16]} · {row.payload_bytes} octets"
                                 + (" · épinglée" if row.pinned_until else ""))
            selected = preferred if preferred in ids else old if old in ids else ids[0] if ids else None
            if selected:
                self.rows.set_active_id(selected)
            self.status.set_label(f"{len(ids)} archives HTTP chiffrées ; aucun envoi.")
        self._submit("Lister les archives HTTP", lambda: self.vault.sessions(self.scope), done)

    def _pin(self, pinned):
        sid = self._selected()
        if sid:
            self._submit("Modifier l’épingle HTTP",
                         lambda: self.vault.pin(self.scope, sid, pinned=pinned, confirmed=True),
                         lambda _: self._list(preferred=sid))

    def _apply_retention(self, *_):
        days = self.retention_days.get_value_as_int()
        volume = self.retention_mib.get_value_as_int() * 1024 * 1024
        self._submit(
            "Configurer la rétention du coffre",
            lambda: self.broker.set_capture_retention_policy(days, volume),
            lambda _: self.status.set_label("Limites de rétention enregistrées ; purge automatique."),
        )

    def _delete(self, *_):
        sid = self._selected()
        if sid and self.delete_confirm.get_active():
            self.delete_confirm.set_active(False)
            self._submit("Supprimer une archive HTTP",
                         lambda: self.vault.delete(self.scope, sid, confirmed=True),
                         lambda _: self._list())

    def close(self):
        self.closed = True
        if self.private is not None:
            self.private.close()
        self.exporter.close()
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None
        self.rows.remove_all()



def _archive_refusal_message(exc):
    # Only public, fixed error codes; never display arbitrary exception data.
    return {
        "vault_trace_incomplete": "Archivage refusé : échanges de cette preuve absents ou incomplets.",
        "vault_trace_inactive": "Archivage refusé : niveau Trace inactif.",
        "vault_scope_denied": "Archivage refusé : sélection ou autorisation devenue invalide.",
        "vault_confirmation_required": "Archivage refusé : consentement requis.",
        "vault_archive_rollback_failed": "Archivage refusé : incident de stockage local.",
    }.get(str(exc), "Archivage refusé ou annulé : preuve, clé ou stockage indisponible.")


_RECIPE_LABELS = {"loans": "Prêts", "search": "Recherche", "detail": "Détail",
                  "pagination": "Pagination", "availability": "Disponibilité",
                  "personal_library": "Bibliothèque personnelle", "quotas": "Quotas", "rights": "Droits"}
_RECIPE_OUTCOMES = {"success": "Réussi", "unknown": "Non qualifié",
                    "attested_empty": "Vide attesté", "auth": "Authentification requise",
                    "failed": "Échec", "cancelled": "Annulé"}
_REPLAY_OUTCOMES = {"equal": "Conforme", "inventory_equal": "Inventaire conforme",
                    "different": "Écart", "inventory_different": "Écart d’inventaire",
                    "unknown": "Non qualifiable"}


_REPLAY_REASONS = {
    "replay_metadata": "métadonnées HTTP non admissibles",
    "replay_scope": "portée de preuve non admissible",
    "replay_incomplete": "bande HTTP ou reçu d’exhaustivité incomplet",
    "replay_encoding": "encodage non pris en charge",
    "replay_invalid": "archive non valide",
    "replay_unmatched_request": "lecture non présente dans la preuve",
    "replay_body_limit": "limite de taille des corps",
    "replay_request_limit": "limite de taille du rejeu",
    "replay_worker": "parseur isolé indisponible ou preuve refusée",
    "replay_worker_timeout": "délai du parseur isolé dépassé",
    "replay_unsupported": "capacité de rejeu non prise en charge ou parseur non déclaré",
    "replay_source": "sources du parseur non qualifiées",
    "replay_producer": "producteur de preuve non qualifié",
    "replay_coordinates": "coordonnées non qualifiées",
    "replay_projection_kind": "projection non qualifiée",
    "replay_provider_binding": "fournisseur publié non qualifié",
    "replay_observation": "observation archivée non qualifiée",
    "replay_baseline": "référence métier absente ou non qualifiée",
    "replay_version": "version de parseur non qualifiée",
    "replay_context_changed": "contexte fournisseur modifié",
    "replay_internal": "incident technique non qualifié",
}


def _replay_reason(result):
    code = result.get("reason")
    return code if type(code) is str and code in _REPLAY_REASONS else "replay_internal"


_RECEIPT_LOG = logging.getLogger("cifereca.plugin.ui.page.diagnostics")
_RECEIPT_ERRORS = frozenset({
    "cancelled", "vault_trace_incomplete", "vault_trace_inactive",
    "vault_scope_denied", "vault_confirmation_required", "vault_archive_rollback_failed",
    "vault_key_unavailable", "vault_limit", "vault_activation_expired",
    "vault_invalid", "vault_archive_pending", "vault_unsafe_file",
})


def _receipt_error(exc):
    try:
        code = str(exc)
        return code if code in _RECEIPT_ERRORS else "other"
    except Exception:
        return "other"


class _ProviderReceiptJournal:
    """Page-local pseudonyms; no persistent identifiers or new logging sink."""

    def __init__(self):
        self._key = None

    def _alias(self, parts):
        if self._key is None:
            self._key = secrets.token_bytes(32)
        data = json.dumps(parts, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        return hmac.digest(self._key, data.encode("ascii"), "sha256").hex()[:32]

    def begin(self, stage, scope, generation, token=None):
        try:
            binding = (scope.provider_id, scope.instance_id, scope.account_id,
                       scope.identity_id, generation)
            context = {"schema": "cifereca.provider-ui-receipt/1",
                       "operation": secrets.token_hex(16), "stage": stage,
                       "scope_ref": self._alias(("scope", binding))}
            if token is not None:
                capability = token.capability if token.capability in _RECIPE_LABELS else "other"
                context["capability"] = capability
                context["proof_ref"] = self._alias(("proof", binding, token.capability,
                                                     token.evidence_ref))
                if token.capture_id:
                    context["archive_ref"] = self._alias(("archive", binding,
                                                           token.capability, token.evidence_ref,
                                                           token.capture_id))
            def emit(state, result=None, *, error=None, count=None, capability=None,
                     archive_id=None):
                try:
                    record = dict(context, state=state)
                    if result in {"submitted", "submit_failed", "committed", "unconfirmed",
                                  "refused", "completed", "empty", "current", "changed",
                                  "selected", "not_selected", "cancelled", "restored",
                                  *_RECIPE_OUTCOMES, *_REPLAY_OUTCOMES}:
                        record["result"] = result
                    if error in _RECEIPT_ERRORS or error in _REPLAY_REASONS or error == "other":
                        record["reason"] = error
                    if type(count) is int and 0 <= count <= 10000:
                        record["rows"] = count
                    if capability in _RECIPE_LABELS:
                        record["capability"] = capability
                    if archive_id and token is not None:
                        record["archive_ref"] = self._alias(("archive", binding,
                            token.capability, token.evidence_ref, archive_id))
                    _RECEIPT_LOG.info("provider_ui_receipt %s", json.dumps(
                        record, ensure_ascii=True, separators=(",", ":")))
                except Exception:
                    pass  # Observation must never change a business outcome.
            return emit
        except Exception:
            return lambda *args, **kwargs: None


def _receipt_for(controller, stage, scope, generation, token=None):
    try:
        journal = getattr(controller, "receipt_journal", None)
        if journal is None:
            journal = controller.receipt_journal = _ProviderReceiptJournal()
        return journal.begin(stage, scope, generation, token)
    except Exception:
        return lambda *args, **kwargs: None


def _token_matches_option(token, option):
    return (option is not None and token.scope == option["scope"]
            and token.generation == option["generation"])


def _recipe_summary(option, receipt, tokens, replays):
    """Only exact selected scope/generation; no inferred results or authority."""
    if option is None:
        return "Choisir un compte de recette pour afficher son bilan."
    results = receipt[2] if receipt is not None and receipt[:2] == (
        option["scope"], option["generation"]) else {}
    selected = tuple(dict.fromkeys(token for token in tokens if _token_matches_option(token, option)))
    lines = ["Dernière recette de cette page | Archives (enregistrées/disponibles) | Rejeu local"]
    for capability, label in _RECIPE_LABELS.items():
        proofs = tuple(token for token in selected if token.capability == capability)
        archived = tuple(token for token in proofs if token.capture_id)
        replayed = tuple(_REPLAY_OUTCOMES.get(replays[token], "Non qualifiable")
                         for token in archived if token in replays)
        replay = ", ".join(f"{value} ({replayed.count(value)})"
                           for value in dict.fromkeys(replayed)) if replayed else "Non testé"
        if replayed and len(replayed) < len(archived):
            replay += f" ; {len(archived) - len(replayed)} non testé(s)"
        result = _RECIPE_OUTCOMES.get(results.get(capability), "Non qualifié") if capability in results else "Non testé"
        archive = f"{len(archived)}/{len(proofs)}" if proofs else "—"
        lines.append(f"{label} : {result} | {archive} | {replay if archived else '—'}")
    return "\n".join(lines)


class ProviderEvidenceArchive:
    """Separate, explicit private observation selection; no provider requests."""

    def __init__(self, container, *, vault, broker, tasks, host, current, folder,
                 gtk, gio, glib):
        self.vault, self.broker, self.tasks = vault, broker, tasks
        self.current, self.glib = current, glib
        self.closed = False
        self.handle = None
        self.tokens = {}
        self.replay_receipts = {}
        self.analysis_receipt = None
        self.analysis_button = None
        self.on_analysis_revoked = None
        self.receipt_journal = _ProviderReceiptJournal()
        self.rows = gtk.ComboBoxText()
        self.status = gtk.Label(label="Preuves fournisseurs de l’identité active", xalign=0, wrap=True)
        self.reload = gtk.Button(label="Actualiser les observations fournisseurs")
        self.consent = gtk.CheckButton(label="J’autorise l’archivage chiffré de cette observation.")
        self.save = gtk.Button(label="Archiver la preuve sélectionnée")
        self.export = gtk.Button(label="Exporter la preuve archivée…")
        self.recipe = None
        if all(callable(getattr(broker, name, None)) for name in (
                "provider_health_recipe_options", "run_provider_health_recipe")):
            self.recipe = ProviderRecipeControls(container, broker=broker, tasks=tasks,
                current=current, gtk=gtk, glib=glib, after=self.refresh,
                restore=getattr(vault, "restore_provider_health_history", None),
                receipt_journal=self.receipt_journal)
        self.summary = gtk.Label(label="", xalign=0, wrap=True)
        if self.recipe is not None:
            container.append(self.summary)
            self.recipe.on_selection = self._recipe_changed
        container.append(gtk.Label(label="2. Archiver une observation (choisir « loans » pour les prêts)",
                                   xalign=0, wrap=True))
        for widget in (self.status, self.reload, self.rows, self.consent, self.save, self.export):
            container.append(widget)
        self.exporter = HTTPTraceExport(
            self.export, broker=broker, tasks=tasks, host=host, current=current, folder=folder,
            gtk=gtk, gio=gio, glib=glib, vault=vault, archive_source=self._export_source,
            archive_current=self._valid)
        self.bundle_exporter = None
        if callable(getattr(vault, "export_provider_health_bundle", None)):
            self.bundle_button = gtk.Button(label="Exporter le dossier LLM du compte sélectionné…")
            container.append(self.bundle_button)
            self.bundle_exporter = HTTPTraceExport(
                self.bundle_button, broker=broker, tasks=tasks, host=host, current=current,
                folder=folder, gtk=gtk, gio=gio, glib=glib, vault=vault,
                archive_source=self._bundle_source, archive_current=self._bundle_valid, bundle=True)
        self.replay_button = None
        self.replay_consent = None
        if callable(getattr(vault, "replay_provider_health", None)):
            self.replay_consent = gtk.CheckButton(
                label="J’autorise le rejeu local de cette preuve privée, sans requête fournisseur.")
            self.replay_button = gtk.Button(label="Rejouer et comparer la preuve archivée")
            container.append(gtk.Label(label="3. Rejouer la preuve archivée, sans réseau",
                                       xalign=0, wrap=True))
            container.append(gtk.Label(
                label="Pilote qualifié pour les prêts (loans). Les autres capacités peuvent être archivées, mais leur rejeu n’est pas garanti.",
                xalign=0, wrap=True))
            container.append(self.replay_consent)
            container.append(self.replay_button)
            self.replay_consent.connect("toggled", lambda *_: self._controls())
            self.replay_button.connect("clicked", self._replay)
        self.rows.connect("changed", self._changed)
        self.consent.connect("toggled", lambda *_: self._controls())
        self.reload.connect("clicked", lambda *_: self.refresh())
        self.save.connect("clicked", self._archive)
        self.refresh()

    def _selected(self):
        if self.closed or not self.current() or self.handle is not None:
            return None
        token = self.tokens.get(self.rows.get_active_id())
        if self.recipe is not None and token is not None and not _token_matches_option(
                token, self.recipe._selected()):
            return None
        return token

    def _recipe_changed(self):
        if self.closed or not self.current():
            return
        self.replay_receipts.clear()
        self.consent.set_active(False)
        if self.replay_consent is not None:
            self.replay_consent.set_active(False)
        self._invalidate_exports()
        self._refresh_summary()
        self.refresh()

    def _refresh_summary(self):
        if not hasattr(self, "summary") or self.recipe is None or self.closed or not self.current():
            return
        option = self.recipe._selected()
        tokens = tuple(token for token in self.tokens.values()
                       if _token_matches_option(token, option) and self._valid(token))
        self.replay_receipts = {token: outcome for token, outcome in self.replay_receipts.items()
                                if token in tokens}
        self.summary.set_label(_recipe_summary(option, self.recipe.last_result, tokens,
                                               self.replay_receipts))

    def _valid(self, token):
        if self.closed or not self.current() or token is None:
            return False
        try:
            return self.broker.provider_health_selection_current(
                token.scope, token.capability, token.evidence_ref,
                token.capture_id, token.generation) is True
        except Exception:
            return False

    def _export_source(self):
        token = self._selected()
        return token if token is not None and token.capture_id and self._valid(token) else None

    def _bundle_source(self):
        token = self._selected()
        if token is None:
            return None
        rows = tuple((item.capability, item.evidence_ref, item.capture_id, item.generation)
                     for item in self.tokens.values()
                     if item.scope == token.scope and item.capture_id
                     and item.generation == token.generation)
        if not 1 <= len(rows) <= 25 or len({row[2] for row in rows}) != len(rows):
            return None
        bundle = ScopedHealthBundle(token.scope, rows)
        return bundle if self._bundle_valid(bundle) else None

    def _bundle_valid(self, bundle):
        if self.closed or not self.current():
            return False
        return all(self._valid(ScopedHTTPArchive(capture, bundle.scope, capability, evidence, generation))
                   for capability, evidence, capture, generation in bundle.selections)

    def _invalidate_exports(self):
        self.exporter.invalidate()
        if self.bundle_exporter is not None:
            self.bundle_exporter.invalidate()
        self.clear_replay_analysis()

    def install_replay_analysis(self, container, gtk, *, prepare, revoke):
        if self.replay_button is None:
            return
        self.on_analysis_revoked = revoke
        self.analysis_button = gtk.Button(label="Prévisualiser l’analyse IA du résultat de rejeu")
        self.analysis_button.set_sensitive(False)
        container.insert_child_after(self.analysis_button, self.replay_button)

        def clicked(_button):
            receipt = self.analysis_receipt
            token = self._selected()
            if receipt is None or token != receipt[0]:
                return

            def current():
                return self.analysis_receipt is receipt and self._valid(token)

            if current():
                prepare(receipt[1], current)

        self.analysis_button.connect("clicked", clicked)

    def clear_replay_analysis(self):
        self.analysis_receipt = None
        if self.analysis_button is not None:
            self.analysis_button.set_sensitive(False)
            self.on_analysis_revoked()

    def _controls(self):
        token = self._selected()
        idle = not self.closed and self.current() and self.handle is None
        try:
            trace = self.broker.http_trace_status().get("active") is True
        except Exception:
            trace = False
        allowed = idle and token is not None and not token.capture_id and trace and self._valid(token)
        self.reload.set_sensitive(idle)
        self.rows.set_sensitive(idle)
        self.consent.set_sensitive(allowed)
        self.save.set_sensitive(allowed and self.consent.get_active())
        if self.replay_button is not None:
            can_replay = idle and token is not None and bool(token.capture_id) and self._valid(token)
            self.replay_consent.set_sensitive(can_replay)
            self.replay_button.set_sensitive(can_replay and self.replay_consent.get_active())
        self.exporter.refresh()
        if self.bundle_exporter is not None:
            self.bundle_exporter.refresh()

    def _changed(self, *_):
        self._invalidate_exports()
        self.consent.set_active(False)
        if self.replay_consent is not None:
            self.replay_consent.set_active(False)
        self._controls()

    def refresh(self, *, selection=None):
        from cifereca.plugin_api.capture_vault import CaptureScope
        if self.closed or not self.current() or self.handle is not None:
            return
        previous = selection if selection is not None else self._selected()
        self._invalidate_exports()
        self.consent.set_active(False)
        if self.replay_consent is not None:
            self.replay_consent.set_active(False)
        self.tokens.clear()
        self.rows.remove_all()
        try:
            observations = self.broker.provider_health_active_observations()
            for row in observations:
                if not row["evidence_ref"] or not row["generation"]:
                    continue
                scope = CaptureScope(row["provider_id"], row["instance_id"],
                                     row["account_id"], row["identity_id"])
                token = ScopedHTTPArchive(row["capture_id"], scope, row["capability"],
                                          row["evidence_ref"], row["generation"])
                if not self._valid(token) or (self.recipe is not None and
                        not _token_matches_option(token, self.recipe._selected())):
                    continue
                key = str(len(self.tokens))
                self.tokens[key] = token
                # Exact account/instance must be distinguishable before consent.
                self.rows.append(key, f'{row["provider_id"]} · {row["instance_id"]} · '
                                      f'{row["account_id"]} · {row["capability"]} · '
                                      f'{row["observed_at"]} · {row["outcome"]} · '
                                      + ("archivée" if token.capture_id else "non archivée"))
            matches = [key for key, token in self.tokens.items() if token == previous]
            if len(matches) == 1:
                self.rows.set_active_id(matches[0])
            elif self.recipe is not None and previous is None:
                loans = [key for key, token in self.tokens.items() if token.capability == "loans"]
                if len(loans) == 1:
                    self.rows.set_active_id(loans[0])
            self.status.set_label(
                f"{len(self.tokens)} observations privées sélectionnables ; "
                f"{sum(bool(token.capture_id) for token in self.tokens.values())} référence(s) d’archive. "
                "La référence ne garantit ni la présence du contenu ni un rejeu possible."
                if self.tokens else "Aucune observation privée sélectionnable ; "
                "couverture non exhaustive. Choisir un compte et lancer sa recette avec Trace.")

        except Exception:
            self.tokens.clear()
            self.rows.remove_all()
            self.status.set_label("Observations fournisseurs indisponibles.")
        self._controls()
        self._refresh_summary()

    def _archive(self, *_):
        token = self._selected()
        if (token is None or token.capture_id or not self.consent.get_active()
                or not self._valid(token)):
            return
        emit = _receipt_for(self, "archive", token.scope, token.generation, token)
        self.consent.set_active(False)
        self._invalidate_exports()
        def execute(control):
            if control.cancelled() or not self._valid(token):
                raise RuntimeError("cancelled")
            return self.vault.archive_provider_trace(
                token.scope, token.capability, token.evidence_ref,
                consented=True, generation=token.generation)
        try:
            self.handle = self.tasks.submit(execute, label="Archivage de preuve fournisseur",
                                            kind="diagnostics")
        except Exception:
            emit("terminal", "submit_failed")
            self.status.set_label("Archivage indisponible.")
            return
        emit("start", "submitted")
        self._controls()
        self.status.set_label("Archivage local chiffré en cours…")
        def completed(handle):
            capture_id = None
            try:
                result = handle.result()
                if type(result) is str and result:
                    capture_id = result
                message = "Archivage non confirmé."
                emit("terminal", "committed" if capture_id else "unconfirmed",
                     archive_id=capture_id)
            except Exception as exc:
                emit("terminal", "refused", error=_receipt_error(exc))
                message = _archive_refusal_message(exc)
            def deliver():
                if self.closed or not self.current() or self.handle is not handle:
                    emit("delivery", "changed")
                    return False
                self.handle = None
                if capture_id is None:
                    self.refresh(selection=token)
                    emit("delivery", "current" if self._selected() == token and self._valid(token)
                         else "changed")
                    self.status.set_label(message)
                else:
                    archived = ScopedHTTPArchive(capture_id, token.scope, token.capability,
                                                 token.evidence_ref, token.generation)
                    self.refresh(selection=archived)
                    if self._selected() == archived and self._valid(archived):
                        emit("delivery", "selected", archive_id=capture_id)
                        self.status.set_label("Preuve archivée et sélectionnée. Autoriser le rejeu local pour la comparer.")
                    else:
                        emit("delivery", "not_selected", archive_id=capture_id)
                        self.status.set_label("Archivage terminé ; preuve non sélectionnable dans le contexte actuel.")
                return False
            self.glib.idle_add(deliver)
        self.handle.add_done_callback(completed)

    def _replay(self, *_):
        token = self._selected()
        if (token is None or not token.capture_id or self.replay_consent is None
                or not self.replay_consent.get_active() or not self._valid(token)):
            return
        emit = _receipt_for(self, "replay", token.scope, token.generation, token)
        self.replay_consent.set_active(False)
        self._invalidate_exports()

        def execute(control):
            if control.cancelled() or not self._valid(token):
                return None
            result = self.vault.replay_provider_health(
                token.scope, token.capability, token.evidence_ref,
                token.capture_id, token.generation, confirmed=True)
            return None if control.cancelled() else result

        try:
            self.handle = self.tasks.submit(execute, label="Rejeu local de preuve fournisseur",
                                            kind="diagnostics")
        except Exception:
            emit("terminal", "submit_failed")
            self.status.set_label("Rejeu indisponible.")
            return
        emit("start", "submitted")
        self._controls()
        self.status.set_label("Rejeu local en cours, sans requête fournisseur…")

        def completed(handle):
            outcome = "unknown"
            receipt = None
            try:
                result = handle.result()
                if result is None:
                    raise RuntimeError("cancelled")
                reported = result.get("outcome")
                outcome = reported if type(reported) is str and reported in _REPLAY_OUTCOMES else "unknown"
                message = {
                    "equal": "Rejeu conforme à la référence métier initiale.",
                    "different": "Écart métier au rejeu ; cause non établie.",
                    "inventory_equal": "Inventaire descriptif conforme (identifiants, titres, supports) ; enrichissement non comparé.",
                    "inventory_different": "Écart d’inventaire descriptif ; cause non établie, enrichissement non comparé.",
                }.get(outcome, "Rejeu non qualifiable : preuve ou parseur insuffisant.")
                count = result.get("rows")
                if outcome == "unknown" or type(count) is not int or not 0 <= count <= 10000:
                    count = None
                if count is not None:
                    message += f" {count} ligne(s) comparée(s)."
                reason = _replay_reason(result) if outcome == "unknown" else None
                if reason is not None:
                    message = "Rejeu non qualifiable : " + _REPLAY_REASONS[reason] + "."
                emit("terminal", outcome, error=reason,
                     count=count)
                if token.capability in _RECIPE_LABELS and type(reported) is str and reported == outcome:
                    receipt = (token, (token.capability, outcome, reason, count))
            except Exception as exc:
                outcome = "unknown"
                emit("terminal", "refused", error=_receipt_error(exc))
                message = "Rejeu refusé ou annulé."

            def deliver():
                if self.closed or not self.current() or self.handle is not handle:
                    emit("delivery", "changed")
                    return False
                self.handle = None
                valid = self._valid(token) and self._selected() == token
                if hasattr(self, "replay_receipts"):
                    if valid:
                        self.replay_receipts[token] = outcome
                        if self.analysis_button is not None and receipt is not None:
                            self.analysis_receipt = receipt
                            self.analysis_button.set_sensitive(True)
                    else:
                        self.refresh()
                self._controls()
                self._refresh_summary()
                emit("delivery", "current" if valid else "changed")
                self.status.set_label(message if valid else "Contexte de rejeu modifié.")
                return False
            self.glib.idle_add(deliver)
        self.handle.add_done_callback(completed)

    def close(self):
        self.closed = True
        self.clear_replay_analysis()
        self.exporter.close()
        if self.bundle_exporter is not None:
            self.bundle_exporter.close()
        if self.recipe is not None:
            self.recipe.close()
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None
        self.tokens.clear()
        self.replay_receipts.clear()
        self.rows.remove_all()


class ProviderRecipeControls:
    """Explicit, single-account recipe; never starts work on refresh."""
    def __init__(self, container, *, broker, tasks, current, gtk, glib, after, restore=None,
                 receipt_journal=None):
        self.receipt_journal = receipt_journal or _ProviderReceiptJournal()
        self.broker, self.tasks, self.current = broker, tasks, current
        self.glib, self.after = glib, after
        self.restore = restore if callable(restore) else None
        self.closed = False
        self.handle = None
        self.options = {}
        self.last_result = None
        self.on_selection = None
        self._refreshing = False
        self.rows = gtk.ComboBoxText()
        self.reload = gtk.Button(label="Actualiser les comptes de recette")
        self.consent = gtk.CheckButton(label="J’autorise les lectures de recette, dont la recherche « livre » (Trace actif).")
        self.run = gtk.Button(label="Lancer la recette manuelle du compte")
        self.status = gtk.Label(label="Recette en lecture seule ; aucun emprunt, achat ou téléchargement.",
                                xalign=0, wrap=True)
        container.append(gtk.Label(label="1. Choisir un compte et lancer la recette en lecture seule",
                                   xalign=0, wrap=True))
        for widget in (self.status, self.reload, self.rows, self.consent, self.run):
            container.append(widget)
        self.restore_button = None
        self.restore_consent = None
        if self.restore is not None:
            self.restore_consent = gtk.CheckButton(
                label="J’autorise la relecture locale des archives chiffrées de ce compte.")
            self.restore_button = gtk.Button(label="Restaurer les preuves historiques")
            container.append(gtk.Label(
                label="Option distincte : restauration d’archives existantes, sans nouvelle recette ni vérification actuelle.",
                xalign=0, wrap=True))
            container.append(self.restore_consent)
            container.append(self.restore_button)
            self.restore_consent.connect("toggled", lambda *_: self._controls())
            self.restore_button.connect("clicked", lambda *_: self._run(restore=True))
        self.rows.connect("changed", self._changed)
        self.consent.connect("toggled", lambda *_: self._controls())
        self.reload.connect("clicked", lambda *_: self.refresh())
        self.run.connect("clicked", self._run)
        self.refresh()

    def _selected(self):
        return self.options.get(self.rows.get_active_id())

    def _controls(self):
        idle = not self.closed and self.current() and self.handle is None
        selected = self._selected()
        allowed = idle and selected is not None and selected["enabled"] is True
        self.rows.set_sensitive(idle)
        self.reload.set_sensitive(idle)
        self.consent.set_sensitive(allowed)
        self.run.set_sensitive(allowed and self.consent.get_active())
        if self.restore_button is not None:
            historical = idle and selected is not None
            self.restore_consent.set_sensitive(historical)
            self.restore_button.set_sensitive(historical and self.restore_consent.get_active())

    def _changed(self, *_):
        self.consent.set_active(False)
        if self.restore_consent is not None:
            self.restore_consent.set_active(False)
        self._controls()
        if not self._refreshing:
            self.last_result = None
            if self.on_selection is not None:
                self.on_selection()

    def refresh(self):
        if self.closed or not self.current() or self.handle is not None:
            return
        previous = self._selected()
        self._refreshing = True
        self.consent.set_active(False)
        if self.restore_consent is not None:
            self.restore_consent.set_active(False)
        self.options.clear()
        self.rows.remove_all()
        try:
            for row in self.broker.provider_health_recipe_options():
                scope = row["scope"]
                key = str(len(self.options))
                self.options[key] = row
                self.rows.append(key, f"{scope.provider_id} · {scope.instance_id} · {scope.account_id}"
                                 + ("" if row["enabled"] else " · désactivé"))
            matches = [key for key, row in self.options.items() if row == previous]
            if len(matches) == 1:
                self.rows.set_active_id(matches[0])
            elif previous is None and len(self.options) == 1:
                self.rows.set_active_id(next(iter(self.options)))
            self.status.set_label(
                f"{len(self.options)} compte(s) disponible(s). Choisir un compte, puis autoriser la recette."
                if self.options else "Aucun compte de recette disponible. Vérifier la surveillance des fournisseurs, l’identité et les comptes connectés.")
        except Exception:
            self.options.clear()
            self.rows.remove_all()
            self.status.set_label("Impossible de charger les comptes de recette.")
        finally:
            self._refreshing = False
        self._controls()
        if self._selected() != previous:
            self.last_result = None
            if getattr(self, "on_selection", None) is not None:
                self.on_selection()

    def _run(self, *_, restore=False):
        option = self._selected()
        if self.closed or not self.current() or self.handle is not None or option is None:
            return
        if restore:
            if self.restore is None or not self.restore_consent.get_active():
                return
        elif option["enabled"] is not True or not self.consent.get_active():
            return
        scope, generation = option["scope"], option["generation"]
        emit = _receipt_for(self, "restore" if restore else "recipe", scope, generation)
        self.last_result = None
        self.consent.set_active(False)
        if self.restore_consent is not None:
            self.restore_consent.set_active(False)

        def execute(control):
            if control.cancelled() or self.closed or not self.current():
                return ()
            if restore:
                return self.restore(scope, generation, confirmed=True)
            return self.broker.run_provider_health_recipe(
                scope, generation, confirmed=True, control=control)
        try:
            self.handle = self.tasks.submit(execute,
                label="Restauration historique locale" if restore else "Recette fournisseur en lecture seule",
                kind="diagnostics")
        except Exception:
            emit("terminal", "submit_failed")
            self.status.set_label("Recette indisponible.")
            return
        emit("start", "submitted")
        self._controls()
        self.status.set_label("Restauration locale en cours…" if restore else "Recette en cours…")
        if self.on_selection is not None:
            self.on_selection()

        def completed(handle):
            receipt = None
            try:
                rows = handle.result()
                if restore:
                    message = (f"{rows} preuve(s) historique(s) restaurée(s) ; état actuel non vérifié."
                               if type(rows) is int else "Restauration annulée.")
                else:
                    receipt = (scope, generation, {
                        row["capability"]: row["outcome"] for row in rows
                        if row["capability"] in _RECIPE_LABELS and type(row["outcome"]) is str
                    }) if rows else None
                    message = ("Recette terminée. Consulter le bilan par capacité puis choisir une preuve.\n"
                               + "\n".join(f'{_RECIPE_LABELS.get(row["capability"], row["capability"])} : '
                                           f'{_RECIPE_OUTCOMES.get(row["outcome"], row["outcome"])} ({row["reason"]})'
                                           for row in rows)) if rows else "Recette annulée."
                if restore:
                    emit("terminal", "restored" if type(rows) is int else "unconfirmed",
                         count=rows if type(rows) is int else None)
                else:
                    if receipt is not None:
                        for capability, outcome in receipt[2].items():
                            emit("capability", outcome if outcome in _RECIPE_OUTCOMES else "unknown",
                                 capability=capability)
                    emit("terminal", "completed" if receipt is not None else "empty")
            except Exception as exc:
                receipt = None
                emit("terminal", "refused", error=_receipt_error(exc))
                message = "Recette indisponible."
            def deliver():
                if self.closed or not self.current() or self.handle is not handle:
                    emit("delivery", "changed")
                    return False
                self.handle = None
                try:
                    valid = any(row["scope"] == scope and row["generation"] == generation
                                for row in self.broker.provider_health_recipe_options())
                except Exception:
                    valid = False
                self.refresh()
                option_now = self._selected()
                same = (valid and option_now is not None and option_now["scope"] == scope
                        and option_now["generation"] == generation)
                self.last_result = receipt if same else None
                emit("delivery", "current" if same else "changed")
                self.status.set_label(message if same else "Contexte de recette modifié.")
                self.after()
                return False
            self.glib.idle_add(deliver)
        self.handle.add_done_callback(completed)

    def close(self):
        self.closed = True
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None
        self.options.clear()
        self.rows.remove_all()
