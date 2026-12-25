"""Temporary closed CI diagnostics for #8766; revert after diagnosis."""


def pytest_terminal_summary(terminalreporter):
    """Emit test identifiers only, never parameters, output or exceptions."""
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
        terminalreporter.write_line("::error::CORE_DIAG test=" + marker)
