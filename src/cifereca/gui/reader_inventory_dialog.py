"""Explicit #8188 inventory, separate one-file import confirmation."""
from __future__ import annotations


def _import_summary(admission):
    p = admission.plan
    suffix = '.kepub.epub' if p.entry.format_hint == 'kepub' else '.epub'
    target = p.scope.identity_root / 'manual' / ('reader-import-v1-' + p.operation_id.split(':', 1)[1] + suffix)
    warning = ('Un livre de même titre existe : conserver une variante distincte, sans remplacer le livre présent.'
               if p.comparison == 'same_title_review' else 'Aucun doublon observé dans ce profil ; contrôle répété avant import.')
    return '\n'.join((f'Profil : {p.inventory.identity_id}', f'Source : {p.entry.relative_path}',
        f'Taille : {p.entry.size} octets', f'SHA256 : {p.entry.sha256}',
        f'Destination : {target}', warning,
        'Aucune protection détectée ne signifie pas absence garantie de DRM ni droit de copie.',
        'Une copie indépendante sera ajoutée à Cifereca. Aucun fichier de la liseuse ne sera modifié ou supprimé.'))


def close_stale_reader_inventory(window):
    dialog = getattr(window, "_reader_inventory_dialog", None)
    if dialog is not None and not dialog._reader_inventory_current():
        dialog.close()


def show_reader_inventory(window, *, Gtk, inventory, current, review_selected,
                          prepare_selected, admit_selected):
    from gi.repository import Adw
    from threading import Event
    from ..core.device_usb_import_admission import _Admission
    from ..core.device_usb_import_staging import ReaderImportResult
    from ..core.device_usb_managed_scan import UsbReaderInventory
    from ..core.device_usb_inventory_review import ReaderDocumentReview
    from ..task_queue import TaskPriority

    if not current() or type(inventory) is not UsbReaderInventory:
        return
    previous = getattr(window, '_reader_inventory_dialog', None)
    if previous is not None:
        previous.close()
    dialog = Adw.MessageDialog.new(window, 'Livres présents sur la liseuse',
        f'{len(inventory.entries)} fichier(s) candidat(s). Inventaire consultatif uniquement ; '
        'un import exige une sélection et une confirmation séparées ; aucun fichier de la liseuse ne sera modifié ou supprimé.')
    dialog.set_modal(True)
    dialog.add_response('close', 'Fermer')
    dialog.set_close_response('close')
    window._reader_inventory_dialog = dialog
    dialog._reader_inventory_current = current

    def live():
        return getattr(window, '_reader_inventory_dialog', None) is dialog and current()

    cancel_event = Event()
    confirmation = None

    def closed(*_args):
        nonlocal confirmation
        cancel_event.set()
        stale = confirmation
        confirmation = None
        if stale is not None:
            stale.close()
        if getattr(window, '_reader_inventory_dialog', None) is dialog:
            window._reader_inventory_dialog = None
    dialog.connect('response', closed)
    dialog.connect('close-request', lambda *_: (closed(), False)[1])
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    page_label = Gtk.Label(xalign=0)
    panel.append(page_label)
    selection = Gtk.DropDown.new_from_strings([])
    panel.append(selection)
    buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    prev = Gtk.Button(label='Précédent')
    nxt = Gtk.Button(label='Suivant')
    review = Gtk.Button(label='Examiner le fichier sélectionné')
    prepare = Gtk.Button(label='Préparer l’import du fichier sélectionné')
    for item in (prev, nxt, review, prepare):
        buttons.append(item)
    panel.append(buttons)
    details = Gtk.Label(xalign=0, wrap=True, selectable=True)
    panel.append(details)
    dialog.set_extra_child(panel)
    size = 50
    offset = 0
    nonce = None

    def page(delta=0):
        nonlocal offset, nonce, cancel_event
        if not live():
            return
        offset = max(0, min(offset + delta * size, max(0, (len(inventory.entries)-1)//size)*size))
        nonce = None
        cancel_event.set()
        cancel_event = Event()
        rows = inventory.entries[offset:offset+size]
        selection.set_model(Gtk.StringList.new([
            f"{row.relative_path} · "
            + ("dossier géré" if row.in_managed_directory else "hors dossier géré")
            for row in rows
        ]))
        if rows:
            selection.set_selected(0)
        page_label.set_label(f'{offset+1 if rows else 0}–{offset+len(rows)} / {len(inventory.entries)}')
        prev.set_sensitive(offset > 0)
        nxt.set_sensitive(offset + size < len(inventory.entries))
        review.set_sensitive(bool(rows))
        prepare.set_sensitive(bool(rows))
        details.set_label('')

    def clicked(_button):
        nonlocal nonce, cancel_event
        if not live():
            return
        index = selection.get_selected()
        rows = inventory.entries[offset:offset+size]
        if type(index) is not int or not 0 <= index < len(rows):
            return
        entry = rows[index]
        token = nonce = object()
        cancel_event.set()
        cancel_event = Event()
        def finish(result):
            if not live() or nonce is not token or selection.get_selected() != index:
                return
            if type(result) is not ReaderDocumentReview:
                details.set_label('Fichier non vérifiable. Réexaminez la liseuse.')
                return
            # Closed status codes; metadata values are plain text, never markup.
            protection = {'not_detected': 'non détectée', 'reported': 'signalée',
                          'unknown': 'inconnue'}.get(result.protection, 'inconnue')
            status = {'review':'Structure examinée', 'acsm_token':'Jeton ACSM, pas un livre',
                      'protection_reported':'Protection signalée',
                      'stream_unavailable':'Fichier volumineux : vérifiez le support et l’espace disque local.',
                      'size_limit':'Fichier trop volumineux pour ce format.'}.get(result.status,'Fichier non qualifié')
            details.set_label('\n'.join(filter(None, (status,
                f'Format observé : {result.observed_format or "inconnu"}',
                f'Protection : {protection}', result.title,
                ', '.join(result.authors), ', '.join(result.declared_collections),
                'Aucun droit ni autorisation d’import déduit.'))))
        window.runner.submit('Examiner le contenu sélectionné…', lambda: review_selected(entry),
            ok=finish, err=lambda _: finish(None), control=review,
            priority=TaskPriority.USER_ACTION, kind='maintenance-inspection', origin='user')
    def prepare_clicked(_button):
        nonlocal nonce, cancel_event
        if not live() or getattr(window, '_reader_sync_active', False):
            return
        index = selection.get_selected()
        rows = inventory.entries[offset:offset+size]
        if type(index) is not int or not 0 <= index < len(rows):
            return
        entry = rows[index]
        if entry.format_hint not in ('epub', 'kepub'):
            details.set_label('Import indisponible pour ce format. Choisissez un fichier EPUB ou KEPUB.')
            return
        token = nonce = object()
        cancel_event.set()
        cancel_event = Event()
        event = cancel_event
        def selected_current():
            return (live() and nonce is token and not event.is_set()
                    and selection.get_selected() == index
                    and not getattr(window, '_reader_sync_active', False))
        def finish(result):
            nonlocal confirmation
            if not selected_current():
                return
            if type(result) is not _Admission or result.plan.entry is not entry:
                details.set_label('Import non admissible : vérifiez le format, la taille, l’espace disque ou le support.')
                return
            comparison = result.plan.comparison
            if comparison in ('same_sha_review', 'same_sha_conflict', 'comparison_unbounded'):
                details.set_label('Doublon ou conflit à examiner dans la bibliothèque. Aucun import ni écrasement.')
                return
            if comparison not in ('same_title_review', 'no_match_observed'):
                return
            question = Adw.MessageDialog.new(dialog, 'Confirmer l’import local', _import_summary(result))
            confirmation = question
            question.set_modal(True)
            question.add_response('cancel', 'Annuler')
            question.add_response('import', 'Importer comme variante distincte' if comparison == 'same_title_review' else 'Importer cette copie')
            question.set_close_response('cancel')
            question.set_default_response('cancel')
            attestation = Gtk.CheckButton(label='Je confirme disposer du droit de copier ce fichier dans ce profil.')
            question.set_extra_child(attestation)
            question.set_response_enabled('import', False)
            attestation.connect('toggled', lambda item: question.set_response_enabled('import', item.get_active() and selected_current()))
            def answered(_dialog, response):
                nonlocal confirmation
                if confirmation is question:
                    confirmation = None
                if response != 'import' or not selected_current() or not attestation.get_active():
                    event.set()
                    return
                work = admit_selected(result, confirmed=True, rights_confirmed=True,
                    keep_distinct=comparison == 'same_title_review', cancelled=event.is_set)
                if not callable(work):
                    details.set_label('Consentement périmé ou refusé. Repréparez l’import.')
                    return
                def done(outcome):
                    if not selected_current():
                        return
                    status = outcome.status if type(outcome) is ReaderImportResult else 'unknown'
                    messages = {
                        'published': 'Import enregistré et indexé dans la bibliothèque. Liseuse inchangée.',
                        'already_published': 'Import déjà enregistré. Aucun doublon créé.',
                        'published_projection_pending': 'Import enregistré. Actualisation du catalogue à reprendre ; ne pas réimporter.',
                        'reconciliation_required': 'Import interrompu ou conflit : vérifiez le reçu avant toute nouvelle confirmation.',
                        'busy': 'Bibliothèque occupée : aucun nouveau transfert autorisé.',
                        'scope_changed': 'Contexte modifié : import refusé.',
                        'source_changed': 'Fichier modifié : réexaminez la liseuse.',
                        'comparison_changed': 'Comparaison modifiée : repréparez l’import.',
                        'consent_consumed': 'Consentement déjà utilisé.',
                    }
                    details.set_label(messages.get(status, 'Résultat non vérifié : consultez la bibliothèque avant de réessayer.'))
                window.runner.submit('Importer la copie sélectionnée…', work,
                    ok=done, err=lambda _: done(None), control=prepare,
                    priority=TaskPriority.USER_ACTION, kind='reader-import', origin='user')
            question.connect('response', answered)
            question.present()
        window.runner.submit('Préparer l’import sélectionné…', lambda: prepare_selected(entry),
            ok=finish, err=lambda _: finish(None), control=prepare,
            priority=TaskPriority.USER_ACTION, kind='maintenance-inspection', origin='user')
    prepare.connect('clicked', prepare_clicked)
    prev.connect('clicked', lambda _: page(-1))
    nxt.connect('clicked', lambda _: page(1))
    review.connect('clicked', clicked)
    def changed(*_args):
        nonlocal nonce, cancel_event
        nonce = None
        cancel_event.set()
        cancel_event = Event()
        details.set_label('')
    selection.connect('notify::selected', changed)
    page()
    if live():
        dialog.present()
