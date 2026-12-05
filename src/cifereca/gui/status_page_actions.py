"""Trusted confirmation and navigation feedback for the Status page."""
from __future__ import annotations

from ..plugin_api.page_lifecycle import PageViewContext
from ..plugin_api.status import StatusRecipeOption


def set_indicator(window, active):
    row = getattr(window, "nav_rows", {}).get("status")
    indicator = getattr(row, "_status_indicator", None)
    if indicator is not None:
        indicator.set_visible(active)


def dismiss_recipe(window):
    dialog = getattr(window, "_status_recipe_dialog", None)
    if dialog is not None:
        dialog.close()


def confirm_recipe(host, option, view, completed):
    """The Core owns confirmation and revalidates the exact view at response."""
    from gi.repository import Adw, GLib

    window = host.window
    dispatcher = getattr(window, "_page_lifecycle_dispatcher", None)
    manager = window.plugin_manager
    if (dispatcher is None or manager is None or type(option) is not StatusRecipeOption
            or type(view) is not PageViewContext):
        return False

    def current():
        mounted = dispatcher.current_view("status")
        return (host._status_page and host._window_alive() and window.plugin_manager is manager
                and mounted is not None and mounted.generation == view.generation
                and mounted.identity_id == view.identity_id == option.scope.identity_id
                and view.route == "status" and view.is_current())

    if not current() or getattr(window, "_status_recipe_dialog", None) is not None:
        return False
    status = manager.broker("status")
    if status is None:
        return False
    scope = option.scope
    # GTK heading/body are literal text. A scope is presented before consent.
    dialog = Adw.MessageDialog(
        transient_for=window, modal=True, destroy_with_parent=True,
        heading="Vérifier cette connexion ?",
        body=f"{scope.provider_id} · {scope.instance_id} · {scope.account_id or 'Compte principal'}\n\n"
             "Cette recette effectue des lectures fournisseur. La santé fournisseur "
             "et le niveau Trace doivent déjà être actifs.",
    )
    dialog.add_response("cancel", "Annuler")
    dialog.add_response("run", "Vérifier")
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    window._status_recipe_dialog = dialog

    def on_response(_dialog, response):
        if getattr(window, "_status_recipe_dialog", None) is not dialog:
            return
        window._status_recipe_dialog = None
        if not current():
            return
        if response != "run":
            completed("cancelled")
            return
        try:
            handle = status.request_recipe(option, confirmed=True, current=current)
        except Exception:
            handle = None
        if handle is None:
            completed("unavailable")
            return

        def done(task):
            try:
                result = task.result()
                outcome = "complete" if result else "unavailable"
            except Exception:
                outcome = "unavailable"

            def deliver():
                if current():
                    completed(outcome)
                return False

            GLib.idle_add(deliver)

        handle.add_done_callback(done)

    dialog.connect("response", on_response)
    dialog.present()
    return True
