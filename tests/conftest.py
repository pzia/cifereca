"""Temporary closed CI diagnostics for #8766; revert after diagnosis."""

import re

_TARGET = (
    "test_core_p1_4093_capture_real_httpx_offline."
    "test_capture_txt_session_observes_real_mock_httpx_without_replay"
)
_FRAMES = frozenset({
    "test_core_p1_4093_capture_real_httpx_offline.py",
    "app.py", "capture_text_export.py", "capture_session_export.py",
    "http_trace.py",
})


def pytest_terminal_summary(terminalreporter):
    """Emit test identifiers and bounded source lines, never failure text."""
    reports = (
        list(terminalreporter.stats.get("failed", ()))
        + list(terminalreporter.stats.get("error", ()))
    )
    emitted = set()
    for report in reports:
        parts = report.nodeid.split("::")
        if len(parts) < 2:
            continue
        module = parts[0].rsplit("/", 1)[-1]
        if not module.endswith(".py"):
            continue
        module = module[:-3]
        test = parts[-1].split("[", 1)[0]
        owner = parts[-2] if len(parts) > 2 else ""
        if (not module.isidentifier() or not test.isidentifier()
                or (owner and not owner.isidentifier())):
            continue
        marker = module + ("." + owner if owner else "") + "." + test
        if marker in emitted:
            continue
        emitted.add(marker)
        suffix = ""
        if marker == _TARGET:
            crash = getattr(report.longrepr, "reprcrash", None)
            line = getattr(crash, "lineno", None)
            if type(line) is int and 1 <= line <= 5000:
                suffix = " line=" + str(line)
            else:
                text = (report.longrepr if type(report.longrepr) is str
                        else str(report.longrepr))
                frames = []
                for name, number in re.findall(
                        r"(?m)^[^\n]*?([A-Za-z0-9_]+\.py):([0-9]+):", text):
                    number = int(number)
                    if name in _FRAMES and 1 <= number <= 5000:
                        frames.append(name + ":" + str(number))
                suffix = (" frames=" + ",".join(frames[:8]) if frames
                          else " line=unavailable")
        terminalreporter.write_line("::error::CORE_DIAG test=" + marker + suffix)
