"""Contextual lender choices retain the full canonical roster proof (#4325)."""
from .library_refresh import _library_scope, _same_library_scope


def capture_lender_consultation(window):
    if getattr(window, "_library_all_profiles", False) is not True:
        return None
    return _library_scope(window)


def lender_consultation_current(window, scope):
    if scope is None:
        return getattr(window, "_library_all_profiles", False) is not True
    return _same_library_scope(scope, _library_scope(window))


def displayed_lenders(rows, scope):
    if scope is None:
        return rows
    if scope[5] is None:
        return ()
    return tuple(row for row in rows
                 if type(getattr(getattr(row, "_account", None), "identity_id", None)) is str
                 and row._account.identity_id in scope[6])
