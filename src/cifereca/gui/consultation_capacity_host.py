"""#4747: pin the existing consultation navigation witness before public read."""
from __future__ import annotations

from .library_refresh import _library_scope, _same_library_scope


def read_capacity_for_window(window):
    if getattr(window, "_closed", False):
        return None
    try:
        witness = _library_scope(window)
        if witness is None or witness[5] is None:
            return None
        from ..brokers import IdentityBrokerImpl
        scope = witness[5]
        view = IdentityBrokerImpl(witness[0]).consultation_loan_capacity(
            kind=scope.kind.value, key=scope.key,
        )
        if (getattr(window, "_closed", False)
                or not _same_library_scope(witness, _library_scope(window))):
            return None
        return view
    except (AttributeError, TypeError, ValueError):
        return None
