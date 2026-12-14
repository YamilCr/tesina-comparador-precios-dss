"""Bounded candidate retrieval and explicit, safe HTML search pagination."""

import logging
from html.parser import HTMLParser
from time import perf_counter
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

from .query_relevance import select_products

logger = logging.getLogger(__name__)


def candidate_windows(limit: int, *, query: str = "", margin: int = 1) -> tuple[int, int]:
    """Reduce named searches, keeping headroom for broad one-word searches.

    Preserve the previous candidate budget in at most two requests. The common
    case no longer downloads a minimum of ten products to return just one to three.
    Live comparisons showed that shrinking broad queries such as "leche" caused
    another request and more bytes. Multi-word queries can use smaller windows;
    the caller can retain a larger margin when the source needs it.
    """
    old_window = min(50, max(10, limit * 3))
    initial = (
        min(old_window, max(limit * margin, 2 * old_window - 50))
        if len(query.split()) > 1
        else old_window
    )
    budget = 2 * old_window
    return initial, min(50, budget - initial)


async def search_vtex(
    *, session, fetch, base_url, query, limit, normalize, channel=None, initial_margin=1
):
    started = perf_counter()
    candidates, seen = [], set()
    offset = 0
    for page, page_size in enumerate(candidate_windows(limit, query=query, margin=initial_margin)):
        params = {"ft": query, "_from": offset, "_to": offset + page_size - 1}
        if channel is not None:
            params["sc"] = channel
        data = await fetch(
            session,
            f"{base_url}/api/catalog_system/pub/products/search?{urlencode(params, quote_via=quote)}",
            context=f"search query={query!r} page={page}",
        )
        if not isinstance(data, list):
            raise RuntimeError("The catalog search returned an invalid product page.")
        for item in data:
            product = normalize(item)
            if product is not None and product["external_id"] not in seen:
                candidates.append(product)
                seen.add(product["external_id"])
        selected = select_products(candidates, query, limit)
        if len(selected) >= limit or len(data) < page_size:
            break
        offset += len(data)
    logger.info(
        "search source=%s query=%r candidates=%d accepted=%d pages=%d duration_ms=%.1f",
        base_url,
        query,
        len(candidates),
        len(selected),
        page + 1,
        (perf_counter() - started) * 1000,
    )
    return selected


class _NextLinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "a" and (
            "next" in (data.get("rel") or "").split() or "next" in (data.get("class") or "").split()
        ):
            if data.get("href"):
                self.links.append(data["href"])


def next_search_page(body: str, current_url: str) -> str | None:
    """Follow only explicit next links of the same search, never arbitrary URLs."""
    parser = _NextLinkParser()
    parser.feed(body)
    current = urlsplit(current_url)
    current_query = parse_qs(current.query)

    def search_path(path):
        # Magento uses both /result/ and /result/index/ for the same search route.
        if path.endswith("/catalogsearch/result/index/"):
            return path.removesuffix("index/")
        return path

    for link in parser.links:
        candidate = urlsplit(urljoin(current_url, link))
        if (candidate.scheme, candidate.netloc, search_path(candidate.path)) != (
            current.scheme,
            current.netloc,
            search_path(current.path),
        ):
            continue
        candidate_query = parse_qs(candidate.query)
        if current_query.get("q") != candidate_query.get("q"):
            continue
        if candidate.geturl() != current_url:
            return candidate.geturl()
    return None


def html_search_status(body: str, parsed_count: int) -> str:
    if parsed_count:
        return "products"
    parser = _VisibleTextParser()
    parser.feed(body)
    text = " ".join(parser.parts).casefold()
    if any(marker in text for marker in ("captcha", "verify you are human", "access denied")):
        return "blocked"
    if any(
        marker in text
        for marker in (
            "no results",
            "no se encontraron",
            "no hemos encontrado",
            "no encontramos",
            "sin resultados",
            "no obtuvo resultados",
            "no hay productos",
            "no tiene resultados",
            "no hay resultados",
            "no se han encontrado",
            "no coinciden con ningún",
        )
    ):
        return "empty"
    if "product-item-info" in body.casefold() or "id-codigo-producto" in body.casefold():
        return "unpriced"
    return "unrecognized"


class _VisibleTextParser(HTMLParser):
    """Ignore CAPTCHA configuration embedded in otherwise normal storefront scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skipped = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skipped += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skipped = max(0, self.skipped - 1)

    def handle_data(self, data):
        if not self.skipped:
            self.parts.append(data)
