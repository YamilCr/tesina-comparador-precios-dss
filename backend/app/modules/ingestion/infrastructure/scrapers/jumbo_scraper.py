"""Jumbo public catalog adapter used by the single-chain scraping pilot."""

import asyncio
import logging
from decimal import Decimal, InvalidOperation
from typing import Any, AsyncIterator
from urllib.parse import urlencode, urljoin

import aiohttp

from app.modules.ingestion.domain.ports import ScraperPort

from .http_metrics import make_trace
from .query_relevance import clean_queries
from .metadata_cache import cached_metadata, invalidate_metadata
from .search_support import search_vtex
from .vtex_catalog import leaf_category_paths
from .vtex_region import VtexRegionContext, get_jumbo_location_target, resolve_vtex_region_context

CHAIN_SLUG = "jumbo"
DEFAULT_CITY = "Comodoro Rivadavia"
DEFAULT_BASE_URL = "https://www.jumbo.com.ar"
DEFAULT_RESULT_LIMIT = 10
logger = logging.getLogger(__name__)


class JumboScraper(ScraperPort):
    """Extracts a small set of public Jumbo catalog search results."""

    def __init__(
        self,
        queries: list[str],
        *,
        city: str = DEFAULT_CITY,
        base_url: str = DEFAULT_BASE_URL,
        result_limit: int = DEFAULT_RESULT_LIMIT,
        timeout_seconds: int = 12,
        max_retries: int = 3,
        allow_empty_queries: bool = False,
    ) -> None:
        cleaned_queries = clean_queries(queries)
        if not cleaned_queries and not allow_empty_queries:
            raise ValueError("At least one product query is required.")
        if not city.strip():
            raise ValueError("City cannot be empty.")
        if result_limit < 1 or result_limit > 50:
            raise ValueError("Result limit must be between 1 and 50.")
        if max_retries < 1:
            raise ValueError("Max retries must be at least 1.")

        self._queries = cleaned_queries
        self.metrics: dict = {}
        self._city = city.strip()
        self._base_url = base_url.rstrip("/")
        self._result_limit = result_limit
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self.catalog_complete = False
        self.catalog_stop_reason: str | None = None

    async def scrape(self) -> list[dict]:
        """Fetches and validates catalog matches, deduplicated by Jumbo product id."""
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        connector = aiohttp.TCPConnector(limit=3)
        headers = {
            "Accept": "application/json",
            "User-Agent": "dss-price-comparator-pilot/0.1 (+educational-demo)",
        }
        async with aiohttp.ClientSession(
            trace_configs=[make_trace(self.metrics)],
            connector=connector,
            timeout=timeout,
            headers=headers,
        ) as session:
            context = await resolve_vtex_region_context(
                session, base_url=self._base_url,
                target=get_jumbo_location_target(self._city), source_name="Jumbo", use_session_api=True,
            )
            results = await self._search_queries_concurrently(session, context=context)

        unique_results = {item["external_id"]: item for item in results}
        return list(unique_results.values())

    async def scan_catalog(
        self, *, page_size: int, max_pages: int, max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Streams leaf-category search pages; completion is explicit and conservative."""
        self.catalog_complete = False
        self.catalog_stop_reason = None
        headers = {"Accept": "application/json", "User-Agent": "dss-price-comparator-pilot/0.1 (+educational-demo)"}
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        seen: set[str] = set()
        pages = 0
        unparsed_products = False
        async with aiohttp.ClientSession(trace_configs=[make_trace(self.metrics)], timeout=timeout, headers=headers) as session:
            context = await resolve_vtex_region_context(
                session, base_url=self._base_url,
                target=get_jumbo_location_target(self._city), source_name="Jumbo", use_session_api=True,
            )
            tree = await cached_metadata(
                ("category-tree", self._base_url),
                lambda: self._get_json_with_retry(
                    session, f"{self._base_url}/api/catalog_system/pub/category/tree/10",
                    context="Jumbo category tree",
                ), ttl=900,
            )
            paths = leaf_category_paths(tree, consumption_only=True)
            if not paths:
                raise RuntimeError("Jumbo category tree has no leaf categories.")
            for path in paths:
                offset = 0
                while True:
                    if pages >= max_pages:
                        self.catalog_stop_reason = "max_pages reached"
                        return
                    if len(seen) >= max_products_per_run:
                        self.catalog_stop_reason = "max_products_per_run reached"
                        return
                    params = urlencode({"fq": f"C:/{'/'.join(path)}/", "_from": offset, "_to": offset + page_size - 1, "sc": context.sales_channel})
                    data = await self._get_json_with_retry(
                        session, f"{self._base_url}/api/catalog_system/pub/products/search?{params}",
                        context=f"Jumbo category {'/'.join(path)} offset={offset}",
                    )
                    pages += 1
                    if not isinstance(data, list):
                        raise RuntimeError("Jumbo returned an invalid catalog page.")
                    batch: list[dict] = []
                    for item in data:
                        sku_items = item.get("items") if isinstance(item, dict) else None
                        if not isinstance(sku_items, list) or not sku_items:
                            unparsed_products = True
                            continue
                        for sku_index in range(len(sku_items)):
                            product = normalize_jumbo_product(
                                item, city=self._city, base_url=self._base_url,
                                allow_unpriced=True, sku_index=sku_index, location_verified=True,
                            )
                            if product is None:
                                unparsed_products = True
                                continue
                            if product["external_id"] in seen:
                                continue
                            product["price_basis"] = "online_delivery_postal_code_9000"
                            seen.add(product["external_id"])
                            batch.append(product)
                            if len(seen) >= max_products_per_run:
                                break
                        if len(seen) >= max_products_per_run:
                            break
                    if batch:
                        yield batch
                    if len(seen) >= max_products_per_run:
                        self.catalog_stop_reason = "max_products_per_run reached"
                        return
                    if len(data) < page_size:
                        break
                    offset += page_size
        self.catalog_complete = not unparsed_products
        if unparsed_products:
            self.catalog_stop_reason = "Some catalog products could not be parsed."


    async def _search_queries_concurrently(
        self,
        session: aiohttp.ClientSession,
        *, context: VtexRegionContext,
    ) -> list[dict]:
        """Bounds simultaneous requests while preserving partial query results."""
        semaphore = asyncio.Semaphore(3)

        async def search(query: str) -> list[dict]:
            async with semaphore:
                return await self.search_product(session, query, context=context)

        outcomes = await asyncio.gather(
            *(search(query) for query in self._queries),
            return_exceptions=True,
        )
        results: list[dict] = []
        errors: list[Exception] = []
        for query, outcome in zip(self._queries, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning("Jumbo query %r failed without aborting the source.", query)
                errors.append(outcome)
                continue
            results.extend(outcome)
        if errors and len(errors) == len(outcomes):
            raise RuntimeError("All Jumbo queries failed.") from errors[0]
        return results

    async def search_product(
        self, session: aiohttp.ClientSession, query: str,
        *, context: VtexRegionContext | None = None,
    ) -> list[dict]:
        """Retrieve bounded candidates, filter relevance, then apply the result limit."""
        return await search_vtex(
            session=session, fetch=self._get_json_with_retry, base_url=self._base_url,
            query=query, limit=self._result_limit,
            initial_margin=2,
            channel=context.sales_channel if context is not None else None,
            normalize=lambda item: normalize_jumbo_product(
                item, city=self._city, base_url=self._base_url,
                location_verified=context is not None,
            ),
        )

    async def _get_json_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        context: str,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                async with session.get(url) as response:
                    if response.status == 429 or response.status >= 500:
                        raise aiohttp.ClientResponseError(
                            response.request_info,
                            response.history,
                            status=response.status,
                            message=f"Retryable HTTP status for {context}",
                            headers=response.headers,
                        )
                    if response.status >= 400:
                        invalidate_metadata(("vtex-region", self._base_url))
                        response_text = (await response.text()).strip().replace("\n", " ")
                        raise RuntimeError(
                            f"Jumbo rejected request with HTTP {response.status}: {response_text[:300]}"
                        )
                    return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)

        raise RuntimeError(f"Jumbo request failed after {self._max_retries} attempts: {context}") from last_error


def normalize_jumbo_product(
    item: dict[str, Any],
    *,
    city: str = DEFAULT_CITY,
    base_url: str = DEFAULT_BASE_URL,
    allow_unpriced: bool = False,
    sku_index: int = 0,
    location_verified: bool = False,
) -> dict | None:
    """Transforms Jumbo's catalog payload into the pilot's raw extraction contract."""
    try:
        product_id = str(item["productId"]).strip()
        product_item = item["items"][sku_index]
        product_name = str(product_item.get("name") or item["productName"]).strip()
        sellers = product_item["sellers"]
        seller = next((entry for entry in sellers if entry.get("sellerDefault")), sellers[0])
        offer = seller["commertialOffer"]
        price = Decimal(str(offer.get("Price") or 0))
        quantity = offer.get("AvailableQuantity")
        available = (price.is_finite() and price > 0
                     and bool(offer.get("IsAvailable", True))
                     and (quantity is None or Decimal(str(quantity)) > 0))
        if (not product_id or not product_name or not price.is_finite()
                or (not available and not allow_unpriced)):
            return None
    except (IndexError, InvalidOperation, KeyError, TypeError, ValueError):
        return None

    images = product_item.get("images") or []
    image_url = next(
        (
            image.get("imageUrl")
            for image in images
            if isinstance(image, dict) and isinstance(image.get("imageUrl"), str)
        ),
        None,
    )
    link_text = item.get("linkText")
    product_url = urljoin(f"{base_url.rstrip('/')}/", f"{link_text}/p") if link_text else None

    result = {
        "ean": product_item.get("ean"),
        "name": product_name,
        "brand": item.get("brand") or None,
        "categories": item.get("categories"),
        "price": float(price) if price > 0 else None,
        "external_id": product_id if sku_index == 0 else f"{product_id}:{product_item.get('itemId') or sku_index}",
        "source": CHAIN_SLUG,
        "identifier_type": "gtin",
        "url": product_url,
        "image_url": image_url,
        "presentation": None,
        "city": city,
        "location_verified": location_verified,
    }
    if location_verified:
        result["price_basis"] = "online_delivery_postal_code_9000"
    if allow_unpriced:
        result["available"] = available
    return result
