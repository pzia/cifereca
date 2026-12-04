from types import SimpleNamespace as NS

from cifereca.gui.search_personalization_contribution import (
    CAPABILITY, PACKAGE_ID, PLUGIN_ID, contribution_enabled,
)


def test_declarative_contribution_requires_exact_ready_enabled_descriptor():
    descriptor = NS(id=PLUGIN_ID, package_id=PACKAGE_ID, entrypoint=None,
                    capabilities=(CAPABILITY,))
    status = NS(state="ready", enabled=True, descriptor=descriptor)
    manager = NS(candidates=lambda category: [status] if category == "meta.bundle" else [])
    assert contribution_enabled(manager)
    for field, rejected in (("enabled", False), ("state", "degraded")):
        old = getattr(status, field)
        setattr(status, field, rejected)
        assert not contribution_enabled(manager)
        setattr(status, field, old)
    for field, rejected in (("package_id", "other"), ("id", "other"),
                            ("entrypoint", "unsafe:PLUGIN"), ("capabilities", ())):
        old = getattr(descriptor, field)
        setattr(descriptor, field, rejected)
        assert not contribution_enabled(manager)
        setattr(descriptor, field, old)
    assert not contribution_enabled(None)
