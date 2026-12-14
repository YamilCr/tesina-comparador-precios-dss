"""Domain entity for an automatic scraping refresh schedule."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID


@dataclass
class ScrapingSchedule:
    """Defines when and how one configured source is refreshed."""

    id: UUID
    scraping_source_id: UUID
    name: str
    queries: tuple[str, ...]
    city: str
    interval_minutes: int
    retry_delay_minutes: int
    result_limit: int
    timeout_seconds: int
    next_run_at: datetime
    mode: str = "search"
    page_size: int = 50
    max_pages: int = 100
    max_products_per_run: int = 5000
    enabled: bool = True
    locked_until: datetime | None = None
    consecutive_failures: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        self.name = self.name.strip()
        self.city = self.city.strip()
        self.queries = self._normalize_queries(self.queries, required=self.mode == "search")
        if self.mode not in {"search", "full_catalog"}:
            raise ValueError("Invalid scraping schedule mode.")
        if not 1 <= self.page_size <= 50 or not 1 <= self.max_pages <= 1000:
            raise ValueError("Invalid catalog pagination limits.")
        if not 1 <= self.max_products_per_run <= 100000:
            raise ValueError("Invalid catalog product limit.")
        if self.mode == "full_catalog" and self.interval_minutes < 360:
            raise ValueError("Full catalog interval must be at least six hours.")
        if not self.name:
            raise ValueError("Scraping schedule name cannot be empty.")
        if not self.city:
            raise ValueError("Scraping schedule city cannot be empty.")
        if not 1 <= self.interval_minutes <= 10080:
            raise ValueError("Scraping schedule interval must be between 1 and 10080 minutes.")
        if not 1 <= self.retry_delay_minutes <= 1440:
            raise ValueError("Scraping schedule retry delay must be between 1 and 1440 minutes.")
        if not 1 <= self.result_limit <= 20:
            raise ValueError("Scraping schedule result limit must be between 1 and 20.")
        if not 1 <= self.timeout_seconds <= 7200:
            raise ValueError("Scraping schedule timeout must be between 1 and 7200 seconds.")
        if self.consecutive_failures < 0:
            raise ValueError("Scraping schedule failure count cannot be negative.")

    @staticmethod
    def _normalize_queries(queries: tuple[str, ...], *, required: bool = True) -> tuple[str, ...]:
        normalized = tuple(dict.fromkeys(query.strip() for query in queries if query.strip()))
        if (required and not 1 <= len(normalized) <= 5) or (not required and normalized):
            raise ValueError("Scraping schedule requires between one and five queries.")
        return normalized

    def update_configuration(
        self,
        *,
        name: str | None = None,
        queries: tuple[str, ...] | None = None,
        city: str | None = None,
        interval_minutes: int | None = None,
        retry_delay_minutes: int | None = None,
        result_limit: int | None = None,
        timeout_seconds: int | None = None,
        next_run_at: datetime | None = None,
        enabled: bool | None = None,
        mode: str | None = None,
        page_size: int | None = None,
        max_pages: int | None = None,
        max_products_per_run: int | None = None,
    ) -> None:
        """Updates administrative values and applies all domain validation again."""
        candidate = ScrapingSchedule(
            id=self.id,
            scraping_source_id=self.scraping_source_id,
            name=self.name if name is None else name,
            queries=self.queries if queries is None else queries,
            city=self.city if city is None else city,
            interval_minutes=(
                self.interval_minutes if interval_minutes is None else interval_minutes
            ),
            retry_delay_minutes=(
                self.retry_delay_minutes
                if retry_delay_minutes is None
                else retry_delay_minutes
            ),
            result_limit=self.result_limit if result_limit is None else result_limit,
            timeout_seconds=(
                self.timeout_seconds if timeout_seconds is None else timeout_seconds
            ),
            next_run_at=self.next_run_at if next_run_at is None else next_run_at,
            enabled=self.enabled if enabled is None else enabled,
            mode=self.mode if mode is None else mode,
            page_size=self.page_size if page_size is None else page_size,
            max_pages=self.max_pages if max_pages is None else max_pages,
            max_products_per_run=(self.max_products_per_run if max_products_per_run is None else max_products_per_run),
            locked_until=self.locked_until,
            consecutive_failures=self.consecutive_failures,
            created_at=self.created_at,
            updated_at=self.updated_at,
        )
        self.name = candidate.name
        self.queries = candidate.queries
        self.city = candidate.city
        self.interval_minutes = candidate.interval_minutes
        self.retry_delay_minutes = candidate.retry_delay_minutes
        self.result_limit = candidate.result_limit
        self.timeout_seconds = candidate.timeout_seconds
        self.next_run_at = candidate.next_run_at
        self.enabled = candidate.enabled
        self.mode = candidate.mode
        self.page_size = candidate.page_size
        self.max_pages = candidate.max_pages
        self.max_products_per_run = candidate.max_products_per_run

    def mark_succeeded(self, finished_at: datetime) -> None:
        """Schedules the regular interval after a successful refresh."""
        self.consecutive_failures = 0
        self.locked_until = None
        self.next_run_at = finished_at + timedelta(minutes=self.interval_minutes)
        self.updated_at = finished_at

    def mark_failed(self, finished_at: datetime) -> None:
        """Releases the lease and applies bounded exponential retry backoff."""
        self.consecutive_failures += 1
        multiplier = 2 ** min(self.consecutive_failures - 1, 3)
        retry_minutes = min(self.retry_delay_minutes * multiplier, self.interval_minutes)
        self.locked_until = None
        self.next_run_at = finished_at + timedelta(minutes=retry_minutes)
        self.updated_at = finished_at
