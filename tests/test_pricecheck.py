"""Evidence check for competitor prices a model says it read: code accepts only what the web tools returned."""

from __future__ import annotations

import math
from datetime import date

import pytest

from pra.llm import ToolResult
from pra.models import CompetitorPrice
from pra.pricecheck import MAX_PRICES, PriceRow, check_prices, site_of

TODAY = date(2026, 12, 2)
A = "https://shop-a.com/products/posture-corrector"
B = "https://shop-b.com/p/123"


def row(price=24.99, url=A, currency="USD", title="Posture Corrector"):
    return PriceRow(price=price, currency=currency, url=url, title=title)


def page(text, url=A, asked="What is the current price?"):
    return ToolResult(text=text, url=url, asked=asked)


def accepted(rows, results, country="US"):
    return [(p.url, p.price) for p in check_prices(rows, country, results, TODAY)[0]]


def rejected(rows, results, country="US"):
    return dict(check_prices(rows, country, results, TODAY)[1])


# --- what is accepted -------------------------------------------------------------------


def test_price_on_the_opened_page_is_accepted():
    prices, dropped = check_prices([row(title="  Posture\nCorrector  Pro ")], "US",
                                   [page("The current price is $24.99, in stock.")], TODAY)
    assert prices == [CompetitorPrice(price=24.99, currency="USD", url=A, title="Posture Corrector Pro",
                                      retrieved=TODAY)]
    assert not dropped


def test_price_and_link_in_one_search_result_are_accepted():
    text = f'Web search results for query: "posture corrector price"\n\nLinks: [{{"title":"A","url":"{A}"}}]\n\n$24.99 at A'
    assert accepted([row()], [ToolResult(text=text, asked="posture corrector price")]) == [(A, 24.99)]


@pytest.mark.parametrize(("text", "price"), [
    ("Price $24.99 today", 24.99),
    ("24.99", 24.99),
    ("$24.99.", 24.99),
    ("**$24.99**", 24.99),
    ("from \\$24.99-\\$29.99", 24.99),
    ("USD24.99", 24.99),
    ("24.99 USD", 24.99),
    ("US $24.99", 24.99),
    ("24,99 USD", 24.99),
    ("$1,299.00", 1299.0),
    ("1.299,00 USD", 1299.0),
    ("$1,299", 1299.0),
    ("$25", 25.0),
    ("25 USD", 25.0),
    ("25 dollars", 25.0),
    ("Price: 25", 25.0),
    ('{"price": 25, "sku": 7}', 25.0),
    ("$25.00", 25.0),
    ("$24.5", 24.5),
])
def test_common_number_formats(text, price):
    assert accepted([row(price=price)], [page(text)]) == [(A, price)]


@pytest.mark.parametrize(("text", "price"), [
    ("R$ 89,90 à vista", 89.9),
    ("R$&nbsp;89,90", 89.9),
    ("R$89.90", 89.9),
    ("89,90", 89.9),
    ("R$ 1.299,00", 1299.0),
    ("R$ 90", 90.0),
    ("porR$89,90", 89.9),
    ("90 reais", 90.0),
    ("Preço: 90", 90.0),
])
def test_brazilian_formats(text, price):
    assert accepted([row(price=price, currency="BRL")], [page(text)], "BR") == [(A, price)]


@pytest.mark.parametrize("written", [
    "http://www.shop-a.com/products/posture-corrector/",
    "https://SHOP-A.com/products/posture-corrector#reviews",
])
def test_the_same_page_written_differently_is_the_same_page(written):
    assert len(accepted([row(url=written)], [page("$24.99")])) == 1


@pytest.mark.parametrize("text", [
    f"[Posture Corrector]({A}) $24.99",
    f"({A}), $24.99",
    f"See {A}. It costs $24.99",
    f'{{"url":"{A}","price":"24.99"}}',
])
def test_links_are_found_inside_markdown_json_and_prose(text):
    assert accepted([row()], [ToolResult(text=text)]) == [(A, 24.99)]


# --- invented prices --------------------------------------------------------------------


def test_no_tool_results_means_no_price():
    assert accepted([row()], []) == []
    assert rejected([row()], []) == {"page not in the web tool results": 1}


def test_invented_page_is_rejected():
    assert accepted([row(url="https://invented.com/p")], [page("$24.99")]) == []


def test_invented_number_is_rejected():
    assert rejected([row(price=24.99)], [page("The price is $31.50")]) == {"price not on that page": 1}


def test_price_must_come_from_the_same_tool_result_as_its_link():
    results = [page("Out of stock", url=A), page("$24.99", url=B)]
    assert accepted([row(url=A)], results) == []
    assert accepted([row(url=B)], results) == [(B, 24.99)]


def test_an_opened_page_confirms_only_its_own_prices_not_those_of_pages_it_links_to():
    # Otherwise one shop's page with a link and two numbers would count as prices from two sites.
    results = [page(f"Ours: $24.99. Also see [B]({B}): $29.99", url=A)]
    assert accepted([row(url=A), row(price=29.99, url=B)], results) == [(A, 24.99)]


def test_a_longer_address_is_another_page():
    assert accepted([row(url=A)], [ToolResult(text=f"{A}-pro costs $24.99")]) == []
    assert accepted([row(url=A)], [ToolResult(text=f"{A}/reviews costs $24.99")]) == []
    assert accepted([row(url=A)], [ToolResult(text=f"{A}?variant=2 costs $24.99")]) == []


@pytest.mark.parametrize(("text", "price"), [
    ("$124.99", 24.99),
    ("$24.995", 24.99),
    ("$24.991,00", 24.99),
    ("24.99.1", 24.99),
    ("1,24.99", 24.99),
    ("$1,299.00", 299.0),
    ("$1,299.00", 1.299),
    ("$24.99", 24.0),
    ("$24.99", 99.0),
    ("$24", 24.99),
    ("24.99% off", 24.99),
    ("24,99 % off", 24.99),
    ("model X24.99", 24.99),
    ("24.99mm wide", 24.99),
    ("2 for $250", 25.0),
])
def test_part_of_another_number_is_not_the_price(text, price):
    assert accepted([row(price=price)], [page(text)]) == []


@pytest.mark.parametrize("text", ["25 reviews", "Updated 25 November", "item 25 of 40", "4.5 stars, 25 sold",
                                  "save 25%", "save $25%"])
def test_a_bare_whole_number_is_not_a_price(text):
    assert accepted([row(price=25.0)], [page(text)]) == []


def test_numbers_inside_links_are_not_prices():
    text = f"{A} https://shop-a.com/price:25 https://shop-a.com/sale-24.99"
    assert accepted([row(price=24.99), row(price=25.0)], [ToolResult(text=text)]) == []


def test_a_number_the_model_asked_about_is_not_confirmed_by_the_answer():
    # Search results repeat the query and a redirect notice repeats the prompt: an echo is not evidence.
    echo = ToolResult(text=f'Web search results for query: "posture corrector $24.99"\n\nLinks: [{{"url":"{A}"}}]',
                      asked="posture corrector $24.99")
    assert accepted([row()], [echo]) == []
    for asked in ("Is the price $24.99?", "24.99 or less?", "Is it 24,99?"):
        assert accepted([row()], [page("The page does not show $24.99.", asked=asked)]) == []
    assert accepted([row(price=25.0)], [page("No, the price 25 is not shown.", asked="Does it cost 25?")]) == []


def test_a_link_the_model_wrote_in_its_query_is_not_confirmed_by_the_answer():
    invented = "https://invented.com/p"
    echo = ToolResult(text=f'Web search results for query: "{invented} price"\n\nLinks: [{{"url":"{B}"}}]\n\n$24.99',
                      asked=f"{invented} price")
    assert accepted([row(url=invented)], [echo]) == []
    assert accepted([row(url=B)], [echo]) == [(B, 24.99)]


def test_one_number_does_not_confirm_two_pages():
    text = f"Links: {A} {B}\n\nPrices start at $24.99"
    assert accepted([row(url=A), row(url=B)], [ToolResult(text=text)]) == [(A, 24.99)]
    twice = f"{A} $24.99\n{B} $24.99"
    assert accepted([row(url=A), row(url=B)], [ToolResult(text=twice)]) == [(A, 24.99), (B, 24.99)]


# --- currency, value and link rules -----------------------------------------------------


@pytest.mark.parametrize(("country", "currency"), [("BR", "USD"), ("US", "BRL"), ("US", "EUR"), ("US", None),
                                                   ("US", "")])
def test_currency_must_match_the_country(country, currency):
    assert rejected([row(currency=currency)], [page("24.99")], country) == {"wrong currency": 1}


@pytest.mark.parametrize(("country", "currency", "text"), [
    ("BR", "BRL", "US$ 24.99"),
    ("BR", "BRL", "$24.99"),
    ("BR", "BRL", "24.99 USD"),
    ("US", "USD", "R$ 24,99"),
    ("US", "USD", "R$24.99"),
    ("US", "USD", "£24.99"),
    ("US", "USD", "€ 24,99"),
    ("US", "USD", "24,99 €"),
    ("US", "USD", "CA$24.99"),
    ("US", "USD", "C $24.99"),
    ("US", "USD", "$24.99 CAD"),
    ("US", "USD", "AUD 24.99"),
    ("US", "USD", "priceCA$24.99"),
    ("US", "USD", "porR$24,99"),
    ("US", "USD", "BRL 24.99 USD 4.50"),
])
def test_a_price_the_page_shows_in_another_currency_is_rejected(country, currency, text):
    assert accepted([row(currency=currency)], [page(text)], country) == []


@pytest.mark.parametrize("price", [None, 0.0, -24.99, math.nan, math.inf])
def test_price_must_be_a_positive_number(price):
    assert rejected([row(price=price)], [page("0 -24.99 nan inf $0.00")]) == {"no usable price": 1}


@pytest.mark.parametrize("url", [None, "", "shop-a.com/p", "ftp://shop-a.com/p", "javascript:alert(1)", "https://",
                                 "https://[bad/p", "https://localhost/p", "https://127.0.0.1/p"])
def test_link_must_be_a_public_http_page(url):
    assert rejected([row(url=url)], [page(f"{url} $24.99", url=url)]) == {"no usable link": 1}


def test_an_unreadable_price_becomes_unknown_instead_of_failing_the_reply():
    assert PriceRow.model_validate({"price": "R$ 89,90"}).price is None
    assert PriceRow.model_validate({"price": "89.90"}).price == 89.9
    assert PriceRow.model_validate({}).url is None


def test_repeats_count_once_and_at_most_six_prices_are_kept():
    values = [f"{n}.99" for n in range(20, 30)]
    results = [page(" ".join(f"${v}" for v in values))]
    assert accepted([row(), row()], results) == [(A, 24.99)]
    assert rejected([row(), row()], results) == {"repeated": 1}
    assert len(accepted([row(price=float(v)) for v in values], results)) == MAX_PRICES == 6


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
