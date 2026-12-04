"""Paris structured search-result projection (including attested HTML facets)."""
from __future__ import annotations
from typing import Any
from cifereca.plugin_api import SearchResult, description_text
from cifereca_paris_formats import projection
from cifereca_paris_bibliography import (
    project_observed_resource_facets, project_attested_search_series,
)
from cifereca_paris_normalize_primitives import strip_html, first_image_url


def normalize_search_result(raw: dict[str, Any], scenario: str) -> SearchResult | None:
    resource = raw.get("Resource")
    if not isinstance(resource, dict) or not resource.get("RscId") or not resource.get("RscBase"):
        return None
    docbase = str(resource["RscBase"])
    record_id = str(resource["RscId"])
    medium, content_type, media_format, metadata, classification = projection(
        resource, raw, scenario, docbase,
    )
    # Resource-level fields observed in Syracuse JSON: no additional GET or
    # implied server-side filtering, ownership, edition or reader-age claim.
    metadata.update(project_observed_resource_facets(resource, scenario))
    # The per-result Search HTML can attest a linked series only for this
    # particular notice. Keep its lower-confidence provenance separate from
    # Resource fields; never overwrite verified subject/tag evidence.
    series = project_attested_search_series(raw, scenario)
    if series:
        metadata["series"] = series["series"]
        metadata.setdefault("bibliography_evidence", {}).update(
            series["bibliography_evidence"]
        )
    return SearchResult(
        id=f"{docbase}:{record_id}",
        record_id=record_id,
        docbase=docbase,
        medium=medium,
        title=str(resource.get("Ttl") or "Sans titre"),
        author=strip_html(resource.get("Crtr")),
        type=str(resource.get("Type")) if resource.get("Type") is not None else None,
        format=media_format,
        publisher=strip_html(resource.get("Pbls")),
        published_at=str(resource.get("Dt")) if resource.get("Dt") is not None else None,
        description=description_text(resource.get("Desc")),
        thumbnail_url=first_image_url(raw.get("CompactResult"), raw.get("CustomResult")),
        friendly_url=str(raw.get("FriendlyUrl")) if raw.get("FriendlyUrl") else None,
        scenario=scenario,
        content_type=content_type,
        metadata=metadata,
        document_classification=classification,
    )
