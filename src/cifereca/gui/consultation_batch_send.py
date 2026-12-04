"""#4325: sequential, individually confirmed copies of visible foreign placements.

A batch is a UI convenience, never a Core authority or a global consent.
Each accepted occurrence goes through the existing canonical copy executor.
"""
from __future__ import annotations

from dataclasses import dataclass
from ..task_queue import TaskPriority
from .library_refresh import _library_scope, _same_library_scope

MAX_BATCH = 20


@dataclass(frozen=True)
class CopyCandidate:
    owner: str
    artifact: str
    placement: str
    title: str


def _coordinate(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value.isprintable() and value == value.strip())


def visible_copy_candidates(objects, *, viewer, members, ambiguous=(), view="library"):
    if view not in ("library", "recent", "search") or type(members) is not frozenset:
        return ()
    if type(objects) is not dict or len(objects) > 20000 or not _coordinate(viewer):
        return ()
    by_placement = {}
    conflicts = set()
    for key, row in objects.items():
        if key in ambiguous or type(row) is not dict or row.get("local") is not True:
            continue
        owner, artifact, placement = (row.get(k) for k in ("identity_id", "artifact_id", "placement_id"))
        if view == "recent":
            marked = (row.get("_consultation_recent_foreign") is True
                      and row.get("_consultation_recent_key") == key)
        elif view == "search":
            marked = (row.get("_consultation_foreign") is True
                      and row.get("_library_view_owner") == owner
                      and row.get("key") == key)
        else:
            marked = row.get("_library_view_owner") == owner
        if (not all(_coordinate(value) for value in (owner, artifact, placement))
                or owner == viewer or owner not in members or not marked):
            continue
        title = row.get("title")
        title = title[:160] if type(title) is str and title.isprintable() else "Livre"
        candidate = CopyCandidate(owner, artifact, placement, title)
        previous = by_placement.get(placement)
        if previous is not None and (previous.owner, previous.artifact) != (owner, artifact):
            conflicts.add(placement)
        by_placement.setdefault(placement, candidate)
    return tuple(candidate for key, candidate in by_placement.items() if key not in conflicts)


def copy_status(result):
    if (type(result) is dict and result.get("status") == "complete"
            and result.get("loan") == "not_attempted" and result.get("delivery") == "present"
            and result.get("transfer") == "completed"
            and result.get("reason_code") == "independent_local_copy_completed"
            and result.get("retry_borrow") is False
            and result.get("copy") in ("created", "already_present")):
        return result["copy"]
    return "unverified"


def present_library_batch_send(window, *, Adw, view="library"):
    if view not in ("library", "recent", "search"):
        return False
    scope_attr = "_library_loaded_scope" if view == "library" else "_recent_loaded_scope"
    objects_attr = "_library_objects" if view == "library" else "_recent_objects"
    ambiguous_attr = "_library_ambiguous_keys" if view == "library" else "_recent_ambiguous_keys"
    route = getattr(window, "_route_display_token", None)
    if (getattr(window, "_closed", False)
            or getattr(window, "_library_all_profiles", False) is not True
            or getattr(window, "_consultation_batch_pending", None) is not None
            or getattr(window, "_foreign_placement_send_pending", None) is not None):
        return False
    scope = _library_scope(window)
    from .consultation_search_batch import current_search_batch
    search_receipt = current_search_batch(window, scope) if view == "search" else None
    if (scope is None or scope[5] is None
            or (search_receipt is None if view == "search"
                else not _same_library_scope(scope, getattr(window, scope_attr, None)))):
        return False
    service = window.service
    requester = service.current_identity
    viewer, members = scope[2], scope[6]
    account_epoch = getattr(service, "_account_context_epoch", None)
    source_epoch = scope[1]
    action = getattr(service, "send_present_placement_copy", None)
    if (not callable(action) or type(account_epoch) is not int or account_epoch < 0
            or getattr(requester, "identity_id", None) != viewer):
        return False

    original_objects = None

    def visible_objects():
        if view == "search":
            receipt = current_search_batch(window, scope)
            return receipt.visible if receipt is search_receipt else {}
        return getattr(window, objects_attr, {})

    def candidates():
        if view == "search":
            receipt = current_search_batch(window, scope)
            if receipt is None or receipt is not search_receipt:
                return ()
            objects = receipt.visible
            ambiguous = ()
        else:
            objects = getattr(window, objects_attr, {})
            ambiguous = getattr(window, ambiguous_attr, ())
        if type(objects) is not dict:
            return ()
        admitted = visible_copy_candidates(
            objects, viewer=viewer, members=members, ambiguous=ambiguous, view=view,
        )
        if original_objects is None:
            return admitted
        # A same-key replacement cannot inherit an open confirmation.
        # Keep conflict detection against the entire live mapping first.
        unchanged = {key: row for key, row in objects.items()
                     if original_objects.get(key) is row}
        retained = set(visible_copy_candidates(
            unchanged, viewer=viewer, members=members, ambiguous=ambiguous, view=view,
        ))
        return tuple(candidate for candidate in admitted if candidate in retained)

    initial = visible_objects()
    original_objects = dict(initial) if type(initial) is dict else {}
    cohort = candidates()
    if not cohort:
        window.toast("Aucune occurrence étrangère locale admissible dans les résultats visibles.")
        return False
    if len(cohort) > MAX_BATCH:
        window.toast(f"Affinez les filtres : au maximum {MAX_BATCH} occurrences par préparation.")
        return False

    token = object()
    window._consultation_batch_pending = token
    state = {"phase": "preview", "index": 0}
    results = []

    def current():
        try:
            return (getattr(window, "_consultation_batch_pending", None) is token
                    and not getattr(window, "_closed", False)
                    and window.service is service and service.current_identity is requester
                    and getattr(window, "_route_display_token", None) is route
                    and getattr(window, "_library_all_profiles", False) is True
                    and service._account_context_epoch == account_epoch
                    and _same_library_scope(scope, _library_scope(window))
                    and (current_search_batch(window, scope) is search_receipt
                         if view == "search" else
                         _same_library_scope(scope, getattr(window, scope_attr, None))))
        except Exception:
            return False

    def finish():
        valid = current()
        state["phase"] = "done"
        if getattr(window, "_consultation_batch_pending", None) is token:
            window._consultation_batch_pending = None
        # A confirmed operation may have committed even after navigation.
        # Refresh the live local view if the same service remains installed,
        # without showing the previous profile's titles in a stale dialog.
        changed = any(status in ("Copie créée", "Déjà présente") for _, status in results)
        if changed and not getattr(window, "_closed", False) and window.service is service:
            window.refresh_library(False)
            window.refresh_recent()
            from .search_snapshot_refresh import invalidate_search_snapshot
            invalidate_search_snapshot(window)
        if (not valid or not results or getattr(window, "_closed", False)
                or window.service is not service
                or getattr(window, "_route_display_token", None) is not route
                or not _same_library_scope(scope, _library_scope(window))):
            return
        # Report each independent outcome, never aggregate it as all-success.
        lines = [f"{candidate.title} ({candidate.owner}) : {status}" for candidate, status in results]
        report = Adw.MessageDialog.new(
            window, "Résultat des copies", "\n".join(lines) or "Aucune copie demandée.",
        )
        report.add_response("close", "Fermer")
        report.present()

    def advance():
        if not current() or state["index"] >= len(cohort):
            finish()
            return
        candidate = cohort[state["index"]]
        state["index"] += 1
        # Re-evaluate the exact visible occurrence before each confirmation.
        if candidate not in candidates() or service.identity_by_id(candidate.owner) is None:
            results.append((candidate, "Occurrence devenue indisponible"))
            advance()
            return
        state["phase"] = "confirm"
        dialog = Adw.MessageDialog.new(
            window, f"Copie {state['index']}/{len(cohort)} : {candidate.title}",
            f"Du profil {candidate.owner} vers {viewer}. "
            "Créer une copie indépendante ? Aucun droit ni emprunt n'est transféré.",
        )
        dialog.add_response("skip", "Refuser cette copie")
        dialog.add_response("send", "Confirmer cette copie")
        dialog.add_response("stop", "Arrêter le lot")

        def answer(_dialog, response):
            if state["phase"] != "confirm" or not current():
                finish()
                return
            # One response owns this index; replay cannot authorize another.
            state["phase"] = "working"
            if response == "stop":
                results.append((candidate, "Non demandée"))
                results.extend((row, "Non demandée") for row in cohort[state["index"]:])
                finish()
                return
            if response != "send":
                results.append((candidate, "Refusée"))
                advance()
                return
            if candidate not in candidates() or service.identity_by_id(candidate.owner) is None:
                results.append((candidate, "Occurrence devenue indisponible"))
                advance()
                return

            from threading import Lock
            lock = Lock()
            dispatched = False
            retired = False

            def work():
                nonlocal dispatched
                with lock:
                    if dispatched or retired:
                        return None
                    dispatched = True
                # No GTK state in the worker. Core checks live source epoch,
                # exact owner/Artifact/Placement and recipient under its lock.
                return action(
                    source_placement_id=candidate.placement,
                    source_identity_id=candidate.owner,
                    source_artifact_id=candidate.artifact,
                    requesting_identity_id=viewer,
                    expected_account_context_epoch=account_epoch,
                    expected_source_context_epoch=source_epoch,
                    admitted_requester_identity=requester,
                    confirmed=True,
                )

            completed = False
            def complete(result):
                nonlocal completed, retired
                with lock:
                    if completed or retired:
                        return
                    completed = True
                    retired = True
                if state["phase"] != "working":
                    return
                state["phase"] = "between"
                status = {"created": "Copie créée", "already_present": "Déjà présente",
                          "unverified": "Non confirmée"}[copy_status(result)]
                results.append((candidate, status))
                advance()

            def failed(_exc):
                complete(None)

            try:
                window.runner.submit("Copie individuelle entre profils…", work, complete, failed,
                                     priority=TaskPriority.USER_ACTION, kind="transfer", origin="user")
            except Exception:
                failed(None)

        # Each dialog has its own one-shot callback fence, including skip→next.
        answered = False
        def once(dialog, response):
            nonlocal answered
            if answered:
                return
            answered = True
            answer(dialog, response)
        dialog.connect("response", once)
        if not current():
            finish()
            return
        try:
            dialog.present()
        except Exception:
            finish()

    preview = Adw.MessageDialog.new(
        window, f"Préparer {len(cohort)} copie(s) vers {viewer}",
        "\n".join(f"{row.title} — {row.owner}" for row in cohort)
        + "\n\nLa préparation ne donne aucun consentement de copie.",
    )
    preview.add_response("cancel", "Annuler")
    preview.add_response("review", "Examiner chaque copie")
    def start(_dialog, response):
        if state["phase"] != "preview":
            return
        if response != "review" or not current():
            finish()
            return
        state["phase"] = "between"
        advance()
    preview.connect("response", start)
    try:
        preview.present()
    except Exception:
        state["phase"] = "done"
        window._consultation_batch_pending = None
        return False
    return True


def open_library_batch_send(window, *, view="library"):
    from gi.repository import Adw
    return present_library_batch_send(window, Adw=Adw, view=view)
