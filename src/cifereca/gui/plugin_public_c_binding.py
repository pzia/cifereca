"""CoreUI-issued opaque epoch receipt for public plugin book presentations.

The old public port yields a DocumentRef without a revision. The optional
binding port carries the never-serialized, originally witnessed Core result
with its persisted C revision, viewer and owner context. No SQLite, network,
rights decisions or source registration occur here.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from ..core.book_cover_projection import CoverDocumentScope
from ..core.notice_c_known_projection import matching_live_public_canonical_ref
from ..core.notice_c_live_revision import persisted_live_c_revision, _native_canonical_ref
from ..core.notice_c_recommendation_known import known_public_c_binding_facts
from ..core.notice_c_cached_revision import matching_cached_public_canonical_ref


_ISSUER = object()


@dataclass(frozen=True, slots=True)
class _PublicCBinding:
    issuer: object = field(repr=False)
    window: object = field(repr=False, compare=False)
    service: object = field(repr=False, compare=False)
    source: object = field(repr=False, compare=False)
    # Equality is useful for progressive plugin publication without reading
    # internals: unchanged source/owner/epoch compares equal; a new one does
    # not. Keep references to prevent id reuse.
    window_id: int
    service_id: int
    source_id: int
    identity_id: str
    account_epoch: int
    source_epoch: int
    document: CoverDocumentScope
    epoch: int
    # Group bindings still name one original representative, but every
    # original member must remain valid for the same document/revision.
    members: tuple[object, ...] = field(default=(), repr=False, compare=False)
    member_ids: tuple[int, ...] = ()


def _binding_facts(item: object, identity_id: str):
    known = known_public_c_binding_facts(item)
    if known is not None:
        return known
    document = matching_live_public_canonical_ref(item, identity_id=identity_id)
    if document is None:
        document = matching_cached_public_canonical_ref(item, identity_id=identity_id)
    epoch = persisted_live_c_revision(item, document)
    return (document, epoch) if document is not None and epoch is not None else None


def issue_public_c_binding(
    window: Any, item: object, *, identity_id: str,
) -> tuple[CoverDocumentScope, object] | None:
    service = getattr(window, "service", None)
    active = getattr(getattr(service, "current_identity", None), "identity_id", None)
    account_epoch = getattr(service, "_account_context_epoch", None)
    source_epoch = getattr(service, "_source_context_epoch", None)
    if (getattr(window, "_closed", False)
            or type(identity_id) is not str or not identity_id
            or active != identity_id
            or type(account_epoch) is not int or account_epoch < 0
            or type(source_epoch) is not int or source_epoch < 0):
        return None
    facts = _binding_facts(item, identity_id)
    if facts is None:
        return None
    document, epoch = facts
    return document, _PublicCBinding(
        issuer=_ISSUER, window=window, service=service, source=item,
        window_id=id(window), service_id=id(service), source_id=id(item),
        identity_id=identity_id, account_epoch=account_epoch,
        source_epoch=source_epoch, document=document, epoch=epoch,
    )


def issue_public_c_group_binding(
    window: Any, item: object, *, members: tuple[object, ...], identity_id: str,
) -> tuple[CoverDocumentScope, object] | None:
    """Issue a paint receipt only for a bounded, exact same-revision group.

    Never take a plugin ranking key as documentary evidence. Members remain
    original native objects; the group grants no action or possession right.
    """
    if (type(members) is not tuple or not 2 <= len(members) <= 256
            or not any(member is item for member in members)
            or len({id(member) for member in members}) != len(members)):
        return None
    try:
        binding = issue_public_c_binding(window, item, identity_id=identity_id)
        if binding is None:
            return None
        document, receipt = binding
        ordered = tuple(sorted(members, key=id))
        group = replace(receipt, members=ordered, member_ids=tuple(map(id, ordered)))
        if public_c_binding_revision(window, document, group) is None:
            return None
        return document, group
    except Exception:
        return None


def public_c_binding_contains(receipt: object, item: object) -> bool:
    """Membership only; callers MUST also revalidate the receipt."""
    return (type(receipt) is _PublicCBinding
            and (receipt.source is item
                 or (type(receipt.members) is tuple
                     and any(member is item for member in receipt.members))))


def public_c_binding_revision(
    window: Any, document: object, receipt: object,
) -> int | None:
    """Revalidate the opaque, original Core receipt, never a plugin integer."""
    if (type(receipt) is not _PublicCBinding
            or receipt.issuer is not _ISSUER
            or receipt.window is not window
            or getattr(window, "_closed", False)
            or receipt.service is not getattr(window, "service", None)
            # The DocumentRef argument crosses a plugin presentation
            # boundary. Validate its native type before dataclass equality:
            # a foreign __eq__ must never be invoked on GTK.
            or not _native_canonical_ref(document)
            or not _native_canonical_ref(receipt.document)
            or receipt.document != document):
        return None
    # The original live SearchResult is mutable. A new Core stamp, provider
    # coordinates, or owner/source generation cannot revive an old receipt.
    service = receipt.service
    account_epoch = getattr(service, "_account_context_epoch", None)
    source_epoch = getattr(service, "_source_context_epoch", None)
    if (getattr(getattr(service, "current_identity", None), "identity_id", None)
            != receipt.identity_id
            or type(account_epoch) is not int or account_epoch != receipt.account_epoch
            or type(source_epoch) is not int or source_epoch != receipt.source_epoch
            or _binding_facts(receipt.source, receipt.identity_id)
                != (document, receipt.epoch)):
        return None
    if type(receipt.members) is not tuple or type(receipt.member_ids) is not tuple:
        return None
    if receipt.members or receipt.member_ids:
        if (not 2 <= len(receipt.members) <= 256
                or len(receipt.member_ids) != len(receipt.members)
                or any(type(value) is not int for value in receipt.member_ids)
                or tuple(map(id, receipt.members)) != receipt.member_ids
                or len(set(receipt.member_ids)) != len(receipt.member_ids)
                or not any(member is receipt.source for member in receipt.members)):
            return None
        try:
            if any(_binding_facts(member, receipt.identity_id) != (document, receipt.epoch)
                   for member in receipt.members):
                return None
        except Exception:
            return None
    return receipt.epoch
