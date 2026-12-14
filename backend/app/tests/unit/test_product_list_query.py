"""Boundary checks for catalog pagination limits."""

import pytest

from app.modules.catalog.application.commands import ProductListQuery


@pytest.mark.parametrize("limit", [1, 20, ProductListQuery.MAX_LIMIT])
def test_product_list_query_accepts_valid_limits(limit: int) -> None:
    assert ProductListQuery(limit=limit).limit == limit


@pytest.mark.parametrize("limit", [0, -1, ProductListQuery.MAX_LIMIT + 1])
def test_product_list_query_rejects_invalid_limits(limit: int) -> None:
    with pytest.raises(ValueError, match="Product list limit"):
        ProductListQuery(limit=limit)
