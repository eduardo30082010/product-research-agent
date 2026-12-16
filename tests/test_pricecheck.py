"""Competitor prices: code opens the pages the model named and reads the price each page publishes."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from pra import http
from pra.models import CompetitorPrice
from pra.pricecheck import MAX_PAGES, MAX_PRICES, PageRow, _amount, page_price, read_prices, site_of

TODAY = date(2026, 12, 7)
A = "https://shop-a.com/products/posture-corrector"
B = "https://shop-b.com/p/123"


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(http, "sleep", no_sleep)


def ld(*nodes) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes)


def product(price=24.99, currency="USD", name="Posture Corrector", **offer) -> dict:
    return {"@context": "https://schema.org", "@type": "Product", "name": name,
            "offers": {"@type": "Offer", "price": price, "priceCurrency": currency, **offer}}


def meta(amount, currency, title="Meta Title") -> str:
    return (f'<meta property="og:title" content="{title}">'
            f'<meta property="og:price:amount" content="{amount}">'
            f"<meta content='{currency}' property='og:price:currency'>")


class Shops:
    """A fake web: address -> page HTML, an HTTP status, or (status, location) for a redirect."""

    def __init__(self, pages: dict):
        self.pages, self.asked = pages, []

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.asked.append(url)
        page = self.pages.get(url, 404)
        if isinstance(page, tuple):
            return httpx.Response(page[0], headers={"location": page[1]})
        if isinstance(page, int):
            return httpx.Response(page, text="Forbidden")
        kind = "application/json" if page.startswith("{") else "text/html; charset=utf-8"
        return httpx.Response(200, text=page, headers={"content-type": kind})


async def read(urls, pages, country="US", searched=None):
    shops = Shops(pages)
    rows = [PageRow(url=u, title="Title in the results") for u in urls]
    async with httpx.AsyncClient(transport=httpx.MockTransport(shops.handle), follow_redirects=True) as client:
        prices, rejected = await read_prices(client, rows, country,
                                             " ".join(u or "" for u in urls) if searched is None else searched, TODAY)
    return prices, dict(rejected), shops.asked


# --- the price a page publishes ----------------------------------------------------------


def test_json_ld_offer_gives_the_price_and_the_name():
    assert page_price(ld(product(24.99)), "USD") == (24.99, "Posture Corrector")
    assert page_price(ld(product("24.99")), "USD") == (24.99, "Posture Corrector")


def test_the_lowest_offer_counts_once():
    node = product()
    node["offers"] = [{"@type": "Offer", "price": "29.99", "priceCurrency": "USD"},
                      {"@type": "Offer", "price": "24.50", "priceCurrency": "USD"}]
    assert page_price(ld(node), "USD")[0] == 24.5
    node["offers"] = {"@type": "AggregateOffer", "lowPrice": "19.90", "highPrice": "39.90", "priceCurrency": "USD"}
    assert page_price(ld(node), "USD")[0] == 19.9


def test_products_in_a_graph_and_variants_of_a_group_count():
    assert page_price(ld({"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, product(31)]}),
                      "USD")[0] == 31
    group = {"@type": "ProductGroup", "name": "Mount", "hasVariant": [product(22), product(18)]}
    assert page_price(ld(group), "USD")[0] == 18


def test_related_products_on_the_page_are_not_its_price():
    node = product(24.99)
    node["isRelatedTo"] = [product(4.99, name="Cheap strap")]
    assert page_price(ld(node), "USD")[0] == 24.99


@pytest.mark.parametrize("offer", [
    {"availability": "https://schema.org/OutOfStock"},
    {"availability": "SoldOut"},
    {"itemCondition": "https://schema.org/UsedCondition"},
    {"itemCondition": "RefurbishedCondition"},
])
def test_an_offer_out_of_stock_or_not_new_is_not_a_price(offer):
    assert page_price(ld(product(9.99, **offer)), "USD") == "no price data on the page"


def test_a_list_price_specification_is_not_the_selling_price():
    node = product()
    node["offers"] = {"@type": "Offer", "priceSpecification": [
        {"@type": "PriceSpecification", "priceType": "https://schema.org/ListPrice", "price": 49.99,
         "priceCurrency": "USD"},
        {"@type": "UnitPriceSpecification", "price": 2.5, "priceCurrency": "USD"},
        {"@type": "PriceSpecification", "price": 29.99, "priceCurrency": "USD"}]}
    assert page_price(ld(node), "USD")[0] == 29.99


def test_another_currency_is_not_converted():
    assert page_price(ld(product(24.99, "CAD")), "USD") == "price in another currency"
    assert page_price(ld(product(24.99, "USD")), "BRL") == "price in another currency"


def test_meta_tags_count_when_the_page_has_no_json_ld_offer():
    assert page_price(meta("1,299.00", "USD"), "USD") == (1299.0, "Meta Title")
    assert page_price(meta("89,90", "BRL"), "BRL") == (89.9, "Meta Title")
    assert page_price(ld(product(20)) + meta("99.00", "USD"), "USD")[0] == 20


def test_a_page_without_product_data_gives_no_price():
    assert page_price("<html><p>Only $24.99 today!</p></html>", "USD") == "no price data on the page"
    assert page_price('<script type="application/ld+json">{broken</script>', "USD") == "no price data on the page"
    assert page_price(ld({"@type": "ItemList", "itemListElement": [product(5)]}), "USD") == "no price data on the page"


@pytest.mark.parametrize(("value", "amount"), [
    (24.99, 24.99), (25, 25.0), ("24.99", 24.99), ("1,299.00", 1299.0), ("89,90", 89.9), ("1.299,90", 1299.9),
    ("1299", 1299.0), (" 24.5 ", 24.5), ("0", None), ("0.00", None), (-3, None), ("abc", None), ("$24.99", None),
    ("1,299,00", None), ("1.234.56", None), (True, None), (None, None), (float("nan"), None), (float("inf"), None),
])
def test_amounts(value, amount):
    assert _amount(value) == amount


# --- opening the pages -------------------------------------------------------------------


async def test_a_named_page_gives_its_price_with_the_page_name():
    prices, rejected, asked = await read([A], {A: ld(product(24.99, name="Posture  Corrector\nPro"))})
    assert prices == [CompetitorPrice(price=24.99, currency="USD", url=A, title="Posture Corrector Pro",
                                      retrieved=TODAY)]
    assert rejected == {} and asked == [A]


async def test_without_a_name_on_the_page_the_title_in_the_results_is_kept():
    node = product(24.99)
    del node["name"]
    prices, _, _ = await read([A], {A: ld(node)})
    assert prices[0].title == "Title in the results"


@pytest.mark.parametrize("answer", [403, 429, 404, 500, '{"price": 24.99}'])
async def test_a_page_that_does_not_open_is_skipped_without_a_retry(answer):
    prices, rejected, asked = await read([A], {A: answer})
    assert prices == [] and rejected == {"page did not open": 1} and asked == [A]


async def test_a_page_the_search_did_not_return_is_not_opened():
    prices, rejected, asked = await read([A, B], {A: ld(product()), B: ld(product())}, searched=f"Links: {A}")
    assert [p.url for p in prices] == [A]
    assert rejected == {"page not in the search results": 1} and asked == [A]


@pytest.mark.parametrize("written", [
    "http://www.shop-a.com/products/posture-corrector/",
    "https://SHOP-A.com/products/posture-corrector#reviews",
])
async def test_the_same_page_written_differently_is_found_in_the_results(written):
    _, rejected, asked = await read([written], {}, searched=f'"url":"{A}"')
    assert rejected == {"page did not open": 1} and len(asked) == 1


async def test_variants_of_one_page_are_opened_once():
    prices, rejected, asked = await read([A, A + "?variant=2"], {A: ld(product())})
    assert len(prices) == 1 and rejected == {"page already listed": 1} and asked == [A]


async def test_at_most_six_prices_and_eight_pages():
    urls = [f"https://shop-{n}.com/p" for n in range(10)]
    prices, _, asked = await read(urls, {u: ld(product(20 + n)) for n, u in enumerate(urls)})
    assert len(prices) == MAX_PRICES == 6 and len(asked) == 6
    prices, rejected, asked = await read(urls, {})
    assert len(asked) == MAX_PAGES == 8 and rejected == {"page did not open": 8}


async def test_a_redirect_to_another_countrys_shop_gives_no_price():
    ca = "https://shop-a.com/en-ca/products/posture-corrector"
    prices, rejected, _ = await read([A], {A: (302, ca), ca: ld(product(24.99))})
    assert prices == [] and rejected == {"page for another country": 1}


async def test_brazil_keeps_reais_only():
    loja = "https://www.loja.com.br/corretor"
    prices, rejected, _ = await read([loja, A], {loja: ld(product("89.90", "BRL")), A: ld(product(24.99))}, "BR")
    assert [(p.price, p.currency) for p in prices] == [(89.9, "BRL")]
    assert rejected == {"price in another currency": 1}


@pytest.mark.parametrize(("country", "url"), [
    ("US", "https://www.amazon.ca/dp/1"),
    ("US", "https://shop.com.au/p"),
    ("US", "https://shop.co.uk/p"),
    ("US", "https://shop.com.mx/p"),
    ("US", "https://shop.com.co/p"),
    ("US", "https://loja.com.br/p"),
    ("US", "https://shop.eu/p"),
    ("US", "https://ca.shop.com/p"),
    ("US", "https://shop.com/en-ca/products/p"),
    ("US", "https://shop.com/ca/p"),
    ("BR", "https://loja.pt/p"),
    ("BR", "https://tienda.com.ar/p"),
    ("BR", "https://shop.com/pt-pt/p"),
])
async def test_a_page_for_another_country_is_not_opened(country, url):
    prices, rejected, asked = await read([url], {url: ld(product(39.99, "USD" if country == "US" else "BRL"))},
                                         country)
    assert prices == [] and rejected == {"page for another country": 1} and asked == []


@pytest.mark.parametrize(("country", "url"), [
    ("US", "https://shop.co/p"),
    ("US", "https://shop.io/p"),
    ("US", "https://brand.shop/p"),
    ("US", "https://shop.us/p"),
    ("US", "https://us.shop.com/en-us/p"),
    ("US", "https://shop.com/en/p"),
    ("BR", "https://loja.com.br/p"),
    ("BR", "https://br.shop.com/pt-br/p"),
    ("BR", "https://loja.shop/p"),
])
async def test_generic_and_own_country_sites_are_accepted(country, url):
    prices, _, _ = await read([url], {url: ld(product(39.99, "USD" if country == "US" else "BRL"))}, country)
    assert [(p.url, p.price) for p in prices] == [(url, 39.99)]


@pytest.mark.parametrize("url", [None, "", "shop-a.com/p", "ftp://shop-a.com/p", "javascript:alert(1)", "https://",
                                 "https://[bad/p", "https://localhost/p", "https://127.0.0.1/p"])
async def test_link_must_be_a_public_http_page(url):
    _, rejected, asked = await read([url], {}, searched=f"{url}")
    assert rejected == {"no usable link": 1} and asked == []


@pytest.mark.parametrize("url", [
    "https://web.archive.org/web/2026/https://shop-a.com/p",
    "https://archive.ph/abc12",
    "https://webcache.googleusercontent.com/search?q=cache:shop-a.com/p",
    "https://shop--a-com.translate.goog/p",
    "https://r.jina.ai/https://shop-a.com/p",
    "https://12ft.io/https://shop-a.com/p",
])
async def test_copies_of_a_page_served_by_another_host_are_not_opened(url):
    """An archive, cache, translation or reader proxy would be a way around a shop that refuses the agent."""
    _, rejected, asked = await read([url], {url: ld(product())})
    assert rejected == {"copy of a page on another host": 1} and asked == []


def test_an_unreadable_row_becomes_unknown_instead_of_failing_the_reply():
    assert PageRow.model_validate({"url": 5, "title": ["x"]}) == PageRow()


# --- sites ------------------------------------------------------------------------------


@pytest.mark.parametrize(("url", "site"), [
    ("https://www.shop.com/p", "shop.com"),
    ("https://eu.store.shop.com/p", "shop.com"),
    ("https://shop.com./p", "shop.com"),
    ("https://produto.mercadolivre.com.br/MLB-1", "mercadolivre.com.br"),
    ("https://lista.mercadolivre.com.br/x", "mercadolivre.com.br"),
    ("https://www.loja.com.br/x", "loja.com.br"),
    ("https://loja.ind.br/x", "loja.ind.br"),
    ("https://www.shop.co.uk/x", "shop.co.uk"),
    ("HTTPS://User@Shop.com:443/p", "shop.com"),
    ("https://localhost/p", None),
    ("https://10.0.0.1/p", None),
    ("not a url", None),
])
def test_site_is_the_registrable_host(url, site):
    assert site_of(url) == site


async def test_read_prices_takes_limits():
    urls = [f"https://shop-{n}.com/p" for n in range(3)]
    shops = Shops({u: ld(product(20 + n)) for n, u in enumerate(urls)})
    rows = [PageRow(url=u, title="t") for u in urls]
    async with httpx.AsyncClient(transport=httpx.MockTransport(shops.handle)) as client:
        prices, _ = await read_prices(client, rows, "US", " ".join(urls), TODAY, max_pages=2)
        assert len(prices) == 2 and len(shops.asked) == 2
        prices, _ = await read_prices(client, rows, "US", " ".join(urls), TODAY, max_prices=1)
        assert len(prices) == 1
