"""eBay Browse API: one application token, then a search for new fixed-price US listings."""

from __future__ import annotations

import base64
from datetime import date

import httpx
import pytest

from pra import http
from pra.sources.ebay import FILTER, LIMIT, EbayClient, ItemSales, Listing


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(http, "sleep", no_sleep)


def summary(title="Posture Corrector Adjustable", value="24.99", currency="USD", seller="anna", url=None):
    return {"title": title, "price": {"value": value, "currency": currency},
            "itemWebUrl": url or f"https://www.ebay.com/itm/{seller}", "seller": {"username": seller}}


class FakeEbay:
    def __init__(self, items=(), search_status=(200,), token_status=200, item=None):
        self.items, self.search_status, self.token_status = list(items), list(search_status), token_status
        self.item = item
        self.requests: list[httpx.Request] = []
        self.tokens = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/identity/v1/oauth2/token":
            self.tokens += 1
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": f"token-{self.tokens}", "expires_in": 7200})
        status = self.search_status.pop(0) if self.search_status else 200
        if status != 200:
            return httpx.Response(status, json={"errors": []})
        if request.url.path.startswith("/buy/browse/v1/item/"):
            return httpx.Response(200, json=self.item)
        return httpx.Response(200, json={"itemSummaries": self.items})


async def search(fake, query="posture corrector", **kw):
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)) as client:
        return await EbayClient(client, "app-id", "cert-id").search(query, **kw)


async def item(fake, item_id="v1|123|0"):
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)) as client:
        return await EbayClient(client, "app-id", "cert-id").item(item_id)


async def test_search_signs_in_once_and_asks_for_new_fixed_price_us_listings():
    fake = FakeEbay([summary(), summary(seller="bob", value="29.5")])
    found = await search(fake)
    assert found == [Listing("Posture Corrector Adjustable", 24.99, "https://www.ebay.com/itm/anna", "anna"),
                     Listing("Posture Corrector Adjustable", 29.5, "https://www.ebay.com/itm/bob", "bob")]
    token, query = fake.requests
    assert token.headers["Authorization"] == "Basic " + base64.b64encode(b"app-id:cert-id").decode()
    assert dict(httpx.QueryParams(token.content.decode())) == {
        "grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"}
    assert query.url.params["q"] == "posture corrector" and query.url.params["filter"] == FILTER
    assert query.headers["Authorization"] == "Bearer token-1"
    assert query.headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_US"


async def test_an_expired_token_is_renewed_once():
    fake = FakeEbay([summary()], search_status=[401, 200])
    assert len(await search(fake)) == 1 and fake.tokens == 2
    fake = FakeEbay([summary()], search_status=[401, 401])
    with pytest.raises(http.SourceError, match="eBay search"):
        await search(fake)


async def test_refused_keys_raise_without_the_secret():
    with pytest.raises(http.SourceError) as e:
        await search(FakeEbay(token_status=401))
    assert "eBay sign-in" in str(e.value) and "cert-id" not in str(e.value)


@pytest.mark.parametrize("item", [
    summary(currency="EUR"), summary(value="0.00"), summary(value="24,99"), summary(value=24.99),
    summary(title=" "), summary(url="http://www.ebay.com/itm/1"), {**summary(), "seller": None}, "not a dict",
])
async def test_unusable_results_are_skipped(item):
    assert await search(FakeEbay([item, summary(seller="ok")])) == [
        Listing("Posture Corrector Adjustable", 24.99, "https://www.ebay.com/itm/ok", "ok")]


async def test_no_results_is_an_empty_list():
    assert await search(FakeEbay()) == []


async def test_search_sends_limit():
    fake = FakeEbay()
    await search(fake, limit=200)
    await search(fake)
    assert [r.url.params["limit"] for r in fake.requests if "item_summary" in r.url.path] == ["200", str(LIMIT)]


async def test_listing_keeps_item_id():
    (found,) = await search(FakeEbay([{**summary(), "itemId": "v1|123|0"}]))
    assert found.item_id == "v1|123|0"


async def test_item_reads_sold_created_price():
    fake = FakeEbay(item={"estimatedAvailabilities": [{"estimatedSoldQuantity": 1512}],
                          "itemCreationDate": "2026-02-10T08:12:55.000Z",
                          "price": {"value": "7.99", "currency": "USD"}})
    assert await item(fake) == ItemSales(1512, date(2026, 2, 10), 7.99)
    assert fake.requests[-1].url.raw_path == b"/buy/browse/v1/item/v1%7C123%7C0"
    assert fake.requests[-1].headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_US"


async def test_item_missing_fields_are_none():
    assert await item(FakeEbay(item={})) == ItemSales(None, None, None)
    fake = FakeEbay(item={"price": {"value": "7.99", "currency": "EUR"}, "itemCreationDate": "soon",
                          "estimatedAvailabilities": [{"estimatedSoldQuantity": "many"}]})
    assert await item(fake) == ItemSales(None, None, None)


async def test_item_failure_raises():
    with pytest.raises(http.SourceError, match="eBay item"):
        await item(FakeEbay(item={}, search_status=[500, 500, 500, 500, 500]))
