"""#4980: mapped native loan list/detail must obey current embedded ambiguity.

Uses the BnF probe's existing synthetic, already-admitted Core projection
boundary. This is not a new SQLite association or a supplier terrain claim.
"""
from copy import deepcopy

from cifereca.core.book_cover_source_projection import exact_loan_cover_scope
from cifereca.core.loan_cover_fallback import canonical_loan_document_proof
from cifereca.core.loan_source_identity import loan_source_key
from cifereca.gui.book_widgets import BookListCell, CoverView
from cifereca.gui.loans_controller import _library_loan_covers_updated


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def verify_loan_embedded_conflict(window, loan, *, await_condition, capture,
                                  report, image_gets, complete, checkpoint):
    checkpoint("embedded_conflict_setup")
    page = window.loan_page
    key = loan_source_key(loan)
    original = window._loan_cover_projection
    epoch, owner, rows = original
    first, = [row for row in rows if row.get("local") is True]
    embedded = first["thumbnail_url"]
    supplier = loan.thumbnail_url
    assert supplier and supplier != embedded
    assert window.loan_objects[key] is loan
    assert page.selection.get_selected_item().key == key
    before_gets = tuple(image_gets)
    scope = exact_loan_cover_scope(loan)
    cache = window._loan_cover_decision_cache
    revision = window._loan_cover_decision_revision
    assert cache.peek(scope, revision=revision).uri == embedded

    def visible_pair():
        left = [cell.cover for cell in walk(page.listview)
                if isinstance(cell, BookListCell) and cell.get_mapped()
                and cell._bound_key == key and cell.cover.get_mapped()]
        right = [cover for cover in walk(page.detail)
                 if isinstance(cover, CoverView) and cover.get_mapped()]
        return tuple(left + right) if len(left) == len(right) == 1 else ()

    def painted(address):
        covers = visible_pair()
        return len(covers) == 2 and all(
            cover._url == address and cover.picture.get_paintable() is not None
            and not cover.placeholder.get_visible() and not cover.spinner.get_visible()
            for cover in covers
        )

    other = deepcopy(first)
    other.update(artifact_id="synthetic-conflict-artifact",
                 placement_id="synthetic-conflict-placement",
                 thumbnail_url="file:///tmp/cifereca-fixture-unmaterialized-conflict.png")
    other["metadata"]["cover_resolution"]["url"] = other["thumbnail_url"]
    for proof in other["_exact_loan_cover_proofs"]:
        proof.update(artifact_id=other["artifact_id"], placement_id=other["placement_id"],
                     url=other["thumbnail_url"])
    # The second proof is admitted at the synthetic producer boundary, not
    # extracted or fetched. Neither candidate may be materialized on conflict.
    def begin_conflict():
        checkpoint("embedded_conflict_publish")
        _library_loan_covers_updated(window, [*rows, other])
        await_condition("embedded_conflict_placeholder", neutral, conflicted)

    def neutral():
        covers = visible_pair()
        current = page.selection.get_selected_item()
        return (current is not None and current.key == key
                and current.thumbnail_url is None and len(covers) == 2
                and all(cover._url is None
                        and cover.picture.get_paintable() is None
                        and cover.placeholder.get_visible()
                        and not cover.spinner.get_visible()
                        for cover in covers))

    def conflicted():
        checkpoint("embedded_conflict_validate")
        current_revision = window._loan_cover_decision_revision
        assert current_revision > revision
        decision = cache.peek(scope, revision=current_revision)
        assert decision.status == "ambiguous" and decision.tier == "embedded"
        assert decision.candidate_count == 2 and not decision.uri
        assert cache.peek(scope, revision=revision) is None
        for address in (embedded, supplier, other["thumbnail_url"]):
            assert cache.selected_token(scope, revision=current_revision, uri=address) is None
        assert tuple(image_gets) == before_gets
        assert window.loan_objects[key] is loan and loan.thumbnail_url == supplier
        assert window.service._account_context_epoch == epoch
        assert window.service.current_identity.identity_id == owner
        capture("10b-bnf-embedded-conflict-placeholder")
        # Restore the original exact proof through the same live callback.
        checkpoint("embedded_conflict_restore")
        _library_loan_covers_updated(window, list(rows))
        await_condition("embedded_conflict_recovered", lambda: painted(embedded), restored)

    def restored():
        checkpoint("embedded_conflict_validate_recovery")
        decision = cache.peek(scope, revision=window._loan_cover_decision_revision)
        assert decision.status == "selected" and decision.uri == embedded
        assert tuple(image_gets) == before_gets
        assert window.loan_objects[key] is loan and loan.thumbnail_url == supplier
        capture("10c-bnf-embedded-conflict-recovered")
        report["checks"]["P0_4980_embedded_ambiguous_placeholder_real_gtk"] = True
        # #8154: same mapped pair, new decision revision, no transaction
        # proof. This is an admitted synthetic Core snapshot, not terrain.
        canonical = deepcopy(first)
        canonical.setdefault("key", "synthetic-canonical-document")
        proof = canonical_loan_document_proof((
            loan.identity_id, loan.source_provider, loan.source_credential,
            loan.source_account_id, loan.record_id, "loan",
        ), canonical)
        assert proof is not None
        canonical["_exact_loan_cover_proofs"] = [proof]
        checkpoint("canonical_loan_document_publish")
        _library_loan_covers_updated(
            window, [canonical if row is first else row for row in rows],
        )
        await_condition("canonical_loan_document_painted",
                        lambda: painted(embedded), canonical_painted)

    def canonical_painted():
        decision = cache.peek(scope, revision=window._loan_cover_decision_revision)
        assert decision.status == "selected" and decision.uri == embedded
        assert tuple(image_gets) == before_gets
        assert window.loan_objects[key] is loan and loan.thumbnail_url == supplier
        assert window.service._account_context_epoch == epoch
        assert window.service.current_identity.identity_id == owner
        report["checks"]["P1_8154_canonical_loan_document_real_gtk_warm"] = True
        # Reuse the production EPUB evidence builder and the Core fixture.
        import hashlib
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from cifereca import epub_metadata
        from cifereca.core.local_cover_evidence import project_verified_local_cover_evidence
        from io import BytesIO
        from PIL import Image
        from unittest.mock import patch
        import importlib.util

        # The Core fixture deliberately uses a header-only PNG: valid for
        # metadata tests, not for native image decoding. Keep its EPUB
        # structure, but supply a real, distinct image for the GTK scenario.
        checkpoint("canonical_epub_fixture")
        fixture_path = Path(__file__).resolve().parents[1] / "tests/test_epub_cover_contract.py"
        spec = importlib.util.spec_from_file_location("cifereca_8154_epub_fixture", fixture_path)
        assert spec is not None and spec.loader is not None
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        expected_pixel = (37, 173, 91, 255)
        encoded = BytesIO()
        Image.new("RGBA", (32, 48), expected_pixel).save(encoded, format="PNG")
        import os
        import json
        import shutil
        phase = os.environ.get("CIFERECA_8154_PHASE", "cold")
        shared = os.environ.get("CIFERECA_8154_RESTART_DIR")
        temporary = TemporaryDirectory(prefix="cifereca-8154-") if not shared else None
        root = Path(shared or temporary.name)
        epub = root / "owned.epub"
        if phase == "restart":
            data = epub.read_bytes()
            persisted = json.loads((root / "packet.json").read_text(encoding="utf-8"))
            assert persisted["pid"] != os.getpid()
            assert persisted["sha256"] == hashlib.sha256(data).hexdigest()
        else:
            with patch.object(fixture, "PNG", encoded.getvalue()):
                data = fixture._write_epub(epub, epub3=True)
        sha = hashlib.sha256(data).hexdigest()
        facts = project_verified_local_cover_evidence(
            identity_id=owner, book_key="artifact:sha256:" + sha,
            artifact_id="sha256:" + sha, placement_id="placement:8154:cold",
            artifact_sha256=sha, verified_path=epub,
            artifact_metadata=epub_metadata.inspect_epub(epub),
        )
        assert facts is not None and facts.embedded is not None
        image = epub_metadata.cover_cache_dir() / facts.embedded.resource.cache_name
        if phase == "restart":
            assert persisted["scope"] == [loan.identity_id, loan.source_provider,
                                           loan.source_credential, loan.source_account_id,
                                           loan.record_id]
            shutil.copy2(root / "embedded.png", image)
            assert hashlib.sha256(image.read_bytes()).hexdigest() == persisted["image_sha256"]
            cache_mtime = image.stat().st_mtime_ns
        else:
            image.unlink(missing_ok=True)
        cold = {
            **first, "key": facts.scope.source_key,
            "artifact_id": facts.scope.artifact_id,
            "placement_id": facts.scope.placement_id,
            "thumbnail_url": None, "metadata": {},
            "_exact_local_cover_evidence": facts,
        }
        cold_proof = canonical_loan_document_proof((
            loan.identity_id, loan.source_provider, loan.source_credential,
            loan.source_account_id, loan.record_id, "loan",
        ), cold)
        assert cold_proof is not None
        cold["_exact_loan_cover_proofs"] = [cold_proof]
        assert "loan_id" not in cold_proof and "url" not in cold_proof
        # The canonical EPUB must work even when the supplier provides
        # no thumbnail. Keep the original Loan and inventory for recovery.
        from copy import copy
        original_loans = list(window.service.last_loans)
        missing = copy(loan)
        missing.thumbnail_url = None
        assert loan_source_key(missing) == key

        def exact_pixels(cover):
            from gi.repository import Gdk
            texture = cover.picture.get_paintable()
            if not isinstance(texture, Gdk.Texture):
                return False
            with Image.open(BytesIO(texture.save_to_png_bytes().get_data())) as painted_image:
                actual = painted_image.convert("RGBA")
                # N4 may paint a size-specific preview. For this uniform
                # fixture every pixel must match, even after resampling.
                return actual.width > 0 and actual.height > 0 and (
                    actual.tobytes() == bytes(expected_pixel) * (actual.width * actual.height)
                )

        def cold_painted():
            covers = visible_pair()
            return image.is_file() and len(covers) == 2 and all(
                not cover.placeholder.get_visible()
                and not cover.spinner.get_visible()
                and exact_pixels(cover)
                for cover in covers
            )

        def revoke():
            checkpoint("canonical_epub_verify_pixels")
            with Image.open(image) as cached:
                expected = cached.convert("RGBA")
                assert expected.size == (32, 48)
                assert expected.tobytes() == bytes(expected_pixel) * (32 * 48)
            assert all(exact_pixels(cover) for cover in visible_pair())
            assert window.loan_objects[key] is missing
            assert missing.thumbnail_url is None and loan.thumbnail_url == supplier
            report["checks"]["P1_8154_canonical_epub_exact_pixels_real_gtk"] = True
            report["checks"]["P1_8154_canonical_epub_no_thumbnail_real_gtk"] = True
            assert tuple(image_gets) == before_gets
            # Keep the closed 224-capture visual inventory unchanged.
            # Exact native pixels are attested by the boolean witness above.
            report["checks"]["P1_8154_canonical_epub_cold_real_gtk"] = True
            if phase == "restart":
                assert image.stat().st_mtime_ns == cache_mtime
                assert hashlib.sha256(image.read_bytes()).hexdigest() == persisted["image_sha256"]
            elif shared:
                shutil.copy2(image, root / "embedded.png")
                (root / "packet.json").write_text(json.dumps({
                    "pid": os.getpid(), "sha256": sha,
                    "scope": [loan.identity_id, loan.source_provider,
                              loan.source_credential, loan.source_account_id, loan.record_id],
                    "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                }), encoding="utf-8")
            _library_loan_covers_updated(window, [
                {**cold, "_exact_loan_cover_proofs": []},
            ])
            await_condition("canonical_epub_revoked", neutral_without_thumbnail, revoked)

        def neutral_without_thumbnail():
            covers = visible_pair()
            return len(covers) == 2 and all(
                cover.picture.get_paintable() is None
                and cover.placeholder.get_visible() and not cover.spinner.get_visible()
                for cover in covers
            )

        def revoked():
            from cifereca.gui.loan_cover_n2_bridge import loan_embedded_cover_for_host
            assert loan_embedded_cover_for_host(window, missing) is None
            assert tuple(image_gets) == before_gets
            assert missing.thumbnail_url is None
            report["checks"]["P1_8154_canonical_epub_revocation_real_gtk"] = True
            if phase == "restart":
                report["checks"]["P1_8154_canonical_epub_restart_real_gtk"] = True
            if temporary is not None:
                temporary.cleanup()
            window._populate_loans(original_loans)
            _library_loan_covers_updated(window, list(rows))
            assert page.select_key(key)
            await_condition("canonical_loan_document_restored",
                            lambda: painted(embedded), complete)

        assert image.exists() == (phase == "restart")
        checkpoint("canonical_epub_publish_cold")
        # Set the exact projection before rendering, so a transient legacy
        # supplier path cannot make an extra GET during the inventory swap.
        window._loan_cover_projection = (epoch, owner, (cold,))
        window._populate_loans([missing if x is loan else x for x in original_loans])
        _library_loan_covers_updated(window, [cold])
        assert page.select_key(key)
        await_condition("canonical_epub_cold_painted", cold_painted, revoke)


    await_condition("embedded_conflict_initial_paint", lambda: painted(embedded), begin_conflict)
