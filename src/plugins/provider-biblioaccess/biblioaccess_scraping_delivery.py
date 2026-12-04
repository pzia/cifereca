"""Pure structural ACSM observation, not proof of fulfillment or rights."""
from __future__ import annotations

from dataclasses import dataclass
import re
from xml.etree import ElementTree as ET

MAX_ACSM_BYTES = 128_000
_ADEPT = "http://ns.adobe.com/adept"


@dataclass(frozen=True)
class AcsmStructure:
    kind: str
    drm: str
    format: str
    duration_display_seconds: int | None
    duration_play_seconds: int | None
    content_available: bool = False
    fulfillment_complete: bool = False


def inspect_acsm_structure(data: bytes) -> AcsmStructure:
    """Structural ADEPT validation only. Deliberately drop tokens and URLs.

    Does not infer borrowing due date, issuer identity, token validity,
    authentication, completed ADEPT fulfillment or EPUB presence.
    """
    if type(data) is not bytes or not 0 < len(data) <= MAX_ACSM_BYTES:
        raise ValueError("biblioaccess_invalid_acsm")
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("biblioaccess_invalid_acsm")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("biblioaccess_invalid_acsm") from None
    if root.tag != "{" + _ADEPT + "}fulfillmentToken":
        raise ValueError("biblioaccess_not_adept")
    def duration(operation):
        nodes = root.findall(
            ".//{" + _ADEPT + "}permissions/{" + _ADEPT + "}" +
            operation + "/{" + _ADEPT + "}duration"
        )
        if len(nodes) != 1 or nodes[0].text is None:
            return None
        value = nodes[0].text.strip()
        if not re.fullmatch(r"[0-9]{1,10}", value):
            return None
        seconds = int(value)
        return seconds if 0 <= seconds <= 315_360_000 else None

    return AcsmStructure(
        kind="loan" if root.attrib.get("fulfillmentType") == "loan"
        else "unknown",
        drm="adobe-adept",
        format="acsm",
        duration_display_seconds=duration("display"),
        duration_play_seconds=duration("play"),
    )
