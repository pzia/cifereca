"""Temporary #8722 native observations; never alter a verdict or retain a widget."""
from __future__ import annotations

import re
from threading import get_ident
from unittest.mock import patch
from weakref import WeakKeyDictionary, ref

_COUNTS = ("hit", "miss", "failed", "ok_recent_count", "failed_recent_count",
           "singleflight", "cooldown", "overflow")
_VERSION = r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}"
_NUMBER = r"-?[0-9]{1,6}"
_MARKERS = (
    re.compile(r"P2_8722_ENV=" + ":".join([_VERSION] * 3)),
    re.compile(r"P2_8722_SURFACE=(cold|warm):(library|recent|search|loans):(list|detail):"
               r"[01]:[01]:[01]:[01]:(cold|warm|unknown):" + ":".join([_NUMBER] * 3)
               + r":[01]"),
    re.compile(r"P2_8722_TOTAL=" + ":".join([_NUMBER] * 12)),
)


def closed_replay_receipts(output):
    """Only fixed synthetic enums and bounded numbers may leave the child."""
    return [line for line in output.splitlines()
            if any(pattern.fullmatch(line) for pattern in _MARKERS)][:36]


def _version(values):
    return ".".join(str(int(value)) for value in values)


def _diff(after, before, key):
    return after["n3_epub_" + key] - before["n3_epub_" + key]


class NativeReplayTrace:
    def __init__(self, loader, resource, source_path, gtk_thread):
        self._physical = loader._epub_physical
        self._resource = resource
        self._source_path = source_path
        self._gtk_thread = gtk_thread
        self._children = WeakKeyDictionary()
        self._cold = {}
        self._warm_base = None
        self._warm_calls = 0
        self._off_thread = 0
        self._original = loader.load_exact_epub
        self._patch = patch.object(loader, "load_exact_epub", new=self._observe_load)
        self._patch.start()

    def stop(self):
        self._patch.stop()

    def environment(self, python, gtk, gi):
        print("P2_8722_ENV=" + ":".join(map(_version, (python, gtk, gi))), flush=True)

    def _observe_load(self, source, **kwargs):
        resource = self._resource
        if (source.scope != resource.scope or source.artifact_sha256 != resource.artifact_sha256
                or source.member != resource.member or source.cache_name != resource.cache_name
                or kwargs.get("source_path") != self._source_path):
            return self._original(source, **kwargs)
        if get_ident() != self._gtk_thread:
            self._off_thread += 1
            return self._original(source, **kwargs)
        phase = "cold" if self._warm_base is None else "warm"
        before = self._physical.stats()
        child = self._original(source, **kwargs)
        after = self._physical.stats()
        self._children[child] = (phase, *(_diff(after, before, key)
                                          for key in ("hit", "miss", "failed")))
        if phase == "warm":
            self._warm_calls += 1
        return child

    def begin_warm(self):
        self._warm_base = self._physical.stats()

    def surface(self, phase, route, variant, widget, texture):
        request = widget._request
        key = (route, variant)
        old = self._cold.get(key)
        same = (False, False, False, False)
        if old is not None:
            same_widget = old[0]() is widget
            same = (same_widget, old[1]() is request, old[2]() is texture,
                    same_widget and old[3] == widget._generation)
        if phase == "cold":
            # GObject weak refs track the native instance, not a recycled
            # Python id; the request is a plain Python object.
            self._cold[key] = (widget.weak_ref(), ref(request), texture.weak_ref(), widget._generation)
        child = request._child
        receipt = self._children.get(child, ("unknown", 0, 0, 0)) if child is not None else ("unknown", 0, 0, 0)
        check = widget._document_check
        current = int(callable(check) and check() is True)
        fields = (phase, route, variant, *(int(value) for value in same), *receipt, current)
        print("P2_8722_SURFACE=" + ":".join(map(str, fields)), flush=True)

    def finish(self):
        before = self._warm_base
        after = self._physical.stats()
        fields = (*(_diff(after, before, key) for key in _COUNTS),
                  before["inflight"], after["inflight"], self._warm_calls, self._off_thread)
        print("P2_8722_TOTAL=" + ":".join(map(str, fields)), flush=True)
        self.stop()
