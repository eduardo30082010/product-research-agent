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
LOJA = "https://www.loja.com.br/corretor"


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


def test_a_search_hit_with_its_own_page_confirms_that_page():
    # A search that returns its hits apart gives one result per hit (llm.py), so link and number belong together.
    hits = [ToolResult(text="Posture Corrector\nNow $24.99", url=A, asked="posture corrector price"),
            ToolResult(text="Posture Brace\nNow $31.00", url=B, asked="posture corrector price")]
    assert accepted([row(), row(price=31.0, url=B)], hits) == [(A, 24.99), (B, 31.0)]
    assert accepted([row(price=31.0), row(url=B)], hits) == []


@pytest.mark.parametrize(("text", "price"), [
    ("Price $24.99 today", 24.99),
    ("$24.99.", 24.99),
    ("Our price is 24.99", 24.99),
    ("usd 24.99", 24.99),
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
    ('{"price":"24.99","priceCurrency":"USD"}', 24.99),
    ("$25.00", 25.0),
    ("$24.5", 24.5),
])
def test_common_number_formats(text, price):
    assert accepted([row(price=price)], [page(text)]) == [(A, price)]


@pytest.mark.parametrize(("text", "price"), [
    ("R$ 89,90 à vista", 89.9),
    ("R$&nbsp;89,90", 89.9),
    ("R$89.90", 89.9),
    ("R$ 1.299,00", 1299.0),
    ("R$ 90", 90.0),
    ("porR$89,90", 89.9),
    ("90 reais", 90.0),
    ("Preço de R$ 89,90", 89.9),
    ("A partir de R$ 89,90", 89.9),
    ("Frete grátis R$ 89,90", 89.9),
])
def test_brazilian_formats(text, price):
    assert accepted([row(price=price, currency="BRL")], [page(text)], "BR") == [(A, price)]
    assert accepted([row(price=price, currency="BRL", url=LOJA)], [page(text, url=LOJA)], "BR") == [(LOJA, price)]


def test_a_price_without_a_currency_counts_as_reais_only_on_a_brazilian_site():
    def check(url):
        return accepted([row(price=90.0, currency="BRL", url=url)], [page("Preço: 90", url=url)], "BR")

    assert check(LOJA) == [(LOJA, 90.0)]
    assert check(A) == []


@pytest.mark.parametrize("written", [
    "http://www.shop-a.com/products/posture-corrector/",
    "https://SHOP-A.com/products/posture-corrector#reviews",
])
def test_the_same_page_written_differently_is_the_same_page(written):
    assert len(accepted([row(url=written)], [page("$24.99")])) == 1


@pytest.mark.parametrize("text", [
    f"[Posture Corrector]({A}) $24.99",
    f"|[Posture Corrector]({A})|$24.99|",
    f"See {A}. It costs $24.99",
    f'{{"url":"{A}","price":"24.99"}}',
])
def test_links_in_the_text_do_not_hide_the_price(text):
    assert accepted([row()], [page(text)]) == [(A, 24.99)]


@pytest.mark.parametrize(("text", "price"), [
    ("Was $49.99, now $24.99. You save $25.00 (50% off).", 24.99),
    ("Regular price $49.99 Sale price $24.99", 24.99),
    ("Original price: $49.99\nCurrent price: $24.99\nFree shipping on orders over $35.00", 24.99),
    ("The product costs $24.99 in black, or 4 interest-free payments of $6.25", 24.99),
    ("$24.99 (was $49.99)", 24.99),
    ("$24.99 + free shipping", 24.99),
    ("Posture Corrector - $24.99", 24.99),
    ("**Current Price:** $24.99\n**Original Price:** $49.99 (50% off)\n**Shipping:** Free", 24.99),
    ("Shipping: Free\nPrice: $24.99\nShipping: 3 days", 24.99),
    ("- Single unit: $24.99\n- 2-pack: $44.99", 24.99),
    ("Rated 4.75 out of 5 by 210 buyers. Price: $24.99", 24.99),
])
def test_the_selling_price_next_to_other_amounts_is_accepted(text, price):
    assert accepted([row(price=price)], [page(text)]) == [(A, price)]


@pytest.mark.parametrize(("text", "price"), [
    ("R$ 499,00 ou 10x de R$ 49,90", 499.0),
    ("R$ 499,00 em até 10x sem juros", 499.0),
    ("De R$ 499,00 por R$ 249,00", 249.0),
    ("De: R$ 499,00\nPor: R$ 249,00\n12x de R$ 20,75 sem juros", 249.0),
    ("R$ 249,00 à vista no Pix", 249.0),
    ("10x sem juros ou R$ 249,00 à vista", 249.0),
    ("Preço: R$ 249,00\nFrete: grátis", 249.0),
])
def test_the_brazilian_selling_price_next_to_other_amounts_is_accepted(text, price):
    assert accepted([row(price=price, currency="BRL", url=LOJA)], [page(text, url=LOJA)], "BR") == [(LOJA, price)]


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


def test_plain_search_text_confirms_nothing():
    # The CLI's web search gives one block: a list of links, and text a search model wrote about all of
    # them. Nothing ties a number to a link, and no page was opened.
    c = "https://shop-c.com/p"
    links = f'Links: [{{"title":"A","url":"{A}"}}, {{"title":"B","url":"{B}"}}, {{"title":"C","url":"{c}"}}]'
    results = [ToolResult(text=f'Web search results for query: "posture corrector"\n\n{links}\n\n'
                               "Prices for posture correctors typically range from $19.99 to $59.99.",
                          asked="posture corrector")]
    rows = [row(price=19.99, url=A), row(price=59.99, url=B)]
    assert accepted(rows, results) == []
    assert rejected(rows, results) == {"page not in the web tool results": 2}
    assert accepted([row()], [ToolResult(text=f"{A} costs $24.99")]) == []


def test_a_page_that_refused_to_open_confirms_nothing():
    hit = page("Posture Corrector, $24.99")
    refused = ToolResult(text="", url=A, refused=True)
    for results in ([hit, refused], [refused, hit], [page("$24.99", url=f"{A}?ref=ads"), refused]):
        rows = [row(url=next(r.url for r in results if not r.refused))]
        assert accepted(rows, results) == []
        assert rejected(rows, results) == {"page did not open": 1}
    assert accepted([row(url=B)], [page("$24.99", url=B), refused]) == [(B, 24.99)]


def test_a_longer_address_is_another_page():
    for url in (f"{A}-pro", f"{A}/reviews", f"{A}?variant=2"):
        assert accepted([row(url=A)], [page("It costs $24.99", url=url)]) == []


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
    ("$24.99% off", 24.99),
    ("price 24,99 % off", 24.99),
    ("model X24.99", 24.99),
    ("24.99mm wide", 24.99),
    ("2 for $250", 25.0),
])
def test_part_of_another_number_is_not_the_price(text, price):
    assert accepted([row(price=price)], [page(text)]) == []


@pytest.mark.parametrize("text", ["25 reviews", "Updated 25 November", "item 25 of 40", "4.5 stars, 25 sold",
                                  "save 25%", "save $25%", "25.00", "25,00", "It weighs 25.00", "SKU 25.00"])
def test_a_number_without_a_currency_or_price_word_is_not_a_price(text):
    assert accepted([row(price=25.0)], [page(text)]) == []


@pytest.mark.parametrize(("text", "price"), [
    ("4 interest-free payments of $12.50", 12.5),
    ("4 installments $12.50", 12.5),
    ("Pay in 4: $12.50", 12.5),
    ("$12.50/mo", 12.5),
    ("$12.50 per month", 12.5),
    ("$12.50 x 4", 12.5),
    ("Was $49.99", 49.99),
    ("(was: $49.99)", 49.99),
    ("~~$49.99~~ $24.99", 49.99),
    ("Original price: $49.99", 49.99),
    ("original price was $49.99", 49.99),
    ("$49.99 (original)", 49.99),
    ("Compare at $49.99", 49.99),
    ('{"price": 24.99, "compare_at_price": 49.99}', 49.99),
    ("List price: $49.99", 49.99),
    ("RRP $49.99", 49.99),
    ("MSRP: $49.99", 49.99),
    ("Regular price $49.99 Sale price $24.99", 49.99),
    ("reduced from $49.99 to $24.99", 49.99),
    ("from $49.99 to $24.99", 49.99),
    ("Save $10.00", 10.0),
    ("You save: $10.00", 10.0),
    ("$10.00 off", 10.0),
    ("$10 off your first order", 10.0),
    ("Discount: $10.00", 10.0),
    ("$10 coupon", 10.0),
    ("-$24.99", 24.99),
    ("\u2212$24.99", 24.99),
    ("XL +$5.00", 5.0),
    ("Shipping: $5.99", 5.99),
    ("Shipping | $5.99", 5.99),
    ("Standard shipping costs $5.99", 5.99),
    ("$5.99 shipping", 5.99),
    ("$24.99 + $5.99 delivery", 5.99),
    ("Free shipping on orders over $35.00", 35.0),
    ("Free shipping on $35+", 35.0),
    ("Posture correctors under $30.00", 30.0),
    ("$2.49 / each, pack of 10", 2.49),
    ("$2.49 each, pack of 10", 2.49),
    ("($2.49/count)", 2.49),
    ("$2.49 per count", 2.49),
    ("Unit price $2.49", 2.49),
    ("$3.99 lb", 3.99),
    ("Rated 4.75 out of 5", 4.75),
    ("30.45 cm", 30.45),
    ("24.99 lb", 24.99),
    ("price 24.99 cm", 24.99),
    ("price 24.99 kr", 24.99),
    ("Price per unit: $2.49", 2.49),
    ("It retails for $49.99", 49.99),
    ("It normally sells for $49.99", 49.99),
    ("$19.99 - $59.99", 59.99),
    ("Prices typically range from $19.99 to $59.99", 19.99),
    ("Prices typically range from $19.99 to $59.99", 59.99),
    ("between $19.99 and $59.99", 59.99),
    ("The average price is about $40.00", 40.0),
    ("Used: $12.00", 12.0),
    ("Add a 2-year warranty for $4.99", 4.99),
])
def test_an_amount_the_page_gives_another_meaning_is_not_the_price(text, price):
    assert accepted([row(price=price)], [page(text)]) == []


@pytest.mark.parametrize(("text", "price"), [
    ("12x de R$ 9,99 sem juros", 9.99),
    ("12 x R$ 9,99", 9.99),
    ("12x de **R$ 9,99**", 9.99),
    ("3x no cartão: R$ 29,97", 29.97),
    ("**De:** R$ 499,00 **Por:** R$ 249,00", 499.0),
    ("R$ 9,99 sem juros", 9.99),
    ("R$ 499,00 ou 10x de R$ 49,90", 49.9),
    ("10 parcelas de R$ 49,90", 49.9),
    ("R$ 49,90/mês", 49.9),
    ("R$ 49,90 por mês", 49.9),
    ("De R$ 499,00 por R$ 249,00", 499.0),
    ("De: R$ 499,00\nPor: R$ 249,00", 499.0),
    ("Preço de: R$ 499,00 Preço por: R$ 249,00", 499.0),
    ("Preço original: R$ 499,00", 499.0),
    ("Antes R$ 499,00", 499.0),
    ("Economize R$ 250,00", 250.0),
    ("R$ 250,00 de desconto", 250.0),
    ("Frete: R$ 15,90", 15.9),
    ("Frete grátis acima de R$ 199,00", 199.0),
    ("R$ 4,90 cada", 4.9),
    ("R$ 4,90/unidade", 4.9),
    ("de R$ 89,90 a R$ 120,00", 120.0),
])
def test_a_brazilian_amount_with_another_meaning_is_not_the_price(text, price):
    assert accepted([row(price=price, currency="BRL", url=LOJA)], [page(text, url=LOJA)], "BR") == []


def test_an_old_price_is_not_confirmed_by_another_mention_of_it():
    text = "Price R$ 249,00 (was R$ 499,00). R$ 499,00 less 50% is R$ 249,00."
    assert accepted([row(price=499.0, currency="BRL", url=LOJA)], [page(text, url=LOJA)], "BR") == []


def test_numbers_inside_links_are_not_prices():
    text = f"{A} https://shop-a.com/price:25 https://shop-a.com/sale-24.99"
    assert accepted([row(price=24.99), row(price=25.0)], [page(text)]) == []


def test_a_number_the_model_asked_about_is_not_confirmed_by_the_answer():
    # A model that answers a question repeats the number in it: an echo is not evidence.
    for asked in ("Is the price $24.99?", "24.99 or less?", "Is it 24,99?"):
        assert accepted([row()], [page("The page does not show $24.99.", asked=asked)]) == []
    assert accepted([row(price=25.0)], [page("No, the price 25 is not shown.", asked="Does it cost 25?")]) == []


# --- one price per page -----------------------------------------------------------------


def test_pack_sizes_on_one_page_count_once_with_the_lowest_price():
    # Otherwise one page's pack sizes outvote the other site in the median.
    results = [page("1 pack $24.99, 2 pack $44.99, 3 pack $64.99"), page("$24.99", url=B)]
    for tiers in ((24.99, 44.99, 64.99), (64.99, 44.99, 24.99)):
        rows = [*(row(price=p) for p in tiers), row(url=B)]
        assert accepted(rows, results) == [(A, 24.99), (B, 24.99)]
        assert rejected(rows, results) == {"page already has a price": 2}


def test_variants_of_one_page_count_once():
    urls = [f"{A}?variant={n}" for n in (1, 2, 3)]
    prices = (44.99, 24.99, 64.99)
    results = [page(f"${p}", url=u) for p, u in zip(prices, urls, strict=True)]
    rows = [row(price=p, url=u) for p, u in zip(prices, urls, strict=True)]
    assert accepted(rows, results) == [(urls[1], 24.99)]
    assert rejected(rows, results) == {"page already has a price": 2}


def test_at_most_six_prices_are_kept():
    urls = [f"https://shop-{n}.com/p" for n in range(8)]
    assert len(accepted([row(url=u) for u in urls], [page("$24.99", url=u) for u in urls])) == MAX_PRICES == 6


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
    ("US", "USD", "CAD $24.99"),
    ("US", "USD", "MXN $24.99"),
    ("US", "USD", "$24.99 (CAD)"),
    ("US", "USD", "$24.99 cad"),
    ("US", "USD", "24.99 pesos"),
    ("US", "USD", "$24.99 pesos"),
    ("US", "USD", "The price is $24.99 in Canadian dollars"),
    ("US", "USD", "24.99 Australian dollars"),
    ("US", "USD", "AU $24.99"),
    ("US", "USD", '{"price": 24.99, "priceCurrency": "CAD"}'),
    ("US", "USD", '{"priceCurrency":"EUR","price":"24.99"}'),
    ("US", "USD", "price 24.99 euros"),
    ("US", "USD", "This store shows all its prices in Canadian dollars. The price of this item today is $24.99."),
    ("US", "USD", "The price is $24.99. Note that the currency that the store uses for this page is CAD."),
    ("BR", "BRL", "24.99 dólares"),
    ("BR", "BRL", "R$ 24,99 pesos"),
    ("BR", "BRL", "preço 24,99 euros"),
])
def test_a_price_the_page_shows_in_another_currency_is_rejected(country, currency, text):
    assert accepted([row(currency=currency)], [page(text)], country) == []


def test_an_explicit_us_dollar_price_is_not_ambiguous():
    text = "The price is US$24.99 today. The store also takes payment in Canadian dollars."
    assert accepted([row()], [page(text)]) == [(A, 24.99)]
    assert accepted([row()], [page(text.replace("US$", "$"))]) == []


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
def test_a_page_for_another_country_is_rejected(country, url):
    currency, text = ("USD", "Price: $39.99") if country == "US" else ("BRL", "Preço R$ 39,99")
    rows, results = [row(price=39.99, currency=currency, url=url)], [page(text, url=url)]
    assert accepted(rows, results, country) == []
    assert rejected(rows, results, country) == {"page for another country": 1}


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
def test_generic_and_own_country_sites_are_accepted(country, url):
    currency, text = ("USD", "Price: $39.99") if country == "US" else ("BRL", "Preço R$ 39,99")
    assert accepted([row(price=39.99, currency=currency, url=url)], [page(text, url=url)], country) == [(url, 39.99)]


def test_an_unmarked_price_on_a_portuguese_site_is_not_reais():
    url = "https://loja.pt/p"
    assert accepted([row(price=89.9, currency="BRL", url=url)], [page("Preço 89,90", url=url)], "BR") == []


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


@pytest.mark.parametrize("url", [
    "https://web.archive.org/web/2026/https://shop-a.com/p",
    "https://archive.ph/abc12",
    "https://webcache.googleusercontent.com/search?q=cache:shop-a.com/p",
    "https://shop--a-com.translate.goog/p",
    "https://r.jina.ai/https://shop-a.com/p",
    "https://12ft.io/https://shop-a.com/p",
])
def test_copies_of_a_page_served_by_another_host_never_confirm_a_price(url):
    """An archive, cache, translation or reader proxy would be a way around a shop that refuses the agent."""
    rows, results = [row(url=url)], [page("The current price is $24.99.", url=url)]
    assert accepted(rows, results) == []
    assert rejected(rows, results) == {"copy of a page on another host": 1}


def test_a_shop_whose_name_only_resembles_a_proxy_is_accepted():
    url = "https://myarchive.ph-store.com/p"
    assert accepted([row(url=url)], [page("The current price is $24.99.", url=url)]) == [(url, 24.99)]
