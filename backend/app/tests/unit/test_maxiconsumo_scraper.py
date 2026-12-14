"""Tests for the static Maxiconsumo Magento catalog adapter."""

import pytest

from app.modules.ingestion.infrastructure.scrapers import (
    MaxiconsumoScraper,
    parse_maxiconsumo_search_html,
)
from app.modules.ingestion.infrastructure.scrapers.maxiconsumo_scraper import (
    parse_maxiconsumo_catalog_page,
    parse_maxiconsumo_category_links,
)


SEARCH_HTML = """
<ol class="products list items product-items">
  <li class="item product product-item">
    <div class="product-item-info" id="product-item-info_5230">
      <a class="product photo product-item-photo" href="/leche-la-lechera-18348.html">
        <img class="product-image-photo" src="/media/leche.jpg" alt="LECHE LA LECHERA 800 GR">
      </a>
      <strong class="product name product-item-name">
        <a class="product-item-link" href="/leche-la-lechera-18348.html">
          LECHE EN POLVO LA LECHERA 800 GR
        </a>
      </strong>
      <span class="product-sku"><span>SKU</span> 18348</span>
      <span class="price-label">Precio unitario por bulto cerrado</span>
      <span data-price-amount="$ 8.999,90"
            class="price-wrapper price-including-tax"><span class="price">$ 8.999,90</span></span>
      <span class="price-label">Precio unitario</span>
      <span data-price-amount="10349.88"
            class="price-wrapper price-including-tax"><span class="price">$ 10.349,88</span></span>
    </div>
  </li>
  <li class="item product product-item">
    <div class="product-item-info" id="product-item-info_9999">
      <a class="product-item-link" href="/producto-sin-precio.html">Producto sin precio</a>
      <span class="product-sku"><span>SKU</span> 9999</span>
    </div>
  </li>
</ol>
"""


def test_parse_maxiconsumo_search_uses_closed_case_unit_price() -> None:
    products = parse_maxiconsumo_search_html(SEARCH_HTML)

    assert products == [
        {
            "ean": "18348",
            "name": "LECHE EN POLVO LA LECHERA 800 GR",
            "brand": None,
            "price": 8999.9,
            "external_id": "18348",
            "source": "maxiconsumo",
            "identifier_type": "internal",
            "url": "https://www.maxiconsumo.com/leche-la-lechera-18348.html",
            "image_url": "https://www.maxiconsumo.com/media/leche.jpg",
            "presentation": None,
            "city": "Comodoro Rivadavia",
            "location_verified": True,
            "price_basis": "unit_price_closed_case",
        }
    ]


@pytest.mark.asyncio
async def test_maxiconsumo_search_filters_irrelevant_results_and_applies_limit() -> None:
    scraper = MaxiconsumoScraper(["leche"], result_limit=1)
    body = SEARCH_HTML.replace("Producto sin precio", "Leche descremada").replace(
        '<span class="product-sku"><span>SKU</span> 9999</span>',
        '<span class="product-sku"><span>SKU</span> 9999</span>'
        '<span class="price-label">Precio unitario por bulto cerrado</span>'
        '<span data-price-amount="1200" class="price-wrapper price-including-tax"></span>',
    )

    async def fake_get_html(*_args, **_kwargs):
        return body

    scraper._get_html_with_retry = fake_get_html
    products = await scraper.search_product(None, "leche")

    assert len(products) == 1
    assert products[0]["external_id"] == "18348"


def test_maxiconsumo_rejects_unconfigured_city() -> None:
    with pytest.raises(ValueError, match="only supports Comodoro Rivadavia"):
        MaxiconsumoScraper(["leche"], city="Trelew")


def _catalog_card(code: str, *, stock: str = "En stock") -> str:
    return f'''
    <li class="item product product-item"><div class="product-item-info" id="product-item-info_{code}">
      <a class="product-item-link" href="/producto-{code}.html">LECHE ENTERA {code} 1 L</a>
      <span class="product-sku">SKU {code}</span>
      <span class="price-label">Precio unitario por bulto cerrado</span>
      <span class="price-wrapper price-including-tax" data-price-amount="1200"></span>
      <span>{stock}</span>
    </div></li>'''


def test_maxiconsumo_category_links_and_page_availability() -> None:
    base = "https://www.maxiconsumo.com/sucursal_comodoro_rivadavia"
    home = f'<li class="category-item"><a href="{base}/almacen.html">Almacen</a></li>'
    home += '<li class="category-item"><a href="https://evil.test/otro.html">Otro</a></li>'
    assert parse_maxiconsumo_category_links(home, base_url=base) == [f"{base}/almacen.html"]
    page = _catalog_card("A", stock="Sin stock")
    page += f'<li class="item pages-item-next"><a class="action next" href="{base}/almacen.html?p=2">Siguiente</a></li>'
    products, next_url, cards_seen = parse_maxiconsumo_catalog_page(page, base_url=base, city="Comodoro Rivadavia")
    assert cards_seen == 1
    assert products[0]["available"] is False
    assert next_url == f"{base}/almacen.html?p=2"


@pytest.mark.asyncio
async def test_maxiconsumo_catalog_follows_pages_and_deduplicates_categories() -> None:
    base = "https://www.maxiconsumo.com/sucursal_comodoro_rivadavia"
    scraper = MaxiconsumoScraper([], base_url=base, allow_empty_queries=True)
    home = "".join(
        f'<li class="category-item"><a href="{base}/{category}.html">{category}</a></li>'
        for category in ("almacen", "bebidas")
    )
    pages = {
        f"{base}/almacen.html": _catalog_card("A") + f'<li class="item pages-item-next"><a class="action next" href="{base}/almacen.html?p=2">Siguiente</a></li>',
        f"{base}/almacen.html?p=2": _catalog_card("B"),
        f"{base}/bebidas.html": _catalog_card("A"),
    }

    async def response(session, url, *, params, context):
        return home if url == f"{base}/" else pages[url]

    scraper._get_html_with_retry = response
    batches = [batch async for batch in scraper.scan_catalog(page_size=1, max_pages=4, max_products_per_run=10)]
    assert [[product["external_id"] for product in batch] for batch in batches] == [["A"], ["B"]]
    assert scraper.catalog_complete is True


@pytest.mark.asyncio
async def test_maxiconsumo_catalog_invalid_next_link_is_partial() -> None:
    base = "https://www.maxiconsumo.com/sucursal_comodoro_rivadavia"
    scraper = MaxiconsumoScraper([], base_url=base, allow_empty_queries=True)
    home = f'<li class="category-item"><a href="{base}/almacen.html">Almacen</a></li>'
    page = _catalog_card("A") + '<li class="item pages-item-next"><a class="action next" href="https://evil.test/steal.html">Siguiente</a></li>'

    async def response(session, url, *, params, context):
        return home if url == f"{base}/" else page

    scraper._get_html_with_retry = response
    batches = [batch async for batch in scraper.scan_catalog(page_size=2, max_pages=4, max_products_per_run=10)]
    assert len(batches) == 1
    assert scraper.catalog_complete is False
    assert scraper.catalog_stop_reason == "Invalid or repeated Maxiconsumo pagination link."
