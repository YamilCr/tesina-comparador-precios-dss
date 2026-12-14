"""Unit coverage for the internal empty-result fallback."""

from uuid import UUID

import pytest

from app.modules.ingestion.domain.ports import ScraperPort
from app.modules.ingestion.infrastructure.scrapers.precios_claros_fallback import (
    EmptyResultFallbackScraper,
    PreciosClarosFallbackScraper,
    configured_branch_targets,
    normalize_precios_claros_product,
)


class _StaticScraper(ScraperPort):
    def __init__(self, items: list[dict]) -> None:
        self.items = items
        self.calls = 0

    async def scrape(self) -> list[dict]:
        self.calls += 1
        return self.items


@pytest.mark.asyncio
async def test_fallback_runs_only_when_primary_is_empty() -> None:
    primary = _StaticScraper([{"external_id": "primary"}])
    fallback = _StaticScraper([{"external_id": "fallback"}])

    result = await EmptyResultFallbackScraper(primary, fallback).scrape()

    assert result == [{"external_id": "primary"}]
    assert fallback.calls == 0

    primary.items = []
    result = await EmptyResultFallbackScraper(primary, fallback).scrape()
    assert result == [{"external_id": "fallback"}]
    assert fallback.calls == 1


def test_normalize_precios_claros_preserves_official_target_branch() -> None:
    branch_id = UUID("10000000-0000-0000-0000-000000000021")
    product = {
        "id": "0656750790489",
        "nombre": "Tostaditas Arroz sin TACC Primer Precio 100 Gr",
        "marca": "PRIMER PRECIO",
        "presentacion": "100 gr",
    }
    branch = {
        "comercioId": 13,
        "banderaId": 1,
        "id": "145",
        "preciosProducto": {"precioLista": 1600.0},
    }

    normalized = normalize_precios_claros_product(
        product,
        branch,
        city="Comodoro Rivadavia",
        branch_ids={"13-1-145": branch_id},
    )

    assert normalized is not None
    assert normalized["target_branch_id"] == str(branch_id)
    assert normalized["fallback_provider"] == "precios_claros"
    assert normalized["price"] == 1600.0


def test_fallback_is_limited_to_two_cities_and_verified_mappings() -> None:
    assert configured_branch_targets("coope", "Rada Tilly")[0].official_id == "13-1-144"
    assert configured_branch_targets("jumbo", "Comodoro Rivadavia") == ()

    with pytest.raises(ValueError, match="only supports"):
        PreciosClarosFallbackScraper(
            ["arroz"],
            city="Trelew",
            branch_ids={"13-1-145": UUID(int=1)},
        )


@pytest.mark.asyncio
async def test_known_gtin_fetches_branch_prices_without_a_text_search(monkeypatch) -> None:
    branch_id = UUID(int=1)
    known = {"id": "7791234567898", "nombre": "Aceite Natura 900 ml"}
    scraper = PreciosClarosFallbackScraper(
        [], city="Comodoro Rivadavia", branch_ids={"13-1-145": branch_id},
        known_products=[known],
    )
    calls = []

    async def fetch(_session, product, official_ids):
        calls.append((product, official_ids))
        return [{"external_id": product["id"], "target_branch_id": str(branch_id)}]

    async def no_text_search(*_):
        raise AssertionError("Known GTINs must go directly to price details")

    monkeypatch.setattr(scraper, "_fetch_product_prices", fetch)
    monkeypatch.setattr(scraper, "_search_query", no_text_search)
    result = await scraper.scrape()
    assert calls == [(known, ["13-1-145"])]
    assert len(result) == 1
