"""Neutral evaluation of an optional, caller-owned delivery admission lease.

This predicate does not issue authority. None preserves the existing optional
legacy ABI; callers requiring a lease must reject None themselves.
"""


def optional_admission_current(admission_current) -> bool:
    if admission_current is None:
        return True
    try:
        return callable(admission_current) and admission_current() is True
    except Exception:
        return False
