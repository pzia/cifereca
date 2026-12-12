from __future__ import annotations
import hashlib, html, re
from collections import Counter
from dataclasses import replace
from unicodedata import category
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import httpx
from cifereca.plugin_api import HTTPX_TRANSPORT, ProviderSearchResponse, PublicSearchNotice
from cifereca.plugin_api import Account, ItemDetail, SearchResult, ProviderCapabilities, ProviderSearchCapabilities, ProviderCapabilityError, ProviderDescriptor, ProviderError, ProviderPlugin, ProviderSession, TemporaryUnavailable, UnsupportedOperation, Conflict, Cancelled
BASE='https://www.baen.com/'; FREE=BASE+'allbooks/category/index/id/2012'
FREE_JSON=BASE+'allbooks/category/getBooks'
FREE_CATEGORY_ID='2012'
FREE_JSON_PAGE_SIZE=20
MAX_FREE_JSON_BYTES=256*1024
MAX_REQUESTED_PAGES = 101  # Pages 0..100, never a silently clamped page.
UNVERIFIED_SEARCH_WARNING = (
    'partial_results : Baen : recherche et pagination amont non qualifiées'
)


def _trusted_baen_url(value):
    """Baen page and EPUB URLs cannot be supplied by arbitrary HTML hosts."""
    if (type(value) is not str or not value or len(value) > 4096
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        return False
    try:
        parts = urlsplit(value)
        return (parts.scheme == 'https'
                and parts.hostname == 'www.baen.com'
                and parts.port in (None, 443)
                and not parts.username and not parts.password
                and not parts.fragment)
    except ValueError:
        return False



def _public_baen_product_url(value):
    """Only an exact catalogue product page may be fetched as item detail.

    A Baen host alone is insufficient: login, owned downloads, cart and
    arbitrary query routes must not be opened through a public item facade.
    Legacy /allbooks/<slug> is retained for existing public search cards.
    """
    if not _trusted_baen_url(value):
        return False
    try:
        parts = urlsplit(value)
        if parts.query or '%' in parts.path or chr(92) in parts.path:
            return False
        legacy = re.fullmatch(
            r'/allbooks/([A-Za-z0-9][A-Za-z0-9._-]*)', parts.path,
        )
        if legacy is not None:
            return legacy.group(1).casefold() not in {
                'category', 'catalog', 'search', 'account', 'login',
                'checkout', 'cart', 'index', 'page', 'filter',
            }
        # Historical standalone Baen catalogue fixtures use a narrow
        # /allbooks/free/<slug> product namespace. Preserve this exact
        # path shape without admitting arbitrary /allbooks/<section>/...
        # account, category or download endpoints.
        if re.fullmatch(
            r'/allbooks/free/[A-Za-z0-9][A-Za-z0-9._-]*', parts.path,
        ):
            return True
        return bool(re.fullmatch(
            r'/[A-Za-z0-9][A-Za-z0-9_-]*\.html', parts.path,
        ))
    except ValueError:
        return False


def _public_baen_item_scope(item, session):
    """Reject known cross-credential and private collection item provenance.

    Historical standalone callers omit source_credential/collection, whereas
    actual SearchResult rows carry them. An explicitly foreign value always
    fails closed, before any HTTP request.
    """
    credential = getattr(item, 'source_credential', None)
    collection = getattr(item, 'source_collection', None)
    return (
        getattr(item, 'source_provider', None) == session.provider_id
        and (credential is None or credential == session.credential_id)
        and (collection is None or collection in ('public', 'public_catalog'))
    )


def _public_free_library_image_url(value):
    """Only a public, unsigned Baen catalogue image from the observed JSON.

    An upstream imageUrl is bibliographic metadata, not a download offer or
    account URL. Do not publish a signed, foreign or path-rewritten URL to
    GTK's image loader. Unqualified images stay absent without hiding a book.
    """
    if type(value) is not str or len(value) > 2048:
        return None
    if not _trusted_baen_url(value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    path = parsed.path
    if (parsed.query or parsed.fragment
            or not path.startswith('/media/catalog/product/')
            or '%' in path or '\\' in path
            or any(segment in ('', '.', '..') for segment in path.split('/')[1:])
            or not re.fullmatch(
                r'/media/catalog/product/[A-Za-z0-9_./-]+\.(?:jpe?g|png|webp)',
                path, re.I,
            )):
        return None
    return value


def _listing_product_href(href, attrs, page_html):
    """Select only a plausible product URL; never a category or account link.

    The former substring check accepted any URI merely containing /allbooks/,
    including unrelated query parameters and category navigation. Legacy
    synthetic product paths keep working only as one clean /allbooks/<slug>.
    Canonical root .html products still require verified listing/title context.
    """
    try:
        parsed = urlsplit(urljoin(BASE, href))
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            return False
        path = parsed.path
        legacy = re.fullmatch(r'/allbooks/([A-Za-z0-9][A-Za-z0-9._-]*)', path)
        if legacy is not None:
            return legacy.group(1).casefold() not in {
                'category', 'catalog', 'search', 'account', 'login',
                'checkout', 'cart', 'index', 'page', 'filter',
            }
    except ValueError:
        return False

    classes = re.search(r'(?:^|\s)class\s*=\s*["\']([^"\']+)["\']', attrs, re.I)
    if classes is None or 'product-item-link' not in classes.group(1).split():
        return False
    if not re.fullmatch(r'/[A-Za-z0-9][A-Za-z0-9_-]*\.html', path):
        return False
    return bool(re.search(r'\bFree\s+Library\b', page_html, re.I)
                and re.search(r'\bShowing\s+\d+\s*-\s*\d+\s+of\s+\d+\b',
                              page_html, re.I))

def _documentary_product_coordinates(entry):
    """Unique native product and exact observed product URL, not a title join."""
    if type(entry) is not dict:
        return None, None
    product = entry.get("id")
    if type(product) is not int or not 0 < product < 2**63:
        product = None
    href = entry.get("productUrl")
    url = None
    if type(href) is str and 0 < len(href) <= 2048:
        try:
            candidate = urljoin(BASE, href)
            parts = urlsplit(candidate)
            if (_trusted_baen_url(candidate) and parts.netloc == "www.baen.com"
                    and href in (candidate, parts.path)
                    and not parts.query and re.fullmatch(
                        r"/[A-Za-z0-9][A-Za-z0-9_-]*\.html", parts.path)):
                url = candidate
        except ValueError:
            pass
    return product, url


def _anonymous_category_response(response):
    """Do not confer public authority on a cookie/authenticated response."""
    try:
        request = response.request
        return (request.method == "POST" and str(request.url) == FREE_JSON
                and "cookie" not in request.headers
                and "authorization" not in request.headers
                and "proxy-authorization" not in request.headers)
    except (AttributeError, RuntimeError):
        return False


def _observed_free_library_json(response, credential_id, page, *, documentary=False):
    """Parse only Baen's observed Free Library AJAX schema (#2333).

    A category listing is not a general q search or a reader entitlement.
    Products are public *notices* only. Never interpret isOwned or isFree as
    proof of an account, a confirmed EPUB offer or a downloadable file.
    """
    if (getattr(response, 'status_code', None) != 200
            or response.headers.get('content-type', '').split(';')[0].strip().lower()
                != 'application/json'
            or len(response.content) > MAX_FREE_JSON_BYTES):
        raise ValueError('unverified_public_json')
    try:
        payload=response.json()
    except (ValueError, UnicodeError):
        raise ValueError('unverified_public_json') from None
    if (type(payload) is not dict
            or payload.get('returnCode') != 'single cat'
            or type(payload.get('categoryId')) not in (str, int)
            or str(payload['categoryId']) != FREE_CATEGORY_ID
            or type(payload.get('totalBooks')) is not int
            or not 0 <= payload['totalBooks'] <= 100000
            or type(payload.get('numOfBooks')) is not int
            or not 0 <= payload['numOfBooks'] <= FREE_JSON_PAGE_SIZE
            # A claimed category total smaller than the number of rows
            # on this same response is internally contradictory. Do not
            # turn it into a valid-looking partial list or a false zero.
            or payload['numOfBooks'] > payload['totalBooks']
            # The observed route uses one-based pages of exactly 20 rows.
            # A page beyond the remaining declared category total cannot
            # contain positive rows. Do not project impossible cards as
            # public notices merely because their individual URL is valid.
            or (payload['numOfBooks'] > 0
                and (page * FREE_JSON_PAGE_SIZE + payload['numOfBooks']
                     > payload['totalBooks']))
            or type(payload.get('productData')) is not list
            or len(payload['productData']) != payload['numOfBooks']):
        raise ValueError('unverified_public_json')
    if documentary:
        if credential_id != "__public__" or not _anonymous_category_response(response):
            return [], len(payload["productData"]) or 1
        # Count even malformed siblings before the descriptive filter.
        coords = [_documentary_product_coordinates(entry) for entry in payload["productData"]]
        ids = Counter(product for product, _ in coords if product is not None)
        urls = Counter(url for _, url in coords if url is not None)
    out=[];seen=set();rejected=0
    for index, entry in enumerate(payload['productData']):
        if documentary:
            product, exact_url = coords[index]
            if product is None or exact_url is None or ids[product] != 1 or urls[exact_url] != 1:
                rejected += 1
                continue
        if type(entry) is not dict or entry.get('isFree') is not True:
            rejected += 1
            continue
        href=entry.get('productUrl')
        name=entry.get('name')
        if (type(href) is not str or len(href) > 2048
                or type(name) is not str or not 0 < len(name) <= 512):
            rejected += 1
            continue
        title=' '.join(html.unescape(name).split())
        if (not title or len(title) > 256
                or any(category(ch) in {'Cc','Cf','Cs'} for ch in title)):
            rejected += 1
            continue
        # The category contract observes exact root product URLs. Refuse
        # paths that urljoin would rewrite (dot segments, foreign aliases,
        # protocol-relative references, whitespace) in the ordinary search
        # as well as in the documentary path. No native ID requirement is
        # imposed on the legacy descriptive search.
        _, url = _documentary_product_coordinates(entry)
        if url is None:
            rejected += 1
            continue
        if url in seen:
            rejected += 1
            continue
        seen.add(url)
        rid=hashlib.sha256(url.encode('utf-8')).hexdigest()[:24]
        out.append(SearchResult(
            id='baen:'+rid, record_id=rid, docbase='BAEN',
            medium='digital', title=title, author=None, type='Livre numérique',
            format=None, publisher='Baen', published_at=None,
            description=None, thumbnail_url=_public_free_library_image_url(
                entry.get('imageUrl'),
            ), friendly_url=url,
            scenario='BAEN_FREE_LIBRARY', source_provider='baen',
            source_credential=credential_id, download_url=None,
            content_type='ebook', source_collection='public',
            owned=False, downloadable=False,
            metadata={'catalogue_evidence':'baen.free_library_category_json'},
        ))
    # A caller can never promote this page into an exhaustive q result:
    # page 1 has no independently verified HTTPX baseline; an omitted row
    # or publisher-side filtering must be represented as partial.
    return out, rejected


def _baen_explicit_download_offer(html_text, detail_url):
    """Find a trusted download button and whether its EPUB format is proven.

    A generic "Download" button does not attest a public EPUB offer.
    Browsing may report an unknown-format candidate, but delivery must have
    an explicit EPUB signal before contacting any transfer endpoint.
    A PDF/MOBI link is evidence of a different format, not an EPUB offer.
    """
    links = re.findall(
        r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        html_text, re.I | re.S,
    )
    generic_download = None
    for href, label in links:
        text = ' '.join(re.sub('<[^>]+>', ' ', html.unescape(label)).split()).casefold()
        try:
            candidate = urljoin(detail_url, html.unescape(href))
            if not _trusted_baen_url(candidate):
                continue
            parts = urlsplit(candidate)
        except ValueError:
            # Malformed upstream HTML is not a public transfer offer.
            continue
        path = parts.path.casefold()
        segments = path.split('/')
        # A label such as "Download EPUB" does not make an auth endpoint,
        # owned-file route, signed link or encoded traversal public. Check
        # the exact *first segment*, not only /customer/...; /customer and
        # /download/index (without a trailing slash) are private too.
        # The captured /download/index/owned/ path redirected to login.
        if (parts.query or parts.fragment or '%' in parts.path
                or ';' in parts.path or '\\' in parts.path
                or not path.startswith('/')
                or any(not segment or segment in ('.', '..')
                       for segment in segments[1:])
                or segments[1] in (
                    'customer', 'account', 'checkout', 'cart',
                    'login', 'sso', 'admin', 'oauth',
                )
                or segments[1:3] == ['download', 'index']
                or path.endswith(('.pdf', '.mobi', '.azw', '.azw3'))):
            continue
        epub_attested = 'epub' in text or path.endswith('.epub')
        if epub_attested:
            # Prefer the explicit EPUB offer even when a generic "Download"
            # button appears earlier in the same product page.
            return candidate, True
        if 'download' in text and generic_download is None:
            generic_download = candidate
    return generic_download, False


def _public_epub_filename(title, detail_url):
    """Bounded per-product basename, never a raw provider record_id.

    Multiple Baen products can share a title. Only the previously validated
    public detail URL differentiates local destinations, without disclosing
    its query string or letting an arbitrary ID control filesystem paths.
    """
    stem = re.sub(r'[^\w .-]', '_', title if type(title) is str else '')
    stem = stem.strip(' .')[:48].rstrip(' .')
    if not any(char.isalnum() for char in stem):
        stem = 'Livre'
    digest = hashlib.sha256(detail_url.encode('utf-8')).hexdigest()[:16]
    return f'{stem}-{digest}.epub'


def _reject_redirect(response):
    # httpx.raise_for_status() is not a safe substitute for disabling
    # redirects: refuse to follow a product/search redirect to another host.
    if 300 <= getattr(response, 'status_code', 200) < 400:
        raise ProviderError('Baen : public_redirect_unverified')

# The transport can include an URL, filename, raw MIME or exception chain in
# its error. Only allowlisted transport reasons leave this plugin boundary.
_BAEN_DOWNLOAD_STATUSES = {
    'auth_required': 'download_auth_required',
    'access_denied': 'download_access_denied',
    'not_found': 'download_not_found',
    'rate_limited': 'download_rate_limited',
    'service_unavailable': 'download_service_unavailable',
}
_BAEN_DOWNLOAD_REJECTIONS = {
    'transport.http: réponse HTML refusée': 'download_invalid_content',
    'transport.http: réponse vide': 'download_empty_response',
    'transport.http: artefact protégé refusé': 'download_protected',
    'transport.http: fichier trop volumineux': 'download_too_large',
    'transport.http: redirection hors origine refusée': 'download_redirect_denied',
    'transport.http: redirection HTTPS vers HTTP refusée': 'download_redirect_denied',
    'transport.http: destination de redirection invalide': 'download_redirect_denied',
}


def _baen_download_failure(error):
    """Map only built-in broker exception shapes; never reflect raw strings."""
    raw = (error.args[0] if len(error.args) == 1 and
           type(error.args[0]) is str else '')
    if type(error) is TemporaryUnavailable:
        prefix = 'transport.http: '
        code = raw[len(prefix):] if raw.startswith(prefix) else ''
        result = _BAEN_DOWNLOAD_STATUSES.get(code)
        if result is None and code in {
            'redirection sans destination', 'trop de redirections',
            'redirections non résolues',
        }:
            result = 'download_redirect_limit'
        return ProviderError('Baen : ' + (result or 'download_service_unavailable'))
    if type(error) is UnsupportedOperation:
        result = _BAEN_DOWNLOAD_REJECTIONS.get(raw)
        if result is None and raw.startswith('transport.http: content-type refusé ('):
            result = 'download_invalid_content'
        elif result is None and raw.startswith('transport.http: artefact invalide ('):
            result = 'download_invalid_epub'
        return ProviderError('Baen : ' + (result or 'download_rejected'))
    if type(error) is Conflict:
        return ProviderError('Baen : download_destination_conflict')
    return ProviderError('Baen : téléchargement inaccessible ou EPUB invalide')


DESCRIPTOR=ProviderDescriptor(id='baen',display_name='Baen',description='Baen Free Library et catalogue de livres électroniques.',state='ready',capabilities=ProviderCapabilities(search=True,holdings=True,direct_download=True),search_capabilities=ProviderSearchCapabilities(fields=('all',),scopes=('all','digital'),pagination='page',page_size=None,max_pages=MAX_REQUESTED_PAGES,notes=('Seul le champ général est exposé ; le filtrage serveur de la requête reste non qualifié. Aucun champ spécialisé attesté.','Taille non uniforme : 20 produits par page JSON de catégorie observée, 50 demandé par la recherche texte historique non qualifiée. Pagination serveur non attestée ; résultats toujours partiels.',)),homepage=BASE,notes=('Couverture de recherche publique non qualifiée ; achats et bibliothèque privée hors périmètre.',))
class BaenSession(ProviderSession):
    def __init__(self,*,config,diagnostics,transport=None,prepare_download=None,**kw):
        super().__init__(descriptor=DESCRIPTOR,**kw); self.transport=transport; self.prepare_download=prepare_download; self.client=HTTPX_TRANSPORT.client(producer="provider.baen",timeout=float(self.options.get('timeout_seconds',30)),follow_redirects=False,trust_env=False,headers={'Accept-Language':'en-US,en;q=0.8'}); self.maximum=int(self.options.get('max_download_bytes',100*1024*1024)); self.page_size=50
    def connect(self):
        # Baen Free Library has no authenticated reader inventory. Retain
        # any installed explicit connection coordinates for configuration
        # compatibility, but never invent a primary account/borrower for it.
        self.connected = True
        self._accounts = []
        return self.accounts
    def close(self): self.client.close();self.connected=False;self._accounts=[]
    @staticmethod
    def _search_params(query, page, page_size=50):
        params={'page':page+1,'pageSize':int(page_size),'hideBundles':0,'hideEarcs':0}
        query=' '.join(str(query or '').split())
        if query: params['q']=query
        return params
    @staticmethod
    def _detail_metadata(text):
        title_match=re.search(r'<title[^>]*>\s*(.*?)\s+by\s+(.*?)\s+-\s+WebScription Ebook\s*</title>',str(text or ''),re.I|re.S)
        author=None
        if title_match:
            author=' '.join(re.sub('<[^>]+>',' ',html.unescape(title_match.group(2))).split()) or None
        plain=' '.join(re.sub('<[^>]+>',' ',html.unescape(str(text or ''))).split())
        published=None
        match=re.search(r'\bPublished:\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})\b',plain,re.I)
        if match: published=match.group(1)
        isbns=[]
        for value in re.findall(r'\bISBN:\s*([0-9Xx-]{10,17})\b',plain,re.I):
            if value not in isbns: isbns.append(value)
        return {'author':author,'published_at':published,'isbns':isbns}

    @classmethod
    def _enrich_item_from_detail(cls,item,text):
        detail=cls._detail_metadata(text)
        if detail['author'] and not getattr(item,'author',None): item.author=detail['author']
        if detail['published_at'] and not getattr(item,'published_at',None): item.published_at=detail['published_at']
        metadata=getattr(item,'metadata',None)
        if not isinstance(metadata,dict):
            metadata={}
            item.metadata=metadata
        if detail['isbns'] and not metadata.get('isbns'): metadata['isbns']=list(detail['isbns'])
        if detail['author'] or detail['published_at'] or detail['isbns']:
            metadata.setdefault('metadata_evidence','baen.public_product_page')
        return item

    def search(self,query,scope='all',page=0,field='all'):
        warnings = []
        self.last_search_warnings = warnings
        return self._search_page(query, scope, page, field, warnings=warnings)

    def search_with_response_facets(self, query, scope="all", *, field="all", content_types=()):
        """Only the observed anonymous category JSON contributes durable C.

        Free-text GET is still a legacy, partial search, with no same-call
        documentary authority. No detail request or delivery is performed.
        """
        if not (self.connected and self.credential_id == "__public__"
                and type(self.credentials) is dict and not self.credentials
                and type(self._accounts) is list and not self._accounts):
            return ProviderSearchResponse([], partial=True, catalogue_complete=False)
        if (type(content_types) not in (tuple, list, set, frozenset)
                or any(type(value) is not str or not 0 < len(value) <= 80
                       for value in content_types)):
            raise ProviderCapabilityError("Baen : unsupported_content_type")
        requested = {value.casefold() for value in content_types}
        if requested and "ebook" not in requested:
            # The observed category does not attest EPUB/PDF variants.
            return ProviderSearchResponse([], partial=True, catalogue_complete=False)
        scope = "all" if scope == "catalog" else scope
        warnings = []
        self.last_search_warnings = warnings
        documentary = query is None or (type(query) is str and not query.strip())
        rows = self._search_page(query, scope, 0, field, warnings=warnings,
                                 documentary=documentary)
        if not documentary:
            return ProviderSearchResponse(rows, partial=True, catalogue_complete=False)
        # The unverified pagination warning is independent from actual
        # rejected records on this source page. Do not consult a previous
        # call's mutable warnings or insert a second HTTP request.
        return ProviderSearchResponse(
            rows, partial=bool(requested - {"ebook"}) or len(warnings) > 1,
            catalogue_complete=False,
            public_notices=tuple(PublicSearchNotice(row) for row in rows),
        )

    def _search_page(self,query,scope,page,field,*,warnings,documentary=False):
        # A direct caller must not mistake a general search for an exact
        # author/ISBN query. The Core broker also checks these declarations.
        if type(field) is not str or field.strip().casefold() != 'all':
            raise ProviderCapabilityError('Baen : unsupported_field')
        if type(scope) is not str or scope.strip().casefold() not in ('all','digital'):
            raise ProviderCapabilityError('Baen : unsupported_scope')
        if type(page) is not int or not 0 <= page < MAX_REQUESTED_PAGES:
            raise ProviderCapabilityError('Baen : invalid_page')
        if query is None:
            query = ''
        if (type(query) is not str or len(query) > 2048
                or any(category(ch) in {'Cc', 'Cf', 'Cs'} for ch in query)):
            raise ProviderCapabilityError('Baen : invalid_query')
        if not self.connected: raise ProviderError('Baen : connecter le catalogue')
        browse_category = not query.strip()
        try:
            if browse_category:
                # Observed read-only AJAX navigation request, not a borrow,
                # account login or purchase. Never attach a query/credential.
                r=self.client.post(FREE_JSON,data={
                    'categoryId':FREE_CATEGORY_ID, 'page':page+1,
                    'pageSize':FREE_JSON_PAGE_SIZE, 'filter':'release_date',
                    'dir':'DESC', 'hideBundles':0, 'hideEarcs':0,
                    'showAvailable':'false',
                })
            else:
                # Free-text q is not attested by the captured AJAX schema.
                # Preserve the legacy unqualified route, marked partial.
                r=self.client.get(FREE,params=self._search_params(query,page,self.page_size))
            _reject_redirect(r)
            r.raise_for_status()
        except httpx.HTTPStatusError as exc:
            # Expose a stable public code, never upstream response bodies or
            # bearer-like query parameters which httpx formats in exceptions.
            status=exc.response.status_code
            if status == 401:
                code='auth_required'
            elif status == 403:
                code='access_denied'
            elif status == 429:
                code='rate_limited'
            else:
                code='service_unavailable'
            failure = ProviderError(f'Baen : {code}')
            if status == 401:
                failure.code = 'search_authentication_required'
            elif status == 403:
                failure.code = 'search_access_denied'
            elif status in {408, 429} or 500 <= status <= 599:
                failure.code = 'search_temporarily_unavailable'
                failure.retryable = False
            # The transport exception can contain a signed URL, private
            # request parameters or a remote body; keep public diagnostics
            # closed even if a caller inspects __cause__.
            raise failure from None
        except httpx.HTTPError as exc:
            failure = ProviderError('Baen : service_unavailable')
            if isinstance(exc, (httpx.TransportError, httpx.DecodingError)):
                failure.code = 'search_temporarily_unavailable'
                failure.retryable = False
            # Redirect loops are not evidence of a technical outage.
            raise failure from None
        if browse_category:
            try:
                out, rejected = _observed_free_library_json(
                    r, self.credential_id, page, documentary=documentary,
                )
            except ValueError:
                # Invalid JSON/shape must not be mistaken for a genuine
                # empty public category, even on HTTP 200.
                raise ProviderError('Baen : catalogue_schema_unverified') from None
            warnings.append(UNVERIFIED_SEARCH_WARNING)
            if rejected:
                warnings.append(
                    'partial_results : Baen : lignes de catalogue non qualifiées'
                )
            if documentary:
                # The native product ID and URL were both present and unique
                # in this response. Keep the legacy stable URL-based record
                # coordinate, but do not publish inventory, price or delivery.
                return [replace(row, source_collection="public_catalog",
                                metadata={"public_url_evidence": "baen.public_search_product_card"})
                        for row in out]
            return out
        out=[]; seen=set()
        for attrs,body in re.findall(r'<a\b([^>]*)>(.*?)</a\s*>',r.text,re.I|re.S):
            href_match = re.search(r'(?:^|\s)href\s*=\s*["\']([^"\']+)["\']', attrs, re.I)
            if href_match is None: continue
            href = html.unescape(href_match.group(1))
            plain=' '.join(re.sub('<[^>]+>',' ',html.unescape(body)).split())
            if not plain or plain.lower() in {'more...','buy'}: continue
            detail=urljoin(BASE,href)
            if not _trusted_baen_url(detail): continue
            if not _listing_product_href(href, attrs, r.text): continue
            if detail in seen: continue
            seen.add(detail); rid=hashlib.sha256(detail.encode()).hexdigest()[:24]
            out.append(SearchResult(id='baen:'+rid,record_id=rid,docbase='BAEN',medium='digital',title=plain,author=None,type='Livre numérique',format=None,publisher='Baen',published_at=None,description=None,thumbnail_url=None,friendly_url=detail,scenario='BAEN_FREE_LIBRARY',source_provider='baen',source_credential=self.credential_id,download_url=None,content_type='ebook',source_collection='public',owned=False,downloadable=False))
        # Neither cards nor zero markers establish that this legacy route
        # applied q/page/pageSize. Keep every successful response partial
        # until the server search and pagination contract is qualified.
        warnings.append(UNVERIFIED_SEARCH_WARNING)
        if not out:
            # Unknown markup additionally cannot attest even an empty page.
            if not (
                re.search(r'\bShowing\s+0\s*-\s*0\s+of\s+0\b', r.text, re.I)
                and re.search(r'\bNo\s+results\b', r.text, re.I)
            ):
                warnings.append(
                    'partial_results : Baen : absence de résultats non attestée'
                )
        return out[:self.page_size]
    def holdings(self,item,search_terms=''):
        availability = 'unknown'
        label = 'Baen : disponibilité EPUB non vérifiée'
        if getattr(item, 'source_provider', None) == self.provider_id and item.friendly_url:
            if not _public_baen_item_scope(item, self):
                raise ProviderCapabilityError('Baen : untrusted_item_scope')
            if not _public_baen_product_url(item.friendly_url):
                raise ProviderCapabilityError('Baen : untrusted_url')
            try:
                response=self.client.get(item.friendly_url)
                _reject_redirect(response)
                response.raise_for_status()
                self._enrich_item_from_detail(item,response.text)
                offer, epub_attested = _baen_explicit_download_offer(
                    response.text, item.friendly_url,
                )
                if epub_attested:
                    availability = 'available'
                    label = 'Lien EPUB public affiché ; téléchargement non vérifié'
                elif offer:
                    label = 'Lien de téléchargement public présent ; format EPUB inconnu'
                else:
                    label = 'Aucun lien EPUB public explicite sur la fiche'
            except httpx.HTTPError:
                label = 'Fiche Baen inaccessible ; disponibilité EPUB inconnue'
        return ItemDetail(record_id=item.record_id,docbase='BAEN',title=item.title,author=item.author,type=item.type,year=item.published_at,thumbnail_url=item.thumbnail_url,availability_status=availability,availability_label=label,holdings=[],source_provider='baen',source_credential=self.credential_id)

    def download_direct(self,item,target_dir):
        if not _public_baen_item_scope(item, self) or not item.friendly_url:
            raise ProviderCapabilityError('Baen : untrusted_item_scope')
        if not _public_baen_product_url(item.friendly_url):
            raise ProviderCapabilityError('Baen : untrusted_url')
        # Pin the activation and transport generation before the product GET.
        fetch = (self.prepare_download(target_dir) if self.prepare_download is not None
                 else getattr(self.transport, 'fetch', None))
        try:
            r=self.client.get(item.friendly_url)
            _reject_redirect(r)
            r.raise_for_status()
        except httpx.HTTPError:
            # Do not attach a private request URL as a public exception cause.
            failed = True
        else:
            failed = False
        if failed:
            raise ProviderError('Baen : fiche inaccessible')
        self._enrich_item_from_detail(item,r.text)
        # A PDF/MOBI button cannot qualify as a public EPUB offer.
        candidate, epub_attested = _baen_explicit_download_offer(
            r.text, item.friendly_url,
        )
        if not candidate or not epub_attested:
            # The absence of a format proof in the HTML cannot be repaired
            # by trying an arbitrary "Download" endpoint. A later user
            # action after an independently observed EPUB offer is required.
            raise ProviderError('Baen : aucun lien EPUB public explicite sur cette fiche')
        if not callable(fetch): raise ProviderError('Baen : transport HTTP indisponible')
        d=Path(target_dir);d.mkdir(parents=True,exist_ok=True)
        dest=d/_public_epub_filename(item.title,item.friendly_url)
        source={
            'url':candidate,
            'headers':{'Accept':'application/epub+zip, application/zip;q=0.8, application/octet-stream;q=0.5, */*;q=0.2','Referer':item.friendly_url},
            'max_bytes':self.maximum,
            'allowed_content_types':('application/epub+zip','application/zip','application/octet-stream'),
            'expected_format':'epub',
            'classify_http_status':True,
            # The observed anonymous route never attested a public redirect
            # to a third-party host. Preserve only this Baen origin.
            'redirect_policy':'same_origin',
            # Repeated or failed fetches may not replace a previously
            # published local file. transport.http already accepts
            # byte-identical content without clobbering existing bytes.
            'overwrite':False,
        }
        failure = None
        try:
            dest = Path(fetch(source, dest))
        except Cancelled:
            # A user cancellation is not a failed download, and must retain
            # its cooperative control-flow semantics.
            raise
        except Exception as exc:
            # Build the public, closed error inside the handler, but raise it
            # OUTSIDE the handler: no implicit __context__/__cause__ back to
            # a signed URL, filename or response from transport.http.
            failure = _baen_download_failure(exc)
        if failure is not None:
            raise failure
        return dest,item.friendly_url
class Plugin(ProviderPlugin):
    descriptor=DESCRIPTOR
    def __init__(self): self._sessions=[]; self.context=None; self.prepare_download=None
    def activate(self,context):
        self.context=context; self.prepare_download=context.broker('http.public_download')
        if not callable(self.prepare_download): raise ProviderError('Baen : transport HTTP requis')
        return self
    def deactivate(self):
        for session in self._sessions:
            try: session.close()
            except Exception: pass
        self._sessions.clear(); self.prepare_download=None; self.context=None
    def create_session(self,*,credential_id,label,credentials,options,config,storage,diagnostics):
        session=BaenSession(credential_id=credential_id,label=label,credentials=credentials,options=options,config=config,diagnostics=diagnostics,prepare_download=self.prepare_download); self._sessions.append(session); return session
PLUGIN=Plugin()
