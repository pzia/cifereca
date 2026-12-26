"""A delegated installer must not escape its outer POSIX supervisor."""
import os
from pathlib import Path
import sys
import time

import pytest

from cifereca import update_child


@pytest.mark.skipif(os.name != "posix", reason="POSIX sessions required")
@pytest.mark.parametrize("outer_timeout", [True, False])
def test_nested_group_stops_delayed_writer(tmp_path, monkeypatch, outer_timeout):
    monkeypatch.delenv(update_child.DEADLINE_ENV, raising=False)
    marker = tmp_path / "late-write"
    ready = tmp_path / "ready"
    module_root = str(Path(update_child.__file__).resolve().parents[1])
    writer = (
        "import pathlib,time; "
        f"pathlib.Path({str(ready)!r}).touch(); "
        "time.sleep(2); "
        f"pathlib.Path({str(marker)!r}).touch()"
    )
    child = (
        "import sys; "
        f"sys.path.insert(0, {module_root!r}); "
        "from cifereca import update_child as u; "
        # Model the historical outer supervisor without a deadline environment.
        "import os; os.environ.pop(u.DEADLINE_ENV, None); "
        f"u.run_plugin_child([sys.executable, '-c', {writer!r}], "
        f"timeout={10 if outer_timeout else 0.8}, on_line=lambda _: None, "
        "share_supervisor_group=True)"
    )
    if outer_timeout:
        with pytest.raises(TimeoutError):
            update_child.run_plugin_child(
                [sys.executable, "-c", child], timeout=1.2, on_line=lambda _: None,
            )
    else:
        result = update_child.run_plugin_child(
            [sys.executable, "-c", child], timeout=4, on_line=lambda _: None,
        )
        assert result.returncode != 0
    assert ready.exists()
    time.sleep(2.1)
    assert not marker.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX sessions required")
def test_shared_group_refuses_unqualified_caller(monkeypatch):
    monkeypatch.setattr(update_child.os, "getsid", lambda _: -1)
    with pytest.raises(update_child.ChildOutputError, match="group_unqualified"):
        update_child.run_plugin_child(
            [sys.executable, "-c", "raise AssertionError"],
            timeout=10, on_line=lambda _: None, share_supervisor_group=True,
        )
