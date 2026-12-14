"""Tests for the pure Carrefour VTEX payload transformation."""

import pytest

from app.modules.ingestion.infrastructure.scrapers import (
    CarrefourScraper,
    VtexLocationTarget,
    VtexRegionContext,
    normalize_carrefour_product,
)
from app.modules.ingestion.infrastructure.scrapers import carrefour_scraper
from app.modules.ingestion.infrastructure.scrapers.carrefour_scraper import normalize_carrefour_catalog_product
from app.modules.ingestion.infrastructure.scrapers.vtex_region import (
    build_shipping_data_payload,
    get_carrefour_location_target,
)


def test_normalize_carrefour_product_uses_an_available_seller() -> None:
    item = {
        "productId": "12345",
        "productName": "Coca Cola Original 2.25 L",
        "brand": "Coca Cola",
        "categories": ["/Almacen/Bebidas/", "/Almacen/"],
        "linkText": "coca-cola-original-225-l",
        "items": [
            {
                "ean": "7790895000997",
                "images": [{"imageUrl": "https://carrefour.test/coca.jpg"}],
                "sellers": [
                    {"commertialOffer": {"Price": 3200, "AvailableQuantity": 0}},
                    {"commertialOffer": {"Price": 3500.5, "AvailableQuantity": 8}},
                ],
            }
        ],
    }

    product = normalize_carrefour_product(item, city="Comodoro Rivadavia")

    assert product == {
        "ean": "7790895000997",
        "name": "Coca Cola Original 2.25 L",
        "brand": "Coca Cola",
        "categories": ["/Almacen/Bebidas/", "/Almacen/"],
        "price": 3500.5,
        "external_id": "12345",
        "source": "carrefour",
        "identifier_type": "gtin",
        "url": "https://www.carrefour.com.ar/coca-cola-original-225-l/p",
        "image_url": "https://carrefour.test/coca.jpg",
        "presentation": None,
        "city": "Comodoro Rivadavia",
        "location_verified": False,
    }


def test_normalize_carrefour_product_rejects_no_stock_or_price() -> None:
    item = {
        "productId": "12345",
        "productName": "Producto sin stock",
        "items": [
            {
                "sellers": [
                    {"commertialOffer": {"Price": 3200, "AvailableQuantity": 0}},
                    {"commertialOffer": {"Price": 0, "AvailableQuantity": 8}},
                ]
            }
        ],
    }

    assert normalize_carrefour_product(item) is None


def test_carrefour_location_target_and_shipping_payload_use_comodoro_postal_code() -> None:
    target = get_carrefour_location_target("Comodoro Rivadavia")

    assert target == VtexLocationTarget(
        city="Comodoro Rivadavia",
        postal_code="9000",
        state="CH",
    )
    assert build_shipping_data_payload(target)["selectedAddresses"][0]["postalCode"] == "9000"


@pytest.mark.asyncio
async def test_carrefour_uses_the_confirmed_vtex_sales_channel() -> None:
    scraper = CarrefourScraper(["coca cola"])
    requested_urls: list[str] = []

    async def fake_get_json(_session, url, *, context):
        requested_urls.append(url)
        return [
            {
                "productId": "12345",
                "productName": "Coca Cola Original 2.25 L",
                "brand": "Coca Cola",
                "categories": ["/Almacen/Bebidas/", "/Almacen/"],
                "items": [
                    {
                        "ean": "7790895000997",
                        "sellers": [
                            {"commertialOffer": {"Price": 3500, "AvailableQuantity": 1}}
                        ],
                    }
                ],
            }
        ]

    scraper._get_json_with_retry = fake_get_json
    context = VtexRegionContext(
        target=VtexLocationTarget("Comodoro Rivadavia", "9000", "CH"),
        sales_channel="1",
    )

    products = await scraper.search_product(None, "coca cola", context=context)

    assert "&sc=1" in requested_urls[0]
    assert products[0]["location_verified"] is True


def test_carrefour_catalog_keeps_sku_variants_and_no_stock() -> None:
    item = {"productId": "55", "productName": "Leche", "items": [
        {"itemId": "100", "name": "Leche 1 L", "ean": "7790000000010",
         "sellers": [{"commertialOffer": {"Price": 1000, "AvailableQuantity": 0}}]},
        {"itemId": "200", "name": "Leche 2 L", "ean": "7790000000027",
         "sellers": [{"commertialOffer": {"Price": 1800, "AvailableQuantity": 3}}]},
    ]}
    first = normalize_carrefour_catalog_product(item, sku_index=0, city="Comodoro Rivadavia", base_url="https://example.test")
    second = normalize_carrefour_catalog_product(item, sku_index=1, city="Comodoro Rivadavia", base_url="https://example.test")
    assert first["external_id"] == "55" and first["available"] is False
    assert second["external_id"] == "55:200" and second["available"] is True


@pytest.mark.asyncio
async def test_carrefour_catalog_pages_deduplicate_and_finish(monkeypatch) -> None:
    scraper = CarrefourScraper([], base_url="https://example.test", allow_empty_queries=True,
                                allow_unverified_location_fallback=False)
    async def region(*args, **kwargs):
        return VtexRegionContext(get_carrefour_location_target("Comodoro Rivadavia"), "1")
    monkeypatch.setattr(carrefour_scraper, "resolve_vtex_region_context", region)
    urls = []

    def item(code):
        return {"productId": code, "productName": f"Leche {code} 1 L", "items": [
            {"ean": code, "sellers": [{"commertialOffer": {"Price": 1000, "AvailableQuantity": 1}}]}
        ]}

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
    assert [[product["external_id"] for product in page] for page in pages] == [["A", "B"], ["C"]]
    assert scraper.catalog_complete is True
    assert any("sc=1" in url and "fq=C%3A%2F1%2F2%2F" in url for url in urls)


@pytest.mark.asyncio
async def test_carrefour_catalog_requires_confirmed_location(monkeypatch) -> None:
    scraper = CarrefourScraper([], allow_empty_queries=True)
    async def region(*args, **kwargs):
        raise RuntimeError("unconfirmed")
    monkeypatch.setattr(carrefour_scraper, "resolve_vtex_region_context", region)
    with pytest.raises(RuntimeError, match="unconfirmed"):
        async for _ in scraper.scan_catalog(page_size=2, max_pages=1, max_products_per_run=2):
            pass
    assert scraper.catalog_complete is False
