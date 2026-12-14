"""Price recovery must use eligible offers and the audited ingestion pipeline."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.modules.ingestion.application.commands import CreateScrapingSourceCommand
from app.modules.ingestion.application.use_cases import CreateScrapingSourceUseCase
from app.modules.ingestion.application.use_cases.recover_product_prices import RecoverProductPricesUseCase
from app.modules.ingestion.domain.ports import ScraperPort
from app.shared.infrastructure import SQLAlchemyUnitOfWork


class _RecoveryScraper(ScraperPort):
    def __init__(self, branch_id, *, empty=False, fail=False):
        self.branch_id = branch_id
        self.empty = empty
        self.fail = fail

    async def scrape(self):
        if self.fail:
            raise RuntimeError("Fallback temporarily unavailable")
        if self.empty:
            return []
        return [{
            "external_id": "LA-COCA-225",
            "name": "Coca Cola 2.25 L",
            "price": "3300",
            "target_branch_id": str(self.branch_id),
            "fallback_provider": "precios_claros",
        }]


async def _source(uow, seed, *, active=True):
    return await CreateScrapingSourceUseCase(uow).execute(CreateScrapingSourceCommand(
        supermarket_id=seed.la_anonima_id,
        branch_id=seed.la_branch_id,
        scraper_key="la_anonima",
        name="Recovery test source",
        base_url="https://example.test",
        active=active,
    ))


@pytest.mark.asyncio
async def test_recovery_loads_stale_prices_and_does_not_expose_unrecovered_products(
    sqlite_session_factory, seed_data,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data)
    calls = []

    def factory(configured_source, targets):
        calls.append((configured_source.id, [item.product.id for item in targets]))
        return _RecoveryScraper(seed_data.la_branch_id)

    result = await RecoverProductPricesUseCase(uow, factory).execute(
        [seed_data.coca_product_id, seed_data.milk_product_id], [source.id], seed_data.city_id,
    )

    assert calls == [(source.id, [seed_data.coca_product_id, seed_data.milk_product_id])]
    assert result.available_product_ids == [seed_data.coca_product_id]
    assert result.missing_product_ids == [seed_data.milk_product_id]
    assert result.refresh.results[0].load.loaded == 1
    assert result.refresh.results[0].load.created_products == 0
    async with uow as read:
        history = await read.prices.find_history(seed_data.la_coca_source_id)
    assert len(history) == 3
    assert max(item.observed_at for item in history).date() == datetime.now(timezone.utc).date()


@pytest.mark.asyncio
async def test_fresh_selected_price_skips_external_recovery(sqlite_session_factory, seed_data):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data)
    async with uow as write:
        price = await write.prices.get_by_id(seed_data.la_coca_current_price_id)
        price.observed_at = datetime.now(timezone.utc)
        await write.prices.save(price)
        await write.commit()

    def never_called(*_):
        raise AssertionError("Fresh products must not invoke the fallback")

    result = await RecoverProductPricesUseCase(uow, never_called).execute(
        [seed_data.coca_product_id], [source.id], seed_data.city_id,
    )
    assert result.available_product_ids == [seed_data.coca_product_id]
    assert result.attempted_product_ids == []
    assert result.refresh.results == []


@pytest.mark.asyncio
async def test_fresh_price_from_unselected_chain_does_not_skip_recovery(
    sqlite_session_factory, seed_data,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data)
    async with uow as write:
        price = await write.prices.get_by_id(seed_data.carrefour_coca_price_id)
        price.observed_at = datetime.now(timezone.utc)
        await write.prices.save(price)
        await write.commit()
    result = await RecoverProductPricesUseCase(
        uow, lambda *_: _RecoveryScraper(seed_data.la_branch_id, empty=True),
    ).execute([seed_data.coca_product_id], [source.id], seed_data.city_id)
    assert result.attempted_product_ids == [seed_data.coca_product_id]
    assert result.available_product_ids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["inactive", "foreign_branch", "cooldown"])
async def test_recovery_respects_source_branch_and_cooldown_filters(
    sqlite_session_factory, seed_data, case,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data, active=case != "inactive")

    def never_called(*_):
        raise AssertionError("An excluded source must not invoke the fallback")

    result = await RecoverProductPricesUseCase(uow, never_called).execute(
        [seed_data.coca_product_id], [source.id], seed_data.city_id,
        branch_ids=[seed_data.carrefour_branch_id] if case == "foreign_branch" else None,
        refresh_missing=case != "cooldown",
    )
    assert result.available_product_ids == []
    assert result.attempted_product_ids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_failed_or_empty_fallback_keeps_stale_product_hidden(
    sqlite_session_factory, seed_data, fail,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data)
    result = await RecoverProductPricesUseCase(
        uow, lambda *_: _RecoveryScraper(seed_data.la_branch_id, empty=True, fail=fail),
    ).execute([seed_data.coca_product_id], [source.id], seed_data.city_id)
    assert result.available_product_ids == []
    assert result.missing_product_ids == [seed_data.coca_product_id]
    assert result.refresh.results[0].run.status == ("failed" if fail else "succeeded")
    async with uow as read:
        history = await read.prices.find_history(seed_data.la_coca_source_id)
    assert len(history) == 2
    assert history[0].amount == Decimal("2600.00")


@pytest.mark.asyncio
async def test_recovery_endpoint_uses_only_mapped_selected_branches(
    sqlite_uow_override, sqlite_session_factory, seed_data, asgi_request, monkeypatch,
):
    from app.modules.ingestion.interfaces.http import routes

    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data)
    async with uow as write:
        branch = await write.branches.get_by_id(seed_data.la_branch_id)
        branch.name = "Centro - San Martín"
        await write.branches.save(branch)
        await write.commit()

    captured = []

    def fake_fallback(queries, **kwargs):
        captured.append((queries, kwargs))
        return _RecoveryScraper(seed_data.la_branch_id)

    monkeypatch.setattr(routes, "PreciosClarosFallbackScraper", fake_fallback)
    response = await asgi_request("POST", "/api/v1/ingestion/prices/recover", json_body={
        "product_ids": [str(seed_data.coca_product_id)],
        "source_ids": [str(source.id)],
        "city_id": str(seed_data.city_id),
        "branch_ids": [str(seed_data.la_branch_id)],
    })
    assert response.status_code == 200
    assert response.json()["available_product_ids"] == [str(seed_data.coca_product_id)]
    assert captured[0][1]["branch_ids"] == {"2-1-022": seed_data.la_branch_id}


@pytest.mark.asyncio
async def test_recovery_endpoint_skips_busy_fallback_without_409(
    sqlite_uow_override, sqlite_session_factory, seed_data, asgi_request,
):
    from app.modules.ingestion.application.commands import StartScrapingRunCommand
    from app.modules.ingestion.application.use_cases import StartScrapingRunUseCase

    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await _source(uow, seed_data)
    async with uow as write:
        branch = await write.branches.get_by_id(seed_data.la_branch_id)
        branch.name = "Centro - San Martín"
        await write.branches.save(branch)
        await write.commit()
    run = await StartScrapingRunUseCase(uow).execute(StartScrapingRunCommand(source.id))
    response = await asgi_request("POST", "/api/v1/ingestion/prices/recover", json_body={
        "product_ids": [str(seed_data.coca_product_id)],
        "source_ids": [str(source.id)],
        "city_id": str(seed_data.city_id),
    })
    assert response.status_code == 200
    assert response.json()["attempted_product_ids"] == []
    assert response.json()["refresh"]["results"][0]["skipped"] is True
    assert response.json()["refresh"]["results"][0]["run"]["id"] == str(run.id)
