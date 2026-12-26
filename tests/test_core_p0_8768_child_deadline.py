"""Regression coverage for inherited updater watchdog deadlines."""
import json
import sys
import time

import pytest

from cifereca import update_child


def test_standalone_budget_unchanged(monkeypatch):
    monkeypatch.delenv(update_child.DEADLINE_ENV, raising=False)
    assert update_child.bounded_timeout(300, reserve=5) == 300


def test_inherited_budget_never_extends_local_limit(monkeypatch):
    monkeypatch.setattr(update_child.time, "monotonic", lambda: 100.0)
    monkeypatch.setenv(update_child.DEADLINE_ENV, "120")
    assert update_child.bounded_timeout(300, reserve=5) == 15
    assert update_child.bounded_timeout(2, reserve=5) == 2


@pytest.mark.parametrize("deadline", ["nan", "inf", "invalid", "104"])
def test_invalid_or_exhausted_budget_refused(monkeypatch, deadline):
    monkeypatch.setattr(update_child.time, "monotonic", lambda: 100.0)
    monkeypatch.setenv(update_child.DEADLINE_ENV, deadline)
    with pytest.raises(TimeoutError):
        update_child.bounded_timeout(300, reserve=5)


def test_child_receives_deadline_without_override(monkeypatch):
    monkeypatch.delenv(update_child.DEADLINE_ENV, raising=False)
    started = time.monotonic()
    proc = update_child.run_plugin_child(
        [sys.executable, "-c",
         "import os,json; print(json.dumps(float(os.environ['CIFERECA_UPDATE_DEADLINE_MONOTONIC'])))"],
        timeout=10,
        on_line=lambda _: None,
        extra_env={update_child.DEADLINE_ENV: "999999999999"},
    )
    deadline = json.loads(proc.stdout)
    assert proc.returncode == 0
    assert started + 10 <= deadline <= time.monotonic() + 10
