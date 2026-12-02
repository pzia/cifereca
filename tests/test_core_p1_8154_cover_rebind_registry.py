from cifereca.gui.canonical_occurrence_cover import watch_canonical_cover, rebind_canonical_covers


class Host:
    pass


class Widget:
    def __init__(self):
        self.mapped = True
        self.handlers = []

    def get_mapped(self):
        return self.mapped

    def connect(self, signal, callback):
        assert signal == "map"
        self.handlers.append(callback)


def test_publication_revocation_and_remap():
    host = Host()
    widget = Widget()
    observed = []
    host._canonical_cover_projection = "A"
    watch_canonical_cover(host, widget, lambda w: observed.append(host._canonical_cover_projection))
    rebind_canonical_covers(host)
    host._canonical_cover_projection = None
    rebind_canonical_covers(host)
    widget.mapped = False
    host._canonical_cover_projection = "B"
    rebind_canonical_covers(host)
    assert observed == ["A", None]
    widget.mapped = True
    widget.handlers[0](widget)
    assert observed == ["A", None, "B"]
    watch_canonical_cover(host, widget, lambda w: observed.append("new"))
    assert len(widget.handlers) == 1
    widget.handlers[0](widget)
    assert observed[-1] == "new"
