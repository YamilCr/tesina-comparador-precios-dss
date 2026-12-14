"""Entidad de dominio para auditar una corrida de scraping."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


VALID_SCRAPING_RUN_STATUSES = frozenset({"pending", "running", "succeeded", "partial", "failed"})


@dataclass
class ScrapingRun:
    """Registra el ciclo de vida de una ejecucion de scraping."""

    id: UUID
    scraping_source_id: UUID
    started_at: datetime
    status: str = "pending"
    finished_at: datetime | None = None
    items_scraped: int = 0
    items_loaded: int = 0
    error_message: str | None = None
    mode: str = "search"
    complete: bool = False

    def __post_init__(self) -> None:
        """Valida estado, contadores y orden temporal."""
        if self.status not in VALID_SCRAPING_RUN_STATUSES:
            raise ValueError(f"Invalid scraping run status: {self.status}.")
        if self.items_scraped < 0 or self.items_loaded < 0:
            raise ValueError("Scraping run counters cannot be negative.")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("Scraping run finished_at cannot be before started_at.")
        if self.error_message is not None:
            self.error_message = self.error_message.strip() or None

    def mark_running(self) -> None:
        """Marca la corrida como iniciada."""
        if self.status != "pending":
            raise ValueError("Only pending scraping runs can be started.")
        self.status = "running"

    def mark_succeeded(
        self,
        finished_at: datetime,
        items_scraped: int,
        items_loaded: int,
    ) -> None:
        """Marca la corrida como exitosa."""
        if self.status != "running":
            raise ValueError("Only running scraping runs can succeed.")
        if items_scraped < 0 or items_loaded < 0:
            raise ValueError("Scraping run counters cannot be negative.")
        if items_loaded > items_scraped:
            raise ValueError("Scraping run loaded items cannot exceed scraped items.")
        if finished_at < self.started_at:
            raise ValueError("Scraping run finished_at cannot be before started_at.")
        self.status = "succeeded"
        self.finished_at = finished_at
        self.items_scraped = items_scraped
        self.items_loaded = items_loaded
        self.error_message = None

    def mark_failed(self, finished_at: datetime, error_message: str) -> None:
        """Marca la corrida como fallida con un mensaje de error."""
        if self.status != "running":
            raise ValueError("Only running scraping runs can fail.")
        if finished_at < self.started_at:
            raise ValueError("Scraping run finished_at cannot be before started_at.")
        if not error_message or not error_message.strip():
            raise ValueError("Scraping run error message cannot be empty.")
        self.status = "failed"
        self.finished_at = finished_at
        self.error_message = error_message.strip()

    def mark_partial(self, finished_at: datetime, reason: str) -> None:
        if self.status != "running":
            raise ValueError("Only running scraping runs can be partial.")
        self.status = "partial"
        self.finished_at = finished_at
        self.complete = False
        self.error_message = reason[:2000]

    def record_loaded_items(self, items_loaded: int) -> None:
        """Updates the ETL outcome after a successful extraction has been processed."""
        if self.status not in {"running", "succeeded"}:
            raise ValueError("Only running or succeeded scraping runs can record loaded items.")
        if items_loaded < 0 or items_loaded > self.items_scraped:
            raise ValueError("Loaded item count must be between zero and scraped item count.")
        self.items_loaded = items_loaded
