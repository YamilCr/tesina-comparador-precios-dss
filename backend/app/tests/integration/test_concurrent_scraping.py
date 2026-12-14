"""Integration coverage for bounded concurrent extraction and serialized ETL loading."""

import asyncio
from dataclasses import dataclass

import pytest

from app.modules.ingestion.application.commands import CreateScrapingSourceCommand, StartScrapingRunCommand
from app.modules.ingestion.application.use_cases import (
    ConcurrentRefreshScrapingSourcesUseCase,
    CreateScrapingSourceUseCase,
    StartScrapingRunUseCase,
)
from app.modules.ingestion.domain.ports import ScraperPort
from app.shared.infrastructure import SQLAlchemyUnitOfWork

from .conftest import IntegrationSeedData


@dataclass
class ConcurrencyTracker:
    active: int = 0
    maximum: int = 0


class DelayedScraper(ScraperPort):
    def __init__(
        self,
        tracker: ConcurrencyTracker,
        *,
        external_id: str,
        delay: float = 0.04,
        fails: bool = False,
    ) -> None:
        self._tracker = tracker
        self._external_id = external_id
        self._delay = delay
        self._fails = fails

    async def scrape(self) -> list[dict]:
        self._tracker.active += 1
        self._tracker.maximum = max(self._tracker.maximum, self._tracker.active)
        try:
            await asyncio.sleep(self._delay)
            if self._fails:
                raise RuntimeError("Remote source unavailable")
            return [
                {
                    "external_id": self._external_id,
                    "name": "Coca Cola Sabor Original 2.25 L",
                    "price": "3200",
                    "presentation": "2.25 L",
                    "url": f"https://example.test/{self._external_id}",
                }
            ]
        finally:
            self._tracker.active -= 1


@pytest.mark.asyncio
async def test_concurrent_refresh_bounds_network_work_and_preserves_partial_results(
    sqlite_session_factory,
    seed_data: IntegrationSeedData,
) -> None:
    unit_of_work = SQLAlchemyUnitOfWork(sqlite_session_factory)
    create_source = CreateScrapingSourceUseCase(unit_of_work)
    first = await create_source.execute(
        CreateScrapingSourceCommand(
            supermarket_id=seed_data.la_anonima_id,
            name="Concurrent La Anonima",
            base_url="https://example.test/la",
            branch_id=seed_data.la_branch_id,
        )
    )
    second = await create_source.execute(
        CreateScrapingSourceCommand(
            supermarket_id=seed_data.carrefour_id,
            name="Concurrent Carrefour",
            base_url="https://example.test/carrefour",
            branch_id=seed_data.carrefour_branch_id,
        )
    )
    third = await create_source.execute(
        CreateScrapingSourceCommand(
            supermarket_id=seed_data.la_anonima_id,
            name="Concurrent failure",
            base_url="https://example.test/failure",
            branch_id=seed_data.la_branch_id,
        )
    )
    tracker = ConcurrencyTracker()
    scrapers = {
        first.id: DelayedScraper(tracker, external_id="LA-COCA-225"),
        second.id: DelayedScraper(tracker, external_id="CAR-COCA-225"),
        third.id: DelayedScraper(tracker, external_id="FAIL-COCA", fails=True),
    }

    refresh = await ConcurrentRefreshScrapingSourcesUseCase(
        unit_of_work,
        lambda source: scrapers[source.id],
        max_concurrency=2,
        timeout_seconds=1,
    ).execute([first.id, second.id, third.id])

    assert tracker.maximum == 2
    results = {result.source_id: result for result in refresh.results}
    assert results[first.id].run.status == "succeeded"
    assert results[first.id].load is not None
    assert results[second.id].run.status == "succeeded"
    assert results[second.id].load is not None
    assert results[third.id].run.status == "failed"
    assert results[third.id].load is None
    assert results[third.id].error_message == "Remote source unavailable"


async def _sources(uow, seed):
    create = CreateScrapingSourceUseCase(uow)
    return [await create.execute(CreateScrapingSourceCommand(
        supermarket_id=supermarket,
        name=name,
        base_url="https://example.test",
        branch_id=branch,
    )) for supermarket, name, branch in (
        (seed.la_anonima_id, "Batch LA", seed.la_branch_id),
        (seed.carrefour_id, "Batch Carrefour", seed.carrefour_branch_id),
    )]


@pytest.mark.asyncio
@pytest.mark.parametrize("busy_position", [0, 1])
async def test_busy_source_is_skipped_without_aborting_free_source(
    sqlite_session_factory, seed_data, busy_position,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    sources = await _sources(uow, seed_data)
    busy = sources[busy_position]
    active_run = await StartScrapingRunUseCase(uow).execute(StartScrapingRunCommand(busy.id))
    called = []

    def factory(source):
        called.append(source.id)
        return DelayedScraper(ConcurrencyTracker(), external_id="FREE-COCA")

    result = await ConcurrentRefreshScrapingSourcesUseCase(uow, factory).execute(
        [source.id for source in sources]
    )
    by_source = {item.source_id: item for item in result.results}
    assert by_source[busy.id].skipped is True
    assert by_source[busy.id].run.id == active_run.id
    assert by_source[busy.id].error_message is None
    free = sources[1 - busy_position]
    assert called == [free.id]
    assert by_source[free.id].run.status == "succeeded"
    async with uow as read:
        assert len(await read.ingestion.list_runs(busy.id)) == 1
        assert (await read.ingestion.find_open_run(busy.id)).id == active_run.id
        assert await read.ingestion.find_open_run(free.id) is None


@pytest.mark.asyncio
async def test_failed_batch_start_rolls_back_all_new_runs(
    sqlite_session_factory, seed_data, monkeypatch,
):
    from app.modules.ingestion.infrastructure.persistence import SQLAlchemyIngestionRepository

    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    first, second = await _sources(uow, seed_data)
    save = SQLAlchemyIngestionRepository.save_run

    async def fail_second(self, run):
        if run.scraping_source_id == second.id:
            raise RuntimeError("Injected failure during batch startup")
        return await save(self, run)

    monkeypatch.setattr(SQLAlchemyIngestionRepository, "save_run", fail_second)
    with pytest.raises(RuntimeError, match="Injected failure"):
        await ConcurrentRefreshScrapingSourcesUseCase(uow, lambda _: None).execute(
            [first.id, second.id]
        )
    async with uow as read:
        assert await read.ingestion.list_runs() == []


@pytest.mark.asyncio
async def test_cancelled_batch_closes_only_its_own_runs(sqlite_session_factory, seed_data):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    first, busy = await _sources(uow, seed_data)
    busy_run = await StartScrapingRunUseCase(uow).execute(StartScrapingRunCommand(busy.id))
    entered = asyncio.Event()

    class WaitingScraper(ScraperPort):
        async def scrape(self):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(ConcurrentRefreshScrapingSourcesUseCase(
        uow, lambda _: WaitingScraper(),
    ).execute([first.id, busy.id]))
    await asyncio.wait_for(entered.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with uow as read:
        runs = await read.ingestion.list_runs(first.id)
        assert len(runs) == 1
        assert runs[0].status == "failed"
        assert "interrupted" in runs[0].error_message
        assert runs[0].finished_at is not None
        assert await read.ingestion.find_open_run(first.id) is None
        assert (await read.ingestion.find_open_run(busy.id)).id == busy_run.id


@pytest.mark.asyncio
async def test_simultaneous_starts_create_only_one_open_run(sqlite_session_factory, seed_data):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source, _ = await _sources(uow, seed_data)
    results = await asyncio.gather(*(
        StartScrapingRunUseCase(SQLAlchemyUnitOfWork(sqlite_session_factory)).execute(
            StartScrapingRunCommand(source.id)
        ) for _ in range(2)
    ), return_exceptions=True)
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, ValueError) for result in results) == 1
    async with uow as read:
        assert len(await read.ingestion.list_runs(source.id)) == 1


@pytest.mark.asyncio
async def test_overlapping_batches_do_not_scrape_same_source_twice(
    sqlite_session_factory, seed_data,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source, _ = await _sources(uow, seed_data)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    class WaitingScraper(ScraperPort):
        async def scrape(self):
            calls.append(source.id)
            entered.set()
            await release.wait()
            return []

    first = asyncio.create_task(ConcurrentRefreshScrapingSourcesUseCase(
        uow, lambda _: WaitingScraper(),
    ).execute([source.id]))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        second = await ConcurrentRefreshScrapingSourcesUseCase(
            SQLAlchemyUnitOfWork(sqlite_session_factory), lambda _: WaitingScraper(),
        ).execute([source.id])
        assert second.results[0].skipped is True
    finally:
        release.set()
        await first
    assert calls == [source.id]
    async with uow as read:
        runs = await read.ingestion.list_runs(source.id)
        assert len(runs) == 1
        assert runs[0].status == "succeeded"


@pytest.mark.asyncio
async def test_refresh_endpoint_returns_200_for_busy_sources(
    sqlite_uow_override, sqlite_session_factory, seed_data, asgi_request,
):
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    source, _ = await _sources(uow, seed_data)
    run = await StartScrapingRunUseCase(uow).execute(StartScrapingRunCommand(source.id))
    response = await asgi_request(
        "POST", "/api/v1/ingestion/sources/refresh-concurrently",
        json_body={"source_ids": [str(source.id)], "queries": ["coca"]},
    )
    assert response.status_code == 200
    assert response.json()["results"][0]["skipped"] is True
    assert response.json()["results"][0]["run"]["id"] == str(run.id)
