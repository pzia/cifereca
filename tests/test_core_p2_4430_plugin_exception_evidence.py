"""#4430: repeated exceptions remain separate, scoped journal evidence."""
from __future__ import annotations

import sys
from types import ModuleType

import pytest

from cifereca.core.plugin_exception_evidence import PluginExceptionEvidence


def _failure(probe, scope=("profile-a", "provider", "credential", "account"),
             phase="provider_preflight", name="fixture_4430_module"):
    try:
        try:
            raise ImportError("cannot import name 'symbol'", name=name)
        except ImportError as cause:
            raise RuntimeError("synthetic outer") from cause
    except RuntimeError as error:
        return probe.observe(error, phase=phase, scope=scope)


def test_exact_repetitions_preserve_every_occurrence_and_bound_tracebacks(monkeypatch):
    module = ModuleType("fixture_4430_module")
    module.__file__ = "/synthetic/foreign/fixture_4430_module.py"
    monkeypatch.setitem(sys.modules, module.__name__, module)
    probe = PluginExceptionEvidence()
    rows = [_failure(probe) for _ in range(1042)]
    assert [row["exception_occurrence"] for row in rows] == list(range(1, 1043))
    assert len({row["exception_fingerprint"] for row in rows}) == 1
    assert len({row["attempt_ref"] for row in rows}) == 1
    assert sum("traceback" in row for row in rows) == 17
    first = rows[0]
    assert first["exception_chain"][0]["next"] == "cause"
    assert first["exception_chain"][1]["type"] == "builtins.ImportError"
    assert first["exception_chain"][1]["import"]["file"] == module.__file__
    assert "synthetic outer" in first["traceback"] and "cannot import name" in first["traceback"]
    assert sys.modules[module.__name__] is module


def test_scope_phase_origin_and_attempt_are_not_conflated(monkeypatch):
    probe = PluginExceptionEvidence()
    a = _failure(probe)
    b = _failure(probe, scope=("profile-b", "provider", "credential", "account"))
    c = _failure(probe, phase="activation")
    module = ModuleType("fixture_4430_module")
    module.__file__ = "/synthetic/other.py"
    monkeypatch.setitem(sys.modules, module.__name__, module)
    d = _failure(probe)
    assert len({row["exception_fingerprint"] for row in (a, b, c, d)}) == 4
    assert all(row["exception_occurrence"] == 1 for row in (a, b, c, d))
    e = _failure(PluginExceptionEvidence())
    assert e["attempt_ref"] != a["attempt_ref"] and e["exception_occurrence"] == 1


def test_capacity_retains_full_evidence_without_false_count():
    probe = PluginExceptionEvidence(capacity=1)
    first = _failure(probe)
    other = _failure(probe, scope=("other",))
    again = _failure(probe, scope=("other",))
    assert first["exception_occurrence"] == 1
    for row in (other, again):
        assert row["exception_occurrence"] is None
        assert row["exception_count_state"] == "untracked_capacity"
        assert "traceback" in row
    assert _failure(probe)["exception_occurrence"] == 2


def test_diagnostic_failure_does_not_replace_business_exception():
    class BadError(RuntimeError):
        def __str__(self):
            raise ValueError("synthetic diagnostic failure")
    assert PluginExceptionEvidence().observe(BadError(), phase="activation", scope=()) == {
        "traceback_state": "unavailable"}


@pytest.mark.parametrize("kind", [ImportError, ModuleNotFoundError])
def test_absent_module_is_not_imported(kind):
    name = "fixture_4430_never_imported"
    assert name not in sys.modules
    row = PluginExceptionEvidence().observe(kind("missing", name=name),
                                            phase="activation", scope=())
    assert row["exception_chain"][0]["import"] == {"module": name, "loaded": False}
    assert name not in sys.modules


def test_real_loader_refusal_retains_foreign_module_origin(tmp_path, monkeypatch):
    from cifereca.plugins.errors import PluginActivationError
    from cifereca.plugins.loader import load_entrypoint
    name = "fixture_4430_collision"
    module = ModuleType(name)
    module.__file__ = str(tmp_path / "foreign" / (name + ".py"))
    monkeypatch.setitem(sys.modules, name, module)
    root = tmp_path / "expected"
    root.mkdir()
    (root / (name + ".py")).write_text("raise AssertionError('must not execute')\n")
    with pytest.raises(PluginActivationError) as caught:
        load_entrypoint(root, name + ":Plugin")
    row = PluginExceptionEvidence().observe(caught.value, phase="activation", scope=("plugin",))
    assert row["exception_chain"][1]["namespace_conflict"] == {
        "module": name, "loaded": True, "file": module.__file__, "expected_root": str(root),
    }
    assert sys.modules[name] is module
    assert str(root) not in sys.path


def test_real_loader_import_failure_and_circular_import(tmp_path, monkeypatch):
    from cifereca.plugins.errors import PluginActivationError
    from cifereca.plugins.loader import load_entrypoint
    root = tmp_path / "plugin"
    root.mkdir()
    entry = "fixture_4430_circular"
    (root / (entry + ".py")).write_text("from fixture_4430_circular import missing\n")
    try:
        with pytest.raises(PluginActivationError) as caught:
            load_entrypoint(root, entry + ":Plugin")
        row = PluginExceptionEvidence().observe(caught.value, phase="activation", scope=("plugin",))
        assert row["exception_chain"][1]["type"] == "builtins.ImportError"
        assert "partially initialized module" in row["traceback"]
        assert row["exception_chain"][1]["import"]["module"] == entry
        assert row["exception_chain"][1]["import_symbol"] == "missing"
        assert entry not in sys.modules
    finally:
        sys.modules.pop(entry, None)


def test_two_packages_conflict_without_import_or_fabricated_exception(tmp_path):
    from cifereca.plugins.loader import package_namespace_conflicts
    name = "fixture_4430_shared"
    roots = {key: tmp_path / key for key in ("a", "b")}
    for root in roots.values():
        root.mkdir()
        (root / (name + ".py")).write_text("raise AssertionError('must not execute')\n")
    assert package_namespace_conflicts(roots) == {"a": (name,), "b": (name,)}
    assert name not in sys.modules
