"""Recovers missing usable prices through an audited fallback extraction."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from app.modules.catalog.domain.entities import Product
from app.modules.catalog.domain.ports import ProductSearchIndexPort
from app.modules.ingestion.application.dto import ConcurrentScrapingRefreshDTO
from app.modules.ingestion.domain.entities import ScrapingSource
from app.modules.ingestion.domain.ports import ScraperPort
from app.modules.prices.domain.services import PriceQualityPolicy
from app.shared.application import UnitOfWorkPort

from .concurrent_refresh_scraping_sources import ConcurrentRefreshScrapingSourcesUseCase


@dataclass(frozen=True)
class PriceRecoveryTarget:
    product: Product
    gtin: str | None


@dataclass(frozen=True)
class PriceRecoveryResult:
    available_product_ids: list[UUID]
    missing_product_ids: list[UUID]
    attempted_product_ids: list[UUID]
    refresh: ConcurrentScrapingRefreshDTO


class RecoverProductPricesUseCase:
    """Only invokes the fallback for products without an eligible selected offer."""

    def __init__(
        self,
        uow: UnitOfWorkPort,
        scraper_factory: Callable[[ScrapingSource, list[PriceRecoveryTarget]], ScraperPort | None],
        product_search_index: ProductSearchIndexPort | None = None,
    ) -> None:
        self._uow = uow
        self._scraper_factory = scraper_factory
        self._search_index = product_search_index

    async def execute(
        self,
        product_ids: list[UUID],
        source_ids: list[UUID],
        city_id: UUID,
        *,
        branch_ids: list[UUID] | None = None,
        refresh_missing: bool = True,
    ) -> PriceRecoveryResult:
        product_ids = list(dict.fromkeys(product_ids))
        async with self._uow as uow:
            city = await uow.cities.get_by_id(city_id)
            if city is None or city.name not in {"Comodoro Rivadavia", "Rada Tilly"}:
                raise ValueError("Price recovery only supports Comodoro Rivadavia and Rada Tilly.")
            sources = []
            for source_id in dict.fromkeys(source_ids):
                source = await uow.ingestion.get_source_by_id(source_id)
                if source is not None and source.active and source.branch_id is not None:
                    sources.append(source)
            supermarket_ids = {source.supermarket_id for source in sources}
            selected_branches = [
                branch.id for branch in await uow.branches.list_by_city(city_id)
                if branch.active and branch.supermarket_id in supermarket_ids
                and (branch_ids is None or branch.id in branch_ids)
            ]
            products = await uow.products.list_active_by_ids(product_ids)
            publications = [
                publication for product in products
                for publication in await uow.product_sources.find_by_product(product.id)
                if publication.active
            ]
        publications_by_id = {publication.id: publication for publication in publications}

        async def available_ids() -> set[UUID]:
            # Re-read publications after ETL, since the fallback may add a GTIN publication.
            async with self._uow as uow:
                for product in products:
                    for publication in await uow.product_sources.find_by_product(product.id):
                        if publication.active:
                            publications_by_id[publication.id] = publication
                prices = await uow.prices.find_for_basket(product_ids, selected_branches)
            eligible = PriceQualityPolicy().evaluate(
                [price for price in prices if price.product_source_id in publications_by_id
                 and publications_by_id[price.product_source_id].supermarket_id in supermarket_ids],
                as_of=datetime.now(timezone.utc),
            ).eligible
            return {publications_by_id[price.product_source_id].product_id for price in eligible}

        available = await available_ids()
        missing = [product for product in products if product.id not in available]
        refresh = ConcurrentScrapingRefreshDTO(results=[])
        attempted: list[UUID] = []
        if refresh_missing and missing and selected_branches:
            targets = [
                PriceRecoveryTarget(
                    product=product,
                    gtin=next((item.gtin for item in publications
                               if item.product_id == product.id and item.gtin), None),
                )
                for product in missing
            ]
            scrapers = {
                source.id: scraper for source in sources
                if (scraper := self._scraper_factory(source, targets)) is not None
            }
            if scrapers:
                refresh = await ConcurrentRefreshScrapingSourcesUseCase(
                    self._uow,
                    lambda source: scrapers[source.id],
                    max_concurrency=2,
                    timeout_seconds=45,
                    product_search_index=self._search_index,
                    create_missing_products=False,
                ).execute(list(scrapers))
                if any(not item.skipped for item in refresh.results):
                    attempted = [product.id for product in missing]
                available = await available_ids()
        return PriceRecoveryResult(
            available_product_ids=[item for item in product_ids if item in available],
            missing_product_ids=[item for item in product_ids if item not in available],
            attempted_product_ids=attempted,
            refresh=refresh,
        )
