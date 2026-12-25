"""Internet Archive public catalogue; no download or lending capability."""
from __future__ import annotations

from collections import OrderedDict, Counter
from datetime import timezone
from email.utils import parsedate_to_datetime
import logging
from pathlib import Path
import re
from threading import Lock
import time
from urllib.parse import urlsplit

import httpx
from cifereca.plugin_api import (
    AcquisitionOffer, HTTPX_TRANSPORT, CatalogueJSONError, PluginApiError,
    parse_bounded_catalogue_json, ItemDetail, ProviderCapabilities,
    ProviderCapabilityError, ProviderConfigurationError, ProviderDescriptor,
    ProviderError, ProviderPlugin, ProviderSession, ProviderSearchCapabilities,
    ProviderSearchResponse, PublicSearchNotice, SearchResult,
    normalize_language_tag, sanitize_filename_component,
)
from ia_metadata import (
    COLLECTION, MAX_PAGES, PAGE_SIZE, SEARCH_FIELDS,
    bibliography, delivery_candidates, edition_evidence, inventory, search_params, valid_id,
)

VERSION = "0.2.0"
IA = "https://archive.org"
OL = "https://openlibrary.org"
MAX_BYTES = 2 * 1024 * 1024
_LOG = logging.getLogger("cifereca.plugin.provider.internet-archive")
# One process-wide budget per service, independent of session/identity.
_RATE_LOCK = Lock()
_NEXT = {"archive.org": 0.0, "openlibrary.org": 0.0}
DESCRIPTOR = ProviderDescriptor(
    id="internet-archive",
    display_name="Internet Archive / Open Library",
    description="Notices publiques Internet Archive et livraison opt-in attestée.",
    state="ready",
    capabilities=ProviderCapabilities(search=True, holdings=True, direct_download=True),
    search_capabilities=ProviderSearchCapabilities(
        fields=tuple(SEARCH_FIELDS), scopes=("all", "digital"),
        pagination="page", page_size=PAGE_SIZE, max_pages=MAX_PAGES,
        notes=("Recherche littérale dans internetarchivebooks ; anglais par défaut.",
               "Offres EPUB/PDF distinctes, sélection explicite et preuve MDAPI fraîche requises."),
    ),
    homepage=IA,
)


def _reserve(host):
    with _RATE_LOCK:
        now = time.monotonic()
        delay = _NEXT[host] - now
        if delay > 1:
            raise ProviderError("Internet Archive / Open Library : délai de débit actif")
        if delay > 0:
            time.sleep(delay)
        _NEXT[host] = time.monotonic() + 1.0


def _cooldown(host, value):
    # No automatic retry. Respect both standard Retry-After forms.
    seconds = 60
    if type(value) is str and re.fullmatch(r"[0-9]{1,10}", value):
        seconds = int(value)
    elif type(value) is str and len(value) <= 128:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is not None:
                seconds = max(0, date.astimezone(timezone.utc).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            pass
    with _RATE_LOCK:
        _NEXT[host] = max(_NEXT[host], time.monotonic() + max(seconds, 1))


def _failure(status):
    error = ProviderError(f"Internet Archive / Open Library : HTTP {status}")
    if status == 401:
        error.code = "search_authentication_required"
    elif status == 403:
        error.code = "search_access_denied"
    elif status == 429 or status == 408 or status >= 500:
        error.code = "search_temporarily_unavailable"
        error.retryable = False
    return error


class InternetArchiveSession(ProviderSession):
    exact_catalogue_download_offer_required = True

    def __init__(self, *, config, diagnostics, prepare_download=None, **kwargs):
        super().__init__(descriptor=DESCRIPTOR, **kwargs)
        self.diagnostics = diagnostics
        self.prepare_download = prepare_download
        contact = self.options.get("contact", "")
        if (type(contact) is not str or not re.fullmatch(
                r"[A-Za-z0-9.!#$%&'*+/=?^_{}|~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", contact)):
            raise ProviderConfigurationError("Internet Archive : adresse de contact requise")
        english = self.options.get("english_only", True)
        timeout = self.options.get("timeout_seconds", 20)
        if type(english) is not bool or type(timeout) not in (int, float) or not 1 <= timeout <= 60:
            raise ProviderConfigurationError("Internet Archive : configuration invalide")
        self.english_only = english
        self.user_agent = f"Cifereca-InternetArchive/{VERSION} ({contact})"
        self.client = HTTPX_TRANSPORT.client(
            producer="provider.internet-archive", timeout=timeout,
            follow_redirects=False, http2=False,
            headers={"User-Agent": self.user_agent,
                     "Accept": "application/json", "Accept-Encoding": "identity"},
        )
        self._cache = OrderedDict()
        self.last_search_warnings = []

    def connect(self):
        if self.credentials:
            raise ProviderConfigurationError("Internet Archive : source publique sans compte")
        self._accounts = []
        self.connected = True
        return self.accounts

    def close(self):
        self.connected = False
        self._cache.clear()
        self.client.close()

    def _public(self):
        if not self.connected or self.credentials or self.accounts:
            raise ProviderError("Internet Archive : session publique non disponible")

    def _json(self, url, params=(), *, fresh=False):
        self._public()
        key = (url, tuple(params))
        cached = self._cache.get(key)
        if fresh:
            self._cache.pop(key, None)
        elif cached is not None:
            timestamp, raw = cached
            if time.monotonic() - timestamp < 300:
                self._cache.move_to_end(key)
                return parse_bounded_catalogue_json(raw)
            del self._cache[key]
        host = urlsplit(url).hostname
        _reserve(host)
        try:
            with self.client.stream("GET", url, params=params) as response:
                status = response.status_code
                if status != 200:
                    if status in (429, 503):
                        _cooldown(host, response.headers.get("Retry-After"))
                    raise _failure(status)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ProviderError("Internet Archive : compression JSON refusée")
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type != "application/json":
                    raise ProviderError("Internet Archive : type JSON inattendu")
                declared = response.headers.get("content-length")
                if declared is not None and (not declared.isascii() or not declared.isdigit()
                                             or len(declared) > 10 or int(declared) > MAX_BYTES):
                    raise ProviderError("Internet Archive : taille JSON refusée")
                data = bytearray()
                for chunk in response.iter_raw(chunk_size=65536):
                    if len(chunk) > MAX_BYTES - len(data):
                        raise ProviderError("Internet Archive : taille JSON refusée")
                    data.extend(chunk)
                raw = bytes(data)
        except httpx.HTTPError as exc:
            _LOG.warning("Internet Archive API failed url=%s error=%s", url, exc)
            error = ProviderError("Internet Archive / Open Library : transport indisponible")
            error.code = "search_temporarily_unavailable"
            error.retryable = False
            raise error from exc
        try:
            payload = parse_bounded_catalogue_json(raw)
        except CatalogueJSONError as exc:
            raise ProviderError(f"Internet Archive : JSON invalide ({exc.code})") from exc
        # Never cache an error response as a positive observation.
        if type(payload) is dict and "error" not in payload and "errcode" not in payload:
            self._cache[key] = (time.monotonic(), raw)
            self._cache.move_to_end(key)
            while len(self._cache) > 8:
                self._cache.popitem(last=False)
        return payload

    def _row(self, row):
        identifier = row["identifier"]
        langs = tuple(dict.fromkeys(
            lang for raw in row["languages"] if (lang := normalize_language_tag(raw))
        ))
        metadata = {"ia_identifier": identifier, "ia_languages": row["languages"],
                    "language": langs[0] if len(langs) == 1 else None,
                    "ia_rights_declared": row["rights"],
                    "ia_licenseurl_declared": row["licenses"],
                    "ia_restriction_observed": row["restricted"],
                    "ia_acquisition": "not_qualified"}
        if row["date"]:
            metadata["publication_date_evidence"] = "internet_archive.date"
        if row["edition"]:
            metadata["openlibrary_edition"] = row["edition"]
            metadata["openlibrary_url"] = f"{OL}/books/{row['edition']}"
        return SearchResult(
            id=f"internet-archive:{identifier}", record_id=identifier,
            docbase="INTERNET_ARCHIVE", medium="digital", title=row["title"],
            author=row["author"], type="Livre numérisé", format=None,
            publisher=row["publisher"], published_at=row["date"],
            description=None, thumbnail_url=None, friendly_url=f"{IA}/details/{identifier}",
            scenario="IA_ADVANCED_SEARCH", source_provider=self.provider_id,
            source_credential=self.credential_id, content_type="ebook",
            source_collection=COLLECTION, owned=False, downloadable=False, metadata=metadata,
        )

    def _search_page(self, query, scope, page, field):
        self._public()
        if scope not in ("all", "digital"):
            raise ProviderCapabilityError("Internet Archive : unsupported_scope")
        try:
            params = search_params(query, field, page, self.english_only)
        except ValueError as exc:
            if str(exc) == "query_too_short":
                return [], bool(query.strip())
            raise ProviderCapabilityError(f"Internet Archive : {exc}") from exc
        payload = self._json(f"{IA}/advancedsearch.php", params)
        response = payload.get("response") if type(payload) is dict else None
        if type(response) is not dict:
            raise ProviderError("Internet Archive : réponse de recherche invalide")
        docs, total, start = (response.get(k) for k in ("docs", "numFound", "start"))
        if (type(docs) is not list or len(docs) > PAGE_SIZE
                or type(total) is not int or total < 0
                or type(start) is not int or start != page * PAGE_SIZE
                or len(docs) > max(0, total - start)):
            raise ProviderError("Internet Archive : pagination non attestée")
        ids = Counter(doc.get("identifier") for doc in docs if type(doc) is dict
                      and valid_id(doc.get("identifier")))
        rows = []
        for doc in docs:
            row = bibliography(doc)
            if row and ids[row["identifier"]] == 1:
                rows.append(self._row(row))
        return rows, len(rows) != len(docs)

    def search(self, query, scope="all", page=0, field="all"):
        self.last_search_warnings = []
        rows, partial = self._search_page(query, scope, page, field)
        if partial:
            self.last_search_warnings = ["partial_results : notices ou requête non qualifiées"]
        return rows

    def search_with_response_facets(self, query, scope="all", *, field="all", content_types=()):
        self._public()
        if type(content_types) not in (tuple, list, set, frozenset) or any(
                type(x) is not str for x in content_types):
            raise ProviderCapabilityError("Internet Archive : unsupported_content_type")
        types = {x.casefold() for x in content_types}
        # Search metadata cannot establish format availability.
        if types and "ebook" not in types:
            return ProviderSearchResponse([], partial=True, catalogue_complete=False)
        rows, partial = self._search_page(query, "all" if scope == "catalog" else scope, 0, field)
        return ProviderSearchResponse(
            rows, partial=partial or bool(types - {"ebook"}), catalogue_complete=False,
            public_notices=tuple(PublicSearchNotice(row) for row in rows),
        )

    def _item_id(self, item):
        self._public()
        identifier = item.record_id
        if (not valid_id(identifier) or item.id != f"internet-archive:{identifier}"
                or item.source_provider != self.provider_id
                or item.source_credential != self.credential_id
                or item.docbase != "INTERNET_ARCHIVE"):
            raise ProviderCapabilityError("Internet Archive : source de notice invalide")
        return identifier

    def holdings(self, item, search_terms=""):
        identifier = self._item_id(item)
        payload = self._json(f"{IA}/metadata/{identifier}", (("extended_err", "1"),))
        try:
            row, restricted, files = inventory(payload, identifier)
        except ValueError as exc:
            raise ProviderError(f"Internet Archive : détail non attesté ({exc})") from exc
        edition = row["edition"]
        # The IA assertion is a documentary link. Only a reciprocal exact
        # edition/ocaid response permits attaching OL metadata to this item.
        enrichment = None
        if edition:
            try:
                enrichment = edition_evidence(
                    self._json(f"{OL}/books/{edition}.json"), edition, identifier)
            except (ProviderError, ValueError) as exc:
                _LOG.warning("Open Library detail unavailable edition=%s error=%s", edition, exc)
        metadata = self._row(row).metadata
        metadata["ia_restriction_observed"] = restricted
        metadata["ia_file_inventory"] = files
        if enrichment is not None:
            metadata["openlibrary_edition_evidence"] = enrichment
        # Update only same-item documentary evidence, never authority.
        item.metadata = metadata
        item.owned = False
        item.downloadable = False
        item.download_url = None
        label = ("Accès restreint déclaré" if restricted else
                 f"{len(files)} fichier(s) EPUB/PDF recensé(s), sélection et relecture fraîche requises")
        return ItemDetail(
            record_id=identifier, docbase=item.docbase, title=row["title"], author=row["author"],
            type=item.type, year=row["date"], thumbnail_url=None,
            availability_status="unknown", availability_label=label,
            holdings=[], source_provider=self.provider_id,
            source_credential=self.credential_id,
        )

    def _delivery_evidence(self, item):
        identifier = self._item_id(item)
        payload = self._json(f"{IA}/metadata/{identifier}", (("extended_err", "1"),), fresh=True)
        try:
            return delivery_candidates(payload, identifier)
        except ValueError as exc:
            raise ProviderError(f"Internet Archive : preuve fichier non attestée ({exc})") from exc

    def _offer(self, candidate):
        fmt = candidate["format"]
        accept = "application/epub+zip" if fmt == "epub" else "application/pdf"
        return AcquisitionOffer(
            offer_id=f"internet-archive:{candidate['identifier']}:{candidate['evidence_id']}",
            media_type="ebook",
            format=fmt,
            formats=(fmt,),
            drm="none",
            source_kind="http",
            source={
                "url": candidate["url"],
                "allowed_urls": candidate["allowed_urls"],
                "expected_size": candidate["size"],
                "expected_sha1": candidate["sha1"],
                "expected_md5": candidate["md5"],
                "max_bytes": candidate["size"],
                "expected_format": fmt,
                "allowed_content_types": (accept, "application/octet-stream"),
                "headers": {"Accept": accept, "User-Agent": self.user_agent},
                "redirect_policy": "attested_https",
                "overwrite": False,
                "allow_protected": False,
                "allow_downgrade": False,
            },
            metadata={
                "evidence_id": candidate["evidence_id"],
                "identifier": candidate["identifier"],
                "name": candidate["name"],
                "format": fmt,
                "declared_license": candidate["declared_license"],
                "d1": candidate["d1"],
                "d2": candidate["d2"],
                "dir": candidate["dir"],
                "server": candidate["server"],
            },
        )

    def acquisition_offers(self, item):
        return [self._offer(candidate) for candidate in self._delivery_evidence(item)]

    def select_acquisition_offer(self, item, offer_id, *, confirmed=False):
        if confirmed is not True:
            error = ProviderError("Internet Archive : confirmation explicite de l'offre requise")
            error.code = "internet_archive_offer_confirmation_required"
            raise error
        matches = [offer for offer in self.acquisition_offers(item)
                   if type(offer_id) is str and offer.offer_id == offer_id]
        if len(matches) != 1:
            error = ProviderError("Internet Archive : offre sélectionnée inconnue ou ambiguë")
            error.code = "internet_archive_offer_selection_unknown"
            raise error
        offer = matches[0]
        selection = {
            "offer_id": offer.offer_id,
            "evidence_id": offer.metadata["evidence_id"],
            "format": offer.format,
            "url": offer.source["url"],
            "confirmed": True,
        }
        metadata = dict(item.metadata)
        metadata["ia_acquisition_selection"] = selection
        metadata["ia_acquisition"] = "selected"
        item.metadata = metadata
        item.downloadable = True
        item.download_url = selection["url"]
        item.format = offer.format.upper()
        item.owned = False
        return offer

    def _selected_offer(self, item):
        selection = item.metadata.get("ia_acquisition_selection")
        if (type(selection) is not dict
                or set(selection) != {"offer_id", "evidence_id", "format", "url", "confirmed"}):
            error = ProviderError("Internet Archive : selection explicite de l'offre requise")
            error.code = "internet_archive_offer_selection_required"
            raise error
        if selection["confirmed"] is not True:
            error = ProviderError("Internet Archive : confirmation explicite de l'offre requise")
            error.code = "internet_archive_offer_confirmation_required"
            raise error
        if any(type(selection[key]) is not str or not selection[key]
               for key in ("offer_id", "evidence_id", "format", "url")):
            error = ProviderError("Internet Archive : selection explicite de l'offre requise")
            error.code = "internet_archive_offer_selection_required"
            raise error
        if (item.downloadable is not True or item.owned is not False
                or item.download_url != selection["url"]
                or str(item.format or "").strip().casefold() != selection["format"]):
            error = ProviderError("Internet Archive : selection de l'offre incohérente")
            error.code = "internet_archive_offer_selection_invalid"
            raise error
        matches = []
        for candidate in self._delivery_evidence(item):
            offer = self._offer(candidate)
            if (offer.offer_id == selection["offer_id"]
                    and offer.metadata["evidence_id"] == selection["evidence_id"]
                    and offer.format == selection["format"]
                    and offer.source["url"] == selection["url"]):
                matches.append(offer)
        if len(matches) != 1:
            error = ProviderError("Internet Archive : offre modifiée ou indisponible lors de la relecture")
            error.code = "internet_archive_offer_changed"
            raise error
        return matches[0]

    def download_direct(self, item, target_dir: Path):
        offer = self._selected_offer(item)
        if not callable(self.prepare_download):
            raise ProviderConfigurationError("Internet Archive : broker http.public_download requis")
        target_dir.mkdir(parents=True, exist_ok=True)
        evidence_id = offer.metadata["evidence_id"]
        title = sanitize_filename_component(str(item.title or "Internet Archive"), "internet-archive")
        identifier = sanitize_filename_component(offer.metadata["identifier"], "item")
        path = target_dir / f"{title[:100]}_{identifier[:40]}_{evidence_id[:12]}.{offer.format}"
        started = time.perf_counter()
        _LOG.info(
            "TRACE internet-archive download begin record_id=%s evidence_id=%s url=%s",
            item.record_id, evidence_id, offer.source["url"],
        )
        try:
            fetch = self.prepare_download(target_dir)
            if not callable(fetch):
                raise ProviderConfigurationError("Internet Archive : transport HTTP indisponible")
            path = Path(fetch(dict(offer.source), path))
        except (ProviderError, PluginApiError) as exc:
            _LOG.warning(
                "TRACE internet-archive download failed record_id=%s evidence_id=%s error=%s",
                item.record_id, evidence_id, exc,
            )
            raise
        except Exception as exc:
            _LOG.warning(
                "TRACE internet-archive download failed record_id=%s evidence_id=%s error=%s",
                item.record_id, evidence_id, exc,
            )
            raise ProviderError(f"Internet Archive : téléchargement indisponible ({exc})") from exc
        size = path.stat().st_size
        _LOG.info(
            "TRACE internet-archive download end record_id=%s evidence_id=%s path=%s bytes=%s dt_ms=%s",
            item.record_id, evidence_id, path.name, size,
            int((time.perf_counter() - started) * 1000),
        )
        return path, offer.source["url"]


class InternetArchivePlugin(ProviderPlugin):
    descriptor = DESCRIPTOR

    def activate(self, context):
        self._configuration = dict(context.config)
        self._prepare_download = context.broker("http.public_download")
        if not callable(self._prepare_download):
            raise ProviderConfigurationError("Internet Archive : broker http.public_download requis")
        return self

    def create_session(self, *, credential_id, label, credentials, options, config, storage, diagnostics):
        return InternetArchiveSession(
            credential_id=credential_id, label=label, credentials=credentials,
            options={**getattr(self, "_configuration", {}), **options},
            config=config, diagnostics=diagnostics,
            prepare_download=getattr(self, "_prepare_download", None),
        )


PLUGIN = InternetArchivePlugin()
