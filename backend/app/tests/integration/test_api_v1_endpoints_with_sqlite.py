"""Pruebas HTTP de integración usando SQLite async y UnitOfWork real."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.dependencies import get_product_search_index
from app.main import app
from app.modules.catalog.domain.ports import ProductSearchHit
from app.modules.catalog.application.commands import ProductListQuery
from app.modules.catalog.infrastructure.persistence import ProductModel
from app.modules.ingestion.application.commands import CreateScrapingSourceCommand
from app.modules.ingestion.application.use_cases import CreateScrapingSourceUseCase
from app.shared.infrastructure import SQLAlchemyUnitOfWork

from .conftest import ASGIResponse, IntegrationSeedData


@pytest.mark.asyncio
async def test_catalog_and_reference_endpoints_use_real_sqlite_data(
    sqlite_uow_override: None,
    asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData,
) -> None:
    """Verifica endpoints de catálogo y referencias contra una base real temporal."""
    products_response: ASGIResponse = await asgi_request(
        "GET",
        "/api/v1/catalog/products",
        query={"q": "coca"},
    )
    categories_response: ASGIResponse = await asgi_request("GET", "/api/v1/catalog/categories")
    supermarkets_response: ASGIResponse = await asgi_request("GET", "/api/v1/supermarkets")
    branches_response: ASGIResponse = await asgi_request("GET", "/api/v1/branches")

    assert products_response.status_code == 200
    products_payload = products_response.json()
    assert products_payload["pagination"]["count"] == 1
    assert products_payload["items"][0]["id"] == str(seed_data.coca_product_id)
    assert products_payload["items"][0]["category_name"] == "Bebidas"
    assert products_payload["items"][0]["brand_name"] == "Coca Cola"

    assert categories_response.status_code == 200
    assert categories_response.json()["items"][0]["name"] == "Bebidas"

    cities_response: ASGIResponse = await asgi_request("GET", "/api/v1/locations/cities")
    assert cities_response.status_code == 200
    assert cities_response.json()["items"][0]["province_name"] == "Chubut"

    assert supermarkets_response.status_code == 200
    assert {item["name"] for item in supermarkets_response.json()["items"]} == {
        "La Anónima",
        "Carrefour",
    }

    assert branches_response.status_code == 200
    branches_payload = branches_response.json()
    assert branches_payload["pagination"]["count"] == 2
    assert {item["id"] for item in branches_payload["items"]} == {
        str(seed_data.la_branch_id),
        str(seed_data.carrefour_branch_id),
    }


@pytest.mark.asyncio
async def test_catalog_product_search_uses_semantic_candidates_as_discovery(
    sqlite_uow_override: None,
    asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData,
) -> None:
    """Verifica que el endpoint fusione candidatos semánticos sin cambiar el contrato."""
    app.dependency_overrides[get_product_search_index] = lambda: _FakeSearchIndex(
        [ProductSearchHit(seed_data.coca_product_id, 0.84)]
    )

    response: ASGIResponse = await asgi_request(
        "GET",
        "/api/v1/catalog/products",
        query={"q": "cocacola"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["pagination"]["count"] == 1
    assert payload["items"][0]["id"] == str(seed_data.coca_product_id)
    assert "semantic_score" not in payload["items"][0]


@pytest.mark.asyncio
async def test_price_endpoints_use_real_sqlite_data(
    sqlite_uow_override: None,
    asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData,
) -> None:
    """Verifica precios vigentes, historial y comparación con repositorios reales."""
    current_response: ASGIResponse = await asgi_request(
        "GET",
        "/api/v1/prices/current",
        query={
            "product_id": str(seed_data.coca_product_id),
            "as_of": seed_data.observed_at.isoformat(),
        },
    )
    history_response: ASGIResponse = await asgi_request(
        "GET",
        "/api/v1/prices/history",
        query={
            "product_source_id": str(seed_data.la_coca_source_id),
            "branch_id": str(seed_data.la_branch_id),
        },
    )
    compare_response: ASGIResponse = await asgi_request(
        "GET",
        "/api/v1/prices/compare",
        query={
            "product_ids": [
                str(seed_data.coca_product_id),
                str(seed_data.milk_product_id),
            ],
            "as_of": seed_data.observed_at.isoformat(),
        },
    )
    compare_by_supermarket_response: ASGIResponse = await asgi_request(
        "GET",
        "/api/v1/prices/compare",
        query={
            "product_ids": [
                str(seed_data.coca_product_id),
                str(seed_data.milk_product_id),
            ],
            "supermarket_id": str(seed_data.la_anonima_id),
            "as_of": seed_data.observed_at.isoformat(),
        },
    )

    assert current_response.status_code == 200
    current_payload = current_response.json()
    assert current_payload["count"] == 2
    assert {item["amount"] for item in current_payload["items"]} == {"2600.00", "2500.00"}
    assert all(item["available"] is True for item in current_payload["items"])

    assert history_response.status_code == 200
    history_payload = history_response.json()
    assert history_payload["count"] == 2
    assert [item["id"] for item in history_payload["items"]] == [
        str(seed_data.la_coca_current_price_id),
        str(seed_data.la_coca_old_price_id),
    ]

    assert compare_response.status_code == 200
    compare_payload = compare_response.json()
    assert compare_payload["count"] == 4
    assert {item["product_id"] for item in compare_payload["items"]} == {
        str(seed_data.coca_product_id),
        str(seed_data.milk_product_id),
    }

    assert compare_by_supermarket_response.status_code == 200
    compare_by_supermarket_payload = compare_by_supermarket_response.json()
    assert compare_by_supermarket_payload["count"] == 2
    assert {item["supermarket_id"] for item in compare_by_supermarket_payload["items"]} == {
        str(seed_data.la_anonima_id)
    }


@pytest.mark.asyncio
async def test_ranking_endpoint_uses_real_sqlite_seed(
    sqlite_uow_override: None,
    asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData,
) -> None:
    """Verifica el ranking DSS usando datos reales cargados en SQLite temporal."""
    response: ASGIResponse = await asgi_request(
        "POST",
        "/api/v1/decisions/ranking",
        json_body={
            "origin_latitude": "-45.8641",
            "origin_longitude": "-67.4966",
            "items": [
                {"product_id": str(seed_data.coca_product_id), "quantity": "1"},
                {"product_id": str(seed_data.milk_product_id), "quantity": "1"},
            ],
            "as_of": seed_data.observed_at.isoformat(),
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 2
    assert payload["incomplete_count"] == 0
    assert payload["incomplete_branches"] == []
    assert payload["quality"]["eligible_price_count"] == 4
    assert payload["weights"] == {"price": "0.7", "distance": "0.3"}
    assert {Decimal(item["saving"]) for item in payload["ranking"]} == {Decimal("0"), Decimal("50")}
    assert all(len(item["score"].split(".")[1]) == 12 for item in payload["ranking"])
    assert [item["position"] for item in payload["ranking"]] == [1, 2]
    assert {item["total_cost"] for item in payload["ranking"]} == {"4050.00", "4000.00"}


@pytest.mark.asyncio
@pytest.mark.parametrize("weights,winner", [
    ({"price": "1", "distance": "0"}, "carrefour"),
    ({"price": "0", "distance": "1"}, "la_anonima"),
])
async def test_ranking_endpoint_applies_two_explicit_weights(
    sqlite_uow_override: None, asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData, weights: dict, winner: str,
) -> None:
    response = await asgi_request("POST", "/api/v1/decisions/ranking", json_body={
        "origin_latitude": "-45.8641", "origin_longitude": "-67.4966",
        "items": [
            {"product_id": str(seed_data.coca_product_id), "quantity": "1"},
            {"product_id": str(seed_data.milk_product_id), "quantity": "1"},
        ],
        "as_of": seed_data.observed_at.isoformat(), "weights": weights,
    })
    assert response.status_code == 200
    data = response.json()
    assert data["weights"] == weights
    expected_id = seed_data.carrefour_id if winner == "carrefour" else seed_data.la_anonima_id
    assert data["ranking"][0]["branch"]["supermarket_id"] == str(expected_id)
    assert all("saving" in item for item in data["ranking"])


@pytest.mark.asyncio
@pytest.mark.parametrize("weights", [
    {"price": "0.6", "distance": "0.3", "saving": "0.1"},
    {"price": "0.7"},
    {"price": "NaN", "distance": "0.3"},
    {"price": "0.7", "distance": "0.2"},
])
async def test_ranking_endpoint_rejects_invalid_weights(
    asgi_request: Callable[..., Any], seed_data: IntegrationSeedData, weights: dict,
) -> None:
    response = await asgi_request("POST", "/api/v1/decisions/ranking", json_body={
        "city_id": str(seed_data.city_id),
        "items": [{"product_id": str(seed_data.coca_product_id), "quantity": "1"}],
        "weights": weights,
    })
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_catalog_search_respects_active_source_city_and_branch_filters(
    sqlite_uow_override: None,
    sqlite_session_factory,
    asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData,
) -> None:
    uow = SQLAlchemyUnitOfWork(sqlite_session_factory)
    active_source = await CreateScrapingSourceUseCase(uow).execute(
        CreateScrapingSourceCommand(
            supermarket_id=seed_data.la_anonima_id,
            name="Active search source",
            base_url="https://example.test/active",
            branch_id=seed_data.la_branch_id,
            active=True,
        )
    )
    inactive_source = await CreateScrapingSourceUseCase(uow).execute(
        CreateScrapingSourceCommand(
            supermarket_id=seed_data.carrefour_id,
            name="Inactive search source",
            base_url="https://example.test/inactive",
            branch_id=seed_data.carrefour_branch_id,
            active=False,
        )
    )

    active_response = await asgi_request(
        "GET",
        "/api/v1/catalog/products",
        query={
            "q": "coca",
            "source_ids": [str(active_source.id)],
            "city_id": str(seed_data.city_id),
            "branch_ids": [str(seed_data.la_branch_id)],
        },
    )
    inactive_response = await asgi_request(
        "GET",
        "/api/v1/catalog/products",
        query={
            "q": "coca",
            "source_ids": [str(inactive_source.id)],
            "city_id": str(seed_data.city_id),
            "branch_ids": [str(seed_data.carrefour_branch_id)],
        },
    )
    initial_list_response = await asgi_request(
        "GET",
        "/api/v1/catalog/products",
        query={
            "source_ids": [str(active_source.id)],
            "city_id": str(seed_data.city_id),
            "branch_ids": [str(seed_data.la_branch_id)],
        },
    )

    assert active_response.status_code == 200
    assert [item["id"] for item in active_response.json()["items"]] == [
        str(seed_data.coca_product_id)
    ]
    assert inactive_response.status_code == 200
    assert inactive_response.json()["items"] == []
    assert initial_list_response.status_code == 200
    assert str(seed_data.coca_product_id) in {
        item["id"] for item in initial_list_response.json()["items"]
    }


@pytest.mark.asyncio
async def test_filtered_catalog_paginates_matches_beyond_first_batch(
    sqlite_uow_override: None,
    sqlite_session_factory,
    asgi_request: Callable[..., Any],
    seed_data: IntegrationSeedData,
) -> None:
    """A filtered page must not stop at the first 500 unpriced products."""
    async with sqlite_session_factory() as session:
        session.add_all([
            ProductModel(
                id=uuid4(),
                nombre_normalizado=f"A unpriced product {index:04d}",
                activo=True,
            )
            for index in range(ProductListQuery.MAX_LIMIT + 1)
        ])
        await session.commit()

    source = await CreateScrapingSourceUseCase(
        SQLAlchemyUnitOfWork(sqlite_session_factory)
    ).execute(
        CreateScrapingSourceCommand(
            supermarket_id=seed_data.la_anonima_id,
            name="Paginated search source",
            base_url="https://example.test/paginated",
            branch_id=seed_data.la_branch_id,
            active=True,
        )
    )
    filters = {
        "source_ids": [str(source.id)],
        "city_id": str(seed_data.city_id),
        "branch_ids": [str(seed_data.la_branch_id)],
        "category_id": str(seed_data.category_id),
        "page_size": 1,
    }
    for page, expected_ids in (
        (1, [str(seed_data.coca_product_id)]),
        (2, [str(seed_data.milk_product_id)]),
        (3, []),
    ):
        response = await asgi_request(
            "GET", "/api/v1/catalog/products", query={**filters, "page": page}
        )
        assert response.status_code == 200
        assert [item["id"] for item in response.json()["items"]] == expected_ids

    wrong_city = await asgi_request(
        "GET", "/api/v1/catalog/products", query={**filters, "city_id": str(uuid4())}
    )
    assert wrong_city.status_code == 200
    assert wrong_city.json()["items"] == []

    wrong_branch = await asgi_request(
        "GET", "/api/v1/catalog/products",
        query={**filters, "branch_ids": [str(seed_data.carrefour_branch_id)]},
    )
    assert wrong_branch.status_code == 200
    assert wrong_branch.json()["items"] == []


class _FakeSearchIndex:
    def __init__(self, hits: list[ProductSearchHit]) -> None:
        self._hits = hits

    async def search(self, query: str, top_k: int) -> list[ProductSearchHit]:
        return self._hits[:top_k]
