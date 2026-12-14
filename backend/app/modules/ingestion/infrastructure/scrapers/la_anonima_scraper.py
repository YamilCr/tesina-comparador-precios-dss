"""La Anonima server-rendered supermarket catalog adapter."""

from __future__ import annotations

import asyncio
import logging
import re
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any, AsyncIterator
from urllib.parse import quote, urljoin, urlsplit

import aiohttp

from app.modules.ingestion.domain.ports import ScraperPort

from .http_metrics import make_trace

from .metadata_cache import cached_metadata
from .query_relevance import clean_queries, select_products
from .search_support import html_search_status, next_search_page


CHAIN_SLUG = "laanonima"
DEFAULT_CITY = "Comodoro Rivadavia"
DEFAULT_BASE_URL = "https://www.laanonima.com.ar"
LOCATION_API_URL = "https://api.laanonima.com.ar/sucursal/9000"
DEFAULT_RESULT_LIMIT = 5
SUPERMARKET_BRANCH_ID = "47"
SUPERMARKET_BRANCH_ADDRESS = "13 de Diciembre 150"
SUPERMARKET_ROOT_CATEGORIES = {
    "512": "/almacen/n1_512/",
    "513": "/bebidas/n1_513/",
    "516": "/lacteos-y-frescos/n1_516/",
    "766": "/congelados/n1_766/",
    "517": "/frutas-y-verduras/n1_517/",
    "518": "/carniceria/n1_518/",
    "820": "/perfumeria/n1_820/",
    "514": "/limpieza/n1_514/",
    "877": "/mascotas/n1_877/",
}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
logger = logging.getLogger(__name__)


class LaAnonimaScraper(ScraperPort):
    """Extracts the Comodoro supermarket catalog from server-rendered pages."""

    def __init__(
        self,
        queries: list[str],
        *,
        city: str = DEFAULT_CITY,
        base_url: str = DEFAULT_BASE_URL,
        result_limit: int = DEFAULT_RESULT_LIMIT,
        timeout_seconds: int = 25,
        max_workers: int = 2,
        max_retries: int = 3,
        allow_empty_queries: bool = False,
    ) -> None:
        cleaned_queries = [query for query in clean_queries(queries) if len(query) >= 3]
        if not cleaned_queries and not allow_empty_queries:
            raise ValueError("At least one product query with three characters is required.")
        if city.strip().casefold() != DEFAULT_CITY.casefold():
            raise ValueError("La Anonima pilot only supports Comodoro Rivadavia.")
        if result_limit < 1 or result_limit > 20:
            raise ValueError("Result limit must be between 1 and 20.")
        if timeout_seconds < 1:
            raise ValueError("Timeout must be at least one second.")
        if max_workers < 1:
            raise ValueError("Worker count must be at least one.")
        if max_retries < 1:
            raise ValueError("Max retries must be at least one.")

        self._queries = cleaned_queries
        self.metrics: dict = {}
        self._city = DEFAULT_CITY
        self._base_url = base_url.rstrip("/")
        self._result_limit = result_limit
        self._timeout_seconds = timeout_seconds
        self._max_workers = min(max_workers, max(1, len(cleaned_queries)))
        self._max_retries = max_retries
        self.catalog_complete = False
        self.catalog_stop_reason: str | None = None

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "text/html,application/xhtml+xml,application/json",
            "Accept-Language": "es-AR,es;q=0.9",
            "Referer": f"{self._base_url}/supermercado/",
            "User-Agent": USER_AGENT,
            "Cookie": "; ".join(
                f"{name}={value}" for name, value in _location_cookie_values().items()
            ),
        }

    async def scrape(self) -> list[dict]:
        """Runs bounded HTTP searches and deduplicates products by internal code."""
        connector = aiohttp.TCPConnector(limit=self._max_workers)
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        async with aiohttp.ClientSession(
            trace_configs=[make_trace(self.metrics)],
            connector=connector,
            timeout=timeout,
            headers=self._headers(),
        ) as session:
            semaphore = asyncio.Semaphore(self._max_workers)

            async def search(query: str) -> list[dict]:
                async with semaphore:
                    return await self.search_product(session, query)

            outcomes = await asyncio.gather(
                *(search(query) for query in self._queries),
                return_exceptions=True,
            )

        products: list[dict] = []
        errors: list[Exception] = []
        for query, outcome in zip(self._queries, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning("La Anonima query %r failed: %s", query, outcome)
                errors.append(outcome)
                continue
            products.extend(outcome)
        if errors and len(errors) == len(outcomes):
            raise RuntimeError(f"All La Anonima queries failed: {errors[0]}") from errors[0]
        return list({product["external_id"]: product for product in products}.values())

    async def search_product(self, session: aiohttp.ClientSession, query: str) -> list[dict]:
        """Follow at most one explicit next link; preserve query and branch context."""
        url = f"{self._base_url}/buscar/{quote(query, safe='')}"
        candidates, visited = [], set()
        for page_number in range(2):
            if url in visited:
                break
            visited.add(url)
            body = await self._get_text_with_retry(session, url, context=f"La Anonima query={query!r}")
            products, cards_seen, _ = parse_la_anonima_catalog_html(body, city=self._city, base_url=self._base_url)
            status = html_search_status(body, cards_seen)
            if status in {"blocked", "unrecognized"}:
                raise RuntimeError(f"La Anonima search content is {status}; not a confirmed empty result.")
            candidates.extend(products)
            selected = select_products(candidates, query, self._result_limit)
            if len(selected) >= self._result_limit or page_number == 1:
                break
            next_url = next_search_page(body, url)
            if next_url is None:
                break
            url = next_url
        return selected

    async def scan_catalog(
        self,
        *,
        page_size: int,
        max_pages: int,
        max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Streams the nine grocery roots served for branch 47, excluding Electro."""
        self.catalog_complete = False
        self.catalog_stop_reason = None
        seen_codes: set[str] = set()
        pages = 0
        unparsed = False
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        async with aiohttp.ClientSession(trace_configs=[make_trace(self.metrics)], timeout=timeout, headers=self._headers()) as session:
            await self._verify_catalog_location(session)
            async def navigation():
                home = await self._get_text_with_retry(
                    session, f"{self._base_url}/supermercado/",
                    context="La Anonima supermarket navigation",
                )
                urls = parse_la_anonima_supermarket_categories(home, base_url=self._base_url)
                expected = [urljoin(f"{self._base_url}/", path)
                            for path in SUPERMARKET_ROOT_CATEGORIES.values()]
                if urls != expected:
                    raise RuntimeError("La Anonima supermarket navigation no longer matches the verified scope.")
                return urls

            category_urls = await cached_metadata(("navigation", self._base_url, self._city), navigation)

            for category_url in category_urls:
                if pages >= max_pages:
                    self.catalog_stop_reason = "max_pages reached"
                    return
                if len(seen_codes) >= max_products_per_run:
                    self.catalog_stop_reason = "max_products_per_run reached"
                    return
                body = await self._get_text_with_retry(
                    session,
                    category_url,
                    context=f"La Anonima catalog {category_url}",
                )
                pages += 1
                products, cards_seen, invalid_cards = parse_la_anonima_catalog_html(
                    body,
                    city=self._city,
                    base_url=self._base_url,
                )
                if cards_seen == 0:
                    self.catalog_stop_reason = "La Anonima category returned no product cards."
                    return
                if invalid_cards or len(products) != cards_seen:
                    unparsed = True

                batch: list[dict] = []
                for product in products:
                    code = product["external_id"]
                    if code in seen_codes:
                        continue
                    seen_codes.add(code)
                    batch.append(product)
                    if len(batch) >= page_size:
                        yield batch
                        batch = []
                    if len(seen_codes) >= max_products_per_run:
                        break
                if batch:
                    yield batch
                if len(seen_codes) >= max_products_per_run:
                    self.catalog_stop_reason = "max_products_per_run reached"
                    return

        self.catalog_complete = not unparsed
        if unparsed:
            self.catalog_stop_reason = "Some La Anonima product cards could not be parsed."

    async def _verify_catalog_location(self, session: aiohttp.ClientSession) -> None:
        await cached_metadata(
            ("verified-location", self._base_url, self._city),
            lambda: self._verify_catalog_location_uncached(session),
        )

    async def _verify_catalog_location_uncached(self, session: aiohttp.ClientSession) -> None:
        response = await self._get_json_with_retry(
            session,
            LOCATION_API_URL,
            context="La Anonima postal code 9000 branches",
        )
        if not _contains_verified_branch(response):
            raise RuntimeError(
                "La Anonima branch 47 could not be verified for Comodoro Rivadavia."
            )

    async def _get_text_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        context: str,
    ) -> str:
        response = await self._get_response_with_retry(session, url, context=context)
        return await response.text(errors="replace")

    async def _get_json_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        context: str,
    ) -> Any:
        response = await self._get_response_with_retry(session, url, context=context)
        return await response.json(content_type=None)

    async def _get_response_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        context: str,
    ) -> aiohttp.ClientResponse:
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                response = await session.get(url)
                if response.status == 429 or response.status >= 500:
                    response.release()
                    raise aiohttp.ClientResponseError(
                        response.request_info,
                        response.history,
                        status=response.status,
                        message=f"Retryable HTTP status for {context}",
                        headers=response.headers,
                    )
                if response.status >= 400:
                    response_text = (await response.text(errors="replace")).strip()
                    response.release()
                    raise RuntimeError(
                        f"La Anonima rejected request with HTTP {response.status}: "
                        f"{response_text[:300]}"
                    )
                return response
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)
        raise RuntimeError(
            f"La Anonima request failed after {self._max_retries} attempts: {context}"
        ) from last_error


class _LaAnonimaCatalogParser(HTMLParser):
    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }

    def __init__(self, *, city: str, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._city = city
        self._base_url = base_url
        self._card_depth = 0
        self._item: dict[str, Any] | None = None
        self.products: list[dict] = []
        self.cards_seen = 0
        self.invalid_cards = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if self._item is None and tag == "div" and "producto-item" in classes:
            self.cards_seen += 1
            self._card_depth = 1
            self._item = {
                "id": attributes.get("id-codigo-producto"),
                "available": True,
                "is_supermarket": False,
            }
            return
        if self._item is None:
            return
        if tag not in self._VOID_TAGS:
            self._card_depth += 1
        if tag == "a" and attributes.get("data-codigo") == self._item.get("id"):
            self._item.update(
                name=attributes.get("data-nombre"),
                brandName=attributes.get("data-marca"),
                price=attributes.get("data-precio"),
                link=attributes.get("href"),
                unit="unidad",
            )
        elif tag == "img" and not self._item.get("image"):
            image = attributes.get("data-src")
            if image and not image.startswith("data:"):
                self._item["image"] = image
        elif tag == "input" and "es-articulo-super" in classes:
            self._item["is_supermarket"] = attributes.get("value") == "S"

    def handle_endtag(self, tag: str) -> None:
        if self._item is None or tag in self._VOID_TAGS:
            return
        self._card_depth -= 1
        if self._card_depth == 0:
            self._finish_card()

    def close(self) -> None:
        super().close()
        if self._item is not None:
            self._finish_card()

    def _finish_card(self) -> None:
        if self._item is None:
            return
        product = normalize_la_anonima_product(
            self._item,
            city=self._city,
            base_url=self._base_url,
        )
        if product is None or not self._item.get("is_supermarket"):
            self.invalid_cards += 1
        else:
            self.products.append(product)
        self._item = None
        self._card_depth = 0


class _LaAnonimaNavigationParser(HTMLParser):
    def __init__(self, *, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self.urls: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if not href:
            return
        match = re.search(r"/n1_(\d+)/?$", urlsplit(href).path)
        if match and match.group(1) in SUPERMARKET_ROOT_CATEGORIES:
            url = urljoin(f"{self._base_url}/", href)
            if _is_catalog_url(url, self._base_url):
                self.urls[match.group(1)] = url


def parse_la_anonima_catalog_html(
    body: str,
    *,
    city: str = DEFAULT_CITY,
    base_url: str = DEFAULT_BASE_URL,
) -> tuple[list[dict], int, int]:
    parser = _LaAnonimaCatalogParser(city=city, base_url=base_url)
    parser.feed(body)
    parser.close()
    return parser.products, parser.cards_seen, parser.invalid_cards


def parse_la_anonima_supermarket_categories(
    body: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> list[str]:
    parser = _LaAnonimaNavigationParser(base_url=base_url)
    parser.feed(body)
    parser.close()
    return [
        parser.urls[category_id]
        for category_id in SUPERMARKET_ROOT_CATEGORIES
        if category_id in parser.urls
    ]


def normalize_la_anonima_product(
    item: dict[str, Any],
    *,
    city: str = DEFAULT_CITY,
    base_url: str = DEFAULT_BASE_URL,
) -> dict | None:
    """Transforms one server-rendered card into the common raw contract."""
    try:
        external_id = str(item["id"]).strip()
        name = str(item["name"]).strip()
        price = _parse_price(item["price"])
        if not external_id or not name or price <= 0:
            return None
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None

    product_link = item.get("link")
    return {
        "ean": external_id,
        "name": name,
        "brand": item.get("brandName") or "Sin marca",
        "price": float(price),
        "external_id": external_id,
        "source": CHAIN_SLUG,
        "identifier_type": "internal",
        "url": urljoin(f"{base_url.rstrip('/')}/", product_link) if product_link else None,
        "image_url": item.get("image") or None,
        "presentation": item.get("unit") or None,
        "city": city,
        "available": bool(item.get("available", True)),
        "location_verified": city.casefold() == DEFAULT_CITY.casefold(),
        "price_basis": "online_supermarket_branch_47",
    }


def _location_cookie_values() -> dict[str, str]:
    return {
        "ciudad": DEFAULT_CITY,
        "ciudad_id": "449",
        "codigoPostal": "9000",
        "descripcionLocalidadCabezal": DEFAULT_CITY,
        "Id-Sucursal-Electro": "190",
        "Id-Sucursal-Super": SUPERMARKET_BRANCH_ID,
        "idZonaPrecio": "8",
        "operadorLogistico": "AND",
        "provincia": "Chubut",
        "provincia_id": "6",
        "seleccionocp": "1",
        "tipoEnvioUnificado": "3",
    }


def _parse_price(value: Any) -> Decimal:
    raw = str(value).replace("$", "").replace(" ", "").strip()
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    return Decimal(raw)


def _contains_verified_branch(response: Any) -> bool:
    if not isinstance(response, dict):
        return False
    electro = response.get("electro")
    supermarket = response.get("super")
    if not isinstance(electro, dict) or not isinstance(supermarket, dict):
        return False
    if str(electro.get("codigoPostal")) != "9000":
        return False
    if str(electro.get("descripcionLocalidadCabezal", "")).casefold() != DEFAULT_CITY.casefold():
        return False
    branches = supermarket.get("sucursales")
    if not isinstance(branches, list):
        return False
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        branch_id = str(branch.get("idSucursalSuper") or branch.get("idSucursal") or "")
        address = re.sub(r"<[^>]+>", "", str(branch.get("direccion") or ""))
        if branch_id == SUPERMARKET_BRANCH_ID and SUPERMARKET_BRANCH_ADDRESS.casefold() in address.casefold():
            return True
    return False


def _is_catalog_url(url: str, base_url: str) -> bool:
    target = urlsplit(url)
    base = urlsplit(base_url)
    return (
        target.scheme == base.scheme == "https"
        and target.netloc == base.netloc
        and not target.query
        and not target.fragment
    )
