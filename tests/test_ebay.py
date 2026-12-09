"""eBay Browse API: one application token, then a search for new fixed-price US listings."""

from __future__ import annotations

import base64

import httpx
import pytest

from pra import http
from pra.sources.ebay import FILTER, EbayClient, Listing


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(http, "sleep", no_sleep)


def summary(title="Posture Corrector Adjustable", value="24.99", currency="USD", seller="anna", url=None):
    return {"title": title, "price": {"value": value, "currency": currency},
            "itemWebUrl": url or f"https://www.ebay.com/itm/{seller}", "seller": {"username": seller}}


class FakeEbay:
    def __init__(self, items=(), search_status=(200,), token_status=200):
        self.items, self.search_status, self.token_status = list(items), list(search_status), token_status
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
        return httpx.Response(200, json={"itemSummaries": self.items})


async def search(fake, query="posture corrector"):
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)) as client:
        return await EbayClient(client, "app-id", "cert-id").search(query)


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
