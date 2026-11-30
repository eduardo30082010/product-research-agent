import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx

from pra import http
from pra.http import make_client
from pra.sources.shopify import fetch_catalog, store_origin

FIX = Path(__file__).parent / "fixtures"
STORE = "https://shop.example.com"
PRODUCTS = f"{STORE}/products.json"


def load(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def products(n: int, start: int = 0) -> dict:
    """A products.json page with n products shaped like the fixture's first product."""
    base = load("shopify_products.json")["products"][0]
    page = []
    for i in range(start, start + n):
        p = copy.deepcopy(base)
        p.update(id=1000 + i, title=f"Product {i}", handle=f"product-{i}")
        page.append(p)
    return {"products": page}


def by_page(pages: dict[int, dict]):
    def answer(request):
        return httpx.Response(200, json=pages.get(int(request.url.params["page"]), {"products": []}))
    return answer


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(http, "sleep", fake_sleep)


@pytest.fixture
async def client():
    async with make_client() as c:
        yield c


async def test_shopify_paginates_until_empty(client):
    """Plan test: page 1 has 250 items, page 2 has 3, page 3 is empty → 253 items."""
    with respx.mock:
        route = respx.get(PRODUCTS).mock(side_effect=by_page({1: products(250), 2: products(3, start=250)}))
        items = await fetch_catalog(client, STORE)
    assert len(items) == 253
    assert [c.request.url.params["page"] for c in route.calls] == ["1", "2", "3"]
    assert all(c.request.url.params["limit"] == "250" for c in route.calls)


async def test_shopify_non_shopify_store_is_source_error(client):
    """Plan test: an HTML 404 page means this is not a Shopify store."""
    with respx.mock:
        respx.get(PRODUCTS).respond(404, html="<html><body>Not found</body></html>")
        with pytest.raises(http.SourceError) as err:
            await fetch_catalog(client, STORE)
    assert err.value.source == "shopify" and err.value.status == 404


async def test_shopify_html_page_is_source_error(client):
    with respx.mock:
        respx.get(PRODUCTS).respond(200, html="<html><body>Welcome</body></html>")
        with pytest.raises(http.SourceError, match="not JSON"):
            await fetch_catalog(client, STORE)


async def test_shopify_json_without_products_is_source_error(client):
    with respx.mock:
        respx.get(PRODUCTS).respond(json={"items": []})
        with pytest.raises(http.SourceError, match="not a Shopify store"):
            await fetch_catalog(client, STORE)


async def test_shopify_maps_fixture(client):
    with respx.mock:
        respx.get(PRODUCTS).mock(side_effect=by_page({1: load("shopify_products.json")}))
        items = await fetch_catalog(client, STORE)
    first, second = items
    assert (first.store, first.title, first.price) == (STORE, "Magnetic Cable Organizer", 24.99)
    assert first.url == f"{STORE}/products/magnetic-cable-organizer"
    assert first.created_at == datetime(2026, 10, 2, 9, 14, 5, tzinfo=timezone(timedelta(hours=-4)))
    assert (second.title, second.price) == ("Adjustable Laptop Stand", 49.0)


async def test_shopify_stops_at_max_pages(client):
    with respx.mock:
        route = respx.get(PRODUCTS).mock(side_effect=lambda r: httpx.Response(
            200, json=products(250, start=250 * (int(r.url.params["page"]) - 1))))
        items = await fetch_catalog(client, STORE, max_pages=2)
    assert route.call_count == 2 and len(items) == 500


async def test_shopify_stops_when_page_parameter_is_ignored(client):
    """A store that serves page 1 for every page number must not loop to max_pages or duplicate items."""
    with respx.mock:
        route = respx.get(PRODUCTS).respond(json=products(30))
        items = await fetch_catalog(client, STORE)
    assert len(items) == 30 and route.call_count == 2


async def test_shopify_skips_products_without_usable_price(client):
    page = load("shopify_products.json")
    page["products"][0]["variants"] = []
    page["products"][1]["variants"][0]["price"] = "not a price"
    extra = copy.deepcopy(page["products"][1])
    extra.update(id=3, handle="zero", title="Zero")
    extra["variants"][0]["price"] = "0.00"
    page["products"].append(extra)
    with respx.mock:
        respx.get(PRODUCTS).mock(side_effect=by_page({1: page}))
        assert await fetch_catalog(client, STORE) == []


async def test_shopify_store_url_is_reduced_to_its_origin(client):
    with respx.mock:
        route = respx.get(PRODUCTS).mock(side_effect=by_page({}))
        assert await fetch_catalog(client, "Shop.Example.com/collections/all?sort=new") == []
    assert route.call_count == 1


@pytest.mark.parametrize("url", ["http://localhost:8000", "http://127.0.0.1", "http://192.168.0.10",
                                 "ftp://shop.example.com", "file:///C:/secrets", ""])
async def test_shopify_rejects_unsafe_store_urls(client, url):
    with respx.mock:  # any request would fail: no routes
        with pytest.raises(http.SourceError):
            await fetch_catalog(client, url)


# --- review finding M2: one malformed store URL must fail that store, not every run ---


@pytest.mark.parametrize("url", [
    "https://[x",  # unclosed IPv6 bracket: urlsplit raises ValueError
    "https://shop.example.com]",  # stray bracket
    "https://\u2603.example.com",  # a snowman is not allowed in an IDNA label
    "https://b\u00fccher..example",  # empty label in an IDNA name
    "https://xn--zz.example.com",  # an xn-- label that is not valid Punycode
    "https://shop.example.com:99999",  # port out of range
    "https://sh\x00op.example.com",  # a control character the HTTP client refuses
], ids=["open-bracket", "stray-bracket", "idna-codepoint", "idna-empty-label", "bad-a-label", "port", "control-char"])
async def test_shopify_malformed_store_url_is_source_error(client, url):
    with respx.mock:  # any request would fail: no routes
        with pytest.raises(http.SourceError) as err:
            await fetch_catalog(client, url)
    assert err.value.source == "shopify"


def test_shopify_store_host_is_idna_encoded():
    assert store_origin("https://Bücher.Example/sale?page=2") == "https://xn--bcher-kva.example"
    assert store_origin("shop.example.com:8443/collections/all") == "https://shop.example.com:8443"
    assert store_origin("https://[2606:4700:4700::1111]/") == "https://[2606:4700:4700::1111]"
