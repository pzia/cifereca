"""One explicit local wish. GTK never transforms, writes bytes or selects a fallback."""
from __future__ import annotations

from ..core.reader_transfer_preparation import prepare_transfer
from ..plugin_api import TRANSFER_PREPARATION


def offer_transfer(window, *, binding, placement_id, current, original):
    profile = (binding.get("metadata") or {}).get("reader_transfer_profile")
    service = window.service
    manager = getattr(service, "_plugin_manager", None)
    if not profile or manager is None or not any(
        TRANSFER_PREPARATION in row.capabilities
        for row in manager.services("document.transformer")
    ):
        return False

    from gi.repository import Adw, GLib

    if getattr(window, "_transfer_active", None) is not None:
        return True
    nonce = object()
    window._transfer_active = nonce
    device = binding["device_id"]
    owner = binding["identity_id"]
    epoch = service._account_context_epoch
    tasks = manager.broker("tasks")

    def live():
        return (getattr(window, "_transfer_active", None) is nonce
                and service._account_context_epoch == epoch and current()
                and service.storage.device_binding_get(device) == binding)

    def finish():
        if getattr(window, "_transfer_active", None) is nonce:
            window._transfer_active = None
            window._transfer_dialog = None

    def failed():
        finish()
        if current():
            window.show_error("Préparation interrompue. Vérifiez le livre et les souhaits "
                              "de la liseuse avant de réessayer.", "Liseuses")

    def watch(handle, done):
        def complete(task):
            try:
                done(task.result())
            except Exception:
                failed()
            return False

        handle.add_done_callback(lambda task: GLib.idle_add(complete, task))

    def queued(_result):
        finish()
        if current():
            window._render_readers()
            window._activity_result("Variante mise en file. Aucun transfert physique effectué.")

    def present(review):
        if not live():
            finish()
            return
        if not review.options and not review.failures:
            finish()
            original()
            return
        dialog = Adw.MessageDialog.new(
            window, "Préparer cet EPUB pour la liseuse ?",
            "Seul le fichier choisi sera mis en file. La copie nécessitera une confirmation."
            if review.options else
            "Aucune variante vérifiée disponible. Vous pouvez choisir le fichier original.")
        window._transfer_dialog = dialog
        dialog.add_response("cancel", "Annuler")
        dialog.add_response("original", "Mettre l’original en file")
        choices = {}
        for index, option in enumerate(review.options):
            key = f"variant-{index}"
            label = "Réutiliser la variante" if option.reuse_artifact_id else "Optimiser puis mettre en file"
            if review.conflict:
                label += f" · {option.plugin_id}"
            dialog.add_response(key, label)
            choices[key] = option
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")

        def answered(_dialog, reply):
            if getattr(window, "_transfer_dialog", None) is not dialog:
                return
            window._transfer_dialog = None
            if reply == "cancel" or not live():
                finish()
                return
            if reply == "original":
                finish()
                original()
                return
            if reply not in choices:
                finish()
                return
            option = choices[reply]
            try:
                # The worker returns a task handle. Never wait for another
                # worker in the same executor, or for I/O on the GTK thread.
                admission = tasks.submit(lambda control: review.submit_variant(option, queue=True),
                                         kind="library")
                watch(admission, lambda task: watch(task, queued))
            except Exception:
                failed()

        dialog.connect("response", answered)
        dialog.present()

    try:
        job = tasks.submit(lambda control: prepare_transfer(
            service, identity_id=owner, device_id=device, placement_id=placement_id,
            profile_plugin_id=profile, enabled=True, cancelled=control.cancelled,
        ), kind="library")
        watch(job, present)
    except Exception:
        failed()
    return True
