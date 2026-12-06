"""Synthetic receipt is not a human review."""
import sys
import hashlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))
import notice_c_automated_receipt as receipt

SHA = "a" * 40


def rows(count):
    return [dict(width="1366", stage=str(i), appearance=mode,
                 sha256=digest * 64)
            for i in range(count // 2)
            for mode, digest in (("light", "b"), ("dark", "c"))]


@pytest.fixture
def matrix(monkeypatch):
    generic = Mock(return_value=(rows(128), "b" * 64))
    bnf = Mock(return_value=(rows(96), "c" * 64))
    aba = Mock()
    monkeypatch.setattr(receipt.generic, "verify_captures", generic)
    monkeypatch.setattr(receipt.bnf, "inventory", bnf)
    monkeypatch.setattr(receipt, "native_aba_report", aba)
    monkeypatch.setattr(receipt, "clean_head", lambda: SHA)
    monkeypatch.setattr(receipt, "verify_native_titles", Mock())
    monkeypatch.setattr(receipt, "capture_pixel_digest", lambda root, row, family: row["sha256"])
    return SimpleNamespace(generic=generic, bnf=bnf, aba=aba)


def test_closed_receipt(tmp_path, matrix):
    result = receipt.verify(tmp_path, SHA)
    assert result == dict(status="SYNTHETIC_GTK_MATRIX_VERIFIED", git_sha=SHA,
                          capture_count=224, native_aba_surfaces_per_configuration=12,
                          generic_fingerprint="b" * 64, bnf_fingerprint="c" * 64,
                          human_visual_review=False)
    assert matrix.aba.call_count == 4
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("family,count", [("generic", 127), ("bnf", 95)])
def test_missing_capture_refused(tmp_path, matrix, family, count):
    getattr(matrix, family).return_value = ([{}] * count, "d" * 64)
    with pytest.raises(receipt.CaptureError):
        receipt.verify(tmp_path, SHA)


def test_aba_failure_refused(tmp_path, matrix):
    matrix.aba.side_effect = receipt.CaptureError("invalid native report")
    with pytest.raises(receipt.CaptureError):
        receipt.verify(tmp_path, SHA)


def test_head_changed_refused(tmp_path, matrix, monkeypatch):
    monkeypatch.setattr(receipt, "clean_head", lambda: "f" * 40)
    with pytest.raises(receipt.CaptureError):
        receipt.verify(tmp_path, SHA)
    with pytest.raises(receipt.CaptureError):
        receipt.run(sys.executable, SHA)


def test_identical_theme_refused(tmp_path, matrix):
    captures = rows(128)
    captures[1]["sha256"] = captures[0]["sha256"]
    matrix.generic.return_value = (captures, "b" * 64)
    with pytest.raises(receipt.CaptureError):
        receipt.verify(tmp_path, SHA)


def test_invalid_fingerprint_refused(tmp_path, matrix):
    matrix.bnf.return_value = (rows(96), "not-a-digest")
    with pytest.raises(receipt.CaptureError):
        receipt.verify(tmp_path, SHA)


def test_png_metadata_cannot_fake_distinct_theme_pixels(tmp_path, monkeypatch):
    from PIL import Image, PngImagePlugin

    def png(color, note):
        out = BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("note", note)
        Image.new("RGB", (4, 4), color).save(out, format="PNG", pnginfo=info)
        return out.getvalue()

    light = png("white", "light")
    dark = png("white", "dark")
    def sha(raw):
        return hashlib.sha256(raw).hexdigest()
    assert sha(light) != sha(dark)
    captures = [
        dict(width="1366", stage="test", appearance=mode, sha256=sha(raw))
        for mode, raw in (("light", light), ("dark", dark))
    ]
    samples = {"light": light, "dark": dark}
    monkeypatch.setattr(
        receipt, "capture_pixel_digest",
        lambda root, row, family: receipt.pixel_digest(
            samples[row["appearance"]], row["sha256"]),
    )
    with pytest.raises(receipt.CaptureError, match="identical theme pair"):
        receipt.verify_theme_pairs(captures, tmp_path, "generic")
    samples["dark"] = png("black", "dark")
    captures[1]["sha256"] = sha(samples["dark"])
    receipt.verify_theme_pairs(captures, tmp_path, "generic")
    with pytest.raises(receipt.CaptureError, match="changed after validation"):
        receipt.pixel_digest(light, sha(samples["dark"]))


def test_title_geometry_and_contrast_refuse_negative_witnesses():
    from PIL import Image
    from notice_c_native_readability import require_inside, check_pixels
    require_inside((1, 1, 8, 8), (0, 0, 10, 10))
    for clipped in ((-1, 1, 8, 8), (1, 1, 10, 8), (1, 1, 8, 10), (1, 1, 0, 8)):
        with pytest.raises(AssertionError, match="clipped"):
            require_inside(clipped, (0, 0, 10, 10))
    for background, foreground in ((255, 0), (0, 255)):
        image = Image.new("RGB", (12, 12), (background,) * 3)
        with pytest.raises(AssertionError, match="contrast or paint"):
            check_pixels(image, (foreground,) * 3)
        for x in range(4):
            image.putpixel((x + 3, 5), (foreground,) * 3)
        check_pixels(image, (foreground,) * 3)
    image = Image.new("RGB", (12, 12), (255,) * 3)
    for x in range(4):
        image.putpixel((x + 3, 5), (190,) * 3)
    with pytest.raises(AssertionError, match="contrast or paint"):
        check_pixels(image, (190,) * 3)


@pytest.mark.parametrize("bad", [None, False, 1, "true"])
def test_native_title_receipt_refuses_missing_or_nonboolean(tmp_path, monkeypatch, bad):
    import json
    payload = dict(git_sha=SHA, status="PASS", checks={
        "synthetic_native_title_readable": True,
        "synthetic_native_title_0": True,
        "synthetic_native_title_1": bad,
    })
    payload["checks"].update(dict.fromkeys((*receipt.route_title_keys(), *receipt.borrower_title_keys()), True))
    def read(*args):
        return json.dumps(payload).encode()
    monkeypatch.setattr(receipt.generic, "read_regular", read)
    monkeypatch.setattr(receipt.bnf, "read_regular", read)
    with pytest.raises(receipt.CaptureError, match="missing native title witness"):
        receipt.verify_native_titles(tmp_path, SHA)
    payload["checks"]["synthetic_native_title_1"] = True
    receipt.verify_native_titles(tmp_path, SHA)


def test_every_native_route_title_is_required(tmp_path, monkeypatch):
    import json
    keys = (*receipt.route_title_keys(), *receipt.borrower_title_keys())
    assert len(keys) == len(set(keys)) == 32
    payload = dict(git_sha=SHA, status="PASS", checks={
        "synthetic_native_title_readable": True,
        "synthetic_native_title_0": True,
        "synthetic_native_title_1": True,
        **dict.fromkeys(keys, True),
    })

    def read(*args):
        return json.dumps(payload).encode()

    monkeypatch.setattr(receipt.generic, "read_regular", read)
    monkeypatch.setattr(receipt.bnf, "read_regular", read)
    receipt.verify_native_titles(tmp_path, SHA)
    for key in keys:
        del payload["checks"][key]
        with pytest.raises(receipt.CaptureError, match="missing native title witness"):
            receipt.verify_native_titles(tmp_path, SHA)
        payload["checks"][key] = True


def test_closed_title_failure_does_not_export_report_content():
    from notice_c_native_readability import failure_code
    stage = "00-notice-c-library-list-cold"
    report = dict(git_sha=SHA, status="FAIL",
                  synthetic_title_failure={"stage": stage, "code": "geometry"},
                  error="PRIVATE_TOKEN")
    assert receipt.closed_title_failure(report, SHA) == {
        "failed_title_stage": stage, "failed_title_code": "geometry",
    }
    assert failure_code(AssertionError("native title clipped")) == "geometry"
    assert failure_code(AssertionError("PRIVATE_TOKEN")) == "other_assertion"
    assert failure_code(RuntimeError("PRIVATE_TOKEN")) == "runtime"
    assert receipt.closed_title_failure(report, "f" * 40) == {}
    for invalid in (
        {"stage": "PRIVATE_TOKEN", "code": "geometry"},
        {"stage": stage, "code": "PRIVATE_TOKEN"},
        {"stage": stage, "code": []},
        {"stage": stage, "code": "geometry", "private": "PRIVATE_TOKEN"},
    ):
        report["synthetic_title_failure"] = invalid
        assert receipt.closed_title_failure(report, SHA) == {}


def test_native_stack_wait_checks_nested_and_outer_crossfades():
    from notice_c_native_readability import stack_transition_running

    class Node:
        def __init__(self, parent=None):
            self.parent = parent

        def get_parent(self):
            return self.parent

    class Stack(Node):
        running = False

        def get_transition_running(self):
            return self.running

    window = Node()
    outer = Stack(window)
    inner = Stack(Node(outer))
    cover = Node(inner)
    assert not stack_transition_running(cover, window, Stack)
    outer.running = True
    assert stack_transition_running(cover, window, Stack)
    outer.running = False
    inner.running = True
    assert stack_transition_running(cover, window, Stack)
    inner.running = False
    assert not stack_transition_running(cover, window, Stack)
    with pytest.raises(AssertionError, match="hierarchy"):
        stack_transition_running(cover, Node(), Stack)


def test_native_pixel_failure_distinguishes_low_contrast_and_unpainted():
    from PIL import Image
    from notice_c_native_readability import check_pixels, failure_code

    crop = Image.new("RGB", (12, 12), "white")
    for foreground, code in (((0, 0, 0), "paint"), ((190, 190, 190), "contrast")):
        with pytest.raises(AssertionError) as error:
            check_pixels(crop, foreground)
        assert failure_code(error.value) == code


def test_native_search_aba_observations_are_closed():
    stage = "native_epub_exact_search_detail_late_aba"
    report = dict(git_sha=SHA, status="FAIL", local_c_stage=stage,
                  local_c_failure_code="assertion",
                  local_c_search_aba_observations={
                      "holdings_replaced_expected_header": True,
                      "mapped_header_same_after_idle": False,
                      "row_same_after_idle": 1,
                      "texture_same_after_idle": "PRIVATE_TOKEN",
                      "private": "PRIVATE_TOKEN",
                  })
    result = receipt.closed_local_c_failure(report, SHA)
    assert result["failed_local_c_search_aba_observations"] == {
        "holdings_replaced_expected_header": True,
        "mapped_header_same_after_idle": False,
    }
    assert "PRIVATE_TOKEN" not in repr(result)
    assert receipt.closed_local_c_failure(report, "f" * 40) == {}
    report["status"] = "PASS"
    assert receipt.closed_local_c_failure(report, SHA) == {}
    report["status"] = "FAIL"
    report["local_c_stage"] = "native_epub_exact_search_list_late_aba"
    assert "failed_local_c_search_aba_observations" not in receipt.closed_local_c_failure(report, SHA)
    report["local_c_stage"] = stage
    for invalid in (None, True, 1, [], "PRIVATE_TOKEN", {"row_same_after_idle": []}):
        report["local_c_search_aba_observations"] = invalid
        assert "failed_local_c_search_aba_observations" not in receipt.closed_local_c_failure(report, SHA)


@pytest.mark.parametrize("outcome", ["success", "error"])
def test_native_search_holdings_observer_preserves_delivery(outcome):
    import ast

    path = Path(__file__).resolve().parents[1] / "e2e/notice_c_local_views_contract.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    helper = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_observe_native_search_holdings")
    namespace = {}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), str(path), "exec"), namespace)
    remote, other, cover, replacement, row, payload, returned = (object() for _ in range(7))
    selected = SimpleNamespace(row=row)
    panel = SimpleNamespace(_last_header_cover=lambda: cover)
    page = SimpleNamespace(detail=panel, selection=SimpleNamespace(
        get_selected_item=lambda: selected.row))
    window = SimpleNamespace(search_page=page, _search_detail_request_context=lambda: (1, 2, 3, "fixture"))
    observations, calls = {}, []
    phase = {"stage": "before_replay"}

    def original(selected_id, item, value, *, context=None):
        calls.append((selected_id, item, value, context))
        panel._last_header_cover = lambda: replacement
        return returned

    wrapped = namespace[helper.name](window, remote, original, outcome, phase, observations)
    assert wrapped("fixture", other, payload, context=(1, 2)) is returned
    assert observations == {}
    assert wrapped("fixture", remote, payload, context=(1, 2)) is returned
    assert observations == {f"holdings_{outcome}_before_replay": True}
    phase.update(stage="late_replay", expected_cover=cover)
    panel._last_header_cover = lambda: cover
    assert wrapped("fixture", remote, payload, context=(1, 2)) is returned
    assert observations == {
        f"holdings_{outcome}_before_replay": True,
        f"holdings_{outcome}_late_replay": True,
        "holdings_replaced_header_during_replay": True,
        "holdings_replaced_header_same_context": True,
        "holdings_replaced_expected_header": True,
    }
    assert calls == [("fixture", other, payload, (1, 2))] + [
        ("fixture", remote, payload, (1, 2))] * 2
    observations.clear()
    phase.clear()
    assert wrapped("fixture", remote, payload) is returned
    assert observations == {}

    def failing(*args, **kwargs):
        raise RuntimeError("fixture failure")

    phase.update(stage="late_replay", expected_cover=cover)
    wrapped = namespace[helper.name](window, remote, failing, outcome, phase, observations)
    with pytest.raises(RuntimeError, match="fixture failure"):
        wrapped("fixture", remote, payload)
    assert observations == {f"holdings_{outcome}_late_replay": True}


@pytest.mark.parametrize("case", ["current", "stale", "foreign_payload", "changed_row",
                                  "changed_context", "no_replacement", "error", "late_replay"])
def test_native_search_aba_requires_current_gtk_holdings_delivery(case):
    import ast

    path = Path(__file__).resolve().parents[1] / "e2e/notice_c_local_views_contract.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {"_observe_native_search_holdings", "_native_search_holdings_delivered"}
    helpers = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(helpers) == 2
    namespace = {}
    exec(compile(ast.Module(body=helpers, type_ignores=[]), str(path), "exec"), namespace)
    remote, cover, replacement, row, payload = (object() for _ in range(5))
    state = SimpleNamespace(row=row, context=(1, 2, 3, "fixture"))
    panel = SimpleNamespace(_last_header_cover=lambda: cover)
    window = SimpleNamespace(
        search_page=SimpleNamespace(detail=panel, selection=SimpleNamespace(
            get_selected_item=lambda: state.row)),
        _search_detail_request_context=lambda: state.context,
    )
    delivery = {"payload": payload}
    phase = {"stage": "late_replay" if case == "late_replay" else "before_replay"}
    ready = namespace["_native_search_holdings_delivered"]
    calls = []

    def render(selected_id, item, value, *, context=None):
        calls.append((selected_id, item, value, context))
        assert not ready(window, row, cover, delivery)
        if case != "no_replacement":
            panel._last_header_cover = lambda: replacement
        if case == "changed_row":
            state.row = object()
        if case == "changed_context":
            state.context = (2, 2, 3, "fixture")

    wrapped = namespace["_observe_native_search_holdings"](
        window, remote, render, "error" if case == "error" else "success",
        phase, {}, delivery=delivery,
    )
    # N2 may already have painted; no worker result can arm ABA until
    # the exact current GTK renderer returns on the same row and context.
    assert not ready(window, row, cover, delivery)
    value = object() if case == "foreign_payload" else payload
    context = (0, 2, 3, "fixture") if case == "stale" else state.context
    wrapped("fixture", remote, value, context=context)
    assert calls == [("fixture", remote, value, context)]
    assert ready(window, row, replacement, delivery) is (case == "current")
    if case == "current":
        assert not ready(window, row, cover, delivery)
        state.context = (2, 2, 3, "fixture")
        assert not ready(window, row, replacement, delivery)


@pytest.mark.parametrize("status", ["FAIL", "RUNNING", "PASS"])
def test_generic_checkpoint_exact_report(tmp_path, monkeypatch, status):
    probe = tmp_path / "e2e/book_detail_probe.py"
    probe.parent.mkdir()
    probe.write_text('_PUBLIC_STAGE_CODES = frozenset(["search_initial"])\nlater(1, fn)\n')
    monkeypatch.setattr(receipt, "ROOT", tmp_path)
    report = dict(git_sha=SHA, scenario="book-detail-gtk", width=1366, status=status,
                  public_stage="search_initial", callback_line=2,
                  capture_failure_phase="imagegrab", error="PRIVATE_TOKEN")
    result = receipt.closed_generic_probe_failure(report, SHA, "book-detail-1366")
    expected = {"failed_generic_report_state": status}
    if status != "PASS":
        expected.update(failed_generic_public_stage="search_initial",
                        failed_generic_callback_line=2, failed_generic_capture_phase="imagegrab")
    assert result == expected
    assert receipt.closed_generic_probe_failure(report, "f" * 40, "book-detail-1366") == {
        "failed_generic_report_state": "identity_invalid"}
    assert receipt.closed_generic_probe_failure(report, SHA, "book-detail-1600") == {
        "failed_generic_report_state": "identity_invalid"}
    report.update(status="FAIL", public_stage="PRIVATE_TOKEN", callback_line=True,
                  capture_failure_phase=["PRIVATE_TOKEN"])
    assert receipt.closed_generic_probe_failure(report, SHA, "book-detail-1366") == {
        "failed_generic_report_state": "FAIL"}
    report["status"] = ["PRIVATE_TOKEN"]
    assert receipt.closed_generic_probe_failure(report, SHA, "book-detail-1366") == {
        "failed_generic_report_state": "status_invalid"}


@pytest.mark.parametrize("code", [-6, 134, 1, 0, True, 999, "PRIVATE_TOKEN"])
def test_generic_runner_exit_is_closed(tmp_path, code):
    import json
    scenario = "book-detail-1366"
    result = receipt.closed_generic_runner_failure(tmp_path, scenario, 250)
    assert result == {"failed_generic_runner_exit": 250, "failed_generic_runner_summary": "unavailable"}
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps([dict(scenario=scenario, returncode=code, stderr="PRIVATE_TOKEN")]))
    expected = {"failed_generic_runner_exit": 250, "failed_generic_runner_summary": "invalid"}
    if type(code) is int and -255 <= code <= 255 and code:
        expected.update(failed_generic_runner_summary="observed", failed_generic_probe_exit=code)
    assert receipt.closed_generic_runner_failure(tmp_path, scenario, 250) == expected
    assert receipt.closed_generic_runner_failure(tmp_path, "bnf-covers-1366", 250) == {}
    summary.write_text(json.dumps([dict(scenario="book-detail-1600", returncode=134)]))
    assert receipt.closed_generic_runner_failure(tmp_path, scenario, 250) == {
        "failed_generic_runner_exit": 250, "failed_generic_runner_summary": "invalid"}
    summary.write_text("PRIVATE_TOKEN")
    assert receipt.closed_generic_runner_failure(tmp_path, scenario, 250) == {
        "failed_generic_runner_exit": 250, "failed_generic_runner_summary": "unavailable"}
