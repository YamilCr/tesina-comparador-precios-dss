"""Internal Precios Claros fallback for empty live-search results."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from collections.abc import Callable
from typing import Any
from uuid import UUID

import aiohttp

from app.modules.ingestion.domain.ports import ScraperPort

from .query_relevance import matches_query


PRODUCTS_URL = "https://d3e6htiiul5ek9.cloudfront.net/prod/productos"
PRICE_URL = "https://d3e6htiiul5ek9.cloudfront.net/prod/producto"
SUPPORTED_CITIES = frozenset({"Comodoro Rivadavia", "Rada Tilly"})
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreciosClarosBranchTarget:
    official_id: str
    local_branch_name: str


BRANCH_TARGETS: dict[str, dict[str, tuple[PreciosClarosBranchTarget, ...]]] = {
    "Comodoro Rivadavia": {
        "la_anonima": (
            PreciosClarosBranchTarget("2-1-021", "13 de Diciembre"),
            PreciosClarosBranchTarget("2-1-022", "Centro - San Martín"),
            PreciosClarosBranchTarget("2-1-023", "Francisco de Viedma"),
            PreciosClarosBranchTarget("2-1-024", "Alem - BWT"),
            PreciosClarosBranchTarget("2-1-025", "Atahualpa Yupanqui"),
            PreciosClarosBranchTarget("2-1-159", "GOA - Av. Chile"),
            PreciosClarosBranchTarget("2-1-218", "Barrio Italo Dell'Oro"),
        ),
        "coope": (
            PreciosClarosBranchTarget("13-1-138", "Av. Alejandro Maíz"),
            PreciosClarosBranchTarget("13-1-140", "Gregorio Mayo"),
            PreciosClarosBranchTarget("13-1-142", "Martín Fierro"),
            PreciosClarosBranchTarget("13-1-143", "C. Huergo"),
            PreciosClarosBranchTarget("13-1-145", "La Coope - Av. Patricios"),
        ),
    },
    "Rada Tilly": {
        "la_anonima": (
            PreciosClarosBranchTarget("2-1-179", "Francisco Luque"),
        ),
        "coope": (
            PreciosClarosBranchTarget("13-1-144", "Av. Almte. Brown"),
        ),
    },
}


def configured_branch_targets(
    scraper_key: str,
    city: str,
) -> tuple[PreciosClarosBranchTarget, ...]:
    """Returns only explicitly verified official-to-local branch mappings."""
    canonical_city = _canonical_city(city)
    return BRANCH_TARGETS.get(canonical_city, {}).get(scraper_key, ())


class EmptyResultFallbackScraper(ScraperPort):
    """Uses the internal fallback only when the configured primary returns no items."""

    def __init__(
        self,
        primary: ScraperPort | Callable[[], ScraperPort],
        fallback: ScraperPort,
    ) -> None:
        self._primary = primary
        self._fallback = fallback

    async def scrape(self) -> list[dict]:
        try:
            primary = self._primary() if callable(self._primary) else self._primary
            primary_items = await primary.scrape()
        except Exception as error:
            logger.warning("Primary live search failed; trying internal fallback: %s", error)
            primary_items = []
        if primary_items:
            return primary_items
        return await self._fallback.scrape()


class PreciosClarosFallbackScraper(ScraperPort):
    """Queries a bounded set of official branches without becoming a public source."""

    def __init__(
        self,
        queries: list[str],
        *,
        city: str,
        branch_ids: dict[str, UUID],
        result_limit: int = 10,
        timeout_seconds: int = 15,
        max_retries: int = 3,
        known_products: list[dict[str, Any]] | None = None,
    ) -> None:
        cleaned_queries = [query.strip() for query in queries if len(query.strip()) >= 3]
        canonical_city = _canonical_city(city)
        if not cleaned_queries and not known_products:
            raise ValueError("At least one product query with three characters is required.")
        if canonical_city not in SUPPORTED_CITIES:
            raise ValueError("Precios Claros fallback only supports Comodoro Rivadavia and Rada Tilly.")
        if result_limit < 1 or result_limit > 20:
            raise ValueError("Result limit must be between 1 and 20.")

        self._queries = cleaned_queries
        self._city = canonical_city
        self._branch_ids = dict(branch_ids)
        self._result_limit = result_limit
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._known_products = known_products or []

    async def scrape(self) -> list[dict]:
        if not self._branch_ids:
            return []
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "es-419,es;q=0.9",
            "Origin": "https://www.preciosclaros.gob.ar",
            "Referer": "https://www.preciosclaros.gob.ar/",
            "User-Agent": "WebPreciosBot/1.0 (price comparison service)",
        }
        api_key = os.getenv("PRECIOS_CLAROS_API_KEY")
        if api_key:
            headers["x-api-key"] = api_key
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        connector = aiohttp.TCPConnector(limit=5)
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers=headers,
        ) as session:
            semaphore = asyncio.Semaphore(5)

            async def fetch_known(product: dict[str, Any]) -> list[dict]:
                async with semaphore:
                    return await self._fetch_product_prices(session, product, list(self._branch_ids))

            outcomes = await asyncio.gather(
                *(self._search_query(session, query) for query in self._queries),
                *(fetch_known(product) for product in self._known_products),
                return_exceptions=True,
            )
        errors = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        if errors and len(errors) == len(outcomes):
            raise RuntimeError(f"All Precios Claros fallback queries failed: {errors[0]}")
        products = [
            product
            for outcome in outcomes
            if not isinstance(outcome, Exception)
            for product in outcome
        ]
        unique = {
            (product["external_id"], product["target_branch_id"]): product
            for product in products
        }
        return list(unique.values())

    async def _search_query(
        self,
        session: aiohttp.ClientSession,
        query: str,
    ) -> list[dict]:
        official_ids = list(self._branch_ids)
        data = await self._get_json_with_retry(
            session,
            PRODUCTS_URL,
            params={
                "string": query,
                "array_sucursales": ",".join(official_ids),
                "offset": "0",
                "limit": str(min(max(self._result_limit * 10, 30), 100)),
                "sort": "-cant_sucursales_disponible",
            },
            context=f"Precios Claros query={query!r} city={self._city!r}",
        )
        if not isinstance(data, dict):
            return []
        products = data.get("productos")
        if not isinstance(products, list):
            return []
        relevant_products = [
            product
            for product in products
            if matches_query(
                query=query,
                name=str(product.get("nombre") or ""),
                brand=product.get("marca"),
            )
        ][: self._result_limit]

        semaphore = asyncio.Semaphore(5)

        async def fetch(product: dict[str, Any]) -> list[dict]:
            async with semaphore:
                return await self._fetch_product_prices(session, product, official_ids)

        outcomes = await asyncio.gather(
            *(fetch(product) for product in relevant_products),
            return_exceptions=True,
        )
        errors = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        if errors and len(errors) == len(outcomes) and outcomes:
            raise RuntimeError(f"All Precios Claros product details failed: {errors[0]}")
        return [
            item
            for outcome in outcomes
            if not isinstance(outcome, Exception)
            for item in outcome
        ]

    async def _fetch_product_prices(
        self,
        session: aiohttp.ClientSession,
        product: dict[str, Any],
        official_ids: list[str],
    ) -> list[dict]:
        product_id = str(product.get("id") or "").strip()
        if not product_id:
            return []
        data = await self._get_json_with_retry(
            session,
            PRICE_URL,
            params={
                "id_producto": product_id,
                "array_sucursales": ",".join(official_ids),
            },
            context=f"Precios Claros product={product_id!r} city={self._city!r}",
        )
        if not isinstance(data, dict) or not isinstance(data.get("sucursales"), list):
            return []
        return [
            normalized
            for branch_payload in data["sucursales"]
            if (
                normalized := normalize_precios_claros_product(
                    product,
                    branch_payload,
                    city=self._city,
                    branch_ids=self._branch_ids,
                )
            )
        ]

    async def _get_json_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        params: dict[str, str],
        context: str,
    ) -> Any:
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
                        raise RuntimeError(
                            f"Precios Claros rejected request with HTTP {response.status}."
                        )
                    return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)
        raise RuntimeError(
            f"Precios Claros request failed after {self._max_retries} attempts: {context}"
        ) from last_error


def normalize_precios_claros_product(
    product: dict[str, Any],
    branch: dict[str, Any],
    *,
    city: str,
    branch_ids: dict[str, UUID],
) -> dict | None:
    """Normalizes one official branch price with an explicit local branch target."""
    try:
        official_id = _official_branch_id(branch)
        target_branch_id = branch_ids[official_id]
        prices = branch["preciosProducto"]
        amount = Decimal(str(prices.get("precioLista") or prices.get("precio_unitario_con_iva")))
        external_id = str(product["id"]).strip()
        name = str(product["nombre"]).strip()
        if amount <= 0 or not external_id or not name:
            return None
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None

    return {
        "ean": external_id,
        "name": name,
        "brand": product.get("marca") or None,
        "price": float(amount),
        "external_id": external_id,
        "source": "precios_claros_fallback",
        "identifier_type": "gtin",
        "url": None,
        "image_url": None,
        "presentation": product.get("presentacion") or None,
        "city": city,
        "location_verified": True,
        "target_branch_id": str(target_branch_id),
        "fallback_provider": "precios_claros",
        "official_branch_id": official_id,
    }


def _official_branch_id(branch: dict[str, Any]) -> str:
    return "-".join(
        str(branch[key]).strip()
        for key in ("comercioId", "banderaId", "id")
    )


def _canonical_city(city: str) -> str:
    normalized = " ".join(city.strip().casefold().replace("-", " ").split())
    aliases = {
        "comodoro": "Comodoro Rivadavia",
        "comodoro rivadavia": "Comodoro Rivadavia",
        "rada tilly": "Rada Tilly",
    }
    return aliases.get(normalized, city.strip())
