"""Contextual lender choices retain the full canonical roster proof (#4325)."""
from .library_refresh import _library_scope, _same_library_scope


def capture_lender_consultation(window):
    if getattr(window, "_library_all_profiles", False) is not True:
        return None
    return _library_scope(window)


def lender_consultation_current(window, scope, *, public=False):
    if scope is None:
        return getattr(window, "_library_all_profiles", False) is not True
    if not _same_library_scope(scope, _library_scope(window)):
        return False
    if not public:
        return True
    # Public visibility is independent of group membership, not of a valid
    # consultation selection. A deleted group is not a valid empty group.
    from ..core.consultation_scope import ConsultationGroup, ConsultationKind, ConsultationScope
    from .library_page_controller import configured_consultation_groups
    try:
        selected = scope[5]
        if type(selected) is not ConsultationScope:
            return False
        return (selected.kind is ConsultationKind.ALL
                or (selected.kind is ConsultationKind.GROUP
                    and type(configured_consultation_groups(window).get(selected.key))
                    is ConsultationGroup))
    except Exception:
        return False


def public_lender_detail(item, native_roster, canonical_binding, identity_id):
    """Recognize the public C projection, never infer it from a roster alone.

    Callers still independently validate the complete native roster, exact
    selection and current context. A private SearchResult can also bind to C.
    """
    if native_roster is None:
        return False
    from ..core.borrow_for_identity_native_roster import NativeLenderRoster
    from ..core.notice_c_cover_index import is_canonical_cover_document
    if type(native_roster) is not NativeLenderRoster:
        return False
    try:
        if canonical_binding is not None:
            # The C-first Search/Recommendations controller carries the
            # original public document and its independent selection lease.
            if item is not None:
                return False
            binding = canonical_binding
        else:
            from ..core.notice_c_private_search_web import private_search_c_binding_facts
            from ..core.notice_c_recommendation_known import known_public_c_binding_facts
            from ..core.notice_c_known_projection import matching_live_public_canonical_ref
            from ..core.notice_c_cached_revision import matching_cached_public_canonical_ref
            from ..core.notice_c_live_revision import persisted_live_c_revision
            if private_search_c_binding_facts(item, identity_id) is not None:
                return False
            binding = known_public_c_binding_facts(item)
            if binding is None:
                for matcher in (matching_live_public_canonical_ref,
                                matching_cached_public_canonical_ref):
                    document = matcher(item, identity_id=identity_id)
                    if document is not None:
                        epoch = persisted_live_c_revision(item, document)
                        if epoch is not None:
                            binding = (document, epoch)
                            break
        return (type(binding) is tuple and len(binding) == 2
                and is_canonical_cover_document(binding[0])
                and is_canonical_cover_document(native_roster.document)
                and type(binding[1]) is int and binding[1] > 0
                and binding[0] == native_roster.document
                and binding[1] == native_roster.epoch)
    except Exception:
        return False


def displayed_lenders(rows, scope, *, public=False):
    if scope is None:
        return rows
    if scope[5] is None:
        return ()
    if public:
        return rows
    return tuple(row for row in rows
                 if type(getattr(getattr(row, "_account", None), "identity_id", None)) is str
                 and row._account.identity_id in scope[6])
