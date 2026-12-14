"""Deterministic relevance checks for broad supermarket search responses."""

import re
import unicodedata


QUERY_STOP_WORDS = frozenset(
    {"a", "al", "con", "de", "del", "el", "en", "la", "las", "los", "para", "por", "un", "una", "y"}
)
PRODUCT_FAMILIES = frozenset(
    {
        "leche",
        "aceite",
        "arroz",
        "yerba",
        "azucar",
        "harina",
        "cafe",
        "fideos",
        "agua",
        "gaseosa",
        "detergente",
        "lavandina",
        "jabon",
        "shampoo",
    }
)


def matches_query(*, query: str, name: str, brand: str | None = None) -> bool:
    """Requires every meaningful query token to appear in the name or brand."""
    required_tokens = _tokens(query) - QUERY_STOP_WORDS
    if not required_tokens:
        return True
    candidate_tokens = _tokens(" ".join(part for part in (name, brand) if part))
    if not required_tokens.issubset(candidate_tokens):
        return False
    words = _words(query)
    family = next((word for word in words if word not in QUERY_STOP_WORDS), "")
    if family in PRODUCT_FAMILIES:
        brand_words = _tokens(brand or "") - {family}
        name_words = [w for w in _words(name) if w not in QUERY_STOP_WORDS and w not in brand_words]
        # "Leche" is not a milk frother, a cookie or a chocolate containing milk.
        if not name_words or name_words[0] != family:
            return False
    return True


def _tokens(value: str) -> set[str]:
    return set(_words(value))


def _words(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    normalized = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    return re.findall(r"[a-z]+|\d+(?:\.\d+)?", normalized.replace(",", "."))


def clean_queries(queries: list[str]) -> list[str]:
    """Deduplicate equivalent queries while retaining qualifiers and original text."""
    unique = {}
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned:
            unique.setdefault(tuple(_words(cleaned)), cleaned)
    return list(unique.values())


def select_products(products: list[dict], query: str, limit: int) -> list[dict]:
    """Filter before limiting; retain source relevance order within matching products."""
    unique = {}
    for product in products:
        if matches_query(query=query, name=product["name"], brand=product.get("brand")):
            unique.setdefault(product["external_id"], product)
    return list(unique.values())[:limit]
