"""Manual BnF imports retain an exact display link, never a provider receipt."""
from pathlib import Path
from dataclasses import replace
import zipfile

import pytest
import cifereca.services as facade
from tests.test_core_p0_2055_bnf_explicit_stage import connected_core


@pytest.fixture
def bnf_importer(connected_core, tmp_path, monkeypatch, request):
    service, session, account, loan, state, downloaded = connected_core
    monkeypatch.setattr(facade, 'data_dir', lambda: tmp_path / 'data')
    monkeypatch.setattr(service, 'resolve_adept_profile_for_identity', lambda _: ('synthetic', 'identity'))
    monkeypatch.setattr(service, '_originating_adept_profile_id', lambda *a: None)
    requests = []
    media_format = getattr(request, 'param', 'pdf')
    def fulfill(request):
        requests.append(request)
        path = Path(request['destination'])
        if media_format == 'epub':
            with zipfile.ZipFile(path, 'w') as book:
                book.writestr('mimetype', 'application/epub+zip')
                book.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                book.writestr('book.opf', '<package/>')
                book.writestr('body.txt', str(len(requests)))
        else:
            path.write_bytes(b'%PDF-1.4\n% synthetic document ' + str(len(requests)).encode() + b'\n%%EOF\n')
        return {'ok': True, 'artifact': {'path': str(path)}}
    monkeypatch.setattr(service, 'execute_acquisition_request', fulfill)
    yield service, loan, requests


@pytest.mark.parametrize('bnf_importer', ['pdf', 'epub'], indirect=True)
def test_bnf_import_and_observed_loan_have_one_library_row(bnf_importer, request):
    service, loan, requests = bnf_importer
    service._persist_active_loans('default', [loan])
    source = Path(service.stage_explicit_loan_acsm(
        loan, confirmed=True, expected_identity_id='default')['path'])
    rights = service.storage.entitlements()
    result = service.import_bnf_loan_acsm(
        source, expected_identity_id='default', loan=loan, title=loan.title)
    assert result['status'] == 'complete'
    assert Path(result['path']).suffix == '.' + request.node.callspec.params['bnf_importer']
    rows = service.library_entries(identity_id='default', scan=False)
    assert len(rows) == 1
    assert rows[0]['local'] is True
    assert rows[0]['loan_id'] == loan.id
    assert rows[0]['entitlement_type'] == 'loan'
    assert service.storage.entitlements() == rights
    assert requests[0]['source']['provider'] == 'manual'
    ledger, = service.storage.acquisitions()
    assert ledger['provider_id'] == 'manual' and not ledger['entitlement_id']
    assert '/bnf-pret/acsm-' in result['path']
    again = service.import_bnf_loan_acsm(
        source, expected_identity_id='default', loan=loan, title=loan.title)
    assert again['status'] == 'unchanged' and len(requests) == 1
    service.catalog_scan()
    assert len(service.library_entries(identity_id='default', scan=False)) == 1


def staged(service, loan, payload=b'<fulfillment><format>application/pdf</format></fulfillment>'):
    directory = service._acquisition_work_dir(loan.identity_id, 'bnf-pret', loan.id)
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / 'bnf-loan-synthetic.acsm'
    source.write_bytes(payload)
    return source


def imported(service, loan):
    return service.import_bnf_loan_acsm(staged(service, loan),
        expected_identity_id=loan.identity_id, loan=loan, title=loan.title)


@pytest.mark.parametrize('difference', ['identity', 'credential', 'account', 'loan', 'edition'])
def test_link_never_matches_another_borrower_or_loan(bnf_importer, difference):
    service, loan, requests = bnf_importer
    other = replace(loan)
    if difference == 'identity':
        other.identity_id = 'alex'
    elif difference == 'credential':
        other.source_credential = 'other-card'
    elif difference == 'account':
        other.source_account_id = 'other-reader'
    elif difference == 'loan':
        other.id = 'another-loan'
    else:
        other.record_id = 'another-edition'
    service._persist_active_loans(other.identity_id, [other])
    imported(service, loan)
    rights = service.storage.entitlements()
    rows = service.library_entries(identity_id=other.identity_id, scan=False)
    remote, = [r for r in rows if not r['local']]
    assert remote['loan_id'] == other.id
    assert service.storage.entitlements() == rights
    if difference == 'identity':
        assert len(rows) == 1


def test_two_profiles_and_homonymous_loans_remain_distinct(bnf_importer):
    service, loan, requests = bnf_importer
    other_account = replace(service.accounts[0], unique_id='reader-b',
                            credential_id='card-b', identity_id='alex')
    service.accounts.append(other_account)
    service.storage.provider_connection_put({
        'identity_id': 'alex', 'provider_id': 'bnf-pret',
        'credential_id': 'card-b', 'label': 'Synthetic B', 'enabled': True, 'metadata': {}})
    other = replace(loan, identity_id='alex', source_credential='card-b', source_account_id='reader-b')
    service._persist_active_loans('default', [loan])
    service._persist_active_loans('alex', [other])
    first = imported(service, loan)
    service.current_identity = service.identity_by_id('alex')
    second = imported(service, other)
    assert first['path'] != second['path']
    assert len(requests) == 2
    for identity, result in [('default', first), ('alex', second)]:
        rows = service.library_entries(identity_id=identity, scan=True)
        assert len(rows) == 1 and rows[0]['local_path'] == result['path']
        assert rows[0]['identity_id'] == identity
    assert {r['provider_id'] for r in service.storage.acquisitions()} == {'manual'}
    assert len(service.storage.entitlements()) == 2


def test_binding_is_durable_after_restart(bnf_importer):
    from cifereca.services import LibraryService
    from cifereca.storage import Storage
    from cifereca.diagnostics import Diagnostics
    service, loan, requests = bnf_importer
    service._persist_active_loans('default', [loan])
    result = imported(service, loan)
    database, config = service.storage.path, service.config
    service.close()
    reopened = LibraryService(config, Storage(database), Diagnostics())
    try:
        row, = reopened.library_entries(identity_id='default', scan=True)
        assert row['local_path'] == result['path'] and row['loan_id'] == loan.id
        assert row['entitlement_type'] == 'loan'
    finally:
        reopened.close()


def test_existing_manual_file_is_not_moved_or_given_bnf_provenance(bnf_importer):
    service, loan, requests = bnf_importer
    source = staged(service, loan)
    first = service.import_acsm(source, identity_id='default', title=loan.title)
    service._persist_active_loans('default', [loan])
    second = service.import_bnf_loan_acsm(source, expected_identity_id='default', loan=loan)
    assert second['path'] == first['path'] and '/manual/acsm-' in first['path']
    assert second['status'] == 'unchanged' and len(requests) == 1
    ledger, = service.storage.acquisitions()
    assert 'bnf_observed_loan' not in ledger['metadata']
    assert len(service.library_entries(identity_id='default', scan=True)) == 2


@pytest.mark.parametrize('corruption', ['invalid', 'different_pdf', 'symlink'])
def test_reimport_revalidates_existing_bytes_without_new_fulfillment(bnf_importer, corruption):
    from cifereca.core.diagnostic_explicit_loan_action import LoanActionError
    service, loan, requests = bnf_importer
    result = imported(service, loan)
    path = Path(result['path'])
    if corruption == 'symlink':
        target = path.with_name('other.pdf')
        target.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(target)
    else:
        path.write_bytes(b'broken' if corruption == 'invalid' else b'%PDF-1.4\n% changed\n%%EOF\n')
    with pytest.raises(LoanActionError, match='bnf_import_failed'):
        imported(service, loan)
    assert len(requests) == 1


def test_same_token_cannot_overwrite_its_first_observed_borrower(bnf_importer):
    service, loan, requests = bnf_importer
    result = imported(service, loan)
    service.accounts.append(replace(service.accounts[0], unique_id='another-reader'))
    other = replace(loan, source_account_id='another-reader', id='loan-b')
    service._persist_active_loans('default', [other])
    imported(service, other)
    ledger, = service.storage.acquisitions()
    assert ledger['metadata']['bnf_observed_loan']['account_id'] == loan.source_account_id
    assert len(requests) == 1
    assert len(service.library_entries(identity_id='default', scan=False)) == 2


@pytest.mark.parametrize('alteration', ['status', 'identity', 'artifact', 'path', 'schema', 'placement'])
def test_projection_refuses_inconsistent_import_evidence(bnf_importer, alteration):
    service, loan, requests = bnf_importer
    service._persist_active_loans('default', [loan])
    result = imported(service, loan)
    row, = service.storage.acquisitions()
    if alteration == 'status':
        service.storage.acquisition_update_state(row['acquisition_id'], 'retryable_error')
    elif alteration == 'path':
        service.storage.acquisition_update_state(row['acquisition_id'], 'complete', metadata={'path': '/unrelated.pdf'})
    elif alteration in {'identity', 'schema'}:
        scope = row['metadata']['bnf_observed_loan']
        scope['identity_id' if alteration == 'identity' else 'unknown'] = 'another'
        service.storage.acquisition_update_state(row['acquisition_id'], 'complete', metadata={'bnf_observed_loan': scope})
    elif alteration == 'artifact':
        service.storage.acquisition_update_state(row['acquisition_id'], 'complete', artifact_id='sha256:other')
    else:
        placement = service.storage.placement_for_path(Path(result['path']))
        placement['provider_id'] = 'manual'
        # The public storage API now refuses reassignment to another
        # provider. Simulate a legacy-corrupt row directly to retain the
        # independent display/projection regression check.
        with pytest.raises(ValueError, match='placement_scope_conflict'):
            service.storage.placement_put(placement)
        with service.storage._lock, service.storage._connect() as db:
            db.execute(
                'UPDATE placements SET provider_id=? WHERE placement_id=?',
                ('manual', placement['placement_id']),
            )
    rows = service.library_entries(identity_id='default', scan=False)
    assert len(rows) == 2
    assert len([r for r in rows if not r['local']]) == 1


def test_projection_has_no_filesystem_or_provider_side_effects(bnf_importer, monkeypatch):
    service, loan, requests = bnf_importer
    service._persist_active_loans('default', [loan])
    imported(service, loan)
    def forbidden(*args, **kwargs):
        pytest.fail('display must only read SQLite')
    monkeypatch.setattr(service, 'catalog_scan', forbidden)
    monkeypatch.setattr(service, 'execute_acquisition_request', forbidden)
    monkeypatch.setattr(Path, 'open', forbidden)
    rows = service.library_entries(identity_id='default', scan=False)
    assert len(rows) == 1


def test_import_without_observed_right_never_creates_one(bnf_importer):
    service, loan, requests = bnf_importer
    imported(service, loan)
    assert service.storage.entitlements() == []
    row, = service.library_entries(identity_id='default', scan=False)
    assert row['local'] and row['possessions'] == [] and row['entitlement_type'] is None


def test_two_accounts_with_homonymous_editions_get_their_exact_file(bnf_importer):
    service, loan, requests = bnf_importer
    other_account = replace(service.accounts[0], unique_id='reader-b', credential_id='card-b')
    service.accounts.append(other_account)
    service.storage.provider_connection_put({
        'identity_id': 'default', 'provider_id': 'bnf-pret',
        'credential_id': 'card-b', 'label': 'Synthetic B', 'enabled': True, 'metadata': {}})
    other = replace(loan, source_credential='card-b', source_account_id='reader-b',
                    id='loan-b', record_id='book-b')
    service._persist_active_loans('default', [loan, other])
    first = imported(service, loan)
    second = service.import_bnf_loan_acsm(
        staged(service, other, b'<fulfillment><id>other</id><format>application/pdf</format></fulfillment>'),
        expected_identity_id='default', loan=other, title=loan.title)
    rows = service.library_entries(identity_id='default', scan=True)
    assert len(rows) == 2
    assert {r['loan_id']: r['local_path'] for r in rows} == {
        loan.id: first['path'], other.id: second['path']}


def test_two_storage_connections_cannot_replace_first_binding(bnf_importer):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from cifereca.storage import Storage
    from cifereca.core.observed_loan_scope import observed_loan
    service, loan, requests = bnf_importer
    result = service.import_acsm(staged(service, loan), identity_id='default',
                                 placement_provider_id='bnf-pret')
    other = Storage(service.storage.path)
    scopes = [observed_loan(loan), observed_loan(replace(loan, source_account_id='other-reader'))]
    ready = Barrier(2)
    def bind(storage, scope):
        ready.wait(timeout=5)
        return storage.acquisition_bind_observed_display_loan(
            result['acquisition_id'], path=result['path'], artifact_id=result['artifact_id'],
            scope=scope, placement_provider_id='bnf-pret',
            provenance_field='bnf_observed_loan')
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(bind, storage, scope)
                       for storage, scope in zip((service.storage, other), scopes)]
            assert sorted(f.result(timeout=5) for f in futures) == [False, True]
        saved = service.storage.acquisition_get(result['acquisition_id'])['metadata']['bnf_observed_loan']
        assert saved in scopes
    finally:
        other.close()


def test_canonical_bnf_origin_outweighs_older_manual_display_binding(
    bnf_importer, tmp_path,
):
    """An older manual import cannot steal a later canonical loan OriginLink.

    Two genuinely distinct files stay distinct; only the exactly attested
    loan belongs to the canonical artifact. No title/SHA merge is permitted.
    """
    import hashlib
    from tests.test_core_library_placement_identity_scope import _placement

    service, loan, requests = bnf_importer
    service._persist_active_loans("default", [loan])
    manual = imported(service, loan)
    manual_artifact = manual["artifact_id"]

    content = b"same epub contents"
    digest = hashlib.sha256(content).hexdigest()
    canonical_artifact = "sha256:" + digest
    assert canonical_artifact != manual_artifact
    service.storage.artifact_put({
        "artifact_id": canonical_artifact, "sha256": digest,
        "size": len(content), "media_format": "epub",
    })
    canonical_placement = _placement(
        service, tmp_path, owner="default", filename="canonical-bnf.epub",
        artifact_id=canonical_artifact, item_id=loan.record_id,
    )
    with service.storage._lock, service.storage._connect() as db:
        db.execute(
            "INSERT INTO source_references("
            "source_reference_id,identity_id,provider_id,credential_id,"
            "account_id,branch_id,edition_id,right_id,reference_kind,state,"
            "evidence_kind,evidence_ref,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("bnf-exact-source", "default", "bnf-pret",
             loan.source_credential, loan.source_account_id,
             "bnf_html", loan.record_id, loan.id, "loan", "active",
             "provider_response", "bnf_html.active_loans", 1, 1),
        )
        db.execute(
            "INSERT INTO origin_links("
            "origin_link_id,origin_kind,identity_id,artifact_id,"
            "source_reference_id,evidence_ref,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("bnf-exact-origin", "provider", "default", canonical_artifact,
             "bnf-exact-source", "canonical-delivery-receipt", 1, 1),
        )

    rows = service.library_entries(identity_id="default", scan=False)
    assert len(rows) == 2  # Two actual files, not a metadata-only duplicate.
    canonical = next(r for r in rows if r["artifact_id"] == canonical_artifact)
    legacy = next(r for r in rows if r["artifact_id"] == manual_artifact)
    assert canonical["placement_id"] == canonical_placement
    assert canonical["local"] and legacy["local"]
    assert canonical["loan_id"] == loan.id
    assert canonical["entitlement_type"] == "loan"
    assert len(canonical["possessions"]) == 1
    assert legacy["possessions"] == []
    assert legacy["entitlement_type"] is None
    assert len(requests) == 1  # Projection did not redeliver either artifact.
    assert service.storage.entitlements()[0]["loan_id"] == loan.id


def test_loan_import_holds_common_lease_until_display_binding(bnf_importer, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from cifereca.core import observed_import_provenance as provenance
    from cifereca.locking import InterProcessLock, LockBusyError
    from cifereca.core.diagnostic_explicit_loan_action import LoanActionError

    service, loan, requests = bnf_importer
    service._persist_active_loans(loan.identity_id, [loan])
    rights = service.storage.entitlements()
    source = staged(service, loan)
    lock_path = facade.acquisition_lock_file()
    with InterProcessLock(lock_path):
        pass
    with InterProcessLock(lock_path, existing_nofollow=True) as lease:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(LoanActionError, match="bnf_import_failed"):
                pool.submit(service.import_bnf_loan_acsm, source,
                            expected_identity_id=loan.identity_id, loan=loan).result(timeout=5)
        assert not requests and not service.storage.acquisitions()
        assert lease.strict_current()
    bind = provenance.remember_observed_import
    seen = []

    def competing():
        with InterProcessLock(lock_path, existing_nofollow=True):
            return True

    def checked(*args, **kwargs):
        # The actual import already returned, but the display receipt is
        # not yet published. A different worker must still be excluded.
        result = args[1]
        assert result["status"] in ("complete", "unchanged")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(LockBusyError):
                pool.submit(competing).result(timeout=5)
        bind(*args, **kwargs)
        row = service.storage.acquisition_get(result["acquisition_id"])
        assert row["metadata"]["bnf_observed_loan"]["loan_id"] == loan.id
        seen.append(result["status"])

    monkeypatch.setattr(provenance, "remember_observed_import", checked)
    first = service.import_bnf_loan_acsm(
        source, expected_identity_id=loan.identity_id, loan=loan)
    again = service.import_bnf_loan_acsm(
        source, expected_identity_id=loan.identity_id, loan=loan)
    assert seen == ["complete", "unchanged"] and len(requests) == 1
    assert first["path"] == again["path"] and service.storage.entitlements() == rights
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(competing).result(timeout=5)
