"""Streams a bounded catalog run through staging, ETL and availability tracking."""

import asyncio
from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.modules.ingestion.application.dto import ScrapingRunDTO
from app.modules.ingestion.domain.entities import ScrapingRun, ScrapingSchedule
from app.modules.ingestion.domain.ports import CatalogScraperPort
from app.shared.application import UnitOfWorkPort

from .load_scraping_run import LoadScrapingRunUseCase
from .store_scraped_products import StoreScrapedProductsUseCase


class RunFullCatalogUseCase:
    def __init__(self, unit_of_work: UnitOfWorkPort, product_search_index=None) -> None:
        self._unit_of_work = unit_of_work
        self._product_search_index = product_search_index

    async def execute(self, source_id: UUID, schedule: ScrapingSchedule, scraper: CatalogScraperPort) -> ScrapingRunDTO:
        if schedule.mode != "full_catalog" or not isinstance(scraper, CatalogScraperPort):
            raise ValueError("Source does not support full catalog scanning.")
        async with self._unit_of_work as uow:
            source = await uow.ingestion.get_source_by_id(source_id)
            if source is None or not source.active or source.branch_id is None:
                raise ValueError("Full catalog source requires an active configured branch.")
            if await uow.ingestion.find_open_run(source_id) is not None:
                raise ValueError("Scraping source already has an open run.")
            run = ScrapingRun(id=uuid4(), scraping_source_id=source_id,
                              started_at=datetime.now(timezone.utc), mode="full_catalog")
            run.mark_running()
            await uow.ingestion.save_run(run)
            await uow.commit()

        try:
            async with asyncio.timeout(schedule.timeout_seconds):
                async for items in scraper.scan_catalog(
                    page_size=schedule.page_size,
                    max_pages=schedule.max_pages,
                    max_products_per_run=schedule.max_products_per_run,
                ):
                    staged = await StoreScrapedProductsUseCase(self._unit_of_work).execute(run.id, items)
                    async with self._unit_of_work as uow:
                        current = await uow.ingestion.get_run_by_id(run.id)
                        current.items_scraped += len(items)
                        await uow.ingestion.save_run(current)
                        await uow.ingestion.record_catalog_page(
                            run.id, source_id, source.branch_id, items, datetime.now(timezone.utc),
                        )
                        await uow.commit()
                    await LoadScrapingRunUseCase(self._unit_of_work, self._product_search_index).execute(
                        run.id, allow_running=True, staged_ids={item.id for item in staged},
                    )
            async with self._unit_of_work as uow:
                current = await uow.ingestion.get_run_by_id(run.id)
                finished = datetime.now(timezone.utc)
                if scraper.catalog_complete:
                    await uow.ingestion.complete_catalog_availability(
                        run.id, source_id, source.branch_id, finished,
                    )
                    current.mark_succeeded(finished, current.items_scraped, current.items_loaded)
                    current.complete = True
                else:
                    current.mark_partial(finished, scraper.catalog_stop_reason or "Catalog scan stopped before completion.")
                saved = await uow.ingestion.save_run(current)
                await uow.commit()
            return ScrapingRunDTO.from_entity(saved)
        except BaseException as error:
            async with self._unit_of_work as uow:
                current = await uow.ingestion.get_run_by_id(run.id)
                reason = (str(error).strip() or error.__class__.__name__)[:2000]
                if current.items_scraped:
                    current.mark_partial(datetime.now(timezone.utc), reason)
                else:
                    current.mark_failed(datetime.now(timezone.utc), reason)
                saved = await uow.ingestion.save_run(current)
                await uow.commit()
            if isinstance(error, asyncio.CancelledError):
                raise
            return ScrapingRunDTO.from_entity(saved)
