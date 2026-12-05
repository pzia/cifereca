from io import BytesIO
from zipfile import ZipFile

import pytest

from cifereca.plugin_api.capture_vault import (
    VaultError, build_capture_zip, write_capture_zip,
)


def test_private_zip_is_bounded_and_exclusive(tmp_path):
    payload = build_capture_zip({"trace.json": b'{"fixture":true}'}, max_bytes=4096)
    with ZipFile(BytesIO(payload)) as archive:
        assert archive.read("trace.json") == b'{"fixture":true}'
        assert archive.getinfo("trace.json").external_attr >> 16 == 0o600
    dest = tmp_path / "capture.zip"
    with pytest.raises(VaultError, match="private_zip_confirmation_required"):
        write_capture_zip(dest, payload, max_bytes=4096)
    assert not dest.exists()
    assert write_capture_zip(dest, payload, confirmed=True, max_bytes=4096) == len(payload)
    assert dest.stat().st_mode & 0o777 == 0o600
    with pytest.raises(VaultError, match="private_zip_exists"):
        write_capture_zip(dest, payload, confirmed=True, max_bytes=4096)
    assert dest.read_bytes() == payload
    alias = tmp_path / "alias.zip"
    alias.symlink_to(dest)
    with pytest.raises(VaultError, match="private_zip_exists"):
        write_capture_zip(alias, payload, confirmed=True, max_bytes=4096)
    assert dest.read_bytes() == payload


@pytest.mark.parametrize("name", ["../secret", "/absolute", "a/../b", "a//b", "a\\b"])
def test_zip_rejects_unsafe_members(name):
    with pytest.raises(VaultError, match="private_zip_invalid"):
        build_capture_zip({name: b"fictional"}, max_bytes=4096)


def test_zip_rejects_oversized_input_and_output(tmp_path):
    with pytest.raises(VaultError, match="private_zip_limit"):
        build_capture_zip({"trace.json": b"x" * 4097}, max_bytes=1024)
    with pytest.raises(VaultError, match="private_zip_limit"):
        build_capture_zip({"trace.json": b"x"}, max_bytes=16)
    dest = tmp_path / "capture.zip"
    with pytest.raises(VaultError, match="private_zip_limit"):
        write_capture_zip(dest, b"x" * 17, confirmed=True, max_bytes=16)
    assert not dest.exists()


def test_shared_writer_refuses_intermediate_symlink_and_strict_unsafe_directory(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    nested = actual / "nested"
    nested.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    with pytest.raises(VaultError, match="private_zip_write_failed"):
        write_capture_zip(alias / "nested" / "test.zip", b"fixture", confirmed=True, max_bytes=4096)
    assert not list(nested.iterdir())
    nested.chmod(0o777)
    try:
        with pytest.raises(VaultError, match="private_zip_destination"):
            write_capture_zip(nested / "test.zip", b"fixture", confirmed=True, max_bytes=4096,
                              require_safe_parent=True)
    finally:
        nested.chmod(0o700)
    assert not list(nested.iterdir())


@pytest.mark.parametrize("budget", [True, 1.0, 0, -1, None])
def test_private_zip_writer_rejects_invalid_budget(tmp_path, budget):
    with pytest.raises(VaultError, match="private_zip_invalid"):
        write_capture_zip(tmp_path / "capture.zip", b"x", confirmed=True,
                          max_bytes=budget)
    assert not list(tmp_path.iterdir())


def test_private_zip_writer_rejects_empty_payload(tmp_path):
    with pytest.raises(VaultError, match="private_zip_invalid"):
        write_capture_zip(tmp_path / "capture.zip", b"", confirmed=True, max_bytes=4096)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("names", [("a", "a/b"), ("a/b/c", "a"), ("a/b", "a/b/c")])
def test_private_zip_rejects_file_directory_collisions(names):
    with pytest.raises(VaultError, match="private_zip_invalid"):
        build_capture_zip(dict.fromkeys(names, b"fixture"), max_bytes=4096)


def test_private_zip_shared_directory_is_valid_and_deterministic():
    members = {"a/b": b"one", "a/c": b"two", "ab": b"three"}
    payload = build_capture_zip(members, max_bytes=4096)
    assert payload == build_capture_zip(dict(reversed(list(members.items()))), max_bytes=4096)
    with ZipFile(BytesIO(payload)) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == members


def test_private_zip_mode_is_exact_under_restrictive_umask(tmp_path):
    import os

    payload = build_capture_zip({"trace.json": b"fixture"}, max_bytes=4096)
    destination = tmp_path / "capture.zip"
    old_mask = os.umask(0o277)
    try:
        write_capture_zip(destination, payload, confirmed=True, max_bytes=4096)
    finally:
        os.umask(old_mask)
    assert destination.stat().st_mode & 0o777 == 0o600
    assert destination.read_bytes() == payload


def test_streamed_zip_cancellation_and_failure_leave_no_file(tmp_path):
    from cifereca.core.capture_export import _publish_private_zip

    destination = tmp_path / "stream.zip"

    def write(stream):
        with ZipFile(stream, "w") as archive:
            archive.writestr("one.txt", b"fixture")

    def cancel():
        raise InterruptedError("cancelled")

    def fail(stream):
        stream.write(b"partial fixture")
        raise OSError("write failed")

    with pytest.raises(InterruptedError, match="cancelled"):
        _publish_private_zip(destination, write, before_publish=cancel)
    assert not list(tmp_path.iterdir())
    with pytest.raises(OSError, match="write failed"):
        _publish_private_zip(destination, fail)
    assert not list(tmp_path.iterdir())
    assert _publish_private_zip(destination, write) == destination.stat().st_size
    with ZipFile(destination) as archive:
        assert archive.read("one.txt") == b"fixture"
    with pytest.raises(FileExistsError):
        _publish_private_zip(destination, write)
    assert list(tmp_path.iterdir()) == [destination]


def test_streamed_zip_failed_directory_sync_rolls_back(tmp_path, monkeypatch):
    import os
    import stat
    from cifereca.core.capture_export import _publish_private_zip

    fsync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory sync failed")
        return fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory)
    with pytest.raises(OSError, match="directory sync failed"):
        _publish_private_zip(tmp_path / "stream.zip", lambda stream: stream.write(b"fixture"))
    assert not list(tmp_path.iterdir())


def test_daily_journal_publication_preserves_reader_and_raw_values(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from cifereca.core import diagnostic_journal_zip as journal
    from cifereca.journal_zip_contract import DAILY_MEMBERS, read_raw_journal_zip

    events = [{"timestamp": "2026-10-29T09:00:00+00:00", "message": "login=fixture password=secret-test"}]
    monkeypatch.setattr(journal, "_events", lambda _path: (events, ["rotation_1_missing"], False))
    dest = journal.export_daily_journal_zip(
        tmp_path / "fixture.log", tmp_path / "day.zip",
        now=datetime(2026, 10, 29, tzinfo=timezone.utc), zone_name="UTC",
    )
    assert dest.stat().st_mode & 0o777 == 0o600
    with ZipFile(dest) as archive:
        assert set(archive.namelist()) == DAILY_MEMBERS
    document = read_raw_journal_zip(dest, allow_legacy=False)
    assert document["events"] == events
    assert document["coverage"] == "partial"
    assert document["atomic"] is False


def test_daily_journal_rejects_symlink_parent(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from cifereca.core import diagnostic_journal_zip as journal

    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    monkeypatch.setattr(journal, "_events", lambda _path: ([], [], False))
    with pytest.raises(OSError):
        journal.export_daily_journal_zip(
            tmp_path / "fixture.log", alias / "day.zip",
            now=datetime(2026, 10, 29, tzinfo=timezone.utc), zone_name="UTC",
        )
    assert not list(actual.iterdir())


def _session_export_fixture():
    journal = {
        "format": "cifereca-capture-session-journal", "raw": b'{"fixture":true}\n',
        "coverage": "complete", "started_at_utc": "2026-10-29T08:00:00+00:00",
        "finished_at_utc": "2026-10-29T09:00:00+00:00", "session_ref": "a" * 32,
        "process_id": 1, "record_count": 1, "omitted_records": 0,
    }
    http = {"schema": "cifereca.http-trace/1", "exchanges": [{
        "exchange_ref": "b" * 32,
        "request_body": {"state": "complete", "data": b""},
        "response_body": {"state": "complete", "data": b"<html>fixture</html>",
                          "representation": "httpx_buffered_content"},
        "response": {"headers": [["Content-Type", "text/html; charset=utf-8"]]},
    }]}
    return journal, http


def test_capture_session_publication_preserves_validator(tmp_path):
    from cifereca.core.capture_session_export import export_capture_session, validate_capture_session

    journal, http = _session_export_fixture()
    dest = export_capture_session(tmp_path, journal=journal, http_snapshot=http, app_exit_code=0)
    assert dest.stat().st_mode & 0o777 == 0o600
    assert validate_capture_session(dest)["status"] == "valid"
    with ZipFile(dest) as archive:
        assert archive.read("logs/journal.jsonl") == journal["raw"]
        ref = http["exchanges"][0]["exchange_ref"]
        assert archive.read(f"html/{ref}.html") == b"<html>fixture</html>"
        assert archive.read(f"http/bodies/{ref}-response.bin") == b"<html>fixture</html>"


def test_capture_session_refuses_parent_replaced_after_preflight(tmp_path, monkeypatch):
    from cifereca.core import capture_session_export as session

    chosen = tmp_path / "chosen"
    chosen.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    moved = tmp_path / "moved"
    journal, http = _session_export_fixture()
    original = session._http_members

    def swap_parent(snapshot):
        result = original(snapshot)
        chosen.rename(moved)
        chosen.symlink_to(other, target_is_directory=True)
        return result

    monkeypatch.setattr(session, "_http_members", swap_parent)
    with pytest.raises(OSError):
        session.export_capture_session(chosen, journal=journal, http_snapshot=http, app_exit_code=0)
    assert not list(other.iterdir())
    assert not list(moved.iterdir())
