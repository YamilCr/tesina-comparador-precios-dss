"""Catalog page commits, partial runs and absence inference."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from app.modules.catalog.infrastructure.persistence.sqlalchemy_models import ProductSourceModel

from app.modules.ingestion.application.commands import CreateScrapingSourceCommand, CreateScrapingScheduleCommand
from app.modules.ingestion.application.use_cases import CreateScrapingSourceUseCase, CreateScrapingScheduleUseCase
from app.modules.ingestion.application.use_cases.run_full_catalog import RunFullCatalogUseCase
from app.modules.ingestion.domain.entities import ScrapingSchedule
from app.modules.ingestion.domain.ports import ScraperPort
from app.modules.ingestion.infrastructure.scheduler import ScrapingScheduler
from app.modules.ingestion.infrastructure.persistence.sqlalchemy_models import PublicationAvailabilityModel
from app.shared.infrastructure import SQLAlchemyUnitOfWork

from .conftest import IntegrationSeedData


class PageScraper(ScraperPort):
    def __init__(self, pages, *, complete=True, fails=False):
        self.pages = pages
        self.catalog_complete = False
        self.catalog_stop_reason = "max_pages reached"
        self.should_complete = complete
        self.fails = fails

    async def scrape(self):
        return []

    async def scan_catalog(self, **kwargs):
        for page in self.pages:
            yield page
        if self.fails:
            raise RuntimeError("Catalog page request failed")
        self.catalog_complete = self.should_complete


def product(code):
    name = "Aceite de girasol Natura 900 ml" if code == "A" else "Arroz largo fino Gallo 1 kg"
    return {
        "external_id": code, "name": name,
        "brand": "Natura" if code == "A" else "Gallo", "price": "2000",
        "presentation": "900 ml" if code == "A" else "1 kg",
        "url": f"https://example.test/{code}", "available": True,
    }


@pytest.mark.asyncio
async def test_complete_run_marks_absence_but_partial_run_does_not(sqlite_session_factory, seed_data: IntegrationSeedData):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await CreateScrapingSourceUseCase(uow).execute(CreateScrapingSourceCommand(
        supermarket_id=seed_data.la_anonima_id,
        name="Jumbo catalog test", base_url="https://example.test",
        scraper_key="jumbo", branch_id=seed_data.la_branch_id,
    ))
    schedule = ScrapingSchedule(
        id=uuid4(), scraping_source_id=source.id, name="Catalog",
        queries=(), city="Comodoro Rivadavia", interval_minutes=360,
        retry_delay_minutes=5, result_limit=10, timeout_seconds=60,
        next_run_at=datetime.now(timezone.utc), mode="full_catalog",
    )
    execute = RunFullCatalogUseCase(uow)
    first = await execute.execute(source.id, schedule, PageScraper([[product("A")], [product("B")]]))
    assert first.status == "succeeded" and first.complete
    assert first.items_scraped == 2
    assert first.items_loaded == 2
    second = await execute.execute(source.id, schedule, PageScraper([[product("A")]], complete=False))
    assert second.status == "partial" and not second.complete
    failed = await execute.execute(source.id, schedule, PageScraper([[product("A")]], fails=True))
    assert failed.status == "partial" and failed.items_loaded == 1
    async with sqlite_session_factory() as session:
        rows = (await session.scalars(select(PublicationAvailabilityModel))).all()
        assert {row.external_code: row.available for row in rows} == {"A": True, "B": True}
    third = await execute.execute(source.id, schedule, PageScraper([[product("A")]]))
    assert third.status == "succeeded" and third.complete
    async with sqlite_session_factory() as session:
        rows = (await session.scalars(select(PublicationAvailabilityModel))).all()
        assert {row.external_code: row.available for row in rows} == {"A": True, "B": False}
        source_b = await session.scalar(select(ProductSourceModel).where(ProductSourceModel.codigo_externo == "B"))
    async with SQLAlchemyUnitOfWork(sqlite_session_factory) as check:
        assert await check.prices.find_current_by_product_source(source_b.id) == []


@pytest.mark.asyncio
async def test_scheduler_dispatches_catalog_mode_and_records_partial_run(sqlite_session_factory, seed_data: IntegrationSeedData):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source = await CreateScrapingSourceUseCase(uow).execute(CreateScrapingSourceCommand(
        supermarket_id=seed_data.la_anonima_id, name="Jumbo schedule test",
        base_url="https://example.test", scraper_key="jumbo", branch_id=seed_data.la_branch_id,
    ))
    await CreateScrapingScheduleUseCase(uow).execute(CreateScrapingScheduleCommand(
        source_id=source.id, name="Catalog", queries=(), city="Comodoro Rivadavia",
        interval_minutes=360, mode="full_catalog", next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    ))
    scheduler = ScrapingScheduler(
        lambda: SQLAlchemyUnitOfWork(sqlite_session_factory),
        scraper_factory=lambda source, plan: PageScraper([[product("A")]], complete=False),
        max_concurrency=1, lease_seconds=120,
    )
    executions = await scheduler.run_due_once()
    assert len(executions) == 1 and executions[0].status == "partial"
    async with SQLAlchemyUnitOfWork(sqlite_session_factory) as check:
        run = await check.ingestion.get_run_by_id(executions[0].scraping_run_id)
    assert run.status == "partial" and run.items_loaded == 1
