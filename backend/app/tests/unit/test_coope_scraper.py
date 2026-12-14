"""Tests for the pure La Coope payload transformation used by the pilot."""

import pytest

from app.modules.ingestion.infrastructure.scrapers import CoopeScraper, normalize_coope_product


def test_normalize_coope_product_keeps_the_extractable_fields() -> None:
    item = {
        "cod_interno": "12345",
        "descripcion": "Aperitivo Gancia Limon",
        "marca_desc": "Gancia",
        "precio": "5900.50",
        "gramaje": "950",
        "unimed_desc": "ML",
        "imagen": "https://lacoope.test/gancia.jpg",
    }

    product = normalize_coope_product(item, city="Comodoro Rivadavia")

    assert product == {
        "ean": "12345",
        "name": "Aperitivo Gancia Limon",
        "brand": "Gancia",
        "price": 5900.5,
        "external_id": "12345",
        "source": "lacoopeencasa",
        "identifier_type": "internal",
        "url": "https://www.lacoopeencasa.coop/articulo/12345",
        "image_url": "https://lacoope.test/gancia.jpg",
        "presentation": "950 ML",
        "city": "Comodoro Rivadavia",
        "available": True,
        "location_verified": True,
        "price_basis": "online_pickup_branch_140",
    }


def test_normalize_coope_product_rejects_missing_or_non_positive_price() -> None:
    item = {
        "cod_interno": "12345",
        "descripcion": "Producto sin precio",
        "precio": 0,
    }

    assert normalize_coope_product(item) is None


@pytest.mark.asyncio
async def test_coope_search_keeps_only_results_relevant_to_the_query() -> None:
    scraper = CoopeScraper(["gancia"])

    async def fake_get_json(*_args, **_kwargs):
        return {
            "estado": 1,
            "datos": [
                {
                    "cod_interno": "gancia-1",
                    "descripcion": "Aperitivo Americano Gancia 950 cm3",
                    "marca_desc": "Gancia",
                    "precio": "7290",
                },
                {
                    "cod_interno": "perfume-1",
                    "descripcion": "Fragancia Paulvic Gold For Men 50 cm3",
                    "marca_desc": "Paulvic",
                    "precio": "15719",
                },
            ],
        }

    scraper._get_json_with_retry = fake_get_json

    products = await scraper.search_product(None, "gancia")

    assert [product["external_id"] for product in products] == ["gancia-1"]


def _catalog_item(code: int) -> dict:
    return {
        "cod_interno": str(code),
        "descripcion": f"Producto {code}",
        "marca_desc": "Marca",
        "precio": "1250.00",
        "stock": "4.000",
        "estado": "1",
    }


@pytest.mark.asyncio
async def test_coope_catalog_follows_source_windows_and_streams_batches() -> None:
    scraper = CoopeScraper([], allow_empty_queries=True)
    calls: list[tuple[int, int]] = []

    async def verify(_session):
        return None

    async def categories(*_args, **_kwargs):
        return {"estado": 1, "datos": [{"id_categoria": 2}]}

    async def page(*_args, payload, **_kwargs):
        source_page = payload["pagina"]
        count = payload["filtros"]["cant_articulos"]
        calls.append((source_page, count))
        start = source_page * 64 + count
        size = 32 if count == 0 else 8
        items = [_catalog_item(code) for code in range(start, min(start + size, 72))]
        return {
            "estado": 1,
            "datos": {"cantidad_articulos": 72, "articulos": items},
        }

    scraper._verify_catalog_location = verify
    scraper._get_json_with_retry = categories
    scraper._post_json_with_retry = page

    batches = [
        batch
        async for batch in scraper.scan_catalog(
            page_size=25, max_pages=10, max_products_per_run=100,
        )
    ]

    assert [len(batch) for batch in batches] == [25, 7, 8, 8, 8, 8, 8]
    assert sum(len(batch) for batch in batches) == 72
    assert calls == [(0, 0), (0, 32), (0, 40), (0, 48), (0, 56), (1, 0)]
    assert scraper.catalog_complete is True


@pytest.mark.asyncio
async def test_coope_catalog_repeated_page_is_partial() -> None:
    scraper = CoopeScraper([], allow_empty_queries=True)

    async def verify(_session):
        return None

    async def categories(*_args, **_kwargs):
        return {"estado": 1, "datos": [{"id_categoria": 2}]}

    async def repeated(*_args, **_kwargs):
        return {
            "estado": 1,
            "datos": {
                "cantidad_articulos": 100,
                "articulos": [_catalog_item(code) for code in range(32)],
            },
        }

    scraper._verify_catalog_location = verify
    scraper._get_json_with_retry = categories
    scraper._post_json_with_retry = repeated

    batches = [
        batch
        async for batch in scraper.scan_catalog(
            page_size=50, max_pages=10, max_products_per_run=100,
        )
    ]

    assert sum(len(batch) for batch in batches) == 32
    assert scraper.catalog_complete is False
    assert scraper.catalog_stop_reason == (
        "La Coope repeated a catalog page before completion."
    )


def test_coope_rejects_unconfigured_city() -> None:
    with pytest.raises(ValueError, match="only supports Comodoro Rivadavia"):
        CoopeScraper(["leche"], city="Trelew")
