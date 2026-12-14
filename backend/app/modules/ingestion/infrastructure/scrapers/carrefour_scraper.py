"""Carrefour public VTEX catalog adapter for the scraping pilot."""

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
from .vtex_region import (
    VtexRegionContext,
    VtexRegionContextError,
    get_carrefour_location_target,
    resolve_vtex_region_context,
)

CHAIN_SLUG = "carrefour"
DEFAULT_CITY = "Comodoro Rivadavia"
DEFAULT_BASE_URL = "https://www.carrefour.com.ar"
DEFAULT_RESULT_LIMIT = 10
logger = logging.getLogger(__name__)


class CarrefourScraper(ScraperPort):
    """Extracts public Carrefour catalog search results with available offers only."""

    def __init__(
        self,
        queries: list[str],
        *,
        city: str = DEFAULT_CITY,
        base_url: str = DEFAULT_BASE_URL,
        result_limit: int = DEFAULT_RESULT_LIMIT,
        timeout_seconds: int = 12,
        max_retries: int = 3,
        allow_unverified_location_fallback: bool = True,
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
        self._allow_unverified_location_fallback = allow_unverified_location_fallback
        self.catalog_complete = False
        self.catalog_stop_reason: str | None = None

    async def scrape(self) -> list[dict]:
        """Fetches concurrent query results and deduplicates by Carrefour product id."""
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
            context = await self._prepare_location_context(session)
            results = await self._search_queries_concurrently(session, context=context)

        unique_results = {item["external_id"]: item for item in results}
        return list(unique_results.values())

    async def scan_catalog(
        self, *, page_size: int, max_pages: int, max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Streams all leaf-category pages for a confirmed delivery location."""
        self.catalog_complete = False
        self.catalog_stop_reason = None
        headers = {"Accept": "application/json", "User-Agent": "dss-price-comparator-pilot/0.1 (+educational-demo)"}
        seen: set[str] = set()
        pages = 0
        unparsed = False
        async with aiohttp.ClientSession(trace_configs=[make_trace(self.metrics)], timeout=aiohttp.ClientTimeout(total=self._timeout_seconds), headers=headers) as session:
            context = await resolve_vtex_region_context(
                session, base_url=self._base_url,
                target=get_carrefour_location_target(self._city), source_name="Carrefour",
            )
            tree = await cached_metadata(
                ("category-tree", self._base_url),
                lambda: self._get_json_with_retry(
                    session, f"{self._base_url}/api/catalog_system/pub/category/tree/10",
                    context="Carrefour category tree",
                ), ttl=900,
            )
            paths = leaf_category_paths(tree, consumption_only=True)
            if not paths:
                raise RuntimeError("Carrefour category tree has no leaf categories.")
            for path in paths:
                offset = 0
                while True:
                    if pages >= max_pages:
                        self.catalog_stop_reason = "max_pages reached"
                        return
                    if len(seen) >= max_products_per_run:
                        self.catalog_stop_reason = "max_products_per_run reached"
                        return
                    params = urlencode({
                        "fq": f"C:/{'/'.join(path)}/", "_from": offset,
                        "_to": offset + page_size - 1, "sc": context.sales_channel,
                    })
                    data = await self._get_json_with_retry(
                        session, f"{self._base_url}/api/catalog_system/pub/products/search?{params}",
                        context=f"Carrefour category {'/'.join(path)} offset={offset}",
                    )
                    pages += 1
                    if not isinstance(data, list):
                        raise RuntimeError("Carrefour returned an invalid catalog page.")
                    batch: list[dict] = []
                    for item in data:
                        sku_items = item.get("items") if isinstance(item, dict) else None
                        if not isinstance(sku_items, list) or not sku_items:
                            unparsed = True
                            continue
                        for sku_index in range(len(sku_items)):
                            product = normalize_carrefour_catalog_product(
                                item, sku_index=sku_index, city=self._city, base_url=self._base_url,
                            )
                            if product is None:
                                unparsed = True
                                continue
                            if product["external_id"] in seen:
                                continue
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
        self.catalog_complete = not unparsed
        if unparsed:
            self.catalog_stop_reason = "Some catalog products could not be parsed."

    async def _search_queries_concurrently(
        self,
        session: aiohttp.ClientSession,
        *,
        context: VtexRegionContext | None,
    ) -> list[dict]:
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
                logger.warning("Carrefour query %r failed without aborting the source.", query)
                errors.append(outcome)
                continue
            results.extend(outcome)
        if errors and len(errors) == len(outcomes):
            raise RuntimeError("All Carrefour queries failed.") from errors[0]
        return results

    async def search_product(
        self, session: aiohttp.ClientSession, query: str,
        *, context: VtexRegionContext | None = None,
    ) -> list[dict]:
        """Retrieve bounded candidates, filter relevance, then apply the result limit."""
        return await search_vtex(
            session=session, fetch=self._get_json_with_retry, base_url=self._base_url,
            query=query, limit=self._result_limit,
            channel=context.sales_channel if context is not None else None,
            normalize=lambda item: normalize_carrefour_product(
                item, city=self._city, base_url=self._base_url,
                location_verified=context is not None,
            ),
        )

    async def _prepare_location_context(
        self,
        session: aiohttp.ClientSession,
    ) -> VtexRegionContext | None:
        try:
            return await resolve_vtex_region_context(
                session,
                base_url=self._base_url,
                target=get_carrefour_location_target(self._city),
                source_name="Carrefour",
            )
        except (LookupError, VtexRegionContextError, aiohttp.ClientError) as error:
            if not self._allow_unverified_location_fallback:
                raise RuntimeError("Carrefour location context could not be confirmed.") from error
            logger.warning("Carrefour is using an unverified catalog location: %s", error)
            return None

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
                            f"Carrefour rejected request with HTTP {response.status}: "
                            f"{response_text[:300]}"
                        )
                    return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)

        raise RuntimeError(
            f"Carrefour request failed after {self._max_retries} attempts: {context}"
        ) from last_error


def normalize_carrefour_product(
    item: dict[str, Any],
    *,
    city: str = DEFAULT_CITY,
    base_url: str = DEFAULT_BASE_URL,
    location_verified: bool = False,
) -> dict | None:
    """Transforms a VTEX product with stock into the common raw extraction contract."""
    try:
        product_id = str(item["productId"]).strip()
        product_name = str(item["productName"]).strip()
        sku = item["items"][0]
        offer = next(
            seller["commertialOffer"]
            for seller in sku["sellers"]
            if Decimal(str(seller.get("commertialOffer", {}).get("Price", 0))) > 0
            and Decimal(str(seller.get("commertialOffer", {}).get("AvailableQuantity", 0))) > 0
        )
        price = Decimal(str(offer["Price"]))
        if not product_id or not product_name or price <= 0:
            return None
    except (IndexError, InvalidOperation, KeyError, StopIteration, TypeError, ValueError):
        return None

    images = sku.get("images") or []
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
    ean = sku.get("ean")

    return {
        "ean": ean or product_id,
        "name": product_name,
        "brand": item.get("brand") or None,
        "categories": item.get("categories"),
        "price": float(price),
        "external_id": product_id,
        "source": CHAIN_SLUG,
        "identifier_type": "gtin" if ean else "internal",
        "url": product_url,
        "image_url": image_url,
        "presentation": None,
        "city": city,
        "location_verified": location_verified,
    }


def normalize_carrefour_catalog_product(
    item: dict[str, Any], *, sku_index: int, city: str, base_url: str,
) -> dict | None:
    """Preserves SKU variants and no-stock observations for catalog scans."""
    try:
        product_id = str(item["productId"]).strip()
        sku = item["items"][sku_index]
        name = str(sku.get("name") or item["productName"]).strip()
        sellers = sku["sellers"]
        seller = next((candidate for candidate in sellers if candidate.get("sellerDefault")), sellers[0])
        offer = seller["commertialOffer"]
        price = Decimal(str(offer.get("Price") or 0))
        quantity = Decimal(str(offer.get("AvailableQuantity") or 0))
        if not product_id or not name:
            return None
    except (IndexError, InvalidOperation, KeyError, TypeError, ValueError):
        return None

    images = sku.get("images") or []
    image_url = next(
        (image.get("imageUrl") for image in images
         if isinstance(image, dict) and isinstance(image.get("imageUrl"), str)), None,
    )
    link_text = item.get("linkText")
    ean = sku.get("ean")
    return {
        "ean": ean,
        "name": name,
        "brand": item.get("brand") or None,
        "categories": item.get("categories"),
        "price": float(price) if price > 0 else None,
        "external_id": product_id if sku_index == 0 else f"{product_id}:{sku.get('itemId') or sku_index}",
        "source": CHAIN_SLUG,
        "identifier_type": "gtin" if ean else "internal",
        "url": urljoin(f"{base_url.rstrip('/')}/", f"{link_text}/p") if link_text else None,
        "image_url": image_url,
        "presentation": None,
        "city": city,
        "location_verified": True,
        "price_basis": "online_delivery_postal_code_9000",
        "available": bool(offer.get("IsAvailable", True)) and quantity > 0 and price > 0,
    }
