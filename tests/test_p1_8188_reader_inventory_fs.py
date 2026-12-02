from hashlib import sha256
import os
from pathlib import Path
import pytest
from cifereca.core import device_usb_managed_scan as scan
from cifereca.core.device_usb_preview import UsbDeviceScan


@pytest.fixture
def reader(tmp_path):
    root = tmp_path / 'reader'
    root.mkdir()
    info = root.stat()
    binding = {'identity_id': 'A', 'device_id': 'reader-A', 'enabled': True,
               'target_directory': 'Books/Cifereca', 'metadata': {
                   'reader_transport': 'local', 'local_root': str(root),
                   'local_inode': info.st_ino, 'local_device': info.st_dev,
                   'usb_fingerprint': 'local-test-1234'}}
    return root, binding


def inventory(reader, **kwargs):
    root, binding = reader
    return scan.scan_reader_inventory(identity_id=kwargs.get('owner', 'A'),
                                      binding=binding, mountpoint=root)


def test_real_local_inventory_and_managed_separation(reader):
    root, binding = reader
    (root / 'Books/Cifereca').mkdir(parents=True)
    files = {'outside.PDF': b'%PDF-1.7\n%%EOF',
             'Books/other.kepub.epub': b'candidate',
             'Books/Cifereca/known.epub': b'managed',
             'Books/Cifereca/notes.txt': b'notes',
             '.kobo.sqlite': b'system'}
    for path, data in files.items():
        (root / path).write_bytes(data)
    before = {p: ((root/p).read_bytes(), (root/p).stat().st_mtime_ns) for p in files}
    result = inventory(reader)
    assert type(result) is scan.UsbReaderInventory
    assert not isinstance(result, UsbDeviceScan)
    assert not hasattr(result, 'complete')
    assert [(r.relative_path, r.format_hint, r.in_managed_directory) for r in result.entries] == [
        ('Books/Cifereca/known.epub', 'epub', True),
        ('Books/other.kepub.epub', 'kepub', False), ('outside.PDF', 'pdf', False)]
    for row in result.entries:
        assert row.sha256 == sha256(files[row.relative_path]).hexdigest()
        assert row.size == len(files[row.relative_path])
    placements = [{'device_id': 'reader-A', 'artifact_id': 'known',
                   'metadata': {'intent_identity_id': 'A'},
                   'target_relative_path': 'Books/Cifereca/known.epub'}]
    managed = scan.scan_managed_usb(identity_id='A', binding=binding, mountpoint=root,
                                    placements=placements)
    assert type(managed) is UsbDeviceScan and managed.complete
    assert {r.relative_path for r in managed.files.values()} == {'Books/Cifereca/known.epub', 'Books/Cifereca/notes.txt'}
    assert managed.files['known'].sha256 == sha256(b'managed').hexdigest()
    assert {p: ((root/p).read_bytes(), (root/p).stat().st_mtime_ns) for p in files} == before
    assert inventory(reader).entries == result.entries


def test_no_managed_dir_required(reader):
    root, binding = reader
    (root/'book.epub').write_bytes(b'book')
    assert len(inventory(reader).entries) == 1
    assert scan.scan_managed_usb(identity_id='A', binding=binding, mountpoint=root, placements=[]) is None


@pytest.mark.parametrize('bad', ['foreign', 'disabled', 'inode', 'device', 'fingerprint'])
def test_scope_refusals(reader, bad):
    root, binding = reader
    (root/'book.epub').write_bytes(b'book')
    if bad == 'foreign':
        assert inventory(reader, owner='B') is None
        return
    if bad == 'disabled': binding['enabled'] = False
    if bad == 'inode': binding['metadata']['local_inode'] += 1
    if bad == 'device': binding['metadata']['local_device'] += 1
    if bad == 'fingerprint': binding['metadata']['usb_fingerprint'] = ''
    assert inventory(reader) is None


@pytest.mark.parametrize('bad', ['symlink', 'hardlink', 'collision', 'fifo'])
def test_unsafe_entries_refused(reader, tmp_path, bad):
    root, _ = reader
    external = tmp_path/'foreign.epub'
    external.write_bytes(b'outside')
    target = root/'book.epub'
    if bad == 'symlink': target.symlink_to(external)
    if bad == 'hardlink': os.link(external, target)
    if bad == 'collision':
        target.write_bytes(b'first'); (root/'BOOK.EPUB').write_bytes(b'second')
    if bad == 'fifo': os.mkfifo(target)
    assert inventory(reader) is None
    assert external.read_bytes() == b'outside'


def test_nonbook_counts_and_no_hash(reader, monkeypatch):
    root, _ = reader
    (root/'system.db').write_bytes(b'system')
    (root/'book.epub').write_bytes(b'book')
    real_hash = scan._regular_hash
    seen = []
    def checked(fd, name, original, **kwargs):
        seen.append(name)
        return real_hash(fd, name, original, **kwargs)
    monkeypatch.setattr(scan, '_regular_hash', checked)
    assert inventory(reader) is not None
    assert seen == ['book.epub']
    monkeypatch.setattr(scan, '_MAX_FILES', 1)
    assert inventory(reader) is None


def test_budget_refusal(reader, monkeypatch):
    root, _ = reader
    (root/'book.epub').write_bytes(b'long')
    monkeypatch.setattr(scan, '_MAX_TOTAL_BYTES', 3)
    assert inventory(reader) is None


def test_root_replaced(reader):
    root, _ = reader
    (root/'book.epub').write_bytes(b'first')
    root.rename(root.with_name('old'))
    root.mkdir()
    (root/'book.epub').write_bytes(b'second')
    assert inventory(reader) is None


def test_revalidation_after_scan(reader, monkeypatch):
    root, _ = reader
    (root/'book.epub').write_bytes(b'book')
    real = scan.observe_linux_usb_mount
    calls = []
    def revoke(**kwargs):
        calls.append(True)
        return real(**kwargs) if len(calls) == 1 else None
    monkeypatch.setattr(scan, 'observe_linux_usb_mount', revoke)
    assert inventory(reader) is None
    assert len(calls) == 2


def selected(reader, inv, entry, **kwargs):
    root, binding = reader
    return scan.snapshot_reader_entry(identity_id=kwargs.pop('identity_id', 'A'),
        binding=binding, mountpoint=root, inventory=inv, entry=entry, **kwargs)


def test_selected_exact_bytes_and_no_write(reader):
    root, _ = reader
    (root/'nested').mkdir()
    book = root/'nested/book.epub'
    book.write_bytes(b'actual bytes')
    inv = inventory(reader)
    before = book.stat()
    assert selected(reader, inv, inv.entries[0]) == b'actual bytes'
    after = book.stat()
    assert scan._file_stamp(before) == scan._file_stamp(after)
    assert selected(reader, inv, inv.entries[0], max_bytes=3) is None
    assert selected(reader, inv, inv.entries[0], identity_id='B') is None
    assert selected(reader, inv, inventory(reader).entries[0]) is None


@pytest.mark.parametrize('change', ['rewrite', 'replace', 'symlink', 'hardlink', 'parent', 'disable', 'fingerprint'])
def test_selected_stale_refused(reader, tmp_path, change):
    root, binding = reader
    parent = root/'nested'; parent.mkdir()
    book = parent/'book.epub'; book.write_bytes(b'actual bytes')
    inv = inventory(reader)
    if change == 'rewrite': book.write_bytes(b'other bytes!')
    if change == 'replace':
        book.rename(parent/'old'); book.write_bytes(b'actual bytes')
    if change == 'symlink':
        book.rename(tmp_path/'outside'); book.symlink_to(tmp_path/'outside')
    if change == 'hardlink': os.link(book, tmp_path/'outside')
    if change == 'parent':
        parent.rename(root/'old'); parent.mkdir(); book.write_bytes(b'actual bytes')
    if change == 'disable': binding['enabled'] = False
    if change == 'fingerprint': binding['metadata']['usb_fingerprint'] = 'local-new-1234'
    assert selected(reader, inv, inv.entries[0]) is None


def test_selected_revocation_during_read(reader, monkeypatch):
    root, _ = reader
    (root/'book.epub').write_bytes(b'actual bytes')
    inv = inventory(reader)
    real = scan.observe_linux_usb_mount
    calls = []
    def revoke(**kwargs):
        calls.append(True)
        return real(**kwargs) if len(calls) == 1 else None
    monkeypatch.setattr(scan, 'observe_linux_usb_mount', revoke)
    assert selected(reader, inv, inv.entries[0]) is None
    assert len(calls) == 2


def test_selected_replacement_during_read(reader, monkeypatch):
    root, _ = reader
    book = root/'book.epub'; book.write_bytes(b'actual bytes')
    inv = inventory(reader)
    real = scan._regular_hash
    def swap(*args, **kwargs):
        result = real(*args, **kwargs)
        book.rename(root/'old'); book.write_bytes(b'actual bytes')
        return result
    monkeypatch.setattr(scan, '_regular_hash', swap)
    assert selected(reader, inv, inv.entries[0]) is None


def _epub(path, *, extra=None, opf=None):
    from zipfile import ZipFile, ZIP_DEFLATED
    with ZipFile(path, 'w', compression=ZIP_DEFLATED) as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        z.writestr('book.opf', opf or '<package><metadata><title>Titre témoin</title><creator>Auteur témoin</creator><meta property="belongs-to-collection">Série témoin</meta></metadata></package>')
        for name, value in (extra or {}).items(): z.writestr(name, value)


def review(reader, inv=None):
    from cifereca.core.device_usb_inventory_review import review_reader_entry
    root, binding = reader
    inv = inv if inv is not None else inventory(reader)
    return review_reader_entry(identity_id='A', binding=binding, mountpoint=root,
                               inventory=inv, entry=inv.entries[0])


@pytest.mark.parametrize('suffix', ['epub', 'kepub.epub'])
def test_documentary_epub_real_archive(reader, suffix):
    root, _ = reader
    _epub(root/f'book.{suffix}')
    result = review(reader)
    assert (result.status, result.observed_format, result.protection) == ('review', 'epub', 'not_detected')
    assert result.title == 'Titre témoin'
    assert result.authors == ('Auteur témoin',)
    assert result.declared_collections == ('Série témoin',)
    assert not hasattr(result, 'executable')


@pytest.mark.parametrize('name,data,status,fmt', [
    ('book.pdf', b'%PDF-1.7\n%%EOF', 'review', 'pdf'),
    ('book.pdf', b'%PDF-1.7\ntruncated', 'format_unverified', 'pdf'),
    ('book.epub', b'%PDF-1.7\n%%EOF', 'format_mismatch', 'pdf'),
    ('book.acsm', b'<fulfillmentToken><secret>private</secret></fulfillmentToken>', 'acsm_token', 'acsm'),
    ('book.acsm', b'<!DOCTYPE x [<!ENTITY e "a">]><fulfillmentToken>&e;</fulfillmentToken>', 'format_unverified', None),
    ('book.epub', b'not a book', 'format_unverified', None),
])
def test_documentary_format_and_tokens(reader, name, data, status, fmt):
    root, _ = reader
    (root/name).write_bytes(data)
    result = review(reader)
    assert (result.status, result.observed_format) == (status, fmt)
    assert result.protection == 'unknown'
    assert result.title is None
    assert 'private' not in repr(result)


@pytest.mark.parametrize('extra', [
    {'META-INF/rights.xml': '<license>private</license>'},
    {'META-INF/license.lcpl': 'private'},
    {'META-INF/encryption.xml': '<encryption><encrypteddata><encryptionmethod Algorithm="AES"/></encrypteddata></encryption>'},
])
def test_documentary_protected_refusal(reader, extra):
    root, _ = reader
    _epub(root/'book.epub', extra=extra)
    result = review(reader)
    assert (result.status, result.protection, result.title) == ('protection_reported', 'reported', None)


def test_documentary_unsafe_opf_refusal(reader):
    root, _ = reader
    _epub(root/'book.epub', opf='<!DOCTYPE package [<!ENTITY e "a">]><package><metadata><title>&e;</title></metadata></package>')
    assert review(reader).status == 'format_unverified'


def test_documentary_stale_selection(reader):
    root, _ = reader
    _epub(root/'book.epub')
    inv = inventory(reader)
    (root/'book.epub').write_bytes(b'changed')
    assert review(reader, inv).status == 'source_unverified'


def test_documentary_duplicate_zip_member(reader):
    from zipfile import ZipFile
    root, _ = reader
    path = root/'book.epub'
    _epub(path)
    with pytest.warns(UserWarning):
        with ZipFile(path, 'a') as z:
            z.writestr('book.opf', '<package/>')
    assert review(reader).status == 'archive_unverified'


def test_review_private_repr(reader):
    root, _ = reader
    _epub(root/'private.epub')
    inv = inventory(reader)
    assert 'private.epub' not in repr(inv)
    assert 'private.epub' not in repr(inv.entries[0])
    assert 'Titre témoin' not in repr(review(reader, inv))
