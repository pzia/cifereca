"""Private Core observations at actual plugin exception boundaries (#4430)."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import traceback
from types import ModuleType


_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


def loaded_module_origin(name: str) -> dict:
    """Inspect an already loaded module only; never import or evict it."""
    module = sys.modules.get(name)
    if not isinstance(module, ModuleType):
        return {"module": name, "loaded": False}
    namespace = ModuleType.__getattribute__(module, "__dict__")
    path = namespace.get("__file__")
    return {"module": name, "loaded": True,
            **({"file": path} if type(path) is str else {})}


def _exception_chain(error: BaseException) -> list[dict]:
    chain = []
    seen = set()
    while error is not None and id(error) not in seen and len(chain) < 32:
        seen.add(id(error))
        cls = type(error)
        row = {"type": f"{cls.__module__}.{cls.__qualname__}", "message": str(error)}
        if isinstance(error, ImportError):
            name = error.name
            match = re.match(
                r"cannot import name '([A-Za-z_][A-Za-z0-9_]{0,127})' "
                r"from (?:partially initialized module )?'([A-Za-z_][A-Za-z0-9_.]{0,255})'",
                error.msg if type(error.msg) is str else "",
            )
            if match:
                row["import_symbol"] = match.group(1)
                if type(name) is not str or not _MODULE_NAME.fullmatch(name):
                    name = match.group(2)
            if type(name) is str and len(name) <= 255 and _MODULE_NAME.fullmatch(name):
                row["import"] = loaded_module_origin(name)
        # Only the Core loader sets this on its actual namespace refusal.
        from ..plugins.errors import PluginActivationError
        if type(error) is PluginActivationError:
            evidence = error.__dict__.get("_cifereca_namespace_origin")
            if type(evidence) is dict:
                row["namespace_conflict"] = evidence
        chain.append(row)
        if error.__cause__ is not None:
            row["next"] = "cause"
            error = error.__cause__
        elif not error.__suppress_context__ and error.__context__ is not None:
            row["next"] = "context"
            error = error.__context__
        else:
            break
    return chain


class PluginExceptionEvidence:
    """One instance per admitted operation, never shared across attempts.

    Keep every observation, but refer to identical traceback evidence within
    the same scope. Periodically repeat the full trace for rotating journals.
    Saturation fails open for diagnostics: full evidence, no invented count.
    No exception, traceback frame, module or arbitrary plugin object retained.
    """

    def __init__(self, *, capacity=64, repeat_every=64):
        self._capacity = capacity
        self._repeat_every = repeat_every
        self._counts: dict[str, int] = {}
        self._attempt = None

    def observe(self, error: BaseException, *, phase: str, scope: tuple[str, ...],
                import_name: str | None = None) -> dict:
        try:
            if self._attempt is None:
                self._attempt = secrets.token_hex(16)
            chain = _exception_chain(error)
            trace = "".join(traceback.format_exception(error))
            origin = (loaded_module_origin(import_name)
                      if type(import_name) is str and _MODULE_NAME.fullmatch(import_name)
                      else None)
            exact = json.dumps([phase, scope, chain, trace, origin], ensure_ascii=True,
                               sort_keys=True, separators=(",", ":"))
            fingerprint = hashlib.sha256(exact.encode("ascii")).hexdigest()
            count = self._counts.get(fingerprint)
            if count is not None or len(self._counts) < self._capacity:
                count = (count or 0) + 1
                self._counts[fingerprint] = count
            full = count is None or (count - 1) % self._repeat_every == 0
            return {
                "attempt_ref": self._attempt, "exception_fingerprint": fingerprint,
                "exception_occurrence": count, "exception_chain": chain,
                "traceback_state": "full" if full else "repeated",
                **({"traceback": trace} if full else {}),
                **({"import_origin": origin} if origin is not None else {}),
                **({"exception_count_state": "untracked_capacity"} if count is None else {}),
            }
        except Exception:
            # Observation is never an authority or a new business failure.
            return {"traceback_state": "unavailable"}
