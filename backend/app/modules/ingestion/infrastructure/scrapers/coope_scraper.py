"""La Coope en Casa public catalog adapter for the scraping pilot."""

import asyncio
import json
import logging
from decimal import Decimal, InvalidOperation
from typing import Any, AsyncIterator

import aiohttp

from app.modules.ingestion.domain.ports import ScraperPort

from .http_metrics import make_trace

from .metadata_cache import cached_metadata
from .query_relevance import clean_queries, select_products
from .search_support import candidate_windows

CHAIN_SLUG = "lacoopeencasa"
DEFAULT_CITY = "Comodoro Rivadavia"
DEFAULT_BASE_URL = "https://api.lacoopeencasa.coop"
SITE_URL = "https://www.lacoopeencasa.coop"
DEFAULT_RESULT_LIMIT = 15
COOPE_LOCAL_ID = "140"
COOPE_LOCALITY_ID = "594"
COOPE_BRANCH_ADDRESS = "Gregorio Mayo 638"
COOPE_SOURCE_PAGE_CAPACITY = 64
logger = logging.getLogger(__name__)


def _location_cookie() -> str:
    """Builds the public storefront cookie for the only online pickup branch in Comodoro."""
    value = {
        "version": "v2.2.87",
        "environment": "production",
        "id_local": COOPE_LOCAL_ID,
        "telefono_local": "0800-333-3443",
        "telefono": "0291-4566066",
        "id_provincia": "5",
        "provincia": "chubut",
        "id_localidad": COOPE_LOCALITY_ID,
        "localidad": "comodoro+rivadavia",
        "local_coordenadas": {"latitud": -45.8391419, "longitud": -67.4829929},
        "id_localidad_cliente": COOPE_LOCALITY_ID,
        "localidad_cliente_desc": "comodoro+rivadavia",
        "id_punto_retiro": 140,
        "punto_retiro_desc": "comodoro+rivadavia+-+km3",
        "punto_retiro_dir": "gregorio+mayo+638",
        "punto_retiro_loc": "comodoro+rivadavia",
        "local": "comodoro+rivadavia+-+km3",
        "direccion": "gregorio+mayo+638",
        "local_url": "",
        "modo_entrega": "2",
        "ambas_entregas": True,
        "forma_entrega_seleccionada": True,
        "forma_entrega_resumen": "retiro+en+gregorio+mayo+638+(comodoro+rivadavia)",
        "forma_entrega": {
            "id_forma_entrega": "2",
            "forma_entrega_desc": "retiro+en+sucursal",
            "forma_entrega_desc_min": "retiro",
        },
        "horario_local": "Lunes+a+Sabados+de+9:00+a+21:00",
        "email_local": "soporte@lacoopeencasa.coop",
        "local_default": False,
    }
    return json.dumps(value, ensure_ascii=True, separators=("*", ":"))


class CoopeScraper(ScraperPort):
    """Extracts a small set of public La Coope en Casa search results."""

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
        if city.strip().casefold() != DEFAULT_CITY.casefold():
            raise ValueError("La Coope pilot only supports Comodoro Rivadavia.")
        if result_limit < 1 or result_limit > 50:
            raise ValueError("Result limit must be between 1 and 50.")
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

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": SITE_URL,
            "Referer": f"{SITE_URL}/",
            "User-Agent": "dss-price-comparator-pilot/0.1 (+educational-demo)",
            "Cookie": f"_lcec_linf={_location_cookie()}",
        }

    async def scrape(self) -> list[dict]:
        """Fetches search results sequentially and deduplicates internal article codes."""
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        connector = aiohttp.TCPConnector(limit=3)
        async with aiohttp.ClientSession(
            trace_configs=[make_trace(self.metrics)],
            connector=connector,
            timeout=timeout,
            headers=self._headers(),
        ) as session:
            results = await self._search_queries_concurrently(session)

        unique_results = {item["external_id"]: item for item in results}
        return list(unique_results.values())

    async def scan_catalog(
        self,
        *,
        page_size: int,
        max_pages: int,
        max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Streams all top-level categories for La Coope's verified KM3 storefront."""
        self.catalog_complete = False
        self.catalog_stop_reason = None
        seen_codes: set[str] = set()
        requests_made = 0
        unparsed = False
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        async with aiohttp.ClientSession(trace_configs=[make_trace(self.metrics)], timeout=timeout, headers=self._headers()) as session:
            await self._verify_catalog_location(session)
            category_response = await self._get_json_with_retry(
                session,
                f"{self._base_url}/api/categorias/arbol",
                params={},
                context="La Coope category tree",
            )
            categories = _top_level_categories(category_response)
            if not categories:
                raise RuntimeError("La Coope category tree has no top-level categories.")

            for category_id in categories:
                category_items_seen = 0
                source_page = 0
                loaded_on_source_page = 0
                category_codes: set[str] = set()
                expected_total: int | None = None
                while expected_total is None or category_items_seen < expected_total:
                    if requests_made >= max_pages:
                        self.catalog_stop_reason = "max_pages reached"
                        return
                    if len(seen_codes) >= max_products_per_run:
                        self.catalog_stop_reason = "max_products_per_run reached"
                        return

                    response = await self._post_json_with_retry(
                        session,
                        f"{self._base_url}/api/articulos/pagina",
                        payload=_catalog_payload(
                            category_id=category_id,
                            source_page=source_page,
                            loaded_on_source_page=loaded_on_source_page,
                        ),
                        context=f"La Coope category={category_id} page={source_page}",
                    )
                    requests_made += 1
                    parsed = _catalog_page(response, city=self._city)
                    if parsed is None:
                        self.catalog_stop_reason = "La Coope returned an invalid catalog page."
                        return
                    products, raw_count, expected_total = parsed
                    if raw_count == 0:
                        if category_items_seen < expected_total:
                            self.catalog_stop_reason = (
                                "La Coope catalog ended before the advertised category total."
                            )
                            return
                        break

                    raw_codes = {product["external_id"] for product in products}
                    if raw_codes and raw_codes.issubset(category_codes):
                        self.catalog_stop_reason = "La Coope repeated a catalog page before completion."
                        return
                    category_codes.update(raw_codes)
                    if len(products) != raw_count:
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

                    category_items_seen += raw_count
                    loaded_on_source_page += raw_count
                    if loaded_on_source_page >= COOPE_SOURCE_PAGE_CAPACITY:
                        source_page += 1
                        loaded_on_source_page = 0

        self.catalog_complete = not unparsed
        if unparsed:
            self.catalog_stop_reason = "Some La Coope catalog articles could not be parsed."

    async def _verify_catalog_location(self, session: aiohttp.ClientSession) -> None:
        await cached_metadata(
            ("verified-location", self._base_url, self._city),
            lambda: self._verify_catalog_location_uncached(session),
        )

    async def _verify_catalog_location_uncached(self, session: aiohttp.ClientSession) -> None:
        response = await self._get_json_with_retry(
            session,
            f"{self._base_url}/api/localidades/locales_retiro",
            params={"id_localidad": COOPE_LOCALITY_ID},
            context="La Coope Comodoro pickup branches",
        )
        if not _contains_verified_branch(response):
            raise RuntimeError(
                "La Coope KM3 pickup branch could not be verified for Comodoro Rivadavia."
            )

    async def _search_queries_concurrently(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict]:
        """Bounds simultaneous requests while preserving partial query results."""
        semaphore = asyncio.Semaphore(3)

        async def search(query: str) -> list[dict]:
            async with semaphore:
                return await self.search_product(session, query)

        outcomes = await asyncio.gather(
            *(search(query) for query in self._queries),
            return_exceptions=True,
        )
        results: list[dict] = []
        errors: list[Exception] = []
        for query, outcome in zip(self._queries, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning("La Coope query %r failed without aborting the source.", query)
                errors.append(outcome)
                continue
            results.extend(outcome)
        if errors and len(errors) == len(outcomes):
            raise RuntimeError("All La Coope queries failed.") from errors[0]
        return results

    async def search_product(self, session: aiohttp.ClientSession, query: str) -> list[dict]:
        """Fetch at most two windows, applying relevance before the output limit."""
        candidates, seen = [], set()
        offset = 0
        for size in candidate_windows(self._result_limit, query=query):
            data = await self._get_json_with_retry(
                session, f"{self._base_url}/api/buscar/articulos",
                params={"q": query, "offset": str(offset), "pedido": str(size)},
                context=f"La Coope query={query!r} offset={offset}",
            )
            if not isinstance(data, dict) or data.get("estado") != 1 or not isinstance(data.get("datos"), list):
                raise RuntimeError("La Coope returned an invalid search response.")
            items = data["datos"]
            for item in items:
                product = normalize_coope_product(item, city=self._city)
                if product is not None and product["external_id"] not in seen:
                    seen.add(product["external_id"])
                    candidates.append(product)
            selected = select_products(candidates, query, self._result_limit)
            if len(selected) >= self._result_limit or len(items) < size:
                break
            offset += len(items)
        return selected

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
                        response_text = (await response.text()).strip().replace("\n", " ")
                        raise RuntimeError(
                            f"La Coope rejected request with HTTP {response.status}: {response_text[:300]}"
                        )
                    return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)

        raise RuntimeError(
            f"La Coope request failed after {self._max_retries} attempts: {context}"
        ) from last_error

    async def _post_json_with_retry(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        payload: dict[str, Any],
        context: str,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                async with session.post(url, json=payload) as response:
                    if response.status == 429 or response.status >= 500:
                        raise aiohttp.ClientResponseError(
                            response.request_info,
                            response.history,
                            status=response.status,
                            message=f"Retryable HTTP status for {context}",
                            headers=response.headers,
                        )
                    if response.status >= 400:
                        response_text = (await response.text()).strip().replace("\n", " ")
                        raise RuntimeError(
                            f"La Coope rejected request with HTTP {response.status}: "
                            f"{response_text[:300]}"
                        )
                    return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt == self._max_retries:
                    break
                await asyncio.sleep(0.5 * attempt)
        raise RuntimeError(
            f"La Coope request failed after {self._max_retries} attempts: {context}"
        ) from last_error


def _top_level_categories(response: Any) -> list[str]:
    if not isinstance(response, dict) or response.get("estado") != 1:
        return []
    data = response.get("datos")
    if not isinstance(data, list):
        return []
    return list(
        dict.fromkeys(
            str(item["id_categoria"])
            for item in data
            if isinstance(item, dict) and item.get("id_categoria") is not None
        )
    )


def _contains_verified_branch(response: Any) -> bool:
    if not isinstance(response, dict) or response.get("estado") != 1:
        return False
    data = response.get("datos")
    if not isinstance(data, list):
        return False
    for item in data:
        if not isinstance(item, dict):
            continue
        local_id = str(item.get("id_local") or item.get("id") or "")
        address = str(item.get("direccion") or item.get("domicilio") or "")
        if local_id == COOPE_LOCAL_ID and COOPE_BRANCH_ADDRESS.casefold() in address.casefold():
            return True
    return False


def _catalog_payload(
    *, category_id: str, source_page: int, loaded_on_source_page: int,
) -> dict[str, Any]:
    return {
        "id_busqueda": category_id,
        "pagina": source_page,
        "filtros": {
            "preciomenor": -1,
            "preciomayor": -1,
            "marca": [],
            "categoria": [],
            "tipo_seleccion": "categoria",
            "filtros_gramaje": [],
            "filtros_descuento": [],
            "cant_articulos": loaded_on_source_page,
            "ofertas": False,
            "modificado": False,
            "primer_filtro": "",
        },
    }


def _catalog_page(
    response: Any, *, city: str,
) -> tuple[list[dict], int, int] | None:
    if not isinstance(response, dict) or response.get("estado") != 1:
        return None
    data = response.get("datos")
    if not isinstance(data, dict):
        return None
    items = data.get("articulos")
    if not isinstance(items, list):
        return None
    try:
        total = int(data["cantidad_articulos"])
    except (KeyError, TypeError, ValueError):
        return None
    products = [
        product
        for item in items
        if isinstance(item, dict)
        and (product := normalize_coope_product(item, city=city)) is not None
    ]
    return products, len(items), total


def normalize_coope_product(item: dict[str, Any], *, city: str = DEFAULT_CITY) -> dict | None:
    """Transforms La Coope's article payload into the pilot's raw extraction contract."""
    try:
        external_id = str(item["cod_interno"]).strip()
        name = str(item["descripcion"]).strip()
        price = Decimal(str(item["precio"]))
        if not external_id or not name or price <= 0:
            return None
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None

    presentation = " ".join(
        part.strip()
        for part in (str(item.get("gramaje") or ""), str(item.get("unimed_desc") or ""))
        if part.strip()
    ) or None
    image_url = item.get("imagen")

    return {
        "ean": external_id,
        "name": name,
        "brand": item.get("marca_desc") or None,
        "price": float(price),
        "external_id": external_id,
        "source": CHAIN_SLUG,
        "identifier_type": "internal",
        "url": f"{SITE_URL}/articulo/{external_id}",
        "image_url": image_url if isinstance(image_url, str) else None,
        "presentation": presentation,
        "city": city,
        "available": str(item.get("estado", "1")) == "1"
        and _positive_decimal(item.get("stock")),
        "location_verified": True,
        "price_basis": "online_pickup_branch_140",
    }


def _positive_decimal(value: Any) -> bool:
    try:
        return Decimal(str(value if value is not None else "1")) > 0
    except (InvalidOperation, TypeError, ValueError):
        return False
