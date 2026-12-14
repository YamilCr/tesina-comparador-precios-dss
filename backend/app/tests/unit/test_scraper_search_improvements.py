"""Search quality, bounded work and metadata isolation without external requests."""

import asyncio
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import aiohttp
from aiohttp import web
import pytest
from yarl import URL

from app.modules.ingestion.infrastructure.scrapers import (
    CarrefourScraper,
    ChangoMasScraper,
    CoopeScraper,
    JumboScraper,
    LaAnonimaScraper,
    MaxiconsumoScraper,
)
from app.modules.ingestion.infrastructure.scrapers import metadata_cache, vtex_region, jumbo_scraper
from app.modules.ingestion.infrastructure.scrapers import la_anonima_scraper, maxiconsumo_scraper
from app.modules.ingestion.infrastructure.scrapers.http_metrics import make_trace
from app.modules.ingestion.infrastructure.scrapers.query_relevance import (
    clean_queries,
    matches_query,
)
from app.modules.ingestion.infrastructure.scrapers.search_support import (
    candidate_windows,
    html_search_status,
    next_search_page,
    search_vtex,
)
from app.modules.ingestion.infrastructure.scrapers.vtex_catalog import leaf_category_paths


@pytest.mark.parametrize(
    "name,brand,expected",
    [
        ("Leche entera 1 L", None, True),
        ("La Serenísima Leche descremada", "La Serenísima", True),
        ("Batidor de leche", None, False),
        ("Chocolate con leche", None, False),
        ("Crema de leche", None, False),
    ],
)
def test_milk_query_distinguishes_product_from_ingredient(name, brand, expected):
    assert matches_query(query="leche", name=name, brand=brand) is expected


def test_query_qualifiers_survive_normalization_and_deduplication():
    assert clean_queries(["  CAFÉ  ", "cafe", "leche sin lactosa", "leche lactosa", " "]) == [
        "CAFÉ",
        "leche sin lactosa",
        "leche lactosa",
    ]
    assert not matches_query(query="leche sin lactosa", name="Leche con lactosa")
    assert matches_query(query="leche sin lactosa", name="Leche sin lactosa")


@pytest.mark.parametrize(
    "adapter",
    [
        CarrefourScraper,
        ChangoMasScraper,
        CoopeScraper,
        JumboScraper,
        LaAnonimaScraper,
        MaxiconsumoScraper,
    ],
)
def test_all_sources_deduplicate_equivalent_queries(adapter):
    assert adapter([" Leche ", "LECHE", "leche sin lactosa"])._queries == [
        "Leche",
        "leche sin lactosa",
    ]


@pytest.mark.asyncio
async def test_vtex_filters_before_limit_and_encodes_spaces_for_the_storefront():
    calls = []

    async def fetch(session, url, **kwargs):
        calls.append(url)
        return [
            {"external_id": "bad", "name": "Chocolate con leche"},
            {"external_id": "good", "name": "Leche entera"},
        ]

    products = await search_vtex(
        session=None,
        fetch=fetch,
        base_url="https://source.test",
        query="leche entera",
        limit=1,
        normalize=lambda x: x,
        channel="32",
    )
    assert [p["external_id"] for p in products] == ["good"]
    assert len(calls) == 1
    assert "ft=leche%20entera" in calls[0]
    assert parse_qs(urlsplit(calls[0]).query)["sc"] == ["32"]


@pytest.mark.asyncio
async def test_vtex_continues_after_unpriced_page_and_never_fetches_a_third_page():
    calls = []

    async def fetch(session, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return [None] * 10
        return [{"external_id": "good", "name": "Leche"}] * 10

    products = await search_vtex(
        session=None,
        fetch=fetch,
        base_url="https://source.test",
        query="leche",
        limit=3,
        normalize=lambda x: x,
    )
    assert [p["external_id"] for p in products] == ["good"]
    assert len(calls) == 2
    assert parse_qs(urlsplit(calls[1]).query)["_from"] == ["10"]
    assert parse_qs(urlsplit(calls[1]).query)["_to"] == ["19"]


@pytest.mark.asyncio
async def test_coope_fetches_second_window_after_unpriced_candidates(monkeypatch):
    scraper = CoopeScraper(["leche"], result_limit=1)
    offsets = []

    async def fetch(session, url, *, params, context):
        offsets.append(params["offset"])
        if len(offsets) == 1:
            return {
                "estado": 1,
                "datos": [
                    {"cod_interno": str(i), "descripcion": "Leche", "precio": 0} for i in range(10)
                ],
            }
        return {
            "estado": 1,
            "datos": [{"cod_interno": "20", "descripcion": "Leche", "precio": 1000}],
        }

    monkeypatch.setattr(scraper, "_get_json_with_retry", fetch)
    assert [p["external_id"] for p in await scraper.search_product(None, "leche")] == ["20"]
    assert offsets == ["0", "10"]


@pytest.mark.parametrize(
    "limit,expected", [(1, (1, 19)), (3, (3, 17)), (10, (10, 50)), (20, (50, 50)), (50, (50, 50))]
)
def test_candidate_expansion_keeps_the_existing_total_budget(limit, expected):
    assert candidate_windows(limit, query="coca cola") == expected


def test_broad_search_keeps_headroom_and_jumbo_can_request_a_larger_margin():
    assert candidate_windows(3, query="leche") == (10, 10)
    assert candidate_windows(3, query="coca cola", margin=2) == (6, 14)


@pytest.mark.asyncio
async def test_vtex_small_search_does_not_overfetch_when_first_results_are_relevant():
    ranges = []

    async def fetch(session, url, **kwargs):
        params = parse_qs(urlsplit(url).query)
        start, stop = int(params["_from"][0]), int(params["_to"][0])
        ranges.append((start, stop))
        return [{"external_id": str(i), "name": "Coca Cola"} for i in range(start, stop + 1)]

    products = await search_vtex(
        session=None,
        fetch=fetch,
        base_url="https://store.test",
        query="coca cola",
        limit=3,
        normalize=lambda x: x,
    )
    assert len(products) == 3
    assert ranges == [(0, 2)]


@pytest.mark.asyncio
async def test_vtex_expands_without_losing_relevant_products_after_initial_rejections():
    products = [{"external_id": str(i), "name": "Chocolate con leche"} for i in range(20)]
    for i in (0, 9, 19):
        products[i]["name"] = "Leche entera"
    ranges = []

    async def fetch(session, url, **kwargs):
        params = parse_qs(urlsplit(url).query)
        start, stop = int(params["_from"][0]), int(params["_to"][0])
        ranges.append((start, stop))
        return products[start : stop + 1]

    selected = await search_vtex(
        session=None,
        fetch=fetch,
        base_url="https://store.test",
        query="leche entera",
        limit=3,
        normalize=lambda x: x,
    )
    assert [p["external_id"] for p in selected] == ["0", "9", "19"]
    assert ranges == [(0, 2), (3, 19)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "module,adapter,body",
    [
        (
            la_anonima_scraper,
            LaAnonimaScraper,
            """
        <div id-codigo-producto="1" class="producto-item large-4 cell">
          <a href="/leche/art_1/" data-codigo="1" data-nombre="Leche" data-marca="Marca" data-precio="1000">
            <input class="es-articulo-super" value="S">
          </a>
        </div>""",
        ),
        (
            maxiconsumo_scraper,
            MaxiconsumoScraper,
            """
        <li class="item product product-item"><div class="product-item-info">
          <a class="product-item-link" href="/leche.html">Leche</a>
          <span class="product-sku">SKU 1</span>
          <span class="price-label">Precio unitario por bulto cerrado</span>
          <span class="price-wrapper price-including-tax" data-price-amount="1000"></span>
        </div></li>""",
        ),
    ],
)
async def test_html_skips_pagination_parsing_once_results_are_sufficient(
    monkeypatch, module, adapter, body
):
    scraper = adapter(["leche"], result_limit=1)

    async def fetch(*args, **kwargs):
        return body

    def unexpected_parse(*args):
        raise AssertionError("Pagination must not be parsed after reaching the result limit.")

    fetch_method = "_get_text_with_retry" if adapter is LaAnonimaScraper else "_get_html_with_retry"
    monkeypatch.setattr(scraper, fetch_method, fetch)
    monkeypatch.setattr(module, "next_search_page", unexpected_parse)
    assert len(await scraper.search_product(None, "leche")) == 1


@pytest.mark.asyncio
async def test_http_metrics_include_completed_body_size_and_reception_time():
    body = b'{"name":"leche","price":1000}'

    async def response(request):
        return web.Response(body=body, content_type="application/json")

    app = web.Application()
    app.router.add_get("/product", response)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = runner.addresses[0][1]
        metrics = {}
        async with aiohttp.ClientSession(trace_configs=[make_trace(metrics)]) as session:
            async with session.get(f"http://127.0.0.1:{port}/product") as result:
                assert (await result.json())["price"] == 1000
        assert metrics["http_requests"] == 1
        assert metrics["response_body_bytes"] == len(body)
        assert metrics["http_body_ms"] >= 0
        assert metrics["http_header_ms"] > 0
    finally:
        await runner.cleanup()


@pytest.mark.parametrize(
    "link,expected",
    [
        ("?q=leche&p=2", "https://store.test/branch/catalogsearch/result/?q=leche&p=2"),
        (
            "/branch/catalogsearch/result/index/?q=leche&p=2",
            "https://store.test/branch/catalogsearch/result/index/?q=leche&p=2",
        ),
        ("https://evil.test/branch/catalogsearch/result/?q=leche&p=2", None),
        ("/other/catalogsearch/result/?q=leche&p=2", None),
        ("?q=cafe&p=2", None),
        ("?q=leche", None),
    ],
)
def test_html_pagination_stays_within_the_same_store_branch_and_query(link, expected):
    current = "https://store.test/branch/catalogsearch/result/?q=leche"
    assert next_search_page(f'<a class="action next" href="{link}">Next</a>', current) == expected


def test_captcha_configuration_is_not_a_block_and_unknown_markup_is_not_empty():
    assert (
        html_search_status(
            '<script>{"captcha":true}</script><div class="product-item-info"></div>', 0
        )
        == "unpriced"
    )
    assert html_search_status("<h1>Verify you are human</h1>", 0) == "blocked"
    assert html_search_status("<p>No se encontraron productos</p>", 0) == "empty"
    assert html_search_status("<h1>Nuevo diseño</h1>", 0) == "unrecognized"


def test_vtex_scope_uses_category_names_instead_of_ids():
    tree = [
        {"id": 100, "name": "Muebles", "children": []},
        {"id": 900, "name": "Lácteos", "children": [{"id": 901, "children": []}]},
        {"id": 20, "name": "Bebidas", "children": []},
    ]
    assert leaf_category_paths(tree, consumption_only=True) == [("900", "901"), ("20",)]
    assert len(leaf_category_paths(tree)) == 3
    assert leaf_category_paths([{"id": 1}], consumption_only=True) == []


@pytest.mark.parametrize("availability", [{"AvailableQuantity": 0}, {"IsAvailable": False}])
def test_jumbo_excludes_explicitly_unavailable_offers_from_search(availability):
    item = {
        "productId": "1",
        "productName": "Leche",
        "items": [
            {"sellers": [{"commertialOffer": {"Price": 1000, **availability}}]},
        ],
    }
    assert jumbo_scraper.normalize_jumbo_product(item) is None
    catalog = jumbo_scraper.normalize_jumbo_product(item, allow_unpriced=True)
    assert catalog["available"] is False
    assert catalog["price"] == 1000


@pytest.mark.asyncio
async def test_metadata_cache_coalesces_calls_copies_values_and_expires(monkeypatch):
    clock = [0]
    monkeypatch.setattr(metadata_cache, "monotonic", lambda: clock[0])
    calls = []

    async def fetch():
        calls.append(True)
        await asyncio.sleep(0)
        return {"paths": ["milk"]}

    key = ("navigation", "source", "9000")
    first, second = await asyncio.gather(
        *(metadata_cache.cached_metadata(key, fetch, ttl=10) for _ in range(2))
    )
    first["paths"].append("changed")
    assert second == {"paths": ["milk"]}
    assert len(calls) == 1
    clock[0] = 11
    assert await metadata_cache.cached_metadata(key, fetch, ttl=10) == second
    assert len(calls) == 2
    metadata_cache.invalidate_metadata(("navigation", "source"))
    await metadata_cache.cached_metadata(key, fetch)
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_metadata_cache_does_not_store_failures():
    calls = []

    async def fetch():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary failure")
        return "verified"

    with pytest.raises(RuntimeError, match="temporary"):
        await metadata_cache.cached_metadata(("source",), fetch)
    assert await metadata_cache.cached_metadata(("source",), fetch) == "verified"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cancelled_caller_does_not_cancel_shared_metadata_fetch():
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def fetch():
        calls.append(True)
        started.set()
        await release.wait()
        return "verified"

    key = ("navigation",)
    caller = asyncio.create_task(metadata_cache.cached_metadata(key, fetch))
    await started.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    assert await metadata_cache.cached_metadata(key, fetch) == "verified"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_region_cache_restores_cookies_and_isolates_source_postcode_and_channel(monkeypatch):
    calls = []

    async def resolve(session, *, base_url, target, sales_channel, source_name):
        calls.append((base_url, target.postal_code, sales_channel))
        session.cookie_jar.update_cookies(
            {"region": target.postal_code}, response_url=URL(base_url)
        )
        return vtex_region.VtexRegionContext(target, sales_channel)

    monkeypatch.setattr(vtex_region, "_resolve_fresh_context", resolve)
    target = vtex_region.get_jumbo_location_target("Comodoro Rivadavia")
    for base_url, postcode, channel in [
        ("https://one.test", "9000", "1"),
        ("https://one.test", "9000", "1"),
        ("https://two.test", "9000", "1"),
        ("https://one.test", "9001", "1"),
        ("https://one.test", "9000", "2"),
    ]:
        async with aiohttp.ClientSession() as session:
            await vtex_region.resolve_vtex_region_context(
                session,
                base_url=base_url,
                target=replace(target, postal_code=postcode),
                source_name="Test",
                sales_channel=channel,
            )
            assert session.cookie_jar.filter_cookies(URL(base_url))["region"].value == postcode
    assert len(calls) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [None, "country", "postalCode", "channel", "regionId"])
async def test_session_region_requires_country_postcode_channel_and_region(monkeypatch, missing):
    namespaces = {
        "public": {"country": {"value": "ARG"}, "postalCode": {"value": "9000"}},
        "store": {"channel": {"value": "32"}},
        "checkout": {"regionId": {"value": "region-test"}},
    }
    for section in namespaces.values():
        section.pop(missing, None)

    async def post(session, url, payload):
        assert payload["public"]["postalCode"]["value"] == "9000"
        return {"namespaces": namespaces}

    monkeypatch.setattr(vtex_region, "_post_json", post)
    kwargs = dict(
        base_url="https://store.test",
        target=vtex_region.get_jumbo_location_target("Comodoro Rivadavia"),
        source_name="Jumbo",
    )
    if missing:
        with pytest.raises(vtex_region.VtexRegionContextError, match="did not confirm"):
            await vtex_region._resolve_session_context(None, **kwargs)
    else:
        assert (await vtex_region._resolve_session_context(None, **kwargs)).sales_channel == "32"


@pytest.mark.asyncio
async def test_jumbo_resolves_storefront_channel_and_does_not_cache_prices(monkeypatch):
    scraper = JumboScraper(["Leche", "LECHE"], result_limit=1)
    prices = iter([1000, 1200])
    calls = []

    async def region(session, **kwargs):
        assert kwargs["use_session_api"] is True
        return vtex_region.VtexRegionContext(kwargs["target"], "32")

    async def fetch(session, url, **kwargs):
        calls.append(url)
        assert parse_qs(urlsplit(url).query)["sc"] == ["32"]
        return [
            {
                "productId": "1",
                "productName": "Leche entera",
                "items": [
                    {"sellers": [{"commertialOffer": {"Price": next(prices)}}]},
                ],
            }
        ]

    monkeypatch.setattr(jumbo_scraper, "resolve_vtex_region_context", region)
    monkeypatch.setattr(scraper, "_get_json_with_retry", fetch)
    first, second = await scraper.scrape(), await scraper.scrape()
    assert first[0]["price"] == 1000 and second[0]["price"] == 1200
    assert first[0]["location_verified"] is True
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_html_fallback_preserves_original_qualifiers(monkeypatch):
    scraper = MaxiconsumoScraper(["coca cola"])
    calls = []

    async def fetch(session, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return "<p>No se encontraron productos</p>"
        return """<li class="item product product-item"><div class="product-item-info">
            <a class="product-item-link" href="/fernet.html">Fernet Coca 1 L</a>
            <span class="product-sku">SKU 123</span>
            <span class="price-label">Precio unitario por bulto cerrado</span>
            <span class="price-wrapper price-including-tax" data-price-amount="1200"></span>
        </div></li>"""

    monkeypatch.setattr(scraper, "_get_html_with_retry", fetch)
    assert await scraper.search_product(None, "coca cola") == []
    assert [parse_qs(urlsplit(url).query)["q"] for url in calls] == [["coca cola"], ["coca"]]


@pytest.mark.asyncio
async def test_navigation_cache_never_caches_catalog_prices(monkeypatch):
    base = "https://store.test/branch"
    scraper = MaxiconsumoScraper([], base_url=base, allow_empty_queries=True)
    calls = []
    prices = iter([1000, 1500])

    async def fetch(session, url, **kwargs):
        calls.append(url)
        if url == f"{base}/":
            return f'<li class="category-item"><a href="{base}/almacen.html">Almacen</a></li>'
        return f'''<li class="item product product-item"><div class="product-item-info">
            <a class="product-item-link" href="/leche.html">Leche</a>
            <span class="product-sku">SKU 123</span>
            <span class="price-label">Precio unitario por bulto cerrado</span>
            <span class="price-wrapper price-including-tax" data-price-amount="{next(prices)}"></span>
        </div></li>'''

    monkeypatch.setattr(scraper, "_get_html_with_retry", fetch)
    first = [
        batch
        async for batch in scraper.scan_catalog(page_size=1, max_pages=1, max_products_per_run=1)
    ]
    second = [
        batch
        async for batch in scraper.scan_catalog(page_size=1, max_pages=1, max_products_per_run=1)
    ]
    assert first[0][0]["price"] == 1000 and second[0][0]["price"] == 1500
    assert calls == [f"{base}/", f"{base}/almacen.html", f"{base}/almacen.html"]
