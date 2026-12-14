"""Fail-closed checks for the opt-in PostgreSQL integration database."""

import pytest

from app.tests.integration.conftest import _validated_test_database_url


APP_URL = "postgresql+asyncpg://user:secret@localhost:5432/price_dss"


def test_accepts_separate_postgres_test_database():
    test_url = "postgresql+asyncpg://user:secret@localhost:5432/dss-db-test"
    assert _validated_test_database_url(test_url, APP_URL) == test_url


@pytest.mark.parametrize(
    "test_url",
    [
        APP_URL,
        "postgresql+asyncpg://user:secret@localhost:5432/price_dss_backup",
        "sqlite+aiosqlite:///./price_dss_test.db",
    ],
)
def test_rejects_non_test_or_non_postgres_database(test_url):
    with pytest.raises(ValueError):
        _validated_test_database_url(test_url, APP_URL)


def test_rejects_same_database_even_with_different_credentials():
    with pytest.raises(ValueError, match="base principal"):
        _validated_test_database_url(
            "postgresql+asyncpg://other:secret@localhost/dss-db-test",
            "postgresql+asyncpg://user:secret@localhost:5432/dss-db-test",
        )
