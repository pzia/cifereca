"""#8722 native replay evidence; never retain a widget or alter production behavior."""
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


def require_warm_surface(same, same_child, receipt, current, used):
    """Prove a retained exact paint or a distinct new physical resolution."""
    assert current, "warm document not current"
    if all(same) and same_child:
        assert receipt[0] == "cold" and receipt[3] == 0, "retained child not proven"
        return
    assert not same[1] and not same_child, "warm request/child not renewed"
    assert receipt[:4] == ("warm", 1, 0, 0), "warm exact hit not proven"
    serial = receipt[4]
    assert serial > 0 and serial not in used, "warm child proof reused"
    used.add(serial)


def require_warm_totals(fields, calls):
    """All physical work, not just the eight painted surfaces, is accounted for."""
    assert tuple(fields[1:10]) == (0,) * 9, "warm N3 work or inflight"
    assert fields[11] == 0, "warm N3 off GTK thread"
    assert fields[0] == fields[10] == len(calls), "unattributed warm N3 hit"
    assert all(delta == (1, 0, 0) for delta in calls), "warm call not a pure hit"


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
        self._warm_call_deltas = []
        self._warm_seen = set()
        self._used_warm_children = set()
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
        delta = tuple(_diff(after, before, key) for key in ("hit", "miss", "failed"))
        serial = 0
        if phase == "warm":
            self._warm_calls += 1
            self._warm_call_deltas.append(delta)
            serial = self._warm_calls
        self._children[child] = (phase, *delta, serial)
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
        child = request._child
        unknown = ("unknown", 0, 0, 0, 0)
        receipt = self._children.get(child, unknown) if child is not None else unknown
        check = widget._document_check
        current = int(callable(check) and check() is True)
        fields = (phase, route, variant, *(int(value) for value in same), *receipt[:4], current)
        print("P2_8722_SURFACE=" + ":".join(map(str, fields)), flush=True)
        if phase == "cold":
            assert key not in self._cold
            assert current and receipt[0] == "cold" and receipt[3] == 0
            # GObject weak refs track the native instance, not a recycled
            # Python id; the request and its child are plain Python objects.
            self._cold[key] = (widget.weak_ref(), ref(request), texture.weak_ref(),
                               widget._generation, ref(child))
        else:
            assert old is not None and key not in self._warm_seen
            require_warm_surface(same, old[4]() is child, receipt, current,
                                 self._used_warm_children)
            self._warm_seen.add(key)

    def finish(self):
        before = self._warm_base
        after = self._physical.stats()
        fields = (*(_diff(after, before, key) for key in _COUNTS),
                  before["inflight"], after["inflight"], self._warm_calls, self._off_thread)
        print("P2_8722_TOTAL=" + ":".join(map(str, fields)), flush=True)
        self.stop()
        expected = {(route, variant) for route in ("library", "recent", "search", "loans")
                    for variant in ("list", "detail")}
        assert self._cold.keys() == self._warm_seen == expected, "incomplete replay surfaces"
        require_warm_totals(fields, self._warm_call_deltas)
