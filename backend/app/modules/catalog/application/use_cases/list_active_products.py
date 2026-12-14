"""Caso de uso para listar productos activos del catálogo."""

from uuid import UUID

from app.modules.catalog.application.commands import ProductListQuery
from app.modules.catalog.application.dto import ProductDTO
from app.shared.application import UnitOfWorkPort


class ListActiveProductsUseCase:
    """Lista productos activos sin conocer detalles de infraestructura."""

    def __init__(self, uow: UnitOfWorkPort) -> None:
        """Recibe el Unit of Work que provee los puertos de repositorio."""
        self._uow = uow

    async def execute(
        self,
        query: ProductListQuery | None = None,
        *,
        category_id: UUID | None = None,
        source_ids: list[UUID] | None = None,
        city_id: UUID | None = None,
        branch_ids: list[UUID] | None = None,
    ) -> list[ProductDTO]:
        """Aplica filtros antes de paginar, usando lotes acotados del catalogo."""
        query = query or ProductListQuery()
        if source_ids == [] or branch_ids == []:
            return []
        availability_filtered = any(
            value is not None for value in (source_ids, city_id, branch_ids)
        )
        async with self._uow as uow:
            if not availability_filtered and category_id is None:
                products = await uow.products.list_active(limit=query.limit, offset=query.offset)
                return [ProductDTO.from_entity(product) for product in products]

            products = []
            scan_offset = 0
            remaining_skip = query.offset
            # El offset publico corresponde a coincidencias, no a candidatos sin filtrar.
            while len(products) < query.limit:
                candidates = await uow.products.list_active(
                    limit=ProductListQuery.MAX_LIMIT,
                    offset=scan_offset,
                )
                if not candidates:
                    break
                matches = candidates
                if availability_filtered:
                    available_ids = await uow.products.available_product_ids(
                        [product.id for product in candidates],
                        source_ids=source_ids,
                        city_id=city_id,
                        branch_ids=branch_ids,
                    )
                    matches = [product for product in matches if product.id in available_ids]
                if category_id is not None:
                    matches = [product for product in matches if product.category_id == category_id]
                products.extend(matches[remaining_skip : remaining_skip + query.limit - len(products)])
                remaining_skip = max(0, remaining_skip - len(matches))
                scan_offset += len(candidates)
                if len(candidates) < ProductListQuery.MAX_LIMIT:
                    break
            return [ProductDTO.from_entity(product) for product in products]
