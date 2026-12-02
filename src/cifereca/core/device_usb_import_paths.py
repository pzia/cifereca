"""Exact reserved #8188 final/temporary names; no ownership inference."""
from pathlib import Path
import re

_FINAL = re.compile(r"reader-import-v1-([0-9a-f]{64})(?:\.kepub)?\.epub\Z")


def reader_import_operation_for_path(relative: Path) -> str | None:
    if len(relative.parts) != 3 or relative.parts[1] != "manual":
        return None
    match = _FINAL.fullmatch(relative.name)
    return "manual-reader:" + match.group(1) if match else None


def reserved_reader_import_path(path: Path) -> bool:
    """Protect the journaled names from rename/retirement/migration.

    This is a conservative namespace hold, not a proof of publication. A
    published occurrence stays visible to ordinary catalogue/read consumers.
    """
    if len(path.parts) < 2 or path.parent.name != "manual":
        return False
    name = path.name
    if name.startswith('.') and name.endswith('.part'):
        name = name[1:-5]
    return _FINAL.fullmatch(name) is not None
