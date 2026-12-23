"""Consultation-only admission of the current worker's exact cover source."""
from __future__ import annotations

from ..core.consultation_cover import SelectedConsultationCover, ConsultationPublicLoanCover
from ..core.consultation_scope import ConsultationKind
from ..core.local_cover_evidence import VerifiedLocalCoverEvidence
from ..core.notice_c_local_origin_projection import VerifiedLocalPublicCLink


def consultation_cover_source(window, row):
    """Return a packet only for the exact live occurrence and read scope."""
    from .library_refresh import _library_scope, _same_library_scope

    if getattr(window, "_closed", False):
        return None
    route = getattr(row, "_consultation_cover_route", None)
    key = getattr(row, "key", None)
    if type(key) is not str or not key:
        return None
    service = getattr(window, "service", None)
    if route == "recent":
        snapshot = getattr(window, "_consultation_recent_cover_sources", None)
        if (type(snapshot) is not tuple or len(snapshot) != 4
                or snapshot[1] != getattr(window, "_recent_refresh_generation", None)
                or not _same_library_scope(snapshot[0], getattr(window, "_recent_loaded_scope", None))
                or getattr(row, "_recent_ambiguous_key", False)
                or key in getattr(window, "_recent_ambiguous_keys", ())):
            return None
        scope, _, account_epoch, sources = snapshot
        item = getattr(window, "_recent_objects", {}).get(key)
        if (type(item) is not dict
                or item.get("_consultation_recent_foreign") is not True
                or getattr(row, "_recent_source_item", None) is not item):
            return None
        owner = item.get("identity_id")
    elif route == "loans":
        state = getattr(window, "_consultation_inventory_states", {}).get(route)
        if type(state) is not dict:
            return None
        scope, account_epoch = state.get("scope"), state.get("cover_account_epoch")
        sources = state.get("cover_sources", {})
        item = state.get("visible", {}).get(key)
        if (item is None
                or getattr(row, "_consultation_inventory_observation", None) is not item):
            return None
        owner = item.owner
    else:
        return None
    if (not _same_library_scope(scope, _library_scope(window))
            or scope[5] is None
            or scope[5].kind not in (ConsultationKind.ALL, ConsultationKind.GROUP)
            or owner not in scope[6]
            or type(account_epoch) is not int
            or getattr(service, "_account_context_epoch", None) != account_epoch
            or type(sources) is not dict):
        return None
    pair = sources.get(key)
    if type(pair) is not tuple or len(pair) != 2 or pair[0] is not item:
        return None
    source = pair[1]
    if type(source) in (VerifiedLocalCoverEvidence, SelectedConsultationCover):
        if source.scope.identity_id != owner:
            return None
        if route == "recent":
            if (source.scope.kind != "placement"
                    or source.scope.artifact_id != item.get("artifact_id")
                    or source.scope.placement_id != item.get("placement_id")):
                return None
        elif type(source) is SelectedConsultationCover:
            if (source.scope.kind != "loan"
                    or key != "consultation:" + source.scope.source_key):
                return None
        elif source.scope.kind != "placement" or source.embedded is None:
            return None
        return source
    if type(source) is VerifiedLocalPublicCLink and route == "recent":
        from ..core.notice_c_local_origin_projection import valid_local_public_c_link
        if valid_local_public_c_link(
            source, identity_id=owner, artifact_id=item.get("artifact_id"),
            placement_id=item.get("placement_id"),
        ):
            return source
    if type(source) is ConsultationPublicLoanCover and route == "loans":
        from ..core.notice_c_cover_index import is_canonical_cover_document
        if (source.owner == owner and source.account_epoch == account_epoch
                and source.source_epoch == scope[1]
                and key == "consultation:" + source.source_key
                and type(source.epoch) is int and source.epoch > 0
                and is_canonical_cover_document(source.document)):
            return source
    return None


def bind_consultation_cover(window, row, cover, *, variant, current):
    """Reuse the owner N2 registries and shared N3, with no remote image GET."""
    from .document_cover_service import DocumentCoverService
    from .local_cover_adapter import LocalCoverEvidenceAdapter
    from .loan_supplier_document_cover_bridge import LoanSupplierCoverRegistry

    source = consultation_cover_source(window, row)
    service = getattr(window, "document_covers", None)
    adapter = getattr(window, "local_cover_adapter", None)
    if source is None or type(service) is not DocumentCoverService:
        cover.reset()
        return False
    options = {}
    try:
        if type(source) is VerifiedLocalCoverEvidence:
            if type(adapter) is not LocalCoverEvidenceAdapter:
                cover.reset()
                return False
            document = adapter.register(service, source)
        elif type(source) is SelectedConsultationCover:
            if source.scope.kind == "placement":
                if type(adapter) is not LocalCoverEvidenceAdapter:
                    cover.reset()
                    return False
                document = adapter.register_consultation_selected(service, source)
            else:
                registry = getattr(window, "_loan_supplier_cover_registry", None)
                if registry is None:
                    registry = LoanSupplierCoverRegistry()
                    window._loan_supplier_cover_registry = registry
                if type(registry) is not LoanSupplierCoverRegistry:
                    cover.reset()
                    return False
                document = registry.register_consultation_selected(service, source)
        else:
            document = source.document
            options["minimum_revision"] = source.epoch
        if document is None:
            cover.reset()
            return False
        cover.bind_document(
            service, document, variant=variant,
            priority=10 if variant == "list" else 0,
            cache_only=True,
            is_current=lambda: (
                current() and consultation_cover_source(window, row) is source
            ), **options,
        )
    except (TypeError, ValueError, RuntimeError):
        cover.reset()
        return False
    return True


def bind_consultation_detail(window, page, row):
    """Bind the same source after the ordinary neutral detail is rendered."""
    detail = page.detail
    cover = getattr(detail, "_last_header_cover", lambda: None)()
    if cover is None:
        return False
    token = getattr(window, "_route_display_token", None)
    selection = getattr(page, "selection", None)
    route = getattr(row, "_consultation_cover_route", None)

    def current():
        visible = getattr(getattr(window, "view_stack", None), "get_visible_child_name", None)
        return (getattr(window, "_route_display_token", None) is token
                and page.detail is detail
                and getattr(detail, "_last_header_cover", lambda: None)() is cover
                and getattr(page, "selection", None) is selection
                and getattr(selection, "get_selected_item", lambda: None)() is row
                and callable(visible) and visible() == route)

    if not current():
        cover.reset()
        return False
    return bind_consultation_cover(window, row, cover, variant="detail", current=current)
