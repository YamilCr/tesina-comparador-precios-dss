"""Chango Mas public VTEX catalog adapter for the Comodoro pilot."""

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
    get_changomas_location_target,
    resolve_vtex_region_context,
)


CHAIN_SLUG = "changomas"
DEFAULT_CITY = "Comodoro Rivadavia"
DEFAULT_BASE_URL = "https://www.masonline.com.ar"
DEFAULT_RESULT_LIMIT = 10
logger = logging.getLogger(__name__)


class ChangoMasScraper(ScraperPort):
    """Extracts available Mas Online offers for a confirmed delivery region."""

    def __init__(
        self,
        queries: list[str],
        *,
        city: str = DEFAULT_CITY,
        base_url: str = DEFAULT_BASE_URL,
        result_limit: int = DEFAULT_RESULT_LIMIT,
        timeout_seconds: int = 15,
        max_retries: int = 3,
        allow_unverified_location_fallback: bool = False,
        allow_empty_queries: bool = False,
    ) -> None:
        cleaned_queries = [query for query in clean_queries(queries) if len(query) >= 3]
        if not cleaned_queries and not allow_empty_queries:
            raise ValueError("At least one product query with three characters is required.")
        if city.strip().casefold() != DEFAULT_CITY.casefold():
            raise ValueError("Chango Mas pilot only supports Comodoro Rivadavia.")
        if result_limit < 1 or result_limit > 50:
            raise ValueError("Result limit must be between 1 and 50.")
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
        self._allow_unverified_location_fallback = allow_unverified_location_fallback
        self.catalog_complete = False
        self.catalog_stop_reason: str | None = None

    async def scrape(self) -> list[dict]:
        """Runs bounded searches in one location-aware HTTP session."""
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
            products = await self._search_queries_concurrently(session, context=context)

        unique_products = {product["external_id"]: product for product in products}
        return list(unique_products.values())

    async def scan_catalog(
        self, *, page_size: int, max_pages: int, max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Streams Mas Online's public leaf-category pages for a confirmed region."""
        self.catalog_complete = False
        self.catalog_stop_reason = None
        headers = {"Accept": "application/json", "User-Agent": "dss-price-comparator-pilot/0.1 (+educational-demo)"}
        seen: set[str] = set()
        pages = 0
        unparsed = False
        async with aiohttp.ClientSession(trace_configs=[make_trace(self.metrics)], timeout=aiohttp.ClientTimeout(total=self._timeout_seconds), headers=headers) as session:
            context = await resolve_vtex_region_context(
                session, base_url=self._base_url,
                target=get_changomas_location_target(self._city), source_name="Chango Mas",
            )
            tree = await cached_metadata(
                ("category-tree", self._base_url),
                lambda: self._get_json_with_retry(
                    session, f"{self._base_url}/api/catalog_system/pub/category/tree/10",
                    context="Chango Mas category tree",
                ), ttl=900,
            )
            paths = leaf_category_paths(tree, consumption_only=True)
            if not paths:
                raise RuntimeError("Chango Mas category tree has no leaf categories.")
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
                        context=f"Chango Mas category {'/'.join(path)} offset={offset}",
                    )
                    pages += 1
                    if not isinstance(data, list):
                        raise RuntimeError("Chango Mas returned an invalid catalog page.")
                    batch: list[dict] = []
                    for item in data:
                        sku_items = item.get("items") if isinstance(item, dict) else None
                        if not isinstance(sku_items, list) or not sku_items:
                            unparsed = True
                            continue
                        for sku_index in range(len(sku_items)):
                            product = normalize_changomas_catalog_product(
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
        products: list[dict] = []
        errors: list[Exception] = []
        for query, outcome in zip(self._queries, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning("Chango Mas query %r failed: %s", query, outcome)
                errors.append(outcome)
                continue
            products.extend(outcome)
        if errors and len(errors) == len(outcomes):
            raise RuntimeError(f"All Chango Mas queries failed: {errors[0]}") from errors[0]
        return products

    async def search_product(
        self, session: aiohttp.ClientSession, query: str,
        *, context: VtexRegionContext | None = None,
    ) -> list[dict]:
        """Retrieve bounded candidates, filter relevance, then apply the result limit."""
        return await search_vtex(
            session=session, fetch=self._get_json_with_retry, base_url=self._base_url,
            query=query, limit=self._result_limit,
            channel=context.sales_channel if context is not None else None,
            normalize=lambda item: normalize_changomas_product(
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
                target=get_changomas_location_target(self._city),
                source_name="Chango Mas",
            )
        except (LookupError, VtexRegionContextError, aiohttp.ClientError) as error:
            if not self._allow_unverified_location_fallback:
                raise RuntimeError("Chango Mas location context could not be confirmed.") from error
            logger.warning("Chango Mas is using an unverified catalog location: %s", error)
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
                            f"Chango Mas rejected request with HTTP {response.status}: "
                            f"{response_text[:300]}"
                        )
                    return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)

        raise RuntimeError(
            f"Chango Mas request failed after {self._max_retries} attempts: {context}"
        ) from last_error


def normalize_changomas_product(
    item: dict[str, Any],
    *,
    city: str = DEFAULT_CITY,
    base_url: str = DEFAULT_BASE_URL,
    location_verified: bool = False,
) -> dict | None:
    """Transforms one available VTEX offer into the shared extraction contract."""
    try:
        product_id = str(item["productId"]).strip()
        product_name = str(item["productName"]).strip()
        product_item, offer = next(
            (product_item, seller["commertialOffer"])
            for product_item in item["items"]
            for seller in product_item.get("sellers", [])
            if Decimal(str(seller.get("commertialOffer", {}).get("Price", 0))) > 0
            and Decimal(
                str(seller.get("commertialOffer", {}).get("AvailableQuantity", 0))
            )
            > 0
        )
        price = Decimal(str(offer["Price"]))
        if not product_id or not product_name or price <= 0:
            return None
    except (InvalidOperation, KeyError, StopIteration, TypeError, ValueError):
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
    product_link = item.get("link")
    if not product_link and item.get("linkText"):
        product_link = f"{item['linkText']}/p"
    ean = product_item.get("ean")

    return {
        "ean": ean or product_id,
        "name": product_name,
        "brand": item.get("brand") or None,
        "categories": item.get("categories"),
        "price": float(price),
        "external_id": product_id,
        "source": CHAIN_SLUG,
        "identifier_type": "gtin" if ean else "internal",
        "url": urljoin(f"{base_url.rstrip('/')}/", product_link) if product_link else None,
        "image_url": image_url,
        "presentation": None,
        "city": city,
        "location_verified": location_verified,
        "price_basis": "online_delivery_postal_code_9000" if location_verified else "catalog",
    }


def normalize_changomas_catalog_product(
    item: dict[str, Any], *, sku_index: int, city: str, base_url: str,
) -> dict | None:
    """Keeps all catalog SKUs, including explicit no-stock observations."""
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
    product_link = item.get("link")
    if not product_link and item.get("linkText"):
        product_link = f"{item['linkText']}/p"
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
        "url": urljoin(f"{base_url.rstrip('/')}/", product_link) if product_link else None,
        "image_url": image_url,
        "presentation": None,
        "city": city,
        "location_verified": True,
        "price_basis": "online_delivery_postal_code_9000",
        "available": bool(offer.get("IsAvailable", True)) and quantity > 0 and price > 0,
    }
