"""Optional GTK view of the public, descriptive Core Status projection."""
from collections import Counter

from cifereca.plugin_api import STATUS_CONTRACT, StatusSnapshot, UiPageContribution
from cifereca.plugin_api.page_lifecycle import PageLifecycleV1

_CAPABILITIES = {
    "core": "Application", "storage": "Stockage local", "diagnostics": "Journalisation",
    "runtime": "Runtime", "sync": "Synchronisation à l’ouverture", "reader": "Liseuses",
    "performance": "Performances", "search": "Recherche fournisseur",
    "personal_library": "Bibliothèque fournisseur", "loans": "Prêts",
    "detail": "Détails", "rights": "Observations de droits",
    "pagination": "Pagination", "availability": "Disponibilité",
}
_OUTCOMES = {
    "running": "En cours d’exécution", "file_present": "Fichier de base présent",
    "configured": "Configuré", "reported_operational": "Signalé opérationnel",
    "reported_unavailable": "Signalé indisponible", "success": "Réussite observée",
    "attested_empty": "Résultat vide attesté", "partial": "Résultat partiel",
    "failed": "Échec observé", "error": "Erreur observée", "cancelled": "Annulé",
    "disabled": "Désactivé", "observation_disabled": "Observation désactivée",
    "network": "Incident réseau observé", "auth": "Incident d’authentification observé",
    "rate_limit": "Limitation observée", "suspected_change": "Changement suspecté",
    "internal": "Incident interne observé",
}
_FRESHNESS = {"fresh": "Récent", "stale": "Ancien", "unverified": "Non vérifié"}
_COVERAGE = {"local": "Locale", "scope": "Portée observée", "unverified": "Non attestée"}


def _outcome(value):
    return _OUTCOMES.get(value, "Non vérifié")


def _scope(scope):
    if scope is None:
        return "Core"
    if not scope.identity_id:
        return f"{scope.provider_id} · Source publique"
    return f"{scope.provider_id} · {scope.instance_id} · {scope.account_id or 'Compte principal'}"


def _date(value):
    return value.astimezone().strftime("%d/%m/%Y %H:%M %Z") if value is not None else "Date non attestée"


class _StatusPage:
    def __init__(self, host, broker, tasks):
        from gi.repository import Adw, GLib, Gtk

        self.Adw, self.GLib, self.Gtk = Adw, GLib, Gtk
        self.host, self.broker, self.tasks = host, broker, tasks
        self.view = self.pending = self.load_token = None

        self.root = Gtk.ScrolledWindow()
        self.root.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        for side in ("top", "bottom", "start", "end"):
            getattr(column, f"set_margin_{side}")(16)
        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=520)
        clamp.set_child(column)
        self.root.set_child(clamp)

        actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, row_spacing=6, column_spacing=6)
        actions.set_min_children_per_line(1)
        self.check = self._button("Vérifier localement", self._check_local)
        actions.append(self.check)
        self.dossier = None
        if (callable(getattr(host, "open_agent_dossier", None))
                and callable(getattr(host, "dismiss_agent_dossier", None))):
            self.dossier = self._button("Dossier agents", self._export_dossier)
            self.dossier.set_sensitive(False)
            actions.append(self.dossier)
        self.links = []
        for label, route in (("Diagnostics", "diagnostics"), ("Plugins", "plugins"), ("Accueil", "dashboard")):
            button = self._button(label, lambda route=route: self._navigate(route))
            actions.append(button)
            self.links.append((button, route))

        column.append(actions)
        self.message = Gtk.Label(xalign=0, wrap=True)
        self.message.set_visible(False)
        column.append(self.message)
        self.groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        column.append(self.groups)
        self.check.set_sensitive(False)
        self.root.cifereca_page_lifecycle_v1 = PageLifecycleV1(
            self._invalidate, self._show, self._dispose, account_scoped=True,
        )

    def _active(self, view):
        return view is not None and self.view is view and view.is_current()

    def _button(self, label, action):
        button = self.Gtk.Button(label=label)
        button.connect("clicked", lambda *_: action())
        return button

    def _cancel_load(self):
        old = self.pending
        self.load_token = self.pending = None
        if old is not None:
            old.cancel()

    def _clear(self):
        child = self.groups.get_first_child()
        while child is not None:
            self.groups.remove(child)
            child = self.groups.get_first_child()

    def _dispose(self):
        if self.dossier is not None:
            if self.view is not None:
                self.host.dismiss_agent_dossier(self.view)
            self.dossier.set_sensitive(False)
        self.view = None
        self._cancel_load()
        self._clear()
        self.check.set_sensitive(False)
        self._set_message("")

    def _invalidate(self, _view):
        self._dispose()

    def _show(self, view):
        if self.dossier is not None and self.view is not None and self.view is not view:
            self.host.dismiss_agent_dossier(self.view)
        self.view = view
        if self.dossier is not None:
            self.dossier.set_sensitive(self._active(view))
        for button, route in self.links:
            button.set_visible(self._has_route(route))
        self._load(view)

    def _set_message(self, message):
        self.message.set_text(message)
        self.message.set_visible(bool(message))

    def _has_route(self, route):
        available = getattr(self.host, "has_route", None)
        return callable(available) and available(route)

    def _navigate(self, route):
        if self._active(self.view) and self._has_route(route):
            self.host.navigate(route)

    def _export_dossier(self):
        if self.dossier is not None and self._active(self.view):
            self.host.open_agent_dossier(self.view)

    def _check_local(self):
        if self._active(self.view):
            self._load(self.view, check=True)

    def _load(self, view, *, check=False):
        self._cancel_load()
        self._clear()
        if not view.identity_id:
            self.check.set_sensitive(False)
            self._set_message("Aucun profil sélectionné.")
            return
        self.check.set_sensitive(False)
        self._set_message("Lecture de l’état…")
        token = self.load_token = object()

        def read(control):
            if control.cancelled():
                return None, ()
            reader = self.broker.check_local if check else self.broker.snapshot
            snapshot = reader(view.identity_id)
            return snapshot, self.broker.recipe_options() if snapshot is not None else ()

        def completed(handle):
            try:
                data = handle.result()
            except Exception:
                data = None, ()

            def deliver():
                if self.load_token is token and self._active(view):
                    self.pending = self.load_token = None
                    self._render(view, *data)
                return False

            self.GLib.idle_add(deliver)

        try:
            self.pending = self.tasks.submit(read, label="Lecture de l’état local", kind="plugin")
            self.pending.add_done_callback(completed)
        except Exception:
            self.pending = self.load_token = None
            self._render(view, None, ())

    def _render(self, view, snapshot, options):
        self.check.set_sensitive(True)
        if (type(snapshot) is not StatusSnapshot or snapshot.schema != STATUS_CONTRACT
                or snapshot.identity_id != view.identity_id):
            self._set_message("État non vérifié pour ce profil.")
            return
        self._set_message("Certaines observations sont indisponibles." if snapshot.truncated else "")
        confirm = getattr(self.host, "confirm_status_recipe", None)
        recipes = ({option.scope: option for option in options if option.scope.identity_id == view.identity_id}
                   if callable(confirm) else {})
        by_capability = {}
        for item in snapshot.capabilities:
            by_capability.setdefault(item.capability, []).append(item)
        overview = self.Adw.PreferencesGroup()
        for capability, items in by_capability.items():
            group = self.Adw.ExpanderRow(use_markup=False)
            group.set_title(_CAPABILITIES.get(capability, capability))
            states = Counter(_outcome(item.outcome) for item in items)
            group.set_subtitle(" · ".join(f"{n} {state.lower()}" if len(items) > 1 else state
                                          for state, n in states.items()))
            for item in items:
                option = recipes.pop(item.scope, None)
                group.add_row(self._detail(view, item, option))
            overview.add(group)
        self.groups.append(overview)
        if snapshot.transitions:
            history = self.Adw.PreferencesGroup(title="Transitions récentes")
            for transition in reversed(snapshot.transitions):
                row = self.Adw.ActionRow(use_markup=False)
                row.set_title(_CAPABILITIES.get(transition.capability, transition.capability))
                outcome = _outcome(transition.outcome)
                if transition.previous is not None:
                    outcome = f"{_outcome(transition.previous)} → {outcome}"
                row.set_subtitle(f"{_scope(transition.scope)} · {outcome} · {_date(transition.observed_at)}")
                history.add(row)
            self.groups.append(history)

    def _detail(self, view, item, option):
        row = self.Adw.ActionRow(use_markup=False)
        row.set_title(_scope(item.scope))
        row.set_subtitle(f"{_outcome(item.outcome)} · {_FRESHNESS.get(item.freshness, 'Non vérifié')}\n"
                         f"{_date(item.observed_at)} · Couverture {_COVERAGE.get(item.coverage, 'Non attestée').lower()}")
        if option is not None:
            action = self.Gtk.Button(icon_name="system-run-symbolic")
            action.set_tooltip_text("Vérifier ce compte")
            action.update_property([self.Gtk.AccessibleProperty.LABEL], ["Vérifier ce compte"])
            action.set_valign(self.Gtk.Align.CENTER)
            action.connect("clicked", lambda *_: self._verify(view, option, action))
            row.add_suffix(action)
        if item.scope is not None:
            route = "settings" if item.outcome == "auth" else "diagnostics"
            if self._has_route(route):
                caption = "Ouvrir Paramètres" if route == "settings" else "Ouvrir Diagnostics"
                link = self.Gtk.Button(icon_name="go-next-symbolic")
                link.set_tooltip_text(caption)
                link.update_property([self.Gtk.AccessibleProperty.LABEL], [caption])
                link.set_valign(self.Gtk.Align.CENTER)
                link.connect("clicked", lambda *_: self._navigate(route) if self._active(view) else None)
                row.add_suffix(link)
        return row

    def _verify(self, view, option, button):
        if not self._active(view):
            return

        def done(outcome):
            if not self._active(view):
                return
            button.set_sensitive(True)
            if outcome == "complete":
                self.host.toast("Vérification terminée. Consultez les observations du compte.")
                self._load(view)
            elif outcome == "unavailable":
                self.host.toast("Vérification indisponible pour ce compte.")

        if self.host.confirm_status_recipe(option, view, done):
            button.set_sensitive(False)


class StatusPagePlugin:
    def activate(self, context):
        self.broker = context.broker("status")
        self.tasks = context.broker("tasks")
        if self.broker is None or self.tasks is None:
            raise RuntimeError("Broker Status ou tâches indisponible.")
        return self

    def pages(self):
        return [UiPageContribution(
            route="status", title="Status", order=90, group="configuration",
            icon_name="dialog-information-symbolic", factory=self._build,
        )]

    def _build(self, host):
        return _StatusPage(host, self.broker, self.tasks).root


PLUGIN = StatusPagePlugin
