"""Native GTK/XTEST declaration consent with real offline Core and SQLite."""
from pathlib import Path
import hashlib
import json
import tempfile
import zipfile

from cifereca.config import Config
from cifereca.core.library_audit import audit_library
from cifereca.core.library_local_inspection import LocalInspection
from cifereca.diagnostics import Diagnostics
from cifereca.gui.library_inspection_view import LocalInspectionController
from cifereca.models import Account
from cifereca.services import LibraryService
from cifereca.storage import Storage


def _fixture(root, provider_id, *, attested=False):
    """One real SQLite/file scope, with existing evidence only in attested mode."""
    library = root / 'library'
    directory = library / 'declared'
    directory.mkdir(parents=True)
    book = directory / 'synthetic-declaration.epub'
    with zipfile.ZipFile(book, 'w') as archive:
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml',
                        "<container><rootfile full-path='content.opf'/></container>")
        archive.writestr('content.opf',
                        "<package><metadata xmlns:dc='http://purl.org/dc/elements/1.1/'>"
                        '<dc:title>Synthetic declaration</dc:title></metadata>'
                        "<manifest><item id='c' href='cover.png' properties='cover-image'/>"
                        '</manifest></package>')
        archive.writestr('cover.png', b'not needed')
    digest = hashlib.sha256(book.read_bytes()).hexdigest()
    cfg = Config(root / 'config.json')
    cfg.set('library.directory', str(library))
    cfg.set('identities', [{'id': 'default', 'directory_name': 'declared',
                            'label': 'Synthetic declaration', 'preferences': {}}])
    cfg.set('providers.accounts', [])
    service = LibraryService(cfg, Storage(root / 'local.sqlite'), Diagnostics())
    account = Account(display_name='Synthetic declaration source', unique_id='synthetic-account',
                      provider_id=provider_id, credential_id='synthetic-credential',
                      provider_label='Synthetic source', identity_id='default')
    service.accounts = [account]
    service.storage.provider_connection_put({
        'identity_id': 'default', 'provider_id': provider_id,
        'credential_id': account.credential_id, 'label': 'Synthetic',
    })
    if attested:
        # A synthetic right is seeded explicitly for the GUI's negative
        # relink test. Historical Kobo backup_items are archive-only and
        # must never manufacture this right or an A→B receipt.
        service.storage.entitlement_put({
            'entitlement_id': 'synthetic-kobo-right', 'identity_id': 'default',
            'provider_id': 'kobo', 'credential_id': account.credential_id,
            'account_id': account.unique_id, 'item_id': 'synthetic-item',
            'state': 'active', 'entitlement_type': 'owned',
            'metadata': {'source': 'synthetic.e2e_fixture'},
        })
    else:
        service.storage.entitlement_put({
            'entitlement_id': 'synthetic-right', 'identity_id': 'default',
            'provider_id': provider_id, 'credential_id': account.credential_id,
            'account_id': account.unique_id, 'item_id': 'synthetic-item',
            'state': 'active', 'entitlement_type': 'owned',
        })
    return service, book, directory, digest


def exercise(*, parent, Gtk, Adw, GLib, Pango, device, until, walk, report,
             checkpoint, done, attested=False):
    # Keep the existing declaration path, then exercise attested placement
    # through the SAME production controller and separate native consent.
    provider_id = 'kobo' if attested else {
        920: 'test.vendor-a', 1024: 'test.vendor-b',
    }.get(report.get('width'), 'numilog')
    report['checks']['native_declaration_started'] = True
    checkpoint('maint_declaration_start')
    if attested:
        report['checks']['native_declaration_attested_started'] = True
    tmp = tempfile.TemporaryDirectory()
    service, book, directory, digest = _fixture(
        Path(tmp.name), provider_id, attested=attested,
    )
    if attested:
        report['checks']['native_declaration_attested_fixture_ready'] = True
    # Quiescent fixture snapshot; WAL replay has its own Core tests. The
    # subsequent preview/commit runs with real reusable writer connections.
    service.storage.close()
    audit = audit_library(service.storage.path, {'default': (directory,)})
    report['checks']['native_declaration_audit_done'] = True
    checkpoint('maint_declaration_audit_done')
    assert audit.redacted()['status'] == 'complete', audit.redacted().get('reasons')
    report['checks']['native_declaration_audit_validated'] = True
    if attested:
        report['checks']['native_declaration_attested_audit_complete'] = True
    session = LocalInspection(audit, lambda: True, 'default', roots=(directory,), service=service)
    right, = session.page(state='rights_without_verified_file').cases
    report['checks']['native_declaration_right_ready'] = True
    if attested:
        report['checks']['native_declaration_attested_right_ready'] = True
    host = Adw.Window(transient_for=parent, modal=True, title='Synthetic declaration host')
    host.set_default_size(920, 620)
    host.service, host.runner = service, parent.runner
    host.set_content(Gtk.Label(label='Synthetic declaration host'))
    controller = LocalInspectionController(parent=host, Gtk=Gtk, Adw=Adw,
                                          Pango=Pango, GLib=GLib,
                                          alive=lambda: host.get_visible() and not parent._closed)

    def rows(table):
        with service.storage._lock, service.storage._connect() as db:
            return db.execute('SELECT * FROM ' + table + ' ORDER BY 1').fetchall()

    unchanged = {table: rows(table) for table in (
        'entitlements', 'acquisition_ledger', 'placements', 'artifacts', 'backup_items')}
    report['checks']['native_declaration_snapshot_ready'] = True

    def declarations():
        return [json.loads(value) for key, value in rows('metadata')
                if key.startswith('core.library.user-declaration.v1.')]

    def button(label, window=None):
        return next(w for w in walk(window or controller.dialog)
                    if isinstance(w, Gtk.Button) and w.get_label() == label)

    def guided_step():
        return next(
            w.get_text() for w in walk(controller.dialog)
            if isinstance(w, Gtk.Label)
            and w.get_name() == 'reconciliation-guided-step'
        )

    def click(widget, callback, *, observe_expander=False):
        def ready():
            if not widget.get_mapped() or not widget.get_sensitive():
                return False
            widget.grab_focus()
            ancestor = widget.get_parent()
            while ancestor is not None:
                if isinstance(ancestor, Gtk.ScrolledWindow):
                    page = ancestor.get_child()
                    if isinstance(page, Gtk.Viewport):
                        page = page.get_child()
                    ok, box = widget.compute_bounds(page)
                    if ok:
                        adj = ancestor.get_vadjustment()
                        adj.set_value(max(0, min(box.get_y() - adj.get_page_size() / 2,
                                                 adj.get_upper() - adj.get_page_size())))
                ancestor = ancestor.get_parent()
            window = widget.get_root()
            ok, box = widget.compute_bounds(window)
            if not ok or box.get_width() <= 0 or box.get_height() <= 0:
                return False
            x, y = box.get_x() + box.get_width()/2, box.get_y() + box.get_height()/2
            if not (0 <= x < window.get_width() and 0 <= y < window.get_height()):
                return False
            picked = window.pick(x, y, Gtk.PickFlags.DEFAULT)
            while picked is not None and picked is not widget:
                picked = picked.get_parent()
            return picked is widget

        def dispatch():
            if observe_expander:
                report['checks']['native_declaration_expander_target_ready'] = True
            device.click_widget(widget)
            if observe_expander:
                report['checks']['native_declaration_expander_pointer_dispatched'] = True
            callback()

        until(ready, dispatch)

    def message():
        return next((w for w in Gtk.Window.list_toplevels()
                     if isinstance(w, Adw.MessageDialog) and w.get_visible()), None)

    def start():
        report['checks']['native_declaration_host_mapped'] = True
        controller.session = session
        controller.present()
        report['checks']['native_declaration_controller_presented'] = True
        until(lambda: controller.dialog.get_mapped(), select_right)

    def select_right():
        report['checks']['native_declaration_dialog_open'] = True
        checkpoint('maint_declaration_dialog_open')
        if attested:
            report['checks']['native_declaration_attested_dialog_open'] = True
        # P1 #2842 opens on unverified rights, not on an unrelated 50-item
        # inventory page. Keep exercising the explicit shortcut as well.
        assert guided_step().startswith('1/4')
        report['checks']['P1_2842_native_default_right_step'] = True
        click(button('Droits non vérifiés'), lambda: until(right_visible, click_right))

    def right_visible():
        return any(
            isinstance(w, Gtk.ListBoxRow)
            and getattr(w, '_local_case_key', None) == right.key
            for w in walk(controller.dialog)
        )

    def click_right():
        row = next(w for w in walk(controller.dialog)
                   if isinstance(w, Gtk.ListBoxRow)
                   and getattr(w, '_local_case_key', None) == right.key)
        report['checks']['native_declaration_right_row_found'] = True
        def chosen():
            report['checks']['native_declaration_right_row_clicked'] = True
            # Pointer dispatch alone does not establish GTK selection.
            # Wait for the actual selected row before checking Core eligibility.
            until(lambda: row.get_parent().get_selected_row() is row,
                  lambda: right_selected(row))
        click(row, chosen)

    def right_selected(row):
        report['checks']['native_declaration_right_is_selected'] = True
        if attested:
            report['checks']['native_declaration_attested_right_selected'] = True
        if attested:
            until(lambda: button('Examiner les preuves').get_visible(),
                  choose_attested_file)
            return
        until(lambda: any(isinstance(w, Gtk.Label)
                          and 'Fichiers non liés · comparaison manuelle' in w.get_text()
                          for w in walk(controller.dialog)), file_view_visible)

    def choose_attested_file():
        if any(isinstance(w, Gtk.Label)
               and 'Fichiers non liés · comparaison manuelle' in w.get_text()
               for w in walk(controller.dialog)):
            file_view_visible()
            return
        click(button('Comparer tous les fichiers non liés'),
              lambda: until(lambda: any(
                  isinstance(w, Gtk.Label)
                  and 'Fichiers non liés · comparaison manuelle' in w.get_text()
                  for w in walk(controller.dialog)), file_view_visible))

    def file_view_visible():
        report['checks']['native_declaration_manual_files_visible'] = True
        if attested:
            report['checks']['native_declaration_attested_file_view_visible'] = True
        assert guided_step().startswith('3/4')
        assert 'lecture seule' in guided_step()
        report['checks']['P1_2842_native_pair_step_no_auto_write'] = True
        # Distinguish an absent Core right/file context from GTK selection
        # reset. The result is boolean only; never publish account or path.
        files = session.unconfirmed_files(limit=10).cases
        assert len(files) == 1
        report['checks']['native_declaration_one_file_available'] = True
        assert session.declaration_context(right.key, files[0].key) is not None
        report['checks']['native_declaration_core_pair_admissible'] = True
        if attested:
            row = next(w for w in walk(controller.dialog)
                       if isinstance(w, Gtk.ListBoxRow)
                       and getattr(w, '_manual_file_key', None) == files[0].key)
            click(row, lambda: until(
                lambda: row.get_parent().get_selected_row() is row,
                attested_prepare))
            return
        until(lambda: button('Déclarer ce lien…').get_sensitive(), expand)

    def attested_prepare():
        report['checks']['native_declaration_attested_preflight_reached'] = True
        assert service.storage.placement_for_path(book) is None
        assert {table: rows(table) for table in unchanged} == unchanged
        click(button('Examiner les preuves'), lambda: until(
            lambda: button('Vérifier les preuves actuelles…').get_visible(),
            attested_revalidate))

    def attested_revalidate():
        report['checks']['native_declaration_attested_preview_reached'] = True
        assert guided_step().startswith('3/4')
        assert 'lecture seule' in guided_step()
        assert {table: rows(table) for table in unchanged} == unchanged
        # #4859 W4/D5 retired the historical 0.7 positive Kobo operation.
        # Real GTK must now attest the *closed refusal* after an explicit
        # fresh-preview click; no old receipt can grant a new Placement.
        click(button('Vérifier les preuves actuelles…'), lambda: until(
            lambda: guided_step().startswith(
                '3/4 · Preuves insuffisantes · aucun placement autorisé.'
            )
            and any(
                isinstance(widget, Gtk.Label) and widget.get_mapped()
                and 'Kobo : le reçu historique ne prouve pas une livraison A→B'
                in widget.get_text()
                for widget in walk(controller.dialog)
            ),
            attested_historical_refused))

    def attested_historical_refused():
        assert {table: rows(table) for table in unchanged} == unchanged
        assert hashlib.sha256(book.read_bytes()).hexdigest() == digest
        assert service.storage.placement_for_path(book) is None
        assert not declarations()
        assert not button('Confirmer le placement local…').get_visible()
        assert not button('Confirmer le placement local…').get_sensitive()
        assert not button('Annuler le dernier placement…').get_visible()
        assert message() is None
        # The same safety contract is independently asserted in Core pytest.
        # The prior GTK step that demanded a legacy positive B was obsolete,
        # not a permission to weaken the #4859 source-evidence boundary.
        report['checks']['P0_4859_native_historical_kobo_refusal_no_B'] = True
        close_fixture()

    def expand():
        report['checks']['native_declaration_right_selected'] = True
        checkpoint('maint_declaration_right_selected')
        expander = next(w for w in walk(controller.dialog)
                        if isinstance(w, Gtk.Expander)
                        and w.get_label() == 'Association déclarée · sans preuve fournisseur')
        def expanded_changed(widget, _property):
            if widget.get_expanded():
                report['checks']['native_declaration_expanded_observed'] = True
            elif report['checks'].get('native_declaration_expanded_observed') is True:
                report['checks']['native_declaration_closed_after_open'] = True

        observer = expander.connect('notify::expanded', expanded_changed)

        def opened():
            expander.disconnect(observer)
            preview_cancel()

        click(expander, lambda: until(expander.get_expanded, opened),
              observe_expander=True)

    def preview_cancel():
        report['checks']['native_declaration_expander_open'] = True
        checkpoint('maint_declaration_expander_open')
        click(button('Déclarer ce lien…'), lambda: until(lambda: message() is not None, cancel))

    def cancel():
        report['checks']['native_declaration_preview_dialog'] = True
        checkpoint('maint_declaration_preview_dialog')
        dialog = message()
        assert str(book) in dialog.get_body()
        assert 'synthetic-account' in dialog.get_body()
        assert provider_id in dialog.get_body()
        assert not declarations()
        report['checks']['P0_2797_declaration_native_preview_no_write'] = True
        click(button('Annuler', dialog), lambda: until(lambda: message() is None, cancelled))

    def cancelled():
        assert not declarations()
        report['checks']['P0_2797_declaration_native_cancel_no_write'] = True
        click(button('Déclarer ce lien…'), lambda: until(lambda: message() is not None, confirm))

    def confirm():
        click(button('Confirmer la déclaration', message()),
              lambda: until(lambda: len(declarations()) == 1, declared))

    def declared():
        report['checks']['native_declaration_committed'] = True
        checkpoint('maint_declaration_committed')
        assert declarations()[0]['origin'] == 'user_declaration'
        assert declarations()[0]['state'] == 'active'
        assert declarations()[0]['scope']['provider_id'] == provider_id
        assert {table: rows(table) for table in unchanged} == unchanged
        assert hashlib.sha256(book.read_bytes()).hexdigest() == digest
        report['checks']['P0_2797_declaration_native_confirm_separate_trust'] = True
        # The actual mapped GTK label, not only the SQLite declaration, must
        # show the lower trust level and the absence of a supplier receipt.
        def declared_label_visible():
            return any(
                isinstance(w, Gtk.Label) and w.get_mapped()
                and 'Correspondance enregistrée comme déclaration utilisateur' in w.get_text()
                and 'Aucun droit ou lien attesté créé' in w.get_text()
                and 'Déclaration révocable' in w.get_text()
                for w in walk(controller.dialog)
            )
        until(declared_label_visible, declared_label_checked)

    def declared_label_checked():
        report['checks']['P1_3275_native_declared_without_supplier_receipt'] = True
        until(lambda: button('Révoquer la déclaration…').get_visible(), revoke)

    def revoke():
        click(button('Révoquer la déclaration…'),
              lambda: until(lambda: message() is not None, revoke_confirm))

    def revoke_confirm():
        assert declarations()[0]['state'] == 'active'
        click(button('Révoquer la déclaration', message()),
              lambda: until(lambda: declarations()[0]['state'] == 'revoked', finish))

    def finish():
        report['checks']['native_declaration_revoked'] = True
        checkpoint('maint_declaration_revoked')
        assert {table: rows(table) for table in unchanged} == unchanged
        assert hashlib.sha256(book.read_bytes()).hexdigest() == digest
        assert declarations()[0]['revoked_at'] is not None
        report['checks']['P0_2797_declaration_native_revoke_keeps_history'] = True
        report['checks']['native_declaration_revoked_verified'] = True
        if provider_id in ('test.vendor-a', 'test.vendor-b'):
            report['checks']['P0_3171_native_opaque_provider_consent'] = True
        close_fixture()

    def close_fixture():
        report['checks']['native_declaration_cleanup_started'] = True
        controller.clear()
        host.destroy()
        service.close()
        tmp.cleanup()
        report['checks']['native_declaration_cleanup_done'] = True
        # The native historical Kobo W4 replay is retired. Exercise the
        # generic user-declaration GUI only; Core's W1/W4 negative gates
        # separately enforce absence of legacy entitlement and Placement.
        done()

    host.present()
    report['checks']['native_declaration_host_presented'] = True
    until(host.get_mapped, start)
