"""Public optional reader for combined GUI captures (#3913).

Integrity only. No acquisition authority, extraction, network or Core startup.
The caller owns the open ZipFile and its lifetime.
"""
from ..core.capture_session_export import validate_capture_session_archive

__all__ = ["validate_capture_session_archive"]
