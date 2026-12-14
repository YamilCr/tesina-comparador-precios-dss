"""Tests for La Anonima's server-rendered Comodoro catalog adapter."""

import asyncio

import pytest

from app.modules.ingestion.infrastructure.scrapers import (
    LaAnonimaScraper,
    normalize_la_anonima_product,
)
from app.modules.ingestion.infrastructure.scrapers.la_anonima_scraper import (
    SUPERMARKET_ROOT_CATEGORIES,
    parse_la_anonima_catalog_html,
    parse_la_anonima_supermarket_categories,
)


def test_normalize_la_anonima_product_keeps_catalog_fields() -> None:
    product = normalize_la_anonima_product(
        {
            "id": "0231071",
            "name": "Gaseosa Cola Pet Coca Cola x 2,5 Lt.",
            "brandName": "Coca Cola",
            "price": "6.700,00",
            "link": "/gaseosa-cola-pet-coca-cola-x-2-5-lt/art_0231071/",
            "image": "https://laanonima.test/coca.jpg",
            "unit": "unidad",
        }
    )

    assert product == {
        "ean": "0231071",
        "name": "Gaseosa Cola Pet Coca Cola x 2,5 Lt.",
        "brand": "Coca Cola",
        "price": 6700.0,
        "external_id": "0231071",
        "source": "laanonima",
        "identifier_type": "internal",
        "url": (
            "https://www.laanonima.com.ar/"
            "gaseosa-cola-pet-coca-cola-x-2-5-lt/art_0231071/"
        ),
        "image_url": "https://laanonima.test/coca.jpg",
        "presentation": "unidad",
        "city": "Comodoro Rivadavia",
        "available": True,
        "location_verified": True,
        "price_basis": "online_supermarket_branch_47",
    }


def test_normalize_la_anonima_product_rejects_invalid_price() -> None:
    assert (
        normalize_la_anonima_product(
            {"id": "0231071", "name": "Producto", "price": "sin precio"}
        )
        is None
    )


def test_normalize_la_anonima_product_keeps_api_decimal_point() -> None:
    product = normalize_la_anonima_product(
        {"id": "1", "name": "Producto", "price": "1250.50"}
    )

    assert product is not None
    assert product["price"] == 1250.5


def _card(code: str, *, name: str | None = None, supermarket: bool = True) -> str:
    return f"""
    <div id-codigo-producto="{code}" class="producto-item large-4 cell">
      <a href="/producto-{code}/art_{code}/" data-codigo="{code}"
         data-nombre="{name or f'Leche entera {code}'}" data-marca="Marca"
         data-precio="1250">
        <img class="lazy" data-src="https://images.test/{code}.jpg">
        <input class="es-articulo-super" value="{'S' if supermarket else 'N'}">
      </a>
    </div>
    """


def test_parse_la_anonima_catalog_html_extracts_only_supermarket_cards() -> None:
    products, cards_seen, invalid_cards = parse_la_anonima_catalog_html(
        _card("100") + _card("200", supermarket=False)
    )

    assert cards_seen == 2
    assert invalid_cards == 1
    assert [product["external_id"] for product in products] == ["100"]
    assert products[0]["image_url"] == "https://images.test/100.jpg"


def test_parse_la_anonima_navigation_keeps_verified_grocery_roots_in_order() -> None:
    links = "".join(
        f'<a href="{path}">category</a>'
        for path in SUPERMARKET_ROOT_CATEGORIES.values()
    )
    links += '<a href="https://evil.test/almacen/n1_512/">external</a>'
    links += '<a href="/electrohogar/n1_74/">electro</a>'

    assert parse_la_anonima_supermarket_categories(links) == [
        f"https://www.laanonima.com.ar{path}"
        for path in SUPERMARKET_ROOT_CATEGORIES.values()
    ]


@pytest.mark.asyncio
async def test_la_anonima_search_filters_results_and_applies_limit() -> None:
    scraper = LaAnonimaScraper(["leche"], result_limit=1)

    async def response(*_args, **_kwargs):
        return _card("100") + _card("200", name="Arroz largo fino")

    scraper._get_text_with_retry = response
    products = await scraper.search_product(None, "leche")

    assert [product["external_id"] for product in products] == ["100"]


@pytest.mark.asyncio
async def test_la_anonima_search_deduplicates_concurrent_queries() -> None:
    scraper = LaAnonimaScraper(["leche entera", "leche"])

    async def search(_session, _query):
        await asyncio.sleep(0)
        return [{"external_id": "100", "name": "Leche", "price": 1250}]

    scraper.search_product = search
    products = await scraper.scrape()

    assert len(products) == 1
    assert products[0]["external_id"] == "100"


@pytest.mark.asyncio
async def test_la_anonima_catalog_streams_categories_and_deduplicates() -> None:
    scraper = LaAnonimaScraper([], allow_empty_queries=True)
    home = "".join(
        f'<a href="{path}">category</a>'
        for path in SUPERMARKET_ROOT_CATEGORIES.values()
    )
    category_bodies = {
        f"https://www.laanonima.com.ar{path}": _card(str(index)) + _card("shared")
        for index, path in enumerate(SUPERMARKET_ROOT_CATEGORIES.values(), start=1)
    }

    async def verify(_session):
        return None

    async def response(_session, url, *, context):
        return home if url.endswith("/supermercado/") else category_bodies[url]

    scraper._verify_catalog_location = verify
    scraper._get_text_with_retry = response
    batches = [
        batch
        async for batch in scraper.scan_catalog(
            page_size=2,
            max_pages=20,
            max_products_per_run=100,
        )
    ]

    codes = [product["external_id"] for batch in batches for product in batch]
    assert codes == ["1", "shared", "2", "3", "4", "5", "6", "7", "8", "9"]
    assert scraper.catalog_complete is True


@pytest.mark.asyncio
async def test_la_anonima_catalog_page_limit_is_partial() -> None:
    scraper = LaAnonimaScraper([], allow_empty_queries=True)
    home = "".join(
        f'<a href="{path}">category</a>'
        for path in SUPERMARKET_ROOT_CATEGORIES.values()
    )

    async def verify(_session):
        return None

    async def response(_session, url, *, context):
        return home if url.endswith("/supermercado/") else _card("100")

    scraper._verify_catalog_location = verify
    scraper._get_text_with_retry = response
    batches = [
        batch
        async for batch in scraper.scan_catalog(
            page_size=10,
            max_pages=1,
            max_products_per_run=100,
        )
    ]

    assert sum(len(batch) for batch in batches) == 1
    assert scraper.catalog_complete is False
    assert scraper.catalog_stop_reason == "max_pages reached"
