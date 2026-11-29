"""Explicit provider-health opt-in in the existing Diagnostics settings."""
from ..core.provider_health_settings import (
    change_provider_health_setting, provider_health_state,
)
from ..task_queue import TaskPriority


def build_provider_health_settings(window, *, section, page_lifetime, Gtk, Adw):
    group = Adw.PreferencesGroup()
    group.set_title("Santé des fournisseurs")
    section.append(group)
    row = Adw.ActionRow()
    row.set_title("Surveillance des fournisseurs")
    row.set_subtitle(
        "Collecte locale et passive des lectures normales, toutes identités. "
        "Aucune requête supplémentaire. Trace requis pour les captures HTTP ; "
        "archivage et export restent volontaires."
    )
    switch = Gtk.Switch()
    switch.set_name("provider-health-enabled")
    switch.set_valign(Gtk.Align.CENTER)
    row.add_suffix(switch)
    row.set_activatable_widget(switch)
    group.add(row)
    status = Gtk.Label(xalign=0)
    status.set_wrap(True)
    group.add(status)
    shown = [None]
    pending = [None]
    rendering = [False]

    def alive():
        return page_lifetime.alive and not getattr(window, "_closed", False)

    def refresh(*_args):
        if not alive() or pending[0] is not None:
            return
        current = provider_health_state(window.service)
        shown[0] = current
        rendering[0] = True
        try:
            switch.set_active(current is not None and (current[2] or current[3]))
            switch.set_sensitive(current is not None)
        finally:
            rendering[0] = False
        if current is None:
            status.set_label("Surveillance indisponible.")
        elif current[2] != current[3]:
            status.set_label("Collecte arrêtée, désactivation non enregistrée : désactiver à nouveau avant redémarrage.")
        elif current[2]:
            status.set_label("Surveillance active. Consulter Plugins puis Diagnostics.")
        else:
            status.set_label("Surveillance désactivée.")

    def changed(*_args):
        if rendering[0] or not alive() or pending[0] is not None:
            return
        before = shown[0]
        if before is None or before != provider_health_state(window.service):
            refresh()
            return
        desired = switch.get_active()
        service = window.service
        token = object()
        pending[0] = token
        switch.set_sensitive(False)
        status.set_label("Modification du réglage…")

        def work():
            return change_provider_health_setting(
                service, expected=before, enabled=desired,
            )

        def finish():
            if pending[0] is not token:
                return False
            pending[0] = None
            if not alive():
                return False
            refresh()
            return True

        def failed(_error):
            if finish():
                window.show_error(
                    "Réglage Santé non confirmé. Vérifier l’état affiché ; "
                    "si la désactivation n’a pas été enregistrée, réessayer avant redémarrage."
                )

        try:
            window.runner.submit(
                "Réglage de la surveillance des fournisseurs…", work,
                lambda _result: finish(), failed,
                priority=TaskPriority.USER_ACTION, kind="settings",
            )
        except Exception as error:
            failed(error)

    switch.connect("notify::active", changed)
    group.connect("map", refresh)
    refresh()
    return switch
