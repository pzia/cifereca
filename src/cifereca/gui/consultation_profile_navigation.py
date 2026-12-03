"""Explicit exit from consultation into canonical real-profile commands.

Navigation is not admission to a loan, credential or mutation. Retain the
original read witness; the destination's normal guards own all later actions.
"""
from .library_refresh import _library_scope, _same_library_scope


def profile_navigation(window, owner, *, route, current=lambda: True):
    scope = _library_scope(window)
    token = getattr(window, "_route_display_token", None)
    service = window.service
    if (route not in ("loans", "history", "sync") or scope is None
            or scope[5] is None or owner not in scope[6]
            or getattr(window, "_library_all_profiles", False) is not True):
        return None
    identity = service.identity_by_id(owner)
    if identity is None:
        return None
    used = False

    def activate(button):
        nonlocal used
        if (used or getattr(window, "_closed", False)
                or getattr(window, "_route_display_token", None) is not token
                or not _same_library_scope(scope, _library_scope(window))
                or service.identity_by_id(owner) is not identity or not current()):
            return False
        used = True
        from .library_page_controller import select_library_consultation
        select_library_consultation(window, button, all_profiles=False)
        if (getattr(window, "_closed", False) or window.service is not service
                or service.identity_by_id(owner) is not identity
                or getattr(window, "_library_all_profiles", False) is True):
            return False
        window._activate_identity(owner)
        if (getattr(window, "_closed", False) or window.service is not service
                or getattr(service.current_identity, "identity_id", None) != owner):
            return False
        window.navigate(route)
        return True
    return activate
