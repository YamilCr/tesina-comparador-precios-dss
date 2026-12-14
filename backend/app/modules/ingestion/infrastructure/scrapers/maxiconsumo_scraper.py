"""Maxiconsumo server-rendered catalog adapter for the Comodoro pilot."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import aiohttp

from app.modules.ingestion.domain.ports import ScraperPort

from .http_metrics import make_trace
from .metadata_cache import cached_metadata

from .query_relevance import clean_queries, select_products
from .search_support import html_search_status, next_search_page


CHAIN_SLUG = "maxiconsumo"
DEFAULT_CITY = "Comodoro Rivadavia"
DEFAULT_BASE_URL = "https://www.maxiconsumo.com/sucursal_comodoro_rivadavia"
DEFAULT_RESULT_LIMIT = 10
PRICE_BASIS = "unit_price_closed_case"
logger = logging.getLogger(__name__)


class MaxiconsumoScraper(ScraperPort):
    """Extracts Maxiconsumo products from its server-rendered Magento search page."""

    def __init__(
        self,
        queries: list[str],
        *,
        city: str = DEFAULT_CITY,
        base_url: str = DEFAULT_BASE_URL,
        result_limit: int = DEFAULT_RESULT_LIMIT,
        timeout_seconds: int = 20,
        max_retries: int = 3,
        allow_empty_queries: bool = False,
    ) -> None:
        cleaned_queries = [query for query in clean_queries(queries) if len(query) >= 3]
        if not cleaned_queries and not allow_empty_queries:
            raise ValueError("At least one product query with three characters is required.")
        if city.strip().casefold() != DEFAULT_CITY.casefold():
            raise ValueError("Maxiconsumo pilot only supports Comodoro Rivadavia.")
        if result_limit < 1 or result_limit > 20:
            raise ValueError("Result limit must be between 1 and 20.")
        if timeout_seconds < 1:
            raise ValueError("Timeout must be at least one second.")
        if max_retries < 1:
            raise ValueError("Max retries must be at least 1.")

        self._queries = cleaned_queries
        self.metrics: dict = {}
        self._city = DEFAULT_CITY
        self._base_url = base_url.rstrip("/")
        self._result_limit = result_limit
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self.catalog_complete = False
        self.catalog_stop_reason: str | None = None

    async def scrape(self) -> list[dict]:
        """Fetches bounded concurrent searches and deduplicates products by SKU."""
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        connector = aiohttp.TCPConnector(limit=3)
        headers = {
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "es-AR,es;q=0.9",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"
            ),
        }
        async with aiohttp.ClientSession(
            trace_configs=[make_trace(self.metrics)],
            connector=connector,
            timeout=timeout,
            headers=headers,
        ) as session:
            outcomes = await self._search_queries_concurrently(session)

        unique_products = {product["external_id"]: product for product in outcomes}
        return list(unique_products.values())

    async def scan_catalog(
        self, *, page_size: int, max_pages: int, max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Follows branch category pages and their real Magento next links."""
        self.catalog_complete = False
        self.catalog_stop_reason = None
        headers = {
            "Accept": "text/html,application/xhtml+xml", "Accept-Language": "es-AR,es;q=0.9",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        }
        seen_codes: set[str] = set()
        visited_urls: set[str] = set()
        pages = 0
        unparsed = False
        async with aiohttp.ClientSession(trace_configs=[make_trace(self.metrics)], timeout=aiohttp.ClientTimeout(total=self._timeout_seconds), headers=headers) as session:
            async def navigation():
                home = await self._get_html_with_retry(
                    session, f"{self._base_url}/", params={}, context="Maxiconsumo category navigation",
                )
                categories = parse_maxiconsumo_category_links(home, base_url=self._base_url)
                if not categories:
                    raise RuntimeError("Maxiconsumo category navigation has no branch categories.")
                return categories

            categories = await cached_metadata(("navigation", self._base_url, self._city), navigation)
            for category_url in categories:
                next_url: str | None = category_url
                while next_url is not None:
                    if pages >= max_pages:
                        self.catalog_stop_reason = "max_pages reached"
                        return
                    if len(seen_codes) >= max_products_per_run:
                        self.catalog_stop_reason = "max_products_per_run reached"
                        return
                    if next_url in visited_urls or not _is_branch_catalog_url(next_url, self._base_url):
                        self.catalog_stop_reason = "Invalid or repeated Maxiconsumo pagination link."
                        return
                    visited_urls.add(next_url)
                    body = await self._get_html_with_retry(
                        session, next_url, params={}, context=f"Maxiconsumo catalog {next_url}",
                    )
                    pages += 1
                    products, next_page, cards_seen = parse_maxiconsumo_catalog_page(
                        body, base_url=self._base_url, city=self._city,
                    )
                    if cards_seen == 0 or len(products) != cards_seen or any(product["price"] is None for product in products):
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
                    next_url = next_page
        self.catalog_complete = not unparsed
        if unparsed:
            self.catalog_stop_reason = "Some Maxiconsumo category cards were empty or could not be parsed."

    async def _search_queries_concurrently(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict]:
        semaphore = asyncio.Semaphore(3)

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
                logger.warning("Maxiconsumo query %r failed: %s", query, outcome)
                errors.append(outcome)
                continue
            products.extend(outcome)
        if errors and len(errors) == len(outcomes):
            raise RuntimeError(f"All Maxiconsumo queries failed: {errors[0]}") from errors[0]
        return products

    async def search_product(self, session: aiohttp.ClientSession, query: str) -> list[dict]:
        """Bound pagination and one broad-query fallback without relaxing the original filter."""
        candidates = []
        variants = [query]
        first_word = query.split()[0]
        if len(query.split()) > 1 and len(first_word) >= 4:
            variants.append(first_word)
        for variant in variants:
            url = f"{self._base_url}/catalogsearch/result/?{urlencode({'q': variant})}"
            visited = set()
            for page_number in range(2):
                if url in visited:
                    break
                visited.add(url)
                body = await self._get_html_with_retry(
                    session, url, params={}, context=f"Maxiconsumo query={variant!r}",
                )
                products = parse_maxiconsumo_search_html(body, city=self._city, base_url=self._base_url)
                status = html_search_status(body, len(products))
                if status in {"blocked", "unrecognized"}:
                    raise RuntimeError(f"Maxiconsumo search content is {status}; not a confirmed empty result.")
                candidates.extend(products)
                selected = select_products(candidates, query, self._result_limit)
                if len(selected) >= self._result_limit or page_number == 1:
                    break
                next_url = next_search_page(body, url)
                if next_url is None:
                    break
                url = next_url
            if selected:
                break
        return selected

    async def _get_html_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        params: dict[str, str],
        context: str,
    ) -> str:
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                async with session.get(url, params=params) as response:
                    if response.status == 429 or response.status >= 500:
                        raise aiohttp.ClientResponseError(
                            response.request_info,
                            response.history,
                            status=response.status,
                            message=f"Retryable HTTP status for {context}",
                            headers=response.headers,
                        )
                    if response.status >= 400:
                        response_text = (await response.text(errors="replace")).strip()
                        raise RuntimeError(
                            f"Maxiconsumo rejected request with HTTP {response.status}: "
                            f"{response_text[:300]}"
                        )
                    return await response.text(errors="replace")
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)

        raise RuntimeError(
            f"Maxiconsumo request failed after {self._max_retries} attempts: {context}"
        ) from last_error


def parse_maxiconsumo_search_html(
    body: str,
    *,
    city: str = DEFAULT_CITY,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict]:
    """Parses Magento product cards without requiring browser execution."""
    parser = _MaxiconsumoProductParser(city=city, base_url=base_url)
    parser.feed(body)
    parser.close()
    return parser.products


def _is_branch_catalog_url(url: str, base_url: str) -> bool:
    target = urlsplit(url)
    base = urlsplit(base_url)
    query = parse_qs(target.query)
    return (
        target.scheme == base.scheme == "https"
        and target.netloc == base.netloc
        and target.path.startswith(base.path.rstrip("/") + "/")
        and target.path.endswith(".html")
        and not target.fragment
        and (not query or (set(query) == {"p"} and len(query["p"]) == 1 and query["p"][0].isdigit()))
    )


class _MaxiconsumoNavigationParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._li_stack: list[tuple[bool, bool]] = []
        self.categories: list[str] = []
        self.next_url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "li":
            self._li_stack.append(("category-item" in classes, "pages-item-next" in classes))
        elif tag == "a" and self._li_stack:
            href = attributes.get("href")
            if not href:
                return
            if self._li_stack[-1][0]:
                self.categories.append(href)
            elif self._li_stack[-1][1] and "next" in classes:
                self.next_url = href

    def handle_endtag(self, tag: str) -> None:
        if tag == "li" and self._li_stack:
            self._li_stack.pop()


def parse_maxiconsumo_category_links(body: str, *, base_url: str) -> list[str]:
    parser = _MaxiconsumoNavigationParser()
    parser.feed(body)
    parser.close()
    return list(dict.fromkeys(
        url for href in parser.categories
        if _is_branch_catalog_url((url := urljoin(f"{base_url}/", href)), base_url)
        and not urlsplit(url).query
    ))


def parse_maxiconsumo_catalog_page(
    body: str, *, base_url: str, city: str,
) -> tuple[list[dict], str | None, int]:
    products = _MaxiconsumoProductParser(city=city, base_url=base_url, catalog_mode=True)
    products.feed(body)
    products.close()
    navigation = _MaxiconsumoNavigationParser()
    navigation.feed(body)
    navigation.close()
    next_url = urljoin(f"{base_url}/", navigation.next_url) if navigation.next_url else None
    return products.products, next_url, products.cards_seen


class _MaxiconsumoProductParser(HTMLParser):
    def __init__(self, *, city: str, base_url: str, catalog_mode: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._city = city
        self._base_url = base_url
        self._li_depth = 0
        self._card: dict[str, Any] | None = None
        self._capture: str | None = None
        self._capture_depth = 0
        self._capture_parts: list[str] = []
        self._last_price_label = ""
        self._catalog_mode = catalog_mode
        self.cards_seen = 0
        self.products: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if tag == "li" and {"item", "product", "product-item"}.issubset(classes):
            if self._card is None:
                self._card = {"prices": [], "text": []}
                self._li_depth = 1
                self.cards_seen += 1
                return

        if self._card is None:
            return
        if tag == "li":
            self._li_depth += 1
        if self._capture is not None:
            self._capture_depth += 1

        if "product-item-info" in classes:
            info_id = attributes.get("id") or ""
            self._card["product_id"] = info_id.removeprefix("product-item-info_") or None
        elif tag == "a" and "product-item-link" in classes:
            self._card["url"] = attributes.get("href")
            self._start_capture("name")
        elif tag == "img" and "product-image-photo" in classes:
            self._card["image_url"] = attributes.get("src") or attributes.get("data-src")
            self._card["image_alt"] = attributes.get("alt")
        elif tag == "span" and "product-sku" in classes:
            self._start_capture("sku")
        elif tag == "span" and "price-label" in classes:
            self._start_capture("price_label")
        elif tag == "span" and {"price-wrapper", "price-including-tax"}.issubset(classes):
            amount = attributes.get("data-price-amount")
            if amount:
                self._card["prices"].append((self._last_price_label, amount))

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        if self._capture is not None:
            self._capture_depth -= 1
            if self._capture_depth == 0:
                self._finish_capture()
        if tag == "li":
            self._li_depth -= 1
            if self._li_depth == 0:
                product = self._normalize_card(self._card)
                if product is not None:
                    self.products.append(product)
                self._card = None
                self._last_price_label = ""

    def handle_data(self, data: str) -> None:
        if self._card is not None:
            self._card["text"].append(data)
        if self._capture is not None:
            self._capture_parts.append(data)

    def _start_capture(self, field: str) -> None:
        self._capture = field
        self._capture_depth = 1
        self._capture_parts = []

    def _finish_capture(self) -> None:
        value = " ".join("".join(self._capture_parts).split())
        if self._capture == "price_label":
            self._last_price_label = value
        elif self._card is not None:
            self._card[self._capture] = value
        self._capture = None
        self._capture_parts = []

    def _normalize_card(self, card: dict[str, Any]) -> dict | None:
        sku_match = re.search(r"(?:SKU\s*)?([\w.-]+)$", str(card.get("sku") or ""), re.I)
        external_id = sku_match.group(1) if sku_match else card.get("product_id")
        name = str(card.get("name") or card.get("image_alt") or "").strip()
        price = _select_wholesale_unit_price(card.get("prices") or [])
        if not external_id or not name or ((price is None or price <= 0) and not self._catalog_mode):
            return None

        product_url = card.get("url")
        image_url = card.get("image_url")
        product = {
            "ean": str(external_id),
            "name": html.unescape(name),
            "brand": None,
            "price": float(price) if price is not None and price > 0 else None,
            "external_id": str(external_id),
            "source": CHAIN_SLUG,
            "identifier_type": "internal",
            "url": urljoin(f"{self._base_url}/", product_url) if product_url else None,
            "image_url": urljoin(f"{self._base_url}/", image_url) if image_url else None,
            "presentation": None,
            "city": self._city,
            "location_verified": self._city.casefold() == DEFAULT_CITY.casefold(),
            "price_basis": PRICE_BASIS,
        }
        if self._catalog_mode:
            text = " ".join(card.get("text") or []).casefold()
            product["available"] = "sin stock" not in text and price is not None and price > 0
        return product


def _select_wholesale_unit_price(prices: list[tuple[str, str]]) -> Decimal | None:
    preferred = [
        amount
        for label, amount in prices
        if "bulto cerrado" in label.casefold()
    ]
    for amount in (*preferred, *(amount for _, amount in prices)):
        parsed = _parse_price(amount)
        if parsed is not None and parsed > 0:
            return parsed
    return None


def _parse_price(value: str) -> Decimal | None:
    cleaned = re.sub(r"[^0-9.,]", "", html.unescape(value))
    if not cleaned:
        return None
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None
