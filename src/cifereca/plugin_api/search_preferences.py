"""Public declarative Search preference contribution, version 1.

A meta.bundle descriptor without entrypoint may advertise this canonical
capability. Exactly one ready enabled declaration is required. CoreUI owns
all preference values, evidence projection, controls and admission; no
personal data, callbacks or service access are supplied to the contributor.
"""
SEARCH_PREFERENCES_CAPABILITY = "ui.search.preferences.v1"

__all__ = ["SEARCH_PREFERENCES_CAPABILITY"]
