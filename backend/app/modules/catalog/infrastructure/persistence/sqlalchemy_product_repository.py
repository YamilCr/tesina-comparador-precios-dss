"""Adaptador SQLAlchemy asíncrono para el puerto de productos normalizados."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.entities import Product
from app.modules.catalog.domain.ports import ProductRepositoryPort

from .mappers import product_entity_to_model, product_model_to_entity
from .search_matching import matches_product_name_query
from .sqlalchemy_models import ProductModel, ProductSourceModel


class SQLAlchemyProductRepository(ProductRepositoryPort):
    """Implementa el acceso a productos mediante una sesión SQLAlchemy asíncrona."""

    def __init__(self, session: AsyncSession) -> None:
        """Recibe una sesión cuyo ciclo de vida pertenece a la capa llamadora."""
        self._session = session

    async def get_by_id(self, product_id: UUID) -> Product | None:
        """Obtiene un producto por identificador."""
        model = await self._session.get(ProductModel, product_id)
        return product_model_to_entity(model) if model is not None else None

    async def get_by_internal_code(self, internal_code: str) -> Product | None:
        """Obtiene un producto por su código interno."""
        model = await self._session.scalar(
            select(ProductModel).where(ProductModel.codigo_interno == internal_code)
        )
        return product_model_to_entity(model) if model is not None else None

    async def search_by_name(self, query: str, limit: int = 20) -> list[Product]:
        """Busca productos activos por terminos completos del nombre normalizado."""
        models = await self._session.scalars(
            select(ProductModel)
            .where(ProductModel.activo.is_(True))
            .order_by(ProductModel.nombre_normalizado)
            .limit(1000)
        )
        return [
            product_model_to_entity(model)
            for model in models.all()
            if matches_product_name_query(name=model.nombre_normalizado, query=query)
        ][:limit]

    async def list_active(self, limit: int = 100, offset: int = 0) -> list[Product]:
        """Lista productos activos con paginación básica."""
        models = await self._session.scalars(
            select(ProductModel)
            .where(ProductModel.activo.is_(True))
            .order_by(ProductModel.nombre_normalizado, ProductModel.id)
            .limit(limit)
            .offset(offset)
        )
        return [product_model_to_entity(model) for model in models.all()]

    async def list_active_by_ids(self, product_ids: list[UUID]) -> list[Product]:
        """Lista productos activos por ids y conserva el orden recibido."""
        ordered_ids = list(dict.fromkeys(product_ids))
        if not ordered_ids:
            return []
        models = await self._session.scalars(
            select(ProductModel).where(
                ProductModel.activo.is_(True),
                ProductModel.id.in_(ordered_ids),
            )
        )
        products_by_id = {model.id: product_model_to_entity(model) for model in models.all()}
        return [
            products_by_id[product_id]
            for product_id in ordered_ids
            if product_id in products_by_id
        ]

    async def available_product_ids(
        self,
        product_ids: list[UUID],
        *,
        source_ids: list[UUID] | None = None,
        city_id: UUID | None = None,
        branch_ids: list[UUID] | None = None,
    ) -> set[UUID]:
        """Filters catalog products by active scraping sources and priced branches."""
        if not product_ids:
            return set()
        from app.modules.ingestion.infrastructure.persistence import ScrapingSourceModel
        from app.modules.prices.infrastructure.persistence import PriceModel
        from app.modules.supermarkets.infrastructure.persistence import BranchModel

        statement = (
            select(ProductSourceModel.producto_id)
            .join(PriceModel, PriceModel.producto_fuente_id == ProductSourceModel.id)
            .join(BranchModel, BranchModel.id == PriceModel.sucursal_id)
            .join(
                ScrapingSourceModel,
                ScrapingSourceModel.supermercado_id == ProductSourceModel.supermercado_id,
            )
            .where(
                ProductSourceModel.producto_id.in_(product_ids),
                ProductSourceModel.activo.is_(True),
                PriceModel.disponible.is_(True),
                BranchModel.activo.is_(True),
                ScrapingSourceModel.activo.is_(True),
            )
            .distinct()
        )
        if source_ids is not None:
            if not source_ids:
                return set()
            statement = statement.where(ScrapingSourceModel.id.in_(source_ids))
        if city_id is not None:
            statement = statement.where(BranchModel.ciudad_id == city_id)
        if branch_ids is not None:
            if not branch_ids:
                return set()
            statement = statement.where(BranchModel.id.in_(branch_ids))
        return set((await self._session.scalars(statement)).all())

    async def find_identity_candidates(self, name: str, brand: str | None, limit: int = 200,
                                       unit_measure: str | None = None, net_content=None) -> list[Product]:
        tokens = [token for token in name.split() if len(token) >= 4][:2]
        if not tokens:
            return []
        statement = select(ProductModel).where(ProductModel.activo.is_(True))
        if unit_measure is not None and net_content is not None:
            statement = statement.where(ProductModel.unidad_medida == unit_measure,
                                        ProductModel.contenido_neto == net_content)
        else:
            statement = statement.where(or_(*(ProductModel.nombre_normalizado.ilike(f"%{token}%") for token in tokens)))
        models = await self._session.scalars(
            statement
            .order_by(ProductModel.nombre_normalizado, ProductModel.id)
            .limit(limit + 1)
        )
        return [product_model_to_entity(model) for model in models.all()]

    async def save(self, product: Product) -> Product:
        """Crea o actualiza un producto sin confirmar la transacción."""
        model = await self._session.get(ProductModel, product.id)
        if model is None:
            model = product_entity_to_model(product)
            self._session.add(model)
        else:
            model.categoria_id = product.category_id
            model.marca_id = product.brand_id
            model.nombre_normalizado = product.normalized_name
            model.descripcion = product.description
            model.unidad_medida = product.unit_measure
            model.contenido_neto = product.net_content
            model.codigo_interno = product.internal_code
            model.image_url = product.image_url
            model.activo = product.active

        await self._session.flush()
        return product_model_to_entity(model)
