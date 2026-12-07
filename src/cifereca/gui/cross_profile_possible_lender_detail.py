"""#4988: read-only possible-lender summary in shared Search/Recommendations.

The existing worker reads local accounts/SQLite. Only the original exact
detail can consume its result; no eligibility, loan or copy is inferred.
"""
from __future__ import annotations

from ..models import SearchResult
from ..core.borrow_for_identity_discovery import (
    possible_lender_matches, possible_lender_session_matches,
    possible_lender_claims_distinct,
)
from ..task_queue import TaskPriority


def append_possible_lender_summary(panel, item: SearchResult, *,
                                   canonical_binding=None, selection_current=None) -> bool:
    """Schedule a neutral discovery for the exact visible detail."""
    if canonical_binding is None and type(item) is not SearchResult:
        return False
    try:
        if canonical_binding is not None:
            from ..core.notice_c_cover_index import is_canonical_cover_document
            if (type(canonical_binding) is not tuple or len(canonical_binding) != 2
                    or not is_canonical_cover_document(canonical_binding[0])
                    or type(canonical_binding[1]) is not int or canonical_binding[1] < 1
                    or not callable(selection_current) or not selection_current()):
                return False
            visible = getattr(panel, "_action_buttons", None)
            if type(visible) is not list:
                return False
        else:
            visible = panel._rendered_search_detail
            if (type(visible) is not tuple or len(visible) != 2
                    or visible[0] is not item):
                return False

        def render_current():
            if canonical_binding is not None:
                return (getattr(panel, "_action_buttons", None) is visible
                        and selection_current())
            return panel._rendered_search_detail is visible
        window = panel.window
        service = window.service
        identity = service.current_identity
        identity_id = getattr(identity, "identity_id", None)
        account_epoch = service._account_context_epoch
        source_epoch = service._source_context_epoch
        route = getattr(window, "_route_display_token", None)
        ui_identity = getattr(window, "_identity_context_generation", None)
        ui_account = getattr(window, "_account_context_generation", None)
        reader = (getattr(service, "possible_borrow_lenders_for_c_for_current_identity", None)
                  if canonical_binding is not None else
                  service.possible_borrow_lenders_for_current_identity)
        submit = window.runner.submit
        from .consultation_lenders import (
            capture_lender_consultation, lender_consultation_current, displayed_lenders,
            public_lender_detail,
        )
        consultation = capture_lender_consultation(window)
        if (type(identity_id) is not str or not identity_id
                or type(account_epoch) is not int or account_epoch < 0
                or type(source_epoch) is not int or source_epoch < 0
                or not callable(reader) or not callable(submit)):
            return False

        def scope_current():
            # Plain owner/generation checks only, safe on the worker.
            return (not getattr(window, "_closed", False)
                    and window.service is service
                    and service.current_identity is identity
                    and identity.identity_id == identity_id
                    and service._account_context_epoch == account_epoch
                    and service._source_context_epoch == source_epoch
                    and getattr(window, "_route_display_token", None) is route
                    and getattr(window, "_identity_context_generation", None) == ui_identity
                    and getattr(window, "_account_context_generation", None) == ui_account
                    and lender_consultation_current(window, consultation))

        def work():
            if not scope_current():
                return ()
            if canonical_binding is not None:
                if getattr(panel, "_action_buttons", None) is not visible:
                    return ()
                return reader(document=canonical_binding[0], expected_epoch=canonical_binding[1])
            return reader(exact_notice=item) if scope_current() else ()

        pending = True

        def consume():
            nonlocal pending
            if not pending:
                return False
            pending = False
            return True

        from ..core.borrow_for_identity_native_roster import (
            NativeLenderRoster, native_roster_matches_detail, native_roster_matches_document,
        )

        def lender_current(row, native):
            # Revoke a real Core lender whose original session disconnected
            # or changed account without bumping the UI navigation epoch.
            # Legacy sessionless UI-only descriptors are non-executable;
            # Core's borrow executor still requires a live session receipt.
            return (possible_lender_matches(
                row, row._notice if native is not None else item,
                requesting_identity_id=identity_id,
                **({"include_requester": True} if native is not None else {}),
            ) and (row._session is None or possible_lender_session_matches(
                row, row._session,
            )))

        def delivered(result):
            if not consume():
                return
            try:
                native = result if type(result) is NativeLenderRoster else None
                rows = native.rows if native is not None else result
                def roster_current():
                    if canonical_binding is not None:
                        return native_roster_matches_document(
                            service, native, canonical_binding[0],
                            expected_epoch=canonical_binding[1], requesting_identity_id=identity_id,
                        )
                    return (native_roster_matches_detail(
                        service, native, item, requesting_identity_id=identity_id,
                    ) if native is not None else possible_lender_claims_distinct(
                        rows, item, requesting_identity_id=identity_id,
                    ))
                mapped = getattr(panel, "get_mapped", None)
                if (not scope_current() or not render_current()
                        or (callable(mapped) and not mapped())
                        or type(rows) is not tuple or not 1 <= len(rows) <= 64
                        # Repeated references to the same lender receipt are
                        # not distinct accounts. Refuse ambiguous N-way UI.
                        or len({id(row) for row in rows}) != len(rows)
                        or not roster_current()
                        or any(not lender_current(row, native) for row in rows)):
                    return
                public = public_lender_detail(item, native, canonical_binding, identity_id)
                if not lender_consultation_current(window, consultation, public=public):
                    return
                options = displayed_lenders(rows, consultation, public=public)
                if not options:
                    panel._group("Emprunt sur et avec · information", [
                        ("Consultation", "Aucun compte prêteur observé dans cette vue."),
                    ])
                    return
                details = [
                    (
                        f"Profil prêteur {i}",
                        f"{row.label} · compte local prêt pour une tentative · "
                        "offre et quota fournisseur non vérifiés · "
                        "aucun emprunt lancé",
                    )
                    for i, row in enumerate(options, 1)
                ]
                panel._group("Emprunt sur et avec · information" if native is not None
                             else "Emprunt avec un autre profil · information", details)
                # GTK may synchronously notify and navigate during the group
                # append. Never install a choice under a new route.
                if (not scope_current() or not render_current()
                        or not lender_consultation_current(window, consultation, public=public)
                        or public_lender_detail(item, native, canonical_binding, identity_id) != public
                        or (callable(mapped) and not mapped())
                        or not roster_current()
                        or any(not lender_current(row, native) for row in rows)):
                    # The group call may synchronously change the native
                    # source, account or edition without rotating GUI epochs.
                    # Never add a stale lender action after that reentrancy.
                    return
                from .cross_profile_normal_lender_dialog import append_normal_lender_action
                append_normal_lender_action(
                    panel, item=item, rows=rows, visible=visible, service=service,
                    identity=identity, identity_id=identity_id, account_epoch=account_epoch,
                    source_epoch=source_epoch, route=route,
                    **({"native_roster": native} if native is not None else {}),
                    **({"canonical_binding": canonical_binding, "selection_current": selection_current}
                       if canonical_binding is not None else {}),
                )
            except Exception:
                return

        def failed(_error):
            consume()

        try:
            submit("Lecture des profils prêteurs…", work, delivered, failed,
                   priority=TaskPriority.METADATA, kind="detail-cache", origin="automatic")
        except Exception:
            consume()
            return False
        return True
    except Exception:
        return False


def append_c_possible_lender_summary(panel, document, *, expected_epoch, current):
    """C-first Search and Recommendations use the same native roster controller."""
    return append_possible_lender_summary(
        panel, None, canonical_binding=(document, expected_epoch), selection_current=current,
    )


__all__ = ["append_possible_lender_summary", "append_c_possible_lender_summary"]
