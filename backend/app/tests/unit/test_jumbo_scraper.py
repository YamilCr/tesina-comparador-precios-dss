"""Tests for the pure Jumbo payload transformation used by the pilot."""

from app.modules.ingestion.infrastructure.scrapers import normalize_jumbo_product
from app.modules.ingestion.infrastructure.scrapers.jumbo_scraper import JumboScraper
from app.modules.ingestion.infrastructure.scrapers import jumbo_scraper
from app.modules.ingestion.infrastructure.scrapers.vtex_region import VtexRegionContext, get_jumbo_location_target
import pytest


def test_normalize_jumbo_product_keeps_the_extractable_fields() -> None:
    item = {
        "productId": "12345",
        "productName": "Coca Cola Original 2.25 L",
        "brand": "Coca Cola",
        "categories": ["/Almacen/Bebidas/", "/Almacen/"],
        "linkText": "coca-cola-original-225-l",
        "items": [
            {
                "ean": "7790895000997",
                "images": [{"imageUrl": "https://jumbo.test/coca.jpg"}],
                "sellers": [{"commertialOffer": {"Price": 3500.5}}],
            }
        ],
    }

    product = normalize_jumbo_product(item, city="Comodoro Rivadavia")

    assert product == {
        "ean": "7790895000997",
        "name": "Coca Cola Original 2.25 L",
        "brand": "Coca Cola",
        "categories": ["/Almacen/Bebidas/", "/Almacen/"],
        "price": 3500.5,
        "external_id": "12345",
        "source": "jumbo",
        "identifier_type": "gtin",
        "url": "https://www.jumbo.com.ar/coca-cola-original-225-l/p",
        "image_url": "https://jumbo.test/coca.jpg",
        "presentation": None,
        "city": "Comodoro Rivadavia",
        "location_verified": False,
    }


def test_normalize_jumbo_product_rejects_missing_or_non_positive_price() -> None:
    item = {
        "productId": "12345",
        "productName": "Producto sin precio",
        "items": [{"sellers": [{"commertialOffer": {"Price": 0}}]}],
    }

    assert normalize_jumbo_product(item) is None


def test_catalog_keeps_distinct_sku_identity_and_ean() -> None:
    item = {"productId": "55", "productName": "Leche", "items": [
        {"itemId": "100", "name": "Leche 1 L", "ean": "7790000000010", "sellers": [{"commertialOffer": {"Price": 1000}}]},
        {"itemId": "200", "name": "Leche 2 L", "ean": "7790000000027", "sellers": [{"commertialOffer": {"Price": 1800}}]},
    ]}
    first = normalize_jumbo_product(item, allow_unpriced=True)
    second = normalize_jumbo_product(item, allow_unpriced=True, sku_index=1)
    assert first["external_id"] == "55" and first["ean"] == "7790000000010"
    assert second["external_id"] == "55:200" and second["name"] == "Leche 2 L"


@pytest.mark.asyncio
async def test_catalog_scan_deduplicates_across_category_pages_and_completes(monkeypatch) -> None:
    scraper = JumboScraper([], base_url="https://example.test", allow_empty_queries=True)
    async def region(*args, **kwargs):
        return VtexRegionContext(get_jumbo_location_target("Comodoro Rivadavia"), "1")
    monkeypatch.setattr(jumbo_scraper, "resolve_vtex_region_context", region)
    urls = []

    def item(code):
        return {"productId": code, "productName": f"Leche entera {code} 1 L",
                "items": [{"ean": code, "sellers": [{"commertialOffer": {"Price": 1000}}]}]}

    async def response(session, url, *, context):
        urls.append(url)
        if "category/tree" in url:
            return [{"id": 1, "name": "Almacen", "children": [{"id": 2, "name": "Bebidas", "children": []}]}]
        if "_from=0" in url:
            return [item("A"), item("B")]
        if "_from=2" in url:
            return [item("B"), item("C")]
        return []

    monkeypatch.setattr(scraper, "_get_json_with_retry", response)
    pages = [page async for page in scraper.scan_catalog(page_size=2, max_pages=4, max_products_per_run=10)]
    assert [[item["external_id"] for item in page] for page in pages] == [["A", "B"], ["C"]]
    assert scraper.catalog_complete is True
    assert any("fq=C%3A%2F1%2F2%2F" in url for url in urls)


@pytest.mark.asyncio
async def test_catalog_page_cap_is_partial(monkeypatch) -> None:
    scraper = JumboScraper([], base_url="https://example.test", allow_empty_queries=True)
    async def region(*args, **kwargs):
        return VtexRegionContext(get_jumbo_location_target("Comodoro Rivadavia"), "1")
    monkeypatch.setattr(jumbo_scraper, "resolve_vtex_region_context", region)

    async def response(session, url, *, context):
        if "category/tree" in url:
            return [{"id": 1, "name": "Almacen", "children": []}]
        return [{"productId": "A", "productName": "Leche entera 1 L",
                 "items": [{"sellers": [{"commertialOffer": {"Price": 1000}}]}]}]

    monkeypatch.setattr(scraper, "_get_json_with_retry", response)
    pages = [page async for page in scraper.scan_catalog(page_size=1, max_pages=1, max_products_per_run=10)]
    assert len(pages) == 1
    assert scraper.catalog_complete is False
    assert scraper.catalog_stop_reason == "max_pages reached"
