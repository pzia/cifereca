"""Compatibility facade for historical BiblioAccess observation imports.

Catalogue, notice coordinates and ACSM structure are separate domains.
"""
from biblioaccess_scraping_catalogue import (
    BOOK_HOST, TENANT, MAX_HTML_BYTES, MAX_PAGE_INDEX,
    CatalogueLinks, search_summary_url, classify_search_response,
    extract_catalogue_links, extract_summary_catalogue_links, summary_attests_zero,
    _BOOK_PATH, _SEARCH_PATH, _SUMMARY_PATH, _ALLOWED_SEARCH_PARAMS,
    _parts, _search_coordinates, _summary_hidden, _summary_role, _Links,
    book_id_from_url,
)
from biblioaccess_scraping_delivery import AcsmStructure, MAX_ACSM_BYTES, inspect_acsm_structure
