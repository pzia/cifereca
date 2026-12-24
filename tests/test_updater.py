from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace
import zipfile
from pathlib import Path

import pytest

from cifereca import updater


def _mini_project(root: Path, version: str = "9.9.9") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text(version + "\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        f'''[project]\nname = "cifereca"\nversion = "{version}"\nrequires-python = ">=3.11"\n\n[project.scripts]\ncifereca = "x:main"\ncifereca-cli = "x:main"\ncifereca-update = "x:main"\n''',
        encoding="utf-8",
    )
    (root / "x.py").write_text("def main(): return 0\n", encoding="utf-8")
    return root


def test_cifereca_python_launcher_tracks_active_release_and_preserves_argv(
    tmp_path, monkeypatch,
):
    root = tmp_path / "install root ' space"
    bindir = tmp_path / "custom bin"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(bindir))
    releases = [root / "releases" / name for name in ("release A", "release B")]
    for name, release in zip(("A", "B"), releases):
        executable = release / ".venv" / "bin" / "python"
        executable.parent.mkdir(parents=True)
        executable.write_text(
            "#!/bin/sh\n"
            f'printf "%s\n" "{name}" "$@"\n'
            'if [ "$1" = "--fail" ]; then exit 23; fi\n',
            encoding="utf-8",
        )
        executable.chmod(0o755)

    updater._replace_symlink(root / "current", releases[0])
    published = updater._write_launchers(root)
    launcher = bindir / "cifereca-python"
    assert published["cifereca-python"] == str(launcher)
    original = launcher.read_bytes()

    args = ["-c", "print(42)", "with spaces", "dollar$ and ; semicolon"]
    first = subprocess.run([str(launcher), *args], capture_output=True, text=True)
    assert first.returncode == 0
    assert first.stdout.splitlines() == ["A", *args]
    assert subprocess.run([str(launcher), "--fail"]).returncode == 23

    updater._replace_symlink(root / "current", releases[1])
    second = subprocess.run([str(launcher), *args], capture_output=True, text=True)
    assert second.returncode == 0
    assert second.stdout.splitlines() == ["B", *args]
    updater._replace_symlink(root / "current", releases[0])
    assert subprocess.run([str(launcher)], capture_output=True, text=True).stdout == "A\n"
    assert launcher.read_bytes() == original


def test_cifereca_python_refuses_missing_or_broken_active_release(
    tmp_path, monkeypatch,
):
    root = tmp_path / "uninstalled runtime"
    bindir = tmp_path / "bin"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(bindir))
    launcher = Path(updater._write_launchers(root)["cifereca-python"])
    for target in (None, root / "releases" / "missing"):
        if target:
            updater._replace_symlink(root / "current", target)
        outcome = subprocess.run(
            [str(launcher), "-c", "print('must not run')"],
            capture_output=True, text=True,
        )
        assert outcome.returncode == 127
        assert outcome.stdout == ""
        assert "active interpreter unavailable" in outcome.stderr

    release = root / "releases" / "present"
    (release / ".venv" / "bin").mkdir(parents=True)
    updater._replace_symlink(root / "current", release)
    assert subprocess.run([str(launcher)], capture_output=True).returncode == 127


def test_update_dry_run_does_not_create_install_root(tmp_path, monkeypatch):
    source = _mini_project(tmp_path / "src")
    target = tmp_path / "runtime"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(target))
    result = updater.install_source(source, python=os.sys.executable, dry_run=True)
    assert result["version"] == "9.9.9"
    assert result["dry_run"] is True
    assert not target.exists()


def test_archive_rejects_path_traversal(tmp_path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Project/pyproject.toml", "[project]\nname='cifereca'\nversion='1.0.0'\n")
        z.writestr("Project/../../escape", "x")
    with pytest.raises(updater.UpdateError):
        with pytest.MonkeyPatch.context():
            updater.install_archive(archive, dry_run=True)


def test_archive_verified_bytes_converge_on_install_source(tmp_path, monkeypatch):
    source = _mini_project(tmp_path / "source")
    manifest = source / "src" / "cifereca" / "plugin-release.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"packages":{"org.test":{"version":"1"}}}')
    (source / "src" / "plugins").mkdir()
    (source / "src" / "plugins" / "example.txt").write_text("plugin")
    (source / "offline-wheels").mkdir()
    (source / "offline-wheels" / "example.whl").write_bytes(b"fixture")
    archive = tmp_path / "release.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for path in source.rglob("*"):
            if path.is_file():
                z.write(path, "project/" + path.relative_to(source).as_posix())
    expected = updater.hashlib.sha256(archive.read_bytes()).hexdigest()
    extract = updater._extract_release
    def replace_original_before_extraction(snapshot, staging):
        assert snapshot != archive
        archive.write_bytes(b"replaced")
        return extract(snapshot, staging)
    monkeypatch.setattr(updater, "_extract_release", replace_original_before_extraction)
    def install(extracted, **kwargs):
        assert (extracted / "VERSION").read_text().strip() == "9.9.9"
        assert kwargs["provenance"] == {
            "type": "archive", "sha256": expected, "verification": "caller_supplied_digest",
        }
        assert kwargs["backup_persistent"] is True
        assert kwargs["dry_run"] is True
        return {"ok": True}
    monkeypatch.setattr(updater, "install_source", install)
    assert updater.install_archive(archive, expected_sha256=expected.upper(), dry_run=True)["ok"]


def test_archive_digest_failure_precedes_extraction_and_install(tmp_path, monkeypatch):
    archive = tmp_path / "release.zip"
    archive.write_bytes(b"not the expected bytes")
    monkeypatch.setattr(updater, "_extract_release", lambda *a: pytest.fail("extraction"))
    monkeypatch.setattr(updater, "install_source", lambda *a, **k: pytest.fail("install"))
    for digest, message in (("x", "SHA256 attendu"), ("a" * 64, "empreinte attendue")):
        with pytest.raises(updater.UpdateError, match=message):
            updater.install_archive(archive, expected_sha256=digest, dry_run=True)


def test_archive_cli_requires_signature_even_with_digest(tmp_path, monkeypatch, capsys):
    archive = tmp_path / "archive.zip"
    archive.write_bytes(b"fixture")
    digest = updater.hashlib.sha256(archive.read_bytes()).hexdigest()
    monkeypatch.setattr(updater, "_extract_release", lambda *a: pytest.fail("extraction"))
    monkeypatch.setattr(updater, "install_source", lambda *a, **k: pytest.fail("install"))
    assert updater.main([str(archive), "--expected-sha256", digest, "--dry-run", "--json"]) == 1
    assert updater.json.loads(capsys.readouterr().out)["ok"] is False


def _official_zip_fixture(tmp_path):
    source = _mini_project(tmp_path / "official")
    manifest = source / "src/cifereca/plugin-release.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"release":"9.9.9","packages":{"org.test":{"version":"1"}}}')
    package = source / "src/plugins/test/cifereca-plugin.json"
    package.parent.mkdir(parents=True)
    package.write_text('{"package":{"id":"org.test","version":"1"}}')
    wheel = source / "offline-wheels/cifereca-9.9.9-py3-none-any.whl"
    wheel.parent.mkdir()
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("cifereca/_build_identity.json", updater.json.dumps({
            "commit_sha": "b" * 40, "build_version": "9.9.9", "origin": "git_clean_checkout",
        }))
    archive = tmp_path / "official.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for path in source.rglob("*"):
            if path.is_file():
                z.write(path, "project/" + path.relative_to(source).as_posix())
    bundle = archive.with_name(archive.name + ".sigstore.json")
    bundle.write_text("synthetic bundle")
    return archive, bundle


@pytest.mark.parametrize("valid", [True, False])
def test_official_zip_cli_verifies_private_copy_and_fixed_signer(
    tmp_path, monkeypatch, capsys, valid,
):
    archive, bundle = _official_zip_fixture(tmp_path)
    original = archive.read_bytes()
    monkeypatch.setattr(updater.shutil, "which", lambda name: "/fixture/" + name)
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)
    calls = []

    def cosign(command, **kwargs):
        calls.append(command)
        assert command[:2] == ["/fixture/cosign", "verify-blob"]
        assert Path(command[2]).read_bytes() == original
        assert Path(command[2]) != archive
        assert Path(command[4]).read_text() == "synthetic bundle"
        assert Path(command[4]) != bundle
        assert command[command.index("--certificate-github-workflow-repository") + 1] == "pzia/cifereca"
        pattern = command[command.index("--certificate-identity-regexp") + 1]
        assert updater.re.fullmatch(pattern, "https://github.com/pzia/cifereca/.github/workflows/release.yml@refs/heads/main")
        assert not updater.re.fullmatch(pattern, "https://github.com/other/cifereca/.github/workflows/release.yml@refs/heads/main")
        assert not updater.re.fullmatch(pattern, "https://github.com/pzia/cifereca/.github/workflows/pr-ci.yml@refs/heads/main")
        assert kwargs["timeout"] == 120
        archive.write_bytes(b"replaced after copy")
        return SimpleNamespace(returncode=0 if valid else 1, stdout="", stderr="fixture")
    monkeypatch.setattr(updater, "_run_bounded_process", cosign)
    if not valid:
        monkeypatch.setattr(updater, "_extract_release", lambda *a: pytest.fail("unverified extraction"))
    assert updater.main([str(archive), "--dry-run", "--json"]) == int(not valid)
    value = updater.json.loads(capsys.readouterr().out)
    assert len(calls) == 1
    if valid:
        assert value["provenance"] == {
            "type": "archive", "sha256": updater.hashlib.sha256(original).hexdigest(),
            "verification": "official_sigstore", "commit": "b" * 40,
        }
    else:
        assert value["ok"] is False
        assert "Signature officielle" in value["error"]["message"]


def test_archive_rejects_windows_drive_paths():
    info = zipfile.ZipInfo("C:/escape.txt")
    with pytest.raises(updater.UpdateError, match="Chemin interdit"):
        updater._safe_member(info)


def test_archive_resource_limits_are_enforced(tmp_path, monkeypatch):
    archive = tmp_path / "oversized.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Project/pyproject.toml", "[project]\nname='cifereca'\nversion='1.0.0'\n")
        z.writestr("Project/a", "a")
        z.writestr("Project/b", "b")

    monkeypatch.setattr(updater, "MAX_RELEASE_FILES", 2)
    with pytest.raises(updater.UpdateError, match="nombre de fichiers"):
        updater.install_archive(archive, dry_run=True)

    monkeypatch.setattr(updater, "MAX_RELEASE_FILES", 20000)
    monkeypatch.setattr(updater, "MAX_RELEASE_UNCOMPRESSED_BYTES", 16)
    with pytest.raises(updater.UpdateError, match="après extraction"):
        updater.install_archive(archive, dry_run=True)


def test_create_venv_prefers_offline_core_wheelhouse(tmp_path, monkeypatch):
    release = _mini_project(tmp_path / "release")
    wheelhouse = release / "offline-wheels"
    wheelhouse.mkdir()
    (wheelhouse / "cifereca-9.9.9-py3-none-any.whl").write_bytes(b"wheel")
    from cifereca.wheelhouse_quarantine import attest_wheelhouse
    attest_wheelhouse(wheelhouse, core_version="9.9.9")

    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        command = [str(value) for value in command]
        commands.append(command)
        if command[1:3] == ["-m", "venv"]:
            py = release / ".venv" / "bin" / "python"
            py.parent.mkdir(parents=True)
            py.write_text("", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(updater.subprocess, "run", fake_run)

    venv = updater._create_venv(release, os.sys.executable)

    assert venv == release / ".venv"
    assert len(commands) == 2
    pip = commands[1]
    assert pip[:4] == [str(release / ".venv" / "bin" / "python"), "-m", "pip", "install"]
    assert "--no-index" in pip
    assert "--find-links" in pip
    assert pip[pip.index("--find-links") + 1] == str(wheelhouse)
    assert "--ignore-installed" in pip
    assert "cifereca==9.9.9" in pip
    assert str(release) not in pip


def test_create_venv_refuses_missing_wheelhouse_before_any_mutation(tmp_path, monkeypatch):
    """No managed source install may bypass the configured third-party wheel age gate."""
    release = _mini_project(tmp_path / "release")

    def unexpected_run(*args, **kwargs):
        pytest.fail("missing wheelhouse reached venv creation or pip")

    monkeypatch.setattr(updater.subprocess, "run", unexpected_run)
    with pytest.raises(updater.UpdateError, match="dependency_provenance_unavailable"):
        updater._create_venv(release, os.sys.executable)
    assert not (release / ".venv").exists()


def test_create_venv_refuses_unattested_wheelhouse_before_venv_mutation(tmp_path, monkeypatch):
    release = _mini_project(tmp_path / "release")
    wheelhouse = release / "offline-wheels"
    wheelhouse.mkdir()
    (wheelhouse / "cifereca-9.9.9-py3-none-any.whl").write_bytes(b"wheel")

    def unexpected_run(*args, **kwargs):
        pytest.fail("unattested wheel reached subprocess/venv")

    monkeypatch.setattr(updater.subprocess, "run", unexpected_run)
    with pytest.raises(updater.UpdateError, match="dependency_provenance_unavailable"):
        updater._create_venv(release, os.sys.executable)
    assert not (release / ".venv").exists()


def test_atomic_current_switch_and_previous(tmp_path, monkeypatch):
    source1 = _mini_project(tmp_path / "src1", "1.0.0")
    source2 = _mini_project(tmp_path / "src2", "2.0.0")
    root = tmp_path / "runtime"
    bindir = tmp_path / "bin"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(bindir))

    def fake_create_venv(release: Path, python: str):
        b = release / ".venv" / "bin"
        b.mkdir(parents=True)
        for name in updater.PUBLIC_COMMANDS:
            p = b / name
            p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            p.chmod(0o755)
        (b / "python").write_text("", encoding="utf-8")
        return release / ".venv"

    monkeypatch.setattr(updater, "_create_venv", fake_create_venv)
    monkeypatch.setattr(updater, "_smoke", lambda release: None)
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)

    first = updater.install_source(source1)
    first_current = Path(first["current"])
    second = updater.install_source(source2)
    assert Path(second["current"]).name.startswith("2.0.0-")
    assert Path(second["previous"]).resolve() == first_current.resolve()
    launcher = bindir / "cifereca"
    assert launcher.is_file()
    assert "/current/.venv/bin/cifereca" in launcher.read_text(encoding="utf-8")


def test_rollback_repoints_current(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    bindir = tmp_path / "bin"
    releases = root / "releases"
    a = releases / "1.0.0-a"
    b = releases / "2.0.0-b"
    for release in (a, b):
        (release / ".venv" / "bin").mkdir(parents=True)
    root.mkdir(parents=True, exist_ok=True)
    (root / "current").symlink_to(os.path.relpath(b, root))
    (root / "previous").symlink_to(os.path.relpath(a, root))
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(bindir))
    monkeypatch.setattr(updater, "_smoke", lambda release: None)
    result = updater.rollback()
    assert Path(result["current"]).resolve() == a.resolve()


@pytest.mark.parametrize(("managed_current", "managed_target"), [(True, False), (False, True), (True, True)])
def test_rollback_cannot_claim_success_without_managed_plugin_restoration(
    tmp_path, monkeypatch, managed_current, managed_target,
):
    """No Core pointer may move when either generation declares managed plugins."""
    root = tmp_path / "runtime"
    releases = root / "releases"
    previous = releases / "1.0.0-a"
    current = releases / "2.0.0-b"
    for release in (previous, current):
        (release / ".venv" / "bin").mkdir(parents=True)
    manifest = '{"schema": 1, "packages": {"org.test": {"version": "0.1.0"}}}\n'
    for release, managed in ((current, managed_current), (previous, managed_target)):
        if managed:
            folder = release / "src" / "cifereca"
            folder.mkdir(parents=True)
            (folder / "plugin-release.json").write_text(manifest, encoding="utf-8")
    root.mkdir(parents=True, exist_ok=True)
    (root / "current").symlink_to(os.path.relpath(current, root))
    (root / "previous").symlink_to(os.path.relpath(previous, root))
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr(updater, "_smoke", lambda _release: pytest.fail("unsafe rollback reached smoke"))
    with pytest.raises(updater.UpdateError, match="Rollback Core \\+ plugins indisponible"):
        updater.rollback()
    assert updater._symlink_target(root / "current").resolve() == current.resolve()
    assert updater._symlink_target(root / "previous").resolve() == previous.resolve()
    assert not (tmp_path / "bin").exists()


def test_rollback_cli_reports_error_without_moving_managed_core(tmp_path, monkeypatch, capsys):
    root = tmp_path / "runtime"
    a = root / "releases" / "1.0.0-a"
    b = root / "releases" / "2.0.0-b"
    for release in (a, b):
        (release / ".venv" / "bin").mkdir(parents=True)
    path = b / "src" / "cifereca" / "plugin-release.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"schema": 1, "packages": {"org.test": {"version": "0.1.0"}}}\n',
        encoding="utf-8",
    )
    root.mkdir(parents=True, exist_ok=True)
    (root / "current").symlink_to(os.path.relpath(b, root))
    (root / "previous").symlink_to(os.path.relpath(a, root))
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    assert updater.main(["--rollback", "--json"]) == 1
    result = updater.json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert result["error"]["code"] == "update_error"
    assert "snapshot restaurable" in result["error"]["message"]
    assert updater._symlink_target(root / "current").resolve() == b.resolve()


def test_github_dry_run_resolves_sha_without_mutating_runtime(tmp_path, monkeypatch):
    target = tmp_path / "runtime"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(target))
    monkeypatch.setattr(updater.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)

    def fake_run(command, **kwargs):
        command = [str(x) for x in command]
        if command[1:3] == ["api", "repos/pzia/cifereca/commits/main"]:
            return SimpleNamespace(returncode=0, stdout="a" * 40 + "\n", stderr="")
        if command[1:3] == ["repo", "clone"]:
            source = Path(command[4])
            _mini_project(source, "9.9.9")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "fetch" in command or "checkout" in command:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rev-parse" in command:
            return SimpleNamespace(returncode=0, stdout="a" * 40 + "\n", stderr="")
        raise AssertionError(command)

    monkeypatch.setattr(updater.subprocess, "run", fake_run)
    result = updater.install_github("main", dry_run=True, python=os.sys.executable)

    assert result["dry_run"] is True
    assert result["github_commit"] == "a" * 40
    assert result["github_repository"] == "pzia/cifereca"
    assert result["provenance"]["ref"] == "main"
    assert not target.exists()


@pytest.mark.parametrize(
    ("ref", "api_ref"),
    [
        ("v0.9.44-dev.1", "v0.9.44-dev.1"),
        ("refs/tags/v0.9.44-dev.1", "v0.9.44-dev.1"),
        ("b" * 40, "b" * 40),
    ],
)
def test_github_dry_run_accepts_tags(tmp_path, monkeypatch, ref, api_ref):
    target = tmp_path / "runtime"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(target))
    monkeypatch.setattr(updater.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)

    def fake_run(command, **kwargs):
        command = [str(x) for x in command]
        if command[1:3] == ["api", f"repos/pzia/cifereca/commits/{api_ref}"]:
            return SimpleNamespace(returncode=0, stdout="b" * 40 + "\n", stderr="")
        if command[1:3] == ["repo", "clone"]:
            source = Path(command[4])
            _mini_project(source, "9.9.9")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "fetch" in command or "checkout" in command:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rev-parse" in command:
            return SimpleNamespace(returncode=0, stdout="b" * 40 + "\n", stderr="")
        raise AssertionError(command)

    monkeypatch.setattr(updater.subprocess, "run", fake_run)
    result = updater.install_github(ref, dry_run=True, python=os.sys.executable)

    assert result["github_ref"] == ref
    assert result["github_commit"] == "b" * 40
    assert result["provenance"]["ref"] == ref
    assert result["provenance"]["commit"] == "b" * 40
    assert not target.exists()


def test_backup_persistent_state_copies_db_config_and_plugins(tmp_path, monkeypatch):
    config_home = tmp_path / "config-home"
    data_home = tmp_path / "data-home"
    state_home = tmp_path / "state-home"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))

    cfg = updater.config_dir()
    (cfg / "config.json").write_text('{"ok": true}\n', encoding="utf-8")
    db = updater.database_file()
    with updater.sqlite3.connect(db) as conn:
        conn.execute("create table sample(value text)")
        conn.execute("insert into sample values ('kept')")
    plugins = updater.data_dir() / "plugins"
    plugins.mkdir(parents=True)
    (plugins / "state.json").write_text('{"active": true}\n', encoding="utf-8")

    backup = updater._backup_persistent_state("abc123")

    assert (backup / "config" / "config.json").is_file()
    assert (backup / "plugins" / "state.json").is_file()
    with updater.sqlite3.connect(backup / "library.sqlite3") as conn:
        assert conn.execute("select value from sample").fetchone()[0] == "kept"
    metadata = (backup / "backup.json").read_text(encoding="utf-8")
    assert "abc123" in metadata



def _release_with_plugin_manifest(root: Path, version: str = "9.9.9") -> Path:
    source = _mini_project(root, version)
    manifest_dir = source / "src" / "cifereca"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "plugin-release.json").write_text(
        '{"schema":1,"release":"' + version + '","packages":{"org.test":{"version":"2.0.0"}}}\n',
        encoding="utf-8",
    )
    plugins = source / "src" / "plugins" / "test"
    plugins.mkdir(parents=True)
    (plugins / "cifereca-plugin.json").write_text("{}\n", encoding="utf-8")
    scripts = source / "scripts"
    scripts.mkdir()
    (scripts / "package-dev-snapshot.py").write_text("# fixture\n", encoding="utf-8")
    return source


def test_standard_update_applies_release_plugins_after_core_switch(tmp_path, monkeypatch):
    source = _release_with_plugin_manifest(tmp_path / "source")
    root = tmp_path / "runtime"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)

    def fake_venv(release, python):
        bindir = release / ".venv" / "bin"
        bindir.mkdir(parents=True)
        for name in (*updater.PUBLIC_COMMANDS, updater.DEV_COMMAND):
            path = bindir / name
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(0o755)
        (bindir / "python").write_text("", encoding="utf-8")
        return release / ".venv"

    monkeypatch.setattr(updater, "_create_venv", fake_venv)
    monkeypatch.setattr(updater, "_smoke", lambda release: {})
    monkeypatch.setattr(updater, "_smoke_restored_plugins", lambda release, transaction: {"plugin_count": 0})
    snapshot = tmp_path / "snapshot.zip"

    def fake_build(release, destination):
        snapshot.write_bytes(b"snapshot")
        return snapshot

    applied = []
    monkeypatch.setattr(updater, "_build_release_plugin_snapshot", fake_build)
    monkeypatch.setattr(updater, "_snapshot_package_ids", lambda _snapshot: ["org.test"])
    monkeypatch.setattr(
        updater,
        "_apply_release_plugin_snapshot",
        lambda release, snap: applied.append((release, snap)) or {"ok": True, "plugins": ["org.test"]},
    )

    result = updater.install_source(source)
    assert applied
    assert applied[0][0].resolve() == Path(result["current"]).resolve()
    assert applied[0][1] == snapshot
    assert result["plugins"]["plugins"] == ["org.test"]


def test_plugin_upgrade_failure_restores_previous_core(tmp_path, monkeypatch):
    old = tmp_path / "runtime" / "releases" / "1.0.0-old"
    (old / ".venv" / "bin").mkdir(parents=True)
    root = tmp_path / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    (root / "current").symlink_to(os.path.relpath(old, root))
    source = _release_with_plugin_manifest(tmp_path / "source", "2.0.0")
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)
    packages = updater._plugin_packages_root()
    _write_plugin_package(packages, "org.test", "1.0.0", b"before failure", None)

    def fake_venv(release, python):
        bindir = release / ".venv" / "bin"
        bindir.mkdir(parents=True)
        for name in (*updater.PUBLIC_COMMANDS, updater.DEV_COMMAND):
            path = bindir / name
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(0o755)
        (bindir / "python").write_text("", encoding="utf-8")
        return release / ".venv"

    monkeypatch.setattr(updater, "_create_venv", fake_venv)
    monkeypatch.setattr(updater, "_smoke", lambda release: {})
    monkeypatch.setattr(updater, "_smoke_restored_plugins", lambda release, transaction: {"plugin_count": 0})
    monkeypatch.setattr(updater, "_build_release_plugin_snapshot", lambda release, dest: tmp_path / "snapshot.zip")
    monkeypatch.setattr(updater, "_snapshot_package_ids", lambda _snapshot: ["org.test"])

    def fail_after_mutation(*_):
        updater.shutil.rmtree(packages / "org.test")
        _write_plugin_package(packages, "org.test", "1.0.0", b"partial mutation", "1.0.0")
        raise updater.UpdateError("plugin failed")

    monkeypatch.setattr(updater, "_apply_release_plugin_snapshot", fail_after_mutation)

    with pytest.raises(updater.UpdateError, match="plugin failed"):
        updater.install_source(source)
    assert updater._symlink_target(root / "current").resolve() == old.resolve()
    assert (packages / "org.test" / "1.0.0" / "payload.bin").read_bytes() == b"before failure"
    assert updater.json.loads((packages / "org.test" / "current.json").read_text())["active"] is None


def test_release_without_plugin_manifest_keeps_core_only_update_contract(tmp_path):
    source = _mini_project(tmp_path / "source")
    assert updater._release_plugin_manifest(source) == {}


def _write_plugin_package(root: Path, package_id: str, version: str, payload: bytes, active):
    package = root / package_id
    (package / version).mkdir(parents=True, exist_ok=True)
    (package / version / "payload.bin").write_bytes(payload)
    (package / "current.json").write_text(
        updater.json.dumps({"active": active}) + "\n", encoding="utf-8",
    )


def _patch_fake_runtime(monkeypatch):
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)

    def fake_venv(release, python):
        bindir = release / ".venv" / "bin"
        bindir.mkdir(parents=True)
        for name in (*updater.PUBLIC_COMMANDS, updater.DEV_COMMAND):
            path = bindir / name
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(0o755)
        (bindir / "python").write_text("", encoding="utf-8")
        return release / ".venv"

    monkeypatch.setattr(updater, "_create_venv", fake_venv)
    monkeypatch.setattr(updater, "_smoke", lambda release: {})
    monkeypatch.setattr(updater, "_smoke_restored_plugins", lambda release, transaction: {"plugin_count": 0})
    monkeypatch.setattr(
        updater,
        "_build_release_plugin_snapshot",
        lambda release, destination: destination / "snapshot.zip",
    )
    monkeypatch.setattr(updater, "_snapshot_package_ids",
                        lambda _snapshot: ["org.test", "org.only-b"])


def _transactional_update_fixture(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    data_home = tmp_path / "data"
    monkeypatch.setenv("CIFERECA_INSTALL_ROOT", str(root))
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _patch_fake_runtime(monkeypatch)

    old = root / "releases" / "1.0.0-old"
    (old / ".venv" / "bin").mkdir(parents=True)
    manifest_dir = old / "src" / "cifereca"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "plugin-release.json").write_text(
        '{"schema":1,"packages":{"org.test":{"version":"1.0.0"}}}\n', encoding="utf-8",
    )
    (old / ".cifereca-install.json").write_text(
        '{"version":"1.0.0","provenance":{"commit":"old-sha"}}\n', encoding="utf-8",
    )
    root.mkdir(parents=True, exist_ok=True)
    (root / "current").symlink_to(os.path.relpath(old, root))

    packages = updater._plugin_packages_root()
    _write_plugin_package(packages, "org.test", "1.0.0", b"A bytes", None)
    _write_plugin_package(packages, "org.third-party", "7.0.0", b"independent", "7.0.0")

    source = _release_with_plugin_manifest(tmp_path / "source", "2.0.0")
    manifest = source / "src" / "cifereca" / "plugin-release.json"
    manifest.write_text(
        '{"schema":1,"packages":{'
        '"org.test":{"version":"1.0.0"},'
        '"org.only-b":{"version":"2.0.0"}'
        '}}\n',
        encoding="utf-8",
    )

    def apply_plugins(release, snapshot):
        for package_id in ("org.test", "org.only-b"):
            target = packages / package_id
            if target.is_dir():
                updater.shutil.rmtree(target)
        _write_plugin_package(packages, "org.test", "1.0.0", b"B bytes", "1.0.0")
        _write_plugin_package(packages, "org.only-b", "2.0.0", b"only B", "2.0.0")
        return {"ok": True, "plugins": ["org.test", "org.only-b"]}

    monkeypatch.setattr(updater, "_apply_release_plugin_snapshot", apply_plugins)
    result = updater.install_source(
        source,
        provenance={"type": "github", "commit": "new-sha"},
    )
    return root, old, packages, result


def test_transactional_rollback_restores_exact_plugins_and_preserves_unrelated_state(tmp_path, monkeypatch):
    root, old, packages, update = _transactional_update_fixture(tmp_path, monkeypatch)
    config = updater.config_dir() / "config.json"
    config.write_text('{"changed_after_update":true}\n', encoding="utf-8")
    third_party_before = updater._package_identity("org.third-party")

    result = updater.rollback()

    assert Path(result["current"]).resolve() == old.resolve()
    assert (packages / "org.test" / "1.0.0" / "payload.bin").read_bytes() == b"A bytes"
    assert updater.json.loads((packages / "org.test" / "current.json").read_text())["active"] is None
    assert not (packages / "org.only-b").exists()
    assert updater._package_identity("org.third-party") == third_party_before
    assert updater.json.loads(config.read_text())["changed_after_update"] is True
    transaction = updater._read_transaction(Path(update["transaction"]))
    assert transaction["state"] == "rolled_back"
    assert transaction["core"]["before_current"]["commit"] == "old-sha"
    assert transaction["core"]["after"]["commit"] == "new-sha"
    assert transaction["packages"]["org.test"]["before"]["files"] != transaction["packages"]["org.test"]["after"]["files"]


def test_transactional_rollback_refuses_post_update_plugin_change(tmp_path, monkeypatch):
    root, old, packages, update = _transactional_update_fixture(tmp_path, monkeypatch)
    current = updater._symlink_target(root / "current")
    (packages / "org.test" / "1.0.0" / "payload.bin").write_bytes(b"changed later")

    with pytest.raises(updater.UpdateError, match="ont changé après"):
        updater.rollback()

    assert updater._symlink_target(root / "current").resolve() == current.resolve()
    assert (packages / "org.test" / "1.0.0" / "payload.bin").read_bytes() == b"changed later"
    assert updater._read_transaction(Path(update["transaction"]))["state"] == "applied"


def test_interrupted_rollback_is_completed_idempotently(tmp_path, monkeypatch):
    root, old, packages, update = _transactional_update_fixture(tmp_path, monkeypatch)
    transaction_path = Path(update["transaction"])
    transaction = updater._read_transaction(transaction_path)
    updater._save_transaction(transaction_path, transaction, "rolling_back")
    updater.shutil.rmtree(packages / "org.test")

    result = updater.rollback()

    assert result["recovered_transactions"] == [transaction["id"]]
    assert updater._symlink_target(root / "current").resolve() == old.resolve()
    assert (packages / "org.test" / "1.0.0" / "payload.bin").read_bytes() == b"A bytes"
    assert not (packages / "org.only-b").exists()
    assert updater._read_transaction(transaction_path)["state"] == "rolled_back"


def test_status_and_cli_expose_transactional_plugin_restoration(tmp_path, monkeypatch, capsys):
    root, old, packages, update = _transactional_update_fixture(tmp_path, monkeypatch)

    status = updater.status()
    assert status["transaction"]["state"] == "applied"
    assert status["transaction"]["packages"]["org.test"] == {"exists": True, "active": "1.0.0"}
    assert status["integrity"]["state"] == "not_requested"
    assert status["incomplete_transactions"] == []
    details = updater.status(details=True)
    assert details["transaction"]["packages"]["org.test"]["versions"] == ["1.0.0"]
    assert "sha256" not in details["transaction"]["packages"]["org.test"]
    verified = updater.status(verify=True)
    assert verified["integrity"]["state"] == "match"
    assert len(verified["transaction"]["packages"]["org.test"]["sha256"]) == 64

    assert updater.main(["--rollback", "--json"]) == 0
    result = updater.json.loads(capsys.readouterr().out)
    assert Path(result["current"]).resolve() == old.resolve()
    assert result["plugins_restored"] == ["org.only-b", "org.test"]
    assert result["plugin_state"]["org.test"]["active"] is None
    assert (packages / "org.test" / "1.0.0" / "payload.bin").read_bytes() == b"A bytes"




def test_status_deep_history_observation_never_reads_payload(tmp_path, monkeypatch, capsys):
    root, old, packages, _ = _transactional_update_fixture(tmp_path, monkeypatch)
    current = updater._symlink_target(root / "current")
    path, transaction = updater._transaction_for_release(root, current)
    for i in range(21):
        package_id = f"org.fixture.{i:02d}"
        for j in range(10):
            version = f"{j}.0.0"
            _write_plugin_package(packages, package_id, version, b"fixture", version)
            directory = packages / package_id / version
            for number in range(19):
                (directory / f"historical-{number:02d}.bin").write_bytes(b"historical fixture")
            with zipfile.ZipFile(directory / "archive.zip", "w") as archive:
                archive.writestr("payload.txt", "historical archive fixture")
        identity = updater._package_identity(package_id)
        transaction["packages"][package_id] = {"before": identity, "after": identity}
    updater._save_transaction(path, transaction, "applied")
    baseline = updater.json.dumps({
        pid: row["after"] for pid, row in transaction["packages"].items()
    })
    # Reproduce the old status's expensive identity work on exactly the
    # same fixture, not a timing threshold dependent on the CI runner.
    before_reads = []
    original_read = Path.read_bytes
    def counted(path):
        before_reads.append(path)
        return original_read(path)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", counted)
        start = updater.time.perf_counter()
        legacy = {pid: updater._package_identity(pid) for pid in transaction["packages"]}
        before_seconds = updater.time.perf_counter() - start
    assert legacy == {pid: row["after"] for pid, row in transaction["packages"].items()}
    assert len(before_reads) == sum(len(row["files"]) for row in legacy.values())
    def unexpected(*args, **kwargs):
        pytest.fail("nominal status must not read or hash payload")
    with monkeypatch.context() as patch:
        patch.setattr(updater, "_package_identity", unexpected)
        patch.setattr(Path, "read_bytes", unexpected)
        start = updater.time.perf_counter()
        assert updater.main(["--status", "--json"]) == 0
        observed_seconds = updater.time.perf_counter() - start
        output = capsys.readouterr().out
        value = updater.json.loads(output)
        assert value["transaction"]["package_count"] == 23
        assert value["core_current"]["commit"] == "new-sha"
        assert value["core_previous"]["commit"] == "old-sha"
        assert value["rollback_candidate_present"] is True
        assert value["transaction"]["packages"]["org.fixture.00"]["active"] == "9.0.0"
        assert '"sha256"' not in output and '"files"' not in output
        assert len(output) < len(baseline)
        assert updater.main(["--status"]) == 0
        terminal = capsys.readouterr().out
        assert "\n  org.fixture.00:" in terminal
        assert updater.main(["--status", "--details", "--json"]) == 0
        detail = updater.json.loads(capsys.readouterr().out)
        assert detail["transaction"]["packages"]["org.fixture.00"]["version_count"] == 10
    assert updater.main(["--status", "--verify", "--json"]) == 0
    verified = updater.json.loads(capsys.readouterr().out)
    assert verified["integrity"]["state"] == "match"
    assert verified["integrity"]["files_hashed"] >= 21 * 211
    assert verified["integrity"]["packages_compared"] == 23
    with capsys.disabled():
        print("UPDATER_STATUS_FIXTURE " + updater.json.dumps({
            "packages": 23, "legacy_identity_files_read_and_hashed": len(before_reads),
            "legacy_identity_json_bytes": len(baseline.encode()),
            "legacy_identity_seconds": round(before_seconds, 6),
            "observed_payload_files_read_and_hashed": 0,
            "observed_stdout_bytes": len(output.encode()),
            "observed_cli_seconds": round(observed_seconds, 6),
            "audit_files_hashed": verified["integrity"]["files_hashed"],
        }, sort_keys=True), flush=True)


def test_status_incomplete_transaction_is_visible_and_audit_unavailable(tmp_path, monkeypatch, capsys):
    root, _, _, _ = _transactional_update_fixture(tmp_path, monkeypatch)
    current = updater._symlink_target(root / "current")
    path, transaction = updater._transaction_for_release(root, current)
    updater._save_transaction(path, transaction, "restoration_incomplete")
    assert updater.main(["--status", "--json"]) == 0
    observed = updater.json.loads(capsys.readouterr().out)
    assert observed["integrity"]["state"] == "not_requested"
    assert observed["incomplete_transactions"] == [{
        "id": transaction["id"], "state": "restoration_incomplete",
    }]
    before = (path / "transaction.json").read_bytes()
    assert updater.main(["--status", "--verify", "--json"]) == 1
    audited = updater.json.loads(capsys.readouterr().out)
    assert audited["integrity"]["state"] == "unavailable"
    assert (path / "transaction.json").read_bytes() == before


def test_status_audit_reports_byte_difference_and_unreadable_payload(tmp_path, monkeypatch, capsys):
    _, _, packages, _ = _transactional_update_fixture(tmp_path, monkeypatch)
    payload = packages / "org.test" / "1.0.0" / "payload.bin"
    payload.write_bytes(b"unexpected bytes")
    assert updater.main(["--status", "--json"]) == 0
    assert updater.json.loads(capsys.readouterr().out)["integrity"]["state"] == "not_requested"
    assert updater.main(["--status", "--verify", "--json"]) == 1
    value = updater.json.loads(capsys.readouterr().out)
    assert value["ok"] is False
    assert value["integrity"]["state"] == "difference"
    assert value["transaction"]["packages"]["org.test"]["comparison"] == "difference"
    original = Path.read_bytes
    def unreadable(path):
        if path == payload:
            raise OSError("fixture unreadable")
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", unreadable)
    assert updater.main(["--status", "--verify", "--json"]) == 1
    value = updater.json.loads(capsys.readouterr().out)
    assert value["integrity"]["state"] == "unavailable"
    assert value["transaction"]["packages"]["org.test"]["error"] == "fixture unreadable"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFO")
@pytest.mark.parametrize("mode", [[], ["--details"], ["--verify"]])
def test_status_refuses_fifo_pointer_without_blocking_or_mutating(
    tmp_path, monkeypatch, capsys, mode,
):
    import stat

    _, _, packages, _ = _transactional_update_fixture(tmp_path, monkeypatch)
    pointer = packages / "org.test" / "current.json"
    pointer.unlink()
    os.mkfifo(pointer)
    before = pointer.lstat()
    original_open = os.open

    def guarded_open(path, flags, *args, **kwargs):
        # Fail promptly even if a future regression forgets O_NONBLOCK:
        # otherwise the test itself could hang indefinitely on this FIFO.
        if path == pointer or path == str(pointer):
            assert flags & os.O_NONBLOCK, "unsafe blocking metadata open"
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_open)
    assert updater.main(["--status", "--json", *mode]) == 1
    value = updater.json.loads(capsys.readouterr().out)
    assert value["ok"] is False
    assert value["transaction"]["packages"]["org.test"]["error"] == "unsafe_metadata"
    if "--verify" in mode:
        assert value["integrity"]["state"] == "unavailable"
    after = pointer.lstat()
    assert stat.S_ISFIFO(after.st_mode) and before.st_ino == after.st_ino


def test_status_details_and_verify_reject_other_operations(capsys):
    for argv in (["--verify"], ["--details", "--rollback"],
                 ["--status", "--details", "--verify"],
                 ["--status", "--verify", "--github"],
                 ["--status", "--details", "--maintenance-all"]):
        with pytest.raises(SystemExit) as exc:
            updater.main(argv)
        assert exc.value.code == 2
    assert capsys.readouterr().err


def test_github_wheelhouse_preparation_runs_before_managed_install(tmp_path, monkeypatch):
    """A Git checkout without wheels remains installable via configured-age admission."""
    events = []
    def checkout(repository, ref, dest):
        _mini_project(dest)
        (dest / "scripts").mkdir()
        (dest / "scripts" / "prepare-admitted-wheelhouse.py").write_text(
            "print('admitted_wheelhouse_ready')\\n", encoding="utf-8",
        )
        events.append("checkout")
        return "a" * 40

    def staged(source, python):
        events.append("admit")
        assert (source / "scripts" / "prepare-admitted-wheelhouse.py").is_file()

    def installed(source, **kwargs):
        events.append("install")
        assert kwargs["backup_persistent"] is True
        assert kwargs["provenance"]["commit"] == "a" * 40
        return {"ok": True, "version": "9.9.9"}

    monkeypatch.setattr(updater, "_github_checkout", checkout)
    monkeypatch.setattr(updater, "_prepare_github_wheelhouse", staged)
    monkeypatch.setattr(updater, "install_source", installed)
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)
    result = updater.install_github("main")
    assert result["ok"] is True
    assert events == ["checkout", "admit", "install"]


def test_github_dry_run_never_prepares_or_downloads_wheels(tmp_path, monkeypatch):
    def checkout(repository, ref, dest):
        _mini_project(dest)
        return "b" * 40
    monkeypatch.setattr(updater, "_github_checkout", checkout)
    monkeypatch.setattr(updater, "_prepare_github_wheelhouse", lambda *_: pytest.fail(
        "dry-run reached wheel download",
    ))
    monkeypatch.setattr(updater, "select_python", lambda explicit=None: os.sys.executable)
    monkeypatch.setattr(
        updater, "install_source",
        lambda source, **kwargs: {"ok": True, "dry_run": kwargs["dry_run"]},
    )
    assert updater.install_github("main", dry_run=True)["dry_run"] is True


def test_github_wheelhouse_missing_producer_fails_before_subprocess(tmp_path, monkeypatch):
    source = _mini_project(tmp_path / "source")
    monkeypatch.setattr(
        updater, "_run_bounded_process",
        lambda *args, **kwargs: pytest.fail("unverified source executed"),
    )
    with pytest.raises(updater.UpdateError, match="dependency_provenance_unavailable"):
        updater._prepare_github_wheelhouse(source, os.sys.executable)
    assert not (source / "offline-wheels").exists()


def test_github_wheelhouse_producer_failure_is_redacted(tmp_path, monkeypatch):
    source = _mini_project(tmp_path / "source")
    (source / "scripts").mkdir()
    (source / "scripts" / "prepare-admitted-wheelhouse.py").write_text(
        "raise RuntimeError('sensitive')\\n", encoding="utf-8",
    )
    private = "SECRET https://private.invalid/auth?token=SECRET"
    def failing(command, **kwargs):
        assert command[0] == os.sys.executable
        assert kwargs["timeout"] == 900
        assert kwargs["capture_output"] is True
        return SimpleNamespace(returncode=1, stdout=private, stderr=private)
    monkeypatch.setattr(updater, "_run_bounded_process", failing)
    with pytest.raises(updater.UpdateError, match="^dependency_not_eligible$") as error:
        updater._prepare_github_wheelhouse(source, os.sys.executable)
    assert private not in str(error.value)
    assert not (source / "offline-wheels").exists()


def test_github_wheelhouse_success_rechecks_manifest(tmp_path, monkeypatch):
    source = _mini_project(tmp_path / "source")
    (source / "scripts").mkdir()
    (source / "scripts" / "prepare-admitted-wheelhouse.py").write_text(
        "pass\\n", encoding="utf-8",
    )
    from cifereca import wheelhouse_quarantine
    called = []
    def fake_run(command, **kwargs):
        (source / "offline-wheels").mkdir()
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    def check(directory, *, core_version):
        called.append((directory, core_version))
        return ()
    monkeypatch.setattr(updater, "_run_bounded_process", fake_run)
    monkeypatch.setattr(wheelhouse_quarantine, "verify_wheelhouse", check)
    updater._prepare_github_wheelhouse(source, os.sys.executable)
    assert called == [(source / "offline-wheels", "9.9.9")]



def test_retired_public_dev_launcher_migrates_and_historical_rollback_restores(tmp_path, monkeypatch):
    root, bindir = tmp_path / "runtime", tmp_path / "bin"
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(bindir))
    old, new = root / "releases/old", root / "releases/new"
    for release in (old, new):
        target = release / ".venv/bin" / updater.DEV_COMMAND
        target.parent.mkdir(parents=True)
        target.write_text("#!/bin/sh\\nexit 0\\n")
    marker = new / "src/cifereca/updater_public_paths.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("{}")
    updater._replace_symlink(root / "current", old)
    assert updater.DEV_COMMAND in updater._write_launchers(root)
    legacy = bindir / updater.DEV_COMMAND
    expected = legacy.read_bytes()
    updater._replace_symlink(root / "current", new)
    assert updater.DEV_COMMAND not in updater._write_launchers(root)
    assert not legacy.exists()
    assert (new / ".venv/bin" / updater.DEV_COMMAND).is_file()
    updater._replace_symlink(root / "current", old)
    updater._write_launchers(root)
    assert legacy.read_bytes() == expected


@pytest.mark.parametrize("kind", ["foreign", "symlink", "hardlink", "fifo"])
def test_retiring_dev_launcher_preserves_nonmanaged_entries(tmp_path, monkeypatch, kind):
    root, bindir = tmp_path / "runtime", tmp_path / "bin"
    monkeypatch.setenv("CIFERECA_BIN_DIR", str(bindir))
    bindir.mkdir()
    dest = bindir / updater.DEV_COMMAND
    external = tmp_path / "external"
    external.write_text(updater._launcher_content(updater.DEV_COMMAND, root))
    if kind == "foreign":
        dest.write_text("user-owned")
    elif kind == "symlink":
        dest.symlink_to(external)
    elif kind == "hardlink":
        os.link(external, dest)
    else:
        os.mkfifo(dest)
    before = dest.lstat()
    assert not updater._retire_managed_dev_launcher(root)
    assert dest.lstat().st_ino == before.st_ino
    assert external.read_text() == updater._launcher_content(updater.DEV_COMMAND, root)


@pytest.mark.parametrize("interrupt", [False, True])
def test_postcommit_cleanup_cannot_restore_committed_update(tmp_path, monkeypatch, interrupt):
    root, old, packages, baseline = _transactional_update_fixture(tmp_path, monkeypatch)
    before = updater._symlink_target(root / "current")
    source = _release_with_plugin_manifest(tmp_path / "postcommit-source", "3.0.0")

    def fail_cleanup(*args, **kwargs):
        if interrupt:
            raise KeyboardInterrupt()
        raise OSError("cleanup unavailable")

    monkeypatch.setattr(updater, "_strict_postcommit_cleanup", fail_cleanup)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            updater.install_source(source)
    else:
        result = updater.install_source(source)
        assert result["ok"] is True
        assert result["cleanup"]["deferred"] == 1
        assert result["cleanup"]["removed"] is None
    current = updater._symlink_target(root / "current")
    assert current != before and current.name.startswith("3.0.0-")
    assert updater._transaction_for_release(root, current)[1]["state"] == "applied"


def test_outer_update_defers_inner_cleanup(tmp_path, monkeypatch):
    root, old, packages, baseline = _transactional_update_fixture(tmp_path, monkeypatch)
    source = _release_with_plugin_manifest(tmp_path / "nested-source", "3.0.0")
    monkeypatch.setattr(updater, "_strict_postcommit_cleanup",
                        lambda *a: pytest.fail("cleanup before parent commit"))
    with updater._defer_postcommit_retention():
        result = updater.install_source(source)
        assert result["cleanup"]["reason"] == "parent_update_pending"
    assert not updater._retention_is_deferred()
    assert updater._transaction_for_release(root, updater._symlink_target(root / "current"))[1]["state"] == "applied"
