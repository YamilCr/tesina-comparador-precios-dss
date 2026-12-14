"""Streaming contract for a complete external catalog traversal."""

from typing import AsyncIterator, Protocol, runtime_checkable


@runtime_checkable
class CatalogScraperPort(Protocol):
    catalog_complete: bool
    catalog_stop_reason: str | None

    def scan_catalog(
        self, *, page_size: int, max_pages: int, max_products_per_run: int,
    ) -> AsyncIterator[list[dict]]:
        """Yields bounded pages and reports whether all categories were exhausted."""
