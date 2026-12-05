"""#8658: selected materialized evidence, without adding collection authority."""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from cifereca.core.agent_dossier import compose_agent_dossier
from cifereca.core.capture_vault import VaultError


def test_dossier_preserves_members_and_declared_coverage():
    raw = b"login=fixture password=secret-test\x00\xff"
    producer_manifest = b'{"coverage":"partial"}'
    selection = ("journal", "captures", "contracts", "versions")
    sources = {
        "journal": ("partial", {"raw.jsonl": raw, "manifest.json": producer_manifest}),
        "captures": ("not_authorized", {}),
        "contracts": ("available", {"plugin-dev-kit/README.md": b"fixture contract"}),
        "versions": ("unavailable", {}),
    }
    result = compose_agent_dossier(selection, sources, max_bytes=8192)
    assert result == compose_agent_dossier(tuple(reversed(selection)), sources, max_bytes=8192)
    with ZipFile(BytesIO(result)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["schema"] == "cifereca.agent-dossier/1"
        assert manifest["coverage_authority"] == "producer_declared"
        assert set(manifest["not_selected"]) == {"data", "context", "configuration", "source", "reproduction"}
        rows = {row["id"]: row for row in manifest["sections"]}
        assert rows["captures"] == {"id": "captures", "coverage": "not_authorized", "members": []}
        assert rows["versions"]["coverage"] == "unavailable"
        assert rows["journal"]["coverage"] == "partial"
        assert archive.read("sections/journal/raw.jsonl") == raw
        assert archive.read("sections/journal/manifest.json") == producer_manifest
        listed = {entry["path"] for row in rows.values() for entry in row["members"]}
        assert set(archive.namelist()) == listed | {"manifest.json", "README.txt"}
        for row in rows.values():
            for entry in row["members"]:
                data = archive.read(entry["path"])
                assert entry["bytes"] == len(data)
                assert entry["sha256"] == sha256(data).hexdigest()
        assert all(info.external_attr >> 16 == 0o600 for info in archive.infolist())


@pytest.mark.parametrize("selected, sections", [
    ((), {}),
    (("journal", "journal"), {"journal": ("empty", {})}),
    (("unknown",), {"unknown": ("empty", {})}),
    (("journal",), {}),
    (("journal",), {"journal": ("empty", {}), "captures": ("empty", {})}),
    (("journal",), {"journal": ("not_authorized", {"raw": b"secret"})}),
    (("journal",), {"journal": ("available", {})}),
    (("journal",), {"journal": ("invented", {})}),
    (("journal",), {"journal": ("partial", {"raw": "not bytes"})}),
])
def test_dossier_rejects_ambiguous_selection_or_coverage(selected, sections):
    with pytest.raises(VaultError, match="agent_dossier_invalid"):
        compose_agent_dossier(selected, sections, max_bytes=8192)


@pytest.mark.parametrize("members", [{"../escape": b"x"}, {"a": b"x", "a/b": b"y"}])
def test_dossier_uses_common_member_safety(members):
    with pytest.raises(VaultError, match="private_zip_invalid"):
        compose_agent_dossier(("journal",), {"journal": ("available", members)}, max_bytes=8192)


def test_dossier_uses_common_budgets_and_preserves_empty_state():
    with pytest.raises(VaultError, match="private_zip_limit"):
        compose_agent_dossier(("journal",), {"journal": ("available", {"raw": b"x" * 4097})}, max_bytes=1024)
    with pytest.raises(VaultError, match="private_zip_limit"):
        compose_agent_dossier(("journal",), {"journal": ("empty", {})}, max_bytes=16)
    result = compose_agent_dossier(("journal",), {"journal": ("empty", {})}, max_bytes=8192)
    with ZipFile(BytesIO(result)) as archive:
        assert json.loads(archive.read("manifest.json"))["sections"] == [
            {"id": "journal", "coverage": "empty", "members": []},
        ]
