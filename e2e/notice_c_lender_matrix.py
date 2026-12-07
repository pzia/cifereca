#!/usr/bin/env python3
"""#8668: GTK lender visibility/consent on a synthetic, genuinely admitted C.

Reuse the native public-branch fixture contract from #4988, real SQLite,
MainWindow, TaskRunner, Search, Recommendations and native Adw dialogs.
Only the online supplier boundary is simulated; no request or loan is allowed.
Run inside the existing book-detail-1366 GTK/Xvfb scenario, not the capture
inventory matrix (#4980). No new workflow or external fixture.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/plugins/recommendations"))
sys.path.insert(0, str(ROOT / "environnements/openai-chat-debian"))


def checkpoint(stage):
    print("CIFERECA_GTK_LENDER_STAGE:" + stage, flush=True)


def _report_exception(kind, value, tb):
    # This process contains exclusively synthetic inputs. Nevertheless only
    # exact source coordinates, not arbitrary exception details, are public.
    while tb is not None:
        if Path(tb.tb_frame.f_code.co_filename).resolve() == Path(__file__).resolve():
            print("CIFERECA_GTK_LENDER_FAILURE_LINE:" + str(tb.tb_lineno), flush=True)
        tb = tb.tb_next
    sys.__excepthook__(kind, value, None)


sys.excepthook = _report_exception
checkpoint("imports")
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk
from x11_input import X11Input

from cifereca.brokers import CatalogBrokerImpl
from cifereca.config import Config
from cifereca.core.borrow_action_scope import borrow_claim_key
from cifereca.core.borrow_for_identity_public_branch import (
    capture_public_branch_borrow_call, stamp_public_branch_borrow_response,
)
from cifereca.core.consultation_scope import ConsultationGroup
from cifereca.core.notice_c_cover_index import persist_consolidated_cover_source
from cifereca.core.notice_c_recommendation_known import known_public_c_binding_facts
from cifereca.core.notice_cover_repository import persist_notice_cover
from cifereca.core.notice_search_cover_producer import admit_public_search_catalogue
from cifereca.core.search_orchestration import _public_rows_from_response
from cifereca.diagnostics import Diagnostics
from cifereca.gui.library_page_controller import select_library_consultation
from cifereca.gui.main_window import MainWindow
from cifereca.gui.plugin_ui_host import _UiHost
from cifereca.gui.query_model import QueryState
from cifereca.models import Account, SearchResult
from cifereca.plugin_api import ProviderSearchResponse, PublicSearchNotice
from cifereca.providers.base import (
    ManualBorrowPolicy, ProviderCapabilities, ProviderDescriptor, ProviderSession,
)
from cifereca.services import LibraryService
from cifereca.storage import Storage

checkpoint("imports_complete")

TITLE = "Même titre"
SCOPES = (
    (False, None), (True, None), (True, "alex"), (True, "bob"),
    (True, "both"), (True, "neither"), (True, "empty"),
)
SURFACES = ("search", "recommendations", "online")


class OfflineSession(ProviderSession):
    def __init__(self, account):
        super().__init__(
            descriptor=ProviderDescriptor(
                id="paris", display_name="Paris", description="synthetic #8668",
                state="ready", capabilities=ProviderCapabilities(
                    search=True, borrow=True, authentication=True,
                ),
                manual_borrow_policy=ManualBorrowPolicy(
                    docbase="DILICOM", primary_borrower_id="",
                    source_selection_key="primary_paris_connection_id",
                    verification="provider_observed", observed_loan_account_alias="primary",
                ),
                existing_primary_loan_account_alias="primary",
                authenticated_search_public_edition_branches_v1=(
                    ("DILICOM", "EBOOKS", "digital", None),
                ),
            ),
            credential_id=account.credential_id, label="Fixture",
            credentials={}, options={},
        )
        self._accounts = [account]
        self.connected = True
        self._epoch = 7
        self.calls = 0

    def forbidden(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("unexpected supplier operation")

    connect = search = borrow = borrow_explicit_with_claim = forbidden

    def close(self):
        self.connected = False


def notice(credential, *, record="record-1", title=TITLE, collection=None):
    return SearchResult(
        id=record + ":" + credential, record_id=record, docbase="DILICOM",
        medium="digital", title=title, author="Autrice témoin",
        type="ebook", format="EPUB", publisher=None, published_at=None,
        description=None, thumbnail_url=None, friendly_url=None,
        scenario="EBOOKS", source_provider="paris", source_credential=credential,
        source_collection=collection, source_account_id=None,
        owned=False, downloadable=False, download_url=None, metadata={},
    )


def seed(root, same_profile):
    config = Config(root / "config.json")
    config.set("library.directory", str(root / "EBooks"))
    config.set("identities", [
        {"id": key, "label": label, "directory_name": key,
         "preferences": {"reading_languages": ["fr"]},
         "primary_paris_connection_id": "card-" + key}
        for key, label in (("default", "Lecteur"), ("alex", "Alex"), ("bob", "Bob"))
    ])
    config.set("providers.accounts", [])
    config.set_consultation_groups({
        key: ConsultationGroup(key, frozenset(members))
        for key, members in (
            ("alex", ("alex",)), ("bob", ("bob",)), ("both", ("alex", "bob")),
            ("neither", ("default",)), ("empty", ()),
        )
    })
    diagnostics = Diagnostics()
    service = LibraryService(config, Storage(root / "db.sqlite3"), diagnostics)
    try:
        assert service.current_identity.identity_id == "default"
        accounts = (
            Account(identity_id="alex", provider_id="paris", credential_id="card-alex",
                    unique_id="", display_name="Réseau municipal", is_primary=True),
            Account(identity_id="alex" if same_profile else "bob", provider_id="paris",
                    credential_id="card-second", unique_id="",
                    display_name="Réseau municipal", is_primary=True),
        )
        service.accounts = list(accounts)
        service._provider_plugin_ids["paris"] = "fixture.paris"
        manager = NS(
            status=lambda _id: NS(enabled=True, state="ready", descriptor=NS(
                id="fixture.paris", type="provider.library",
                capabilities=("acquisition.borrow",),
            )),
            enabled_for_identity=lambda *_args: True,
        )
        sessions = []
        for account in accounts:
            config.upsert_provider_account({
                "id": account.credential_id, "provider": "paris",
                "identity_id": account.identity_id, "enabled": True,
            })
            session = OfflineSession(account)
            sessions.append(session)
            service._sessions[service._session_key("paris", account.credential_id)] = session
            connection = service.storage.provider_connection_put({
                "identity_id": account.identity_id, "provider_id": "paris",
                "credential_id": account.credential_id, "enabled": True,
            })
            service.storage.provider_account_put({
                "connection_id": connection, "identity_id": account.identity_id,
                "provider_id": "paris", "credential_id": account.credential_id,
                "account_id": "", "is_primary": True,
            })
        raw = notice("__public__", collection="public_catalog")
        rows = _public_rows_from_response(
            ProviderSearchResponse([raw], public_notices=(PublicSearchNotice(raw),)),
            NS(provider_id="paris", credential_id="__public__", credentials={}, _accounts=[]),
        )
        public, = rows
        observation = admit_public_search_catalogue(
            public, identity_id="default", observed_at=100, public_cover_url=None,
        )
        assert observation is not None
        source = persist_notice_cover(
            service.storage, observation, field_path=("search_result", "thumbnail_url"),
            cover_inventory_complete=True,
        )
        c = persist_consolidated_cover_source(
            service.storage, canonical_edition_id=source.observation.key.edition_id,
            source=source, relation_proof_id="self:exact-public-source",
        )
        assert c.sources[0].public_bibliography is not None
        return service, config, diagnostics, manager, accounts, sessions, c
    except BaseException:
        service.close()
        raise


def retain(service, account, session):
    call = capture_public_branch_borrow_call(service, session, None)
    assert call is not None
    row = notice(account.credential_id)
    declaration = PublicSearchNotice(replace(
        row, owned=False, downloadable=False, download_url=None,
        source_account_id=None, friendly_url=None, thumbnail_url=None, metadata={},
        description=None,
    ))
    stamp_public_branch_borrow_response(
        service, call, ProviderSearchResponse([row], public_notices=(declaration,)),
    )
    return row


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def await_state(predicate, message):
    deadline = monotonic() + 8
    context = GLib.MainContext.default()
    while monotonic() < deadline:
        for _ in range(50):
            if not context.pending():
                break
            context.iteration(False)
        result = predicate()
        if result:
            return result
        sleep(.01)
    raise AssertionError(message)


def mapped_dialog(window, heading):
    model = Gtk.Window.get_toplevels()
    return next((
        dialog for i in range(model.get_n_items())
        if isinstance(dialog := model.get_item(i), Adw.MessageDialog)
        and dialog.get_transient_for() is window and dialog.get_mapped()
        and dialog.get_heading() == heading
    ), None)


def action(panel):
    buttons = [
        b for b in panel._action_buttons
        if getattr(b, "_cifereca_action_id", None) == "choose-normal-lender"
    ]
    assert len(buttons) <= 1
    return buttons[0] if buttons else None


def info_count(panel):
    return sum(isinstance(w, Adw.ActionRow)
               and w.get_title().startswith("Profil prêteur ")
               for w in walk(panel.content))


def family(app, root, same_profile):
    import httpx
    import recommendation_service
    from recommendations import RecommendationsPlugin
    from cifereca.gui import search_controller

    checkpoint("seed")
    service, config, diagnostics, manager, accounts, sessions, c = seed(root, same_profile)
    checkpoint("window")
    window = device = None
    try:
        device = X11Input()
        # Construct the ordinary recovery shell, then attach the synthetic
        # provider capability inventory used by the real discovery worker.
        window = MainWindow(app, config, service, diagnostics)
        service._plugin_manager = manager
        service._provider_enabled_for_identity = lambda *_: True
        window.set_default_size(1330, 850)
        window.present()
        window.covers.client.close()
        def unexpected_http(_request):
            raise AssertionError("unexpected cover HTTP")
        window.covers.client = httpx.Client(
            transport=httpx.MockTransport(unexpected_http), trust_env=False,
        )
        # Scope switches must revoke Search, but no supplier refresh is part
        # of this synthetic acceptance. Navigation uses the real controller.
        window.refresh_library = lambda *_a, **_kw: None
        window._library_loaded_generation = window._identity_context_generation

        submitted, deliveries, errors, remote_calls = [], [], [], []
        real_submit = window.runner.submit
        def submit(label, fn, ok=None, err=None, *args, **kwargs):
            kind = kwargs.get("kind")
            submitted.append((label, kind))
            assert kind != "borrow", "consent must never submit a borrow"
            def delivered(value):
                if ok is not None:
                    ok(value)
                deliveries.append((label, value))
            def failed(exc):
                errors.append(label)
                if err is not None:
                    err(exc)
            return real_submit(label, fn, delivered, failed, *args, **kwargs)
        window.runner.submit = submit

        # Use the same ranking port as the existing #4980 GTK witness.
        checkpoint("ranking")
        broker = CatalogBrokerImpl(NS(storage=service.storage))
        class OfflineCatalogue:
            known_public_notices = broker.known_public_notices
            def searchable_providers(self):
                return []
            def search(self, *_a, **_kw):
                raise AssertionError("no recommendation supplier")
            search_progressive = search
        library = NS(library_entries=lambda **_kw: [
            {"title": "Autre livre", "author": "Autrice témoin"},
        ])
        with patch.object(recommendation_service, "build_queries", return_value=("Même", "titre")):
            ranking = recommendation_service.compute_recommendations(
                library, OfflineCatalogue(), "default", exclude_owned=False, max_queries=2,
            )
        ranked, = ranking.ranked
        assert known_public_c_binding_facts(ranked.item) == (c.document, c.epoch)
        assert ranking.network_batches == ranking.cache_batches == 0
        checkpoint("recommendations_setup")
        plugin = RecommendationsPlugin().activate(NS(config={"exclude_owned": False}))
        widget = plugin.build(_UiHost(window))
        view = plugin._view
        view._start_refresh = lambda: None
        view._score.set_value(0)
        view._ranked = [ranked]
        view._reload_providers((("paris", "Paris"),))
        view._reload_languages(view._ranked)
        view._reload_document_choices()
        recommendation_route = "notice-c-lender-fixture"
        window.view_stack.add_named(widget, recommendation_route)

        fresh = notice("__public__", record="independent-record",
                       title=TITLE + " autre", collection="public_catalog")
        def progressive(core, state, on_batch, *, control, request_scope):
            assert core is service and request_scope.current(core) and not control.cancelled()
            remote_calls.append(state.text)
            # One simulated final remote response, through the real Search
            # controller's C-first worker and ordinary final publication.
            return NS(cancelled=False, warnings=()), [fresh]

        def scope(all_profiles, key):
            select_library_consultation(window, None, all_profiles=all_profiles, group_key=key)
            assert window._library_all_profiles is all_profiles
            assert window._library_consultation_group == key

        def show(surface):
            if surface == "recommendations":
                window.view_stack.set_visible_child_name(recommendation_route)
                # The plugin is deliberately mounted as an isolated fixture
                # as in notice_c_local_views_contract.py.
                window._route_display_token = object()
                page = view._master._page
                page.selection.set_selected(Gtk.INVALID_LIST_POSITION)
                view._query_controls.set_state(QueryState(), notify=False)
                view._render()
            else:
                window.navigate("search")
                page = window.search_page
                page.selection.set_selected(Gtk.INVALID_LIST_POSITION)
                window.search_controls.set_state(
                    QueryState(text=TITLE, field="title", scope="all"), notify=False,
                )
                label = "Recherche en ligne…" if surface == "online" else "Recherche dans le connu…"
                start = len(deliveries)
                (window.search_global_button if surface == "online" else window.search_button).emit("clicked")
                await_state(lambda: any(l == label for l, _ in deliveries[start:]),
                            "search delivery missing")
                assert not errors
                if surface == "online":
                    assert window._search_mode == "global"
                    assert window._remote_search_results == [fresh]
                    assert page.store.get_n_items() == 2
            await_state(page.get_mapped, "page not mapped")
            page.selection.set_selected(Gtk.INVALID_LIST_POSITION)
            rows = [i for i in range(page.store.get_n_items())
                    if getattr(page.store.get_item(i), "_cover_document_ref", None) == c.document]
            index, = rows
            start = len(deliveries)
            page.selection.set_selected(index)
            await_state(lambda: any(l == "Lecture des profils prêteurs…" for l, _ in deliveries[start:]),
                        "lender discovery delivery missing")
            assert not errors
            assert page.selection.get_selected_item() is page.store.get_item(index)
            await_state(page.detail.get_mapped, "detail not mapped")
            return page, index

        # Targeted physical XTEST on the affected action, including the
        # formerly suppressed empty-group scope, once per surface and roster
        # size. All adversarial ABA replays remain direct signals on purpose.
        def physical_click(button):
            def allocated_target():
                if not button.get_mapped() or not button.is_sensitive():
                    return False
                if button.get_width() <= 0 or button.get_height() <= 0:
                    return False
                x, y = device.widget_point(button)
                return 0 <= x < 1366 and 0 <= y < 900

            await_state(allocated_target, "XTEST target not allocated")
            observed = []
            handler = button.connect("clicked", lambda *_: observed.append(True))
            try:
                device.click_widget(button)
                await_state(lambda: bool(observed), "XTEST click did not reach exact button")
                assert observed == [True]
            finally:
                button.disconnect(handler)

        def choose(panel, count, *, physical=False):
            # A prior consent must have closed its native window. A matching
            # heading alone is not proof that we found this invocation.
            assert getattr(window, "_cross_profile_borrow_pending", None) is None
            assert mapped_dialog(window, "Choisir le profil prêteur") is None
            assert mapped_dialog(window, "Confirmer l'emprunt sur le profil prêteur ?") is None
            button = action(panel)
            assert button is not None
            await_state(button.get_mapped, "lender CTA not mapped")
            start = len(deliveries)
            if physical:
                physical_click(button)
            else:
                button.emit("clicked")
            await_state(lambda: any(l == "Vérification des sources prêteuses…"
                                    for l, _ in deliveries[start:]), "verification missing")
            heading = ("Choisir le profil prêteur" if count == 2
                       else "Confirmer l'emprunt sur le profil prêteur ?")
            dialog = await_state(lambda: mapped_dialog(window, heading), "native dialog missing")
            if count == 2:
                assert dialog.has_response("choice-0") and dialog.has_response("choice-1")
                assert not dialog.has_response("choice-2")
                labels = [dialog.get_response_label(f"choice-{i}") for i in range(2)]
                assert len(set(labels)) == 2
                if same_profile:
                    assert all("choix" in label.lower() for label in labels)
            return dialog

        def respond_native(dialog, response, *, physical=False):
            # Adw.MessageDialog.response() emits only the signal; the actual
            # response button closes the window before emitting it. Select
            # the unique mapped native button, never a hidden narrow/wide
            # duplicate or a stale dialog with an identical heading.
            assert dialog.get_mapped() and dialog.has_response(response)
            label = dialog.get_response_label(response)
            def target():
                buttons = [
                    w for w in walk(dialog)
                    if isinstance(w, Gtk.Button) and w.get_mapped()
                    and w.is_sensitive() and w.get_label() == label
                ]
                assert len(buttons) <= 1
                return buttons[0] if buttons else None
            button = await_state(target, "native response button not mapped")
            if physical:
                physical_click(button)
            else:
                button.emit("clicked")
            await_state(lambda: not dialog.get_mapped(), "native response did not close dialog")

        def cancel(dialog, *, physical=False):
            respond_native(dialog, "cancel", physical=physical)
            await_state(lambda: getattr(window, "_cross_profile_borrow_pending", None) is None,
                        "dialog token not released")

        rows, cases, counts, cancellations = [], 0, dict.fromkeys(SURFACES, 0), 0
        xtest_cancellations = dict.fromkeys(SURFACES, 0)
        with patch.object(search_controller, "progressive_online_search", side_effect=progressive):
            for count in range(3):
                checkpoint("roster")
                if count:
                    rows.append(retain(service, accounts[count-1], sessions[count-1]))
                roster = service.possible_borrow_lenders_for_c_for_current_identity(
                    document=c.document, expected_epoch=c.epoch,
                )
                assert (len(roster.rows) if roster is not None else 0) == count
                if count:
                    assert {id(r._notice) for r in roster.rows} == {id(r) for r in rows}
                    assert len({r._account.credential_id for r in roster.rows}) == count
                for surface in SURFACES:
                    for all_profiles, key in SCOPES:
                        checkpoint(surface)
                        scope(all_profiles, key)
                        page, index = show(surface)
                        panel = page.detail
                        button = action(panel)
                        assert info_count(panel) == count
                        assert (button is not None) == bool(count)
                        if count:
                            await_state(button.get_mapped, "positive lender CTA not mapped")
                            counts[surface] += 1
                            label = button._cifereca_action_label
                            assert (label == "Emprunter sur et avec…" if count == 2
                                    else label.startswith("Emprunter avec "))
                            # One native cancellation at each roster size
                            # and surface, including the formerly hidden group.
                            if key == "empty":
                                cancel(choose(panel, count, physical=True), physical=True)
                                cancellations += 1
                                xtest_cancellations[surface] += 1
                        assert service.current_identity.identity_id == "default"
                        cases += 1
            assert cases == 63 and counts == dict.fromkeys(SURFACES, 14)
            assert xtest_cancellations == dict.fromkeys(SURFACES, 2)
            # Reopen the real chooser and replay a response after each ABA.
            # Stable selection must open confirmation; all obsolete choices
            # must release the old token without opening a new confirmation.
            guards = []
            for stage in ("stable", "selection", "route", "group", "removed", "disconnect"):
                checkpoint("guard_" + stage)
                scope(True, "empty")
                page, index = show("search")
                dialog = choose(page.detail, 2, physical=stage == "stable")
                if stage == "selection":
                    page.selection.set_selected(Gtk.INVALID_LIST_POSITION)
                    page.selection.set_selected(index)
                elif stage == "route":
                    window.navigate("library")
                    window.navigate("search")
                elif stage == "group":
                    scope(True, "both")
                    scope(True, "empty")
                elif stage == "removed":
                    groups = config.consultation_groups()
                    empty = groups.pop("empty")
                    config.set_consultation_groups(groups)
                elif stage == "disconnect":
                    sessions[1].connected = False
                if stage == "stable":
                    respond_native(dialog, "choice-1", physical=True)
                else:
                    # Deliberately replay the exact old response even if the
                    # route change has already unmapped the chooser. This is
                    # the adversarial ABA probe, not an ordinary user click.
                    dialog.response("choice-1")
                heading = "Confirmer l'emprunt sur le profil prêteur ?"
                if stage == "stable":
                    confirmation = await_state(lambda: mapped_dialog(window, heading),
                                               "stable choice lost confirmation")
                    cancel(confirmation, physical=True)
                else:
                    await_state(lambda: getattr(window, "_cross_profile_borrow_pending", None) is None,
                                "obsolete token not released")
                    assert mapped_dialog(window, heading) is None
                    # Direct signal replay does not close an Adw dialog.
                    # Clean up only the tested old window AFTER the guards
                    # have passed, without resetting any application token.
                    if dialog.get_mapped():
                        dialog.destroy()
                    await_state(lambda: not dialog.get_mapped(), "obsolete chooser still mapped")
                if stage == "removed":
                    groups["empty"] = empty
                    config.set_consultation_groups(groups)
                if stage == "disconnect":
                    sessions[1].connected = True
                guards.append(stage)
            checkpoint("final_checks")
            assert len(remote_calls) == 21
            assert not errors and not any(kind == "borrow" for _, kind in submitted)
            assert all(session.calls == 0 for session in sessions)
            assert all(service.storage.loan_borrow_state(borrow_claim_key(account, row)) is None
                       for account, row in zip(accounts, rows))
            assert service.storage.entitlements() == [] and service.storage.acquisitions() == []
            return {"cases": cases, "mapped_cta": counts, "cancelled_dialogs": cancellations,
                    "guards": guards, "simulated_online_responses": len(remote_calls),
                    "supplier_calls": 0, "borrow_submissions": 0,
                    "xtest_cancellations": xtest_cancellations,
                    "xtest_stable_confirmation_cancelled": "stable" in guards}
    finally:
        if device is not None:
            device.close()
        if window is not None:
            window.close()
        service.close()


def main():
    checkpoint("application")
    app = Adw.Application(
        application_id="org.cifereca.NoticeLenderMatrix",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    assert app.register(None)
    with TemporaryDirectory(prefix="cifereca-8668-") as directory:
        root = Path(directory)
        result = {}
        for name, same in (("two_profiles", False), ("one_profile_two_accounts", True)):
            path = root / name
            path.mkdir()
            result[name] = family(app, path, same)
    checkpoint("complete")
    print("CIFERECA_GTK_LENDER_MATRIX:" + json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
