"""Tests for the Chango Mas public VTEX catalog adapter."""

import pytest

from app.modules.ingestion.infrastructure.scrapers import (
    ChangoMasScraper,
    VtexLocationTarget,
    VtexRegionContext,
    normalize_changomas_product,
)
from app.modules.ingestion.infrastructure.scrapers import changomas_scraper
from app.modules.ingestion.infrastructure.scrapers.changomas_scraper import normalize_changomas_catalog_product
from app.modules.ingestion.infrastructure.scrapers.vtex_region import (
    get_changomas_location_target,
)


def _product_payload(*, stock: int = 8, price: float = 12249) -> dict:
    return {
        "productId": "1140",
        "productName": "Fernet Branca 450 Ml",
        "brand": "Branca",
        "categories": ["/Almacen/Bebidas/", "/Almacen/"],
        "link": "https://www.masonline.com.ar/fernet-branca-450-cc-2/p",
        "items": [
            {
                "itemId": "1139",
                "ean": "7790290001179",
                "images": [{"imageUrl": "https://mas.test/fernet.jpg"}],
                "sellers": [
                    {
                        "commertialOffer": {
                            "Price": price,
                            "AvailableQuantity": stock,
                        }
                    }
                ],
            }
        ],
    }


def test_normalize_changomas_product_keeps_available_vtex_offer() -> None:
    product = normalize_changomas_product(
        _product_payload(),
        city="Comodoro Rivadavia",
        location_verified=True,
    )

    assert product == {
        "ean": "7790290001179",
        "name": "Fernet Branca 450 Ml",
        "brand": "Branca",
        "categories": ["/Almacen/Bebidas/", "/Almacen/"],
        "price": 12249.0,
        "external_id": "1140",
        "source": "changomas",
        "identifier_type": "gtin",
        "url": "https://www.masonline.com.ar/fernet-branca-450-cc-2/p",
        "image_url": "https://mas.test/fernet.jpg",
        "presentation": None,
        "city": "Comodoro Rivadavia",
        "location_verified": True,
        "price_basis": "online_delivery_postal_code_9000",
    }


def test_normalize_changomas_product_rejects_no_stock() -> None:
    assert normalize_changomas_product(_product_payload(stock=0)) is None


def test_changomas_location_target_is_comodoro() -> None:
    assert get_changomas_location_target("Comodoro Rivadavia") == VtexLocationTarget(
        city="Comodoro Rivadavia",
        postal_code="9000",
        state="CH",
    )


@pytest.mark.asyncio
async def test_changomas_search_uses_sales_channel_and_marks_location() -> None:
    scraper = ChangoMasScraper(["fernet branca"])
    requested_urls: list[str] = []

    async def fake_get_json(_session, url, *, context):
        requested_urls.append(url)
        return [_product_payload()]

    scraper._get_json_with_retry = fake_get_json
    context = VtexRegionContext(
        target=VtexLocationTarget("Comodoro Rivadavia", "9000", "CH"),
        sales_channel="1",
    )

    products = await scraper.search_product(None, "fernet branca", context=context)

    assert "&sc=1" in requested_urls[0]
    assert products[0]["location_verified"] is True


def test_changomas_rejects_unconfigured_city_when_resolving_location() -> None:
    with pytest.raises(LookupError, match="no configured VTEX location"):
        get_changomas_location_target("Trelew")

    with pytest.raises(ValueError, match="only supports Comodoro Rivadavia"):
        ChangoMasScraper(["fernet"], city="Trelew")


def test_changomas_catalog_keeps_sku_variants_and_explicit_no_stock() -> None:
    item = _product_payload(stock=0)
    item["items"].append({
        "itemId": "1141", "name": "Fernet Branca 1 L", "ean": "7790290001186",
        "sellers": [{"commertialOffer": {"Price": 18000, "AvailableQuantity": 4}}],
    })
    first = normalize_changomas_catalog_product(item, sku_index=0, city="Comodoro Rivadavia", base_url="https://example.test")
    second = normalize_changomas_catalog_product(item, sku_index=1, city="Comodoro Rivadavia", base_url="https://example.test")
    assert first["external_id"] == "1140" and first["available"] is False
    assert second["external_id"] == "1140:1141" and second["available"] is True


@pytest.mark.asyncio
async def test_changomas_catalog_skips_empty_categories_and_deduplicates_pages(monkeypatch) -> None:
    scraper = ChangoMasScraper([], base_url="https://example.test", allow_empty_queries=True)
    async def region(*args, **kwargs):
        return VtexRegionContext(get_changomas_location_target("Comodoro Rivadavia"), "1")
    monkeypatch.setattr(changomas_scraper, "resolve_vtex_region_context", region)
    urls = []

    def item(code):
        payload = _product_payload()
        payload["productId"] = code
        return payload

    async def response(session, url, *, context):
        urls.append(url)
        if "category/tree" in url:
            return [{"id": 1, "name": "Almacen", "children": []}, {"id": 2, "name": "Bebidas", "children": []}]
        if "fq=C%3A%2F1%2F" in url:
            return []
        if "_from=0" in url:
            return [item("A"), item("B")]
        if "_from=2" in url:
            return [item("B"), item("C")]
        return []

    monkeypatch.setattr(scraper, "_get_json_with_retry", response)
    pages = [page async for page in scraper.scan_catalog(page_size=2, max_pages=5, max_products_per_run=10)]
    assert [[product["external_id"] for product in page] for page in pages] == [["A", "B"], ["C"]]
    assert scraper.catalog_complete is True
    assert any("sc=1" in url and "fq=C%3A%2F2%2F" in url for url in urls)


@pytest.mark.asyncio
async def test_changomas_catalog_page_limit_is_partial(monkeypatch) -> None:
    scraper = ChangoMasScraper([], base_url="https://example.test", allow_empty_queries=True)
    async def region(*args, **kwargs):
        return VtexRegionContext(get_changomas_location_target("Comodoro Rivadavia"), "1")
    monkeypatch.setattr(changomas_scraper, "resolve_vtex_region_context", region)

    async def response(session, url, *, context):
        if "category/tree" in url:
            return [{"id": 1, "name": "Almacen", "children": []}]
        return [_product_payload()]

    monkeypatch.setattr(scraper, "_get_json_with_retry", response)
    pages = [page async for page in scraper.scan_catalog(page_size=1, max_pages=1, max_products_per_run=10)]
    assert len(pages) == 1
    assert scraper.catalog_complete is False
    assert scraper.catalog_stop_reason == "max_pages reached"


@pytest.mark.asyncio
async def test_changomas_catalog_requires_confirmed_location(monkeypatch) -> None:
    scraper = ChangoMasScraper([], allow_empty_queries=True)
    async def region(*args, **kwargs):
        raise RuntimeError("unconfirmed")
    monkeypatch.setattr(changomas_scraper, "resolve_vtex_region_context", region)
    with pytest.raises(RuntimeError, match="unconfirmed"):
        async for _ in scraper.scan_catalog(page_size=2, max_pages=1, max_products_per_run=2):
            pass
    assert scraper.catalog_complete is False
