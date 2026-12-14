"""Commands for automatic scraping schedule administration."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class CreateScrapingScheduleCommand:
    source_id: UUID
    name: str
    city: str
    interval_minutes: int
    queries: tuple[str, ...] = ()
    retry_delay_minutes: int = 5
    result_limit: int = 10
    timeout_seconds: int = 60
    next_run_at: datetime | None = None
    enabled: bool = True
    mode: str = "search"
    page_size: int = 50
    max_pages: int = 100
    max_products_per_run: int = 5000


@dataclass(frozen=True)
class UpdateScrapingScheduleCommand:
    schedule_id: UUID
    name: str | None = None
    queries: tuple[str, ...] | None = None
    city: str | None = None
    interval_minutes: int | None = None
    retry_delay_minutes: int | None = None
    result_limit: int | None = None
    timeout_seconds: int | None = None
    next_run_at: datetime | None = None
    enabled: bool | None = None
    mode: str | None = None
    page_size: int | None = None
    max_pages: int | None = None
    max_products_per_run: int | None = None

