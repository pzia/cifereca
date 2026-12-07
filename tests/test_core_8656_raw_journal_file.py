"""Global raw JSON uses the existing exclusive private publication primitive."""
import stat

import pytest

from cifereca.core.diagnostic_journal import export_raw_journal, write_raw_journal_file


def test_raw_file_preserves_actual_canonical_bytes(tmp_path):
    log = tmp_path / "cifereca.log"
    log.write_text("2026-12-07 06:00:00,000 ERROR cifereca [Worker] password=synthetic\n",
                   encoding="utf-8")
    raw = export_raw_journal(log)
    calls = []
    def read():
        calls.append(1)
        return export_raw_journal(log)
    dest = tmp_path / "export.json"
    assert write_raw_journal_file(read, dest) == dest
    assert dest.read_bytes() == raw
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600 and calls == [1]
    with pytest.raises(FileExistsError):
        write_raw_journal_file(lambda: b"other", dest)
    assert dest.read_bytes() == raw


@pytest.mark.parametrize("boundary", [1, 2, 3])
def test_raw_file_cancel_before_publication(tmp_path, boundary):
    checks, reads = [], []
    def cancelled():
        checks.append(1)
        return len(checks) >= boundary
    def read():
        reads.append(1)
        return b'{}'
    with pytest.raises(InterruptedError, match="journal_export_cancelled"):
        write_raw_journal_file(read, tmp_path / "raw.json", cancelled=cancelled)
    assert not list(tmp_path.iterdir())
    assert len(reads) == int(boundary != 1)


def test_raw_file_does_not_follow_destination_symlink(tmp_path):
    target = tmp_path / "keep"
    target.write_bytes(b"keep")
    dest = tmp_path / "raw.json"
    dest.symlink_to(target)
    with pytest.raises(FileExistsError):
        write_raw_journal_file(lambda: b"new", dest)
    assert dest.is_symlink() and target.read_bytes() == b"keep"
