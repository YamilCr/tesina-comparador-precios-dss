"""Lightweight async scheduler for persistent ingestion refresh plans."""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from app.modules.ingestion.application.dto import (
    ScheduledRefreshExecutionDTO,
    ScrapingScheduleDTO,
)
from app.modules.ingestion.application.use_cases import (
    ClaimDueScrapingSchedulesUseCase,
    RunScrapingScheduleUseCase,
)
from app.modules.catalog.domain.ports import ProductSearchIndexPort
from app.modules.ingestion.domain.entities import ScrapingSchedule, ScrapingSource
from app.modules.ingestion.domain.ports import ScraperPort
from app.modules.ingestion.infrastructure.scrapers import create_scraper_for_source
from app.shared.application import UnitOfWorkPort


logger = logging.getLogger(__name__)
UnitOfWorkFactory = Callable[[], UnitOfWorkPort]
ProductSearchIndexFactory = Callable[[], ProductSearchIndexPort | None]


def create_scheduled_scraper(
    source: ScrapingSource,
    schedule: ScrapingSchedule,
) -> ScraperPort:
    if schedule.mode == "full_catalog":
        if source.scraper_key == "jumbo":
            from app.modules.ingestion.infrastructure.scrapers.jumbo_scraper import JumboScraper
            return JumboScraper([], city=schedule.city, base_url=source.base_url, allow_empty_queries=True)
        if source.scraper_key == "carrefour":
            from app.modules.ingestion.infrastructure.scrapers.carrefour_scraper import CarrefourScraper
            return CarrefourScraper(
                [], city=schedule.city, base_url=source.base_url,
                allow_empty_queries=True, allow_unverified_location_fallback=False,
            )
        if source.scraper_key == "changomas":
            from app.modules.ingestion.infrastructure.scrapers.changomas_scraper import ChangoMasScraper
            return ChangoMasScraper(
                [], city=schedule.city, base_url=source.base_url,
                allow_empty_queries=True, allow_unverified_location_fallback=False,
            )
        if source.scraper_key == "maxiconsumo":
            from app.modules.ingestion.infrastructure.scrapers.maxiconsumo_scraper import MaxiconsumoScraper
            return MaxiconsumoScraper(
                [], city=schedule.city, base_url=source.base_url, allow_empty_queries=True,
            )
        if source.scraper_key == "coope":
            from app.modules.ingestion.infrastructure.scrapers.coope_scraper import CoopeScraper
            return CoopeScraper(
                [], city=schedule.city, base_url=source.base_url, allow_empty_queries=True,
            )
        if source.scraper_key == "la_anonima":
            from app.modules.ingestion.infrastructure.scrapers.la_anonima_scraper import (
                LaAnonimaScraper,
            )
            return LaAnonimaScraper(
                [], city=schedule.city, base_url=source.base_url, allow_empty_queries=True,
            )
        raise ValueError(
            "Full catalog scanning is currently supported only for Jumbo, Carrefour, "
            "Chango Mas, Maxiconsumo, La Coope and La Anonima."
        )
    return create_scraper_for_source(
        source,
        queries=list(schedule.queries),
        city=schedule.city,
        result_limit=schedule.result_limit,
    )


class ScrapingScheduler:
    """Polls persistent plans and executes claimed jobs with bounded concurrency."""

    def __init__(
        self,
        unit_of_work_factory: UnitOfWorkFactory,
        *,
        poll_seconds: int = 30,
        batch_size: int = 10,
        max_concurrency: int = 3,
        lease_seconds: int = 900,
        scraper_factory: Callable[
            [ScrapingSource, ScrapingSchedule], ScraperPort
        ] = create_scheduled_scraper,
        product_search_index_factory: ProductSearchIndexFactory | None = None,
    ) -> None:
        if poll_seconds < 1 or batch_size < 1 or max_concurrency < 1:
            raise ValueError("Scheduler polling and concurrency values must be positive.")
        if lease_seconds < 60:
            raise ValueError("Scheduler lease must be at least 60 seconds.")
        self._unit_of_work_factory = unit_of_work_factory
        self._poll_seconds = poll_seconds
        self._batch_size = batch_size
        self._max_concurrency = max_concurrency
        self._lease_seconds = lease_seconds
        self._scraper_factory = scraper_factory
        self._product_search_index_factory = product_search_index_factory
        self._stop_event = asyncio.Event()
        self._poll_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Starts one background polling task for this application process."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="ingestion-scheduler")
        logger.info("Ingestion scheduler started")

    async def stop(self) -> None:
        """Stops polling and waits for in-flight refreshes to finish cleanly."""
        if self._task is None:
            return
        self._stop_event.set()
        await self._task
        self._task = None
        logger.info("Ingestion scheduler stopped")

    async def run_due_once(self) -> list[ScheduledRefreshExecutionDTO]:
        """Claims and processes one due batch; exposed separately for deterministic tests."""
        async with self._poll_lock:
            now = datetime.now(timezone.utc)
            claimed = await ClaimDueScrapingSchedulesUseCase(
                self._unit_of_work_factory()
            ).execute(
                now=now,
                lease_seconds=self._lease_seconds,
                limit=min(self._batch_size, self._max_concurrency),
            )
            if not claimed:
                return []

            semaphore = asyncio.Semaphore(self._max_concurrency)
            tasks: list[asyncio.Task[ScheduledRefreshExecutionDTO | None]] = []
            async with asyncio.TaskGroup() as task_group:
                for schedule in claimed:
                    tasks.append(
                        task_group.create_task(
                            self._run_claimed_schedule(schedule, semaphore)
                        )
                    )
            return [result for task in tasks if (result := task.result()) is not None]

    async def _run_claimed_schedule(
        self,
        schedule: ScrapingScheduleDTO,
        semaphore: asyncio.Semaphore,
    ) -> ScheduledRefreshExecutionDTO | None:
        try:
            async with semaphore:
                execute_task = asyncio.create_task(RunScrapingScheduleUseCase(
                    self._unit_of_work_factory(),
                    self._scraper_factory,
                    product_search_index=(
                        self._product_search_index_factory()
                        if self._product_search_index_factory is not None
                        else None
                    ),
                ).execute(
                    schedule.id,
                    scheduled_for=schedule.next_run_at,
                ))
                heartbeat_task = asyncio.create_task(self._renew_lease_until_done(schedule, execute_task))
                try:
                    done, _ = await asyncio.wait({execute_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED)
                    if heartbeat_task in done and heartbeat_task.exception() is not None:
                        execute_task.cancel()
                        await asyncio.gather(execute_task, return_exceptions=True)
                        raise heartbeat_task.exception()
                    return await execute_task
                finally:
                    heartbeat_task.cancel()
                    await asyncio.gather(heartbeat_task, return_exceptions=True)
        except Exception:
            logger.exception("Unexpected scheduler failure for schedule %s", schedule.id)
            return None

    async def _renew_lease_until_done(self, schedule: ScrapingScheduleDTO, execution: asyncio.Task) -> None:
        previous = schedule.locked_until
        if previous is None:
            raise RuntimeError("Claimed schedule has no lease.")
        while not execution.done():
            await asyncio.sleep(max(1, self._lease_seconds // 3))
            if execution.done():
                return
            next_until = datetime.now(timezone.utc) + timedelta(seconds=self._lease_seconds)
            async with self._unit_of_work_factory() as uow:
                renewed = await uow.ingestion.renew_schedule_lease(schedule.id, previous, next_until)
                if renewed:
                    await uow.commit()
            if not renewed:
                raise RuntimeError("Scheduler lease was lost during catalog scan.")
            previous = next_until

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_due_once()
            except Exception:
                logger.exception("Unexpected ingestion scheduler polling failure")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._poll_seconds,
                )
            except TimeoutError:
                continue
