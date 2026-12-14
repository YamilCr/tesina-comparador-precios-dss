"""Run the ingestion scheduler independently of the FastAPI process."""

import asyncio

from app.config import get_settings
from app.dependencies import get_product_search_index
from app.modules.ingestion.infrastructure.scheduler import ScrapingScheduler
from app.shared.infrastructure.database import async_session_factory
from app.shared.infrastructure.sqlalchemy_unit_of_work import SQLAlchemyUnitOfWork


async def main() -> None:
    settings = get_settings()
    scheduler = ScrapingScheduler(
        lambda: SQLAlchemyUnitOfWork(async_session_factory),
        poll_seconds=settings.ingestion_scheduler_poll_seconds,
        batch_size=settings.ingestion_scheduler_batch_size,
        max_concurrency=settings.ingestion_scheduler_max_concurrency,
        lease_seconds=settings.ingestion_scheduler_lease_seconds,
        product_search_index_factory=get_product_search_index,
    )
    await scheduler.start()
    try:
        await asyncio.Event().wait()
    finally:
        await scheduler.stop()


if __name__ == "__main__":
    asyncio.run(main())
