"""Coordinates concurrent network extraction with serialized ETL persistence."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from time import perf_counter
from uuid import UUID, uuid4

from app.modules.catalog.domain.ports import ProductSearchIndexPort
from app.modules.ingestion.application.commands import (
    CompleteScrapingRunCommand,
    FailScrapingRunCommand,
)
from app.modules.ingestion.application.dto import (
    ConcurrentScrapingRefreshDTO,
    ConcurrentScrapingSourceResultDTO,
    ScrapingRunDTO,
)
from app.modules.ingestion.domain.entities import ScrapingRun, ScrapingSource
from app.modules.ingestion.domain.ports import ScraperPort
from app.shared.application import UnitOfWorkPort

from .load_scraping_run import LoadScrapingRunUseCase
from .manage_scraping_runs import (
    CompleteScrapingRunUseCase,
    FailScrapingRunUseCase,
)
from .store_scraped_products import StoreScrapedProductsUseCase

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _StartedSourceRun:
    source: ScrapingSource
    run: ScrapingRunDTO


@dataclass(frozen=True)
class _ExtractionOutcome:
    started: _StartedSourceRun
    items: list[dict] | None
    duration_ms: int
    error_message: str | None = None


class ConcurrentRefreshScrapingSourcesUseCase:
    """Runs source I/O concurrently, then persists each audited result serially."""

    def __init__(
        self,
        unit_of_work: UnitOfWorkPort,
        scraper_factory: Callable[[ScrapingSource], ScraperPort],
        *,
        max_concurrency: int = 3,
        timeout_seconds: int = 20,
        product_search_index: ProductSearchIndexPort | None = None,
        create_missing_products: bool = True,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("Max concurrency must be at least one.")
        if timeout_seconds < 1:
            raise ValueError("Source timeout must be at least one second.")
        self._unit_of_work = unit_of_work
        self._scraper_factory = scraper_factory
        self._max_concurrency = max_concurrency
        self._timeout_seconds = timeout_seconds
        self._product_search_index = product_search_index
        self._create_missing_products = create_missing_products

    async def execute(self, source_ids: list[UUID]) -> ConcurrentScrapingRefreshDTO:
        unique_source_ids = list(dict.fromkeys(source_ids))
        if not unique_source_ids:
            raise ValueError("At least one scraping source is required.")

        started_runs: list[_StartedSourceRun] = []
        try:
            results = await self._start_runs(unique_source_ids, started_runs)
            queue: asyncio.Queue[_ExtractionOutcome] = asyncio.Queue()
            semaphore = asyncio.Semaphore(self._max_concurrency)
            async with asyncio.TaskGroup() as task_group:
                for started in started_runs:
                    task_group.create_task(self._extract_to_queue(started, semaphore, queue))
                for _ in range(len(started_runs)):
                    results.append(await self._persist_outcome(await queue.get()))
        except BaseException:
            await asyncio.shield(self._close_interrupted_runs(started_runs))
            raise
        return ConcurrentScrapingRefreshDTO(results=results)

    async def _start_runs(
        self,
        source_ids: list[UUID],
        started_runs: list[_StartedSourceRun],
    ) -> list[ConcurrentScrapingSourceResultDTO]:
        skipped: list[ConcurrentScrapingSourceResultDTO] = []
        async with self._unit_of_work as uow:
            sources = {}
            # A stable lock order prevents deadlocks between overlapping batches.
            for source_id in sorted(source_ids, key=str):
                source = await uow.ingestion.get_source_for_update(source_id)
                if source is None:
                    raise ValueError("Scraping source not found.")
                if not source.active:
                    raise ValueError("Scraping source is inactive.")
                sources[source_id] = source
            for source_id in source_ids:
                source = sources[source_id]
                open_run = await uow.ingestion.find_open_run(source.id)
                if open_run is not None:
                    skipped.append(ConcurrentScrapingSourceResultDTO(
                        source_id=source.id,
                        source_name=source.name,
                        run=ScrapingRunDTO.from_entity(open_run),
                        duration_ms=0,
                        skipped=True,
                        skip_reason="Source already has an active run; no duplicate was started.",
                    ))
                    continue
                run = ScrapingRun(
                    id=uuid4(), scraping_source_id=source.id,
                    started_at=datetime.now(timezone.utc),
                )
                run.mark_running()
                saved = await uow.ingestion.save_run(run)
                started_runs.append(_StartedSourceRun(source=source, run=ScrapingRunDTO.from_entity(saved)))
            await uow.commit()
        return skipped

    async def _close_interrupted_runs(self, started_runs: list[_StartedSourceRun]) -> None:
        try:
            async with self._unit_of_work as uow:
                for started in started_runs:
                    run = await uow.ingestion.get_run_by_id(started.run.id)
                    if run is not None and run.status == "running":
                        run.mark_failed(
                            datetime.now(timezone.utc),
                            "Concurrent refresh interrupted before completion; released source.",
                        )
                        await uow.ingestion.save_run(run)
                await uow.commit()
        except Exception:
            logger.exception("Could not close interrupted scraping runs")

    async def _extract_to_queue(
        self,
        started: _StartedSourceRun,
        semaphore: asyncio.Semaphore,
        queue: asyncio.Queue[_ExtractionOutcome],
    ) -> None:
        began_at = perf_counter()
        try:
            async with semaphore, asyncio.timeout(self._timeout_seconds):
                items = await self._scraper_factory(started.source).scrape()
        except Exception as error:
            await queue.put(
                _ExtractionOutcome(
                    started=started,
                    items=None,
                    duration_ms=_elapsed_ms(began_at),
                    error_message=_format_error(error),
                )
            )
            return
        await queue.put(
            _ExtractionOutcome(
                started=started,
                items=items,
                duration_ms=_elapsed_ms(began_at),
            )
        )

    async def _persist_outcome(
        self,
        outcome: _ExtractionOutcome,
    ) -> ConcurrentScrapingSourceResultDTO:
        if outcome.error_message is not None:
            run = await self._fail_run(outcome.started.run.id, outcome.error_message)
            return self._result(outcome, run=run, error_message=outcome.error_message)

        try:
            await StoreScrapedProductsUseCase(self._unit_of_work).execute(
                outcome.started.run.id,
                outcome.items or [],
            )
        except Exception as error:
            error_message = _format_error(error)
            run = await self._fail_run(outcome.started.run.id, error_message)
            return self._result(outcome, run=run, error_message=error_message)

        try:
            await CompleteScrapingRunUseCase(self._unit_of_work).execute(
                CompleteScrapingRunCommand(
                    run_id=outcome.started.run.id,
                    items_scraped=len(outcome.items or []),
                    items_loaded=0,
                )
            )
            load = await LoadScrapingRunUseCase(
                self._unit_of_work,
                self._product_search_index,
            ).execute(
                outcome.started.run.id,
                create_missing_products=self._create_missing_products,
            )
            async with self._unit_of_work as uow:
                completed_run = await uow.ingestion.get_run_by_id(outcome.started.run.id)
            if completed_run is None:
                raise RuntimeError("Scraping run disappeared after loading.")
            return self._result(
                outcome,
                run=ScrapingRunDTO.from_entity(completed_run),
                load=load,
            )
        except Exception as error:
            async with self._unit_of_work as uow:
                current_run = await uow.ingestion.get_run_by_id(outcome.started.run.id)
            return self._result(
                outcome,
                run=(
                    ScrapingRunDTO.from_entity(current_run)
                    if current_run is not None
                    else outcome.started.run
                ),
                error_message=_format_error(error),
            )

    async def _fail_run(self, run_id: UUID, error_message: str) -> ScrapingRunDTO:
        return await FailScrapingRunUseCase(self._unit_of_work).execute(
            FailScrapingRunCommand(run_id=run_id, error_message=error_message)
        )

    @staticmethod
    def _result(
        outcome: _ExtractionOutcome,
        *,
        run: ScrapingRunDTO,
        load=None,
        error_message: str | None = None,
    ) -> ConcurrentScrapingSourceResultDTO:
        return ConcurrentScrapingSourceResultDTO(
            source_id=outcome.started.source.id,
            source_name=outcome.started.source.name,
            run=run,
            duration_ms=outcome.duration_ms,
            load=load,
            error_message=error_message,
        )


def _elapsed_ms(began_at: float) -> int:
    return round((perf_counter() - began_at) * 1000)


def _format_error(error: Exception) -> str:
    return (str(error).strip() or error.__class__.__name__)[:1000]
