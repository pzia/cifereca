"""Native facet construction preserves properties and per-bind callback ownership."""
import ast
from pathlib import Path
from types import SimpleNamespace


def test_native_facet_constructor_properties_and_independent_callbacks():
    source = Path("src/cifereca/gui/book_widgets.py").read_text()
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "attribute_tag")

    class Widget:
        __gtype__ = object()

        def __init__(self, **kwargs):
            self.props = kwargs
            self.classes = []
            self.signals = {}

        def add_css_class(self, name):
            self.classes.append(name)

        def connect(self, name, callback):
            self.signals[name] = callback

    class Label(Widget):
        pass

    class Button(Widget):
        pass

    def add_css(widget, *classes):
        for name in classes:
            widget.add_css_class(name)

    env = dict(Gtk=SimpleNamespace(Label=Label, Button=Button,
                                   Align=SimpleNamespace(START=1, CENTER=2)),
               Pango=SimpleNamespace(EllipsizeMode=SimpleNamespace(END=3)),
               compact_facet_label=lambda value: value[:5],
               LIST_FACET_MAX_CHARS=5, _add_css=add_css)
    exec(compile(ast.Module(body=[node], type_ignores=[]), "<facet>", "exec"), env)
    create = env["attribute_tag"]
    calls = []
    a = create("abcdef", lambda _: calls.append("a"), group="content", tooltip="full")
    b = create("abcdef", lambda _: calls.append("b"))
    plain = create("abcdef")
    assert a is not b and a.props["child"] is not b.props["child"]
    assert a.props["child"].props == dict(label="abcde", xalign=0,
        single_line_mode=True, ellipsize=3, max_width_chars=5, hexpand=True)
    assert a.props["tooltip_text"] == "full"
    assert a.props["halign"] == 1 and a.props["valign"] == 2
    assert a.classes == ["flat", "book-tag", "tag-content"]
    assert b.classes == ["flat", "book-tag", "tag-form"]
    assert plain.props["tooltip_text"] == "abcdef"
    assert not plain.signals
    a.signals["clicked"](a)
    b.signals["clicked"](b)
    assert calls == ["a", "b"]
