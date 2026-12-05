"""Bounded local ZIP export shared by technical capture consumers."""
from __future__ import annotations

from io import BytesIO
import os
import secrets
from pathlib import Path, PurePosixPath
import stat
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

from .capture_vault import VaultError


def build_capture_zip(members: dict[str, bytes], *, max_bytes: int,
                      compression=ZIP_DEFLATED) -> bytes:
    """Serialize a bounded set of relative members without filesystem reads."""
    if type(max_bytes) is not int or max_bytes <= 0 or type(members) is not dict:
        raise VaultError("private_zip_invalid")
    if compression not in (ZIP_DEFLATED, ZIP_STORED):
        raise VaultError("private_zip_invalid")
    if len(members) > 4096:
        raise VaultError("private_zip_limit")
    for name, body in members.items():
        if (type(name) is not str or not name or len(name) > 512
                or "\\" in name or "\x00" in name
                or any(part in ("", ".", "..") for part in name.split("/"))
                or PurePosixPath(name).is_absolute() or ":" in name
                or type(body) is not bytes):
            raise VaultError("private_zip_invalid")
    # ZIP members are files; no member may also be another member's parent.
    for name in members:
        parts = name.split("/")
        if any("/".join(parts[:index]) in members for index in range(1, len(parts))):
            raise VaultError("private_zip_invalid")
    if sum(map(len, members.values())) > max_bytes * 4:
        raise VaultError("private_zip_limit")
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, body in sorted(members.items()):
            member = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.compress_type = compression
            member.external_attr = 0o600 << 16
            archive.writestr(member, body)
    data = output.getvalue()
    if len(data) > max_bytes:
        raise VaultError("private_zip_limit")
    return data



def _open_parent(directory: Path):
    # Reject symlinks in every component and keep the directory FD through
    # exclusive publication. A normal user-selected 0755 folder is permitted.
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in directory.parts[1:]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _publish_private_zip(destination: Path, write, *, require_safe_parent=False,
                         before_publish=None) -> int:
    """Publish a ZIP written by a trusted callback, without buffering or replacing it.

    Callers own consent, format and content budgets. The parent stays anchored
    during writing and publication. OS errors are left to the caller's contract.
    """
    # Filename policy belongs to each caller (legacy sync reports may have
    # no .zip suffix); the public capture writer still requires it.
    if (not destination.is_absolute() or not destination.name
            or ".." in destination.parts):
        raise ValueError("private_zip_destination")
    folder_fd = None
    try:
        folder_fd = _open_parent(destination.parent)
        info = os.fstat(folder_fd)
        if (not stat.S_ISDIR(info.st_mode)
                or (require_safe_parent and (info.st_uid != os.getuid()
                                            or stat.S_IMODE(info.st_mode) & 0o022))):
            raise VaultError("private_zip_destination")
        temporary = ".cifereca-export-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW, 0o600, dir_fd=folder_fd)
        published = False
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                write(stream)
                stream.flush()
                os.fsync(stream.fileno())
                size = os.fstat(stream.fileno()).st_size
            if before_publish is not None:
                before_publish()
            os.link(temporary, destination.name, src_dir_fd=folder_fd,
                    dst_dir_fd=folder_fd, follow_symlinks=False)
            published = True
            os.fsync(folder_fd)
        except BaseException:
            if published:
                try:
                    os.unlink(destination.name, dir_fd=folder_fd)
                except OSError:
                    pass
            raise
        finally:
            os.unlink(temporary, dir_fd=folder_fd)
        return size
    finally:
        if folder_fd is not None:
            os.close(folder_fd)


def write_capture_zip(destination: Path, payload: bytes, *, confirmed=False,
                      max_bytes: int, require_safe_parent=False,
                      before_publish=None) -> int:
    """Exclusive private local write, only after explicit confirmation."""
    if confirmed is not True:
        raise VaultError("private_zip_confirmation_required")
    destination = Path(destination)
    if (not destination.is_absolute() or destination.suffix.lower() != ".zip"
            or ".." in destination.parts):
        raise VaultError("private_zip_destination")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise VaultError("private_zip_invalid")
    if type(payload) is bytes and not payload:
        raise VaultError("private_zip_invalid")
    if type(payload) is not bytes or len(payload) > max_bytes:
        raise VaultError("private_zip_limit")
    try:
        return _publish_private_zip(
            destination, lambda stream: stream.write(payload),
            require_safe_parent=require_safe_parent, before_publish=before_publish,
        )
    except VaultError:
        raise
    except FileExistsError as exc:
        raise VaultError("private_zip_exists") from exc
    except OSError as exc:
        # No path or OS exception text may appear in the UI/diagnostics.
        raise VaultError("private_zip_write_failed") from exc
