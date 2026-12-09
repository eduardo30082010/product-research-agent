"""Repricing: confirmed competitor prices from public pages replace the cost-based price, in code, before the critic."""

from __future__ import annotations

from datetime import date

import pytest

from pra.config import Settings, Thresholds
from pra.economics import compute_economics
from pra.models import (
    Candidate,
    CompetitorPrice,
    Freight,
    Research,
    ShortlistItem,
    Signals,
    SupplierOffer,
)
from pra.scoring import prescore
from pra.stages import Ctx
from pra.stages.reprice import NO_CONFIRMED_PRICE, reprice
from pra.stages.research import FAILED_FLAG, Researched

TODAY = date(2026, 12, 2)
PROVEN = Signals(youtube_quarters=[12, 6, 5, 4], store_count=None, first_seen=date(2025, 12, 10),
                 providers={"cj", "youtube"})
EMERGING = Signals(youtube_quarters=[8, 0, 0, 0], store_count=None, first_seen=date(2026, 10, 1),
                   providers={"cj", "youtube"})


def ctx(**settings):
    return Ctx(settings=Settings(**settings), conn=None, run_id=1, llm=None, http=None, cj=None, ml=None, today=TODAY,
               fx=5.0)


def shop(n):
    return f"https://shop-{n}.com/p"


def researched(*prices, country="US", signals=PROVEN, competitor=(), flags=()):
    """One researched item; `prices` are (value, url) pairs the evidence check accepted."""
    offer = SupplierOffer(cj_pid="P1", cj_vid="V1", title="Posture Corrector", cost_usd=8.0, weight_kg=0.3,
                          stock_by_country={"CN": 1500}, image_url=None, url="https://cjdropshipping.com/p1.html")
    freight = Freight(country=country, cost_usd=6.0, days_max=9, ships_from="CN")
    econ = compute_economics(offer, freight, country, list(competitor), 5.0, Settings().costs)
    currency = "USD" if country == "US" else "BRL"
    return Researched(
        item=ShortlistItem(
            candidate=Candidate(id="abc", name="Posture Corrector", category="fitness", keywords=[], sources=[]),
            country=country, offer=offer, freight=freight, economics=econ, signals=signals,
            prescore=prescore(econ, signals)),
        research=Research(risk_flags=list(flags), competitor_prices=[
            CompetitorPrice(price=value, currency=currency, url=url, retrieved=TODAY) for value, url in prices]),
    )


def test_two_sites_give_the_median_and_new_economics():
    r = researched((45.0, shop(1)), (50.0, shop(2)), (47.0, shop(2) + "/other"))
    [out] = reprice(ctx(), [r])
    econ = out.researched.item.economics
    assert out.dropped is None and out.repriced
    assert (econ.price, econ.price_source, econ.currency) == (47.0, "competitor_median", "USD")
    # 8.00 product + 6.00 shipping + 2.40 duty, plus 4% fees and 5% returns on the new price
    assert econ.landed_cost == pytest.approx(16.4 + 0.09 * 47.0)
    assert econ.margin == pytest.approx(1 - 16.4 / 47.0 - 0.09)
    assert out.researched.item.prescore == prescore(econ, PROVEN) > r.item.prescore  # no longer capped
    assert r.item.economics.price_source == "fallback"  # the checkpointed record is not changed


def test_two_prices_from_one_site_are_not_enough():
    r = researched((45.0, "https://www.shop.com/a"), (50.0, "https://eu.shop.com/b"))
    [out] = reprice(ctx(), [r])
    assert out.dropped == NO_CONFIRMED_PRICE == "no confirmed competitor price"
    assert not out.repriced and out.researched == r


def test_brazilian_shops_under_com_br_are_different_sites():
    [out] = reprice(ctx(), [researched((350.0, "https://loja-a.com.br/p"), (360.0, "https://loja-b.com.br/p"),
                                       country="BR")])
    assert out.repriced and out.researched.item.economics.price == 355.0
    assert out.researched.item.economics.currency == "BRL"
    [out] = reprice(ctx(), [researched((350.0, "https://produto.mercadolivre.com.br/1"),
                                       (360.0, "https://lista.mercadolivre.com.br/2"), country="BR")])
    assert out.dropped == NO_CONFIRMED_PRICE


@pytest.mark.parametrize(("prices", "reason"), [
    ((30.0, 32.0), "margin"),
    ((19.0, 20.0), "price band"),
    ((200.0, 210.0), "price band"),
])
def test_an_item_that_fails_the_filters_at_the_confirmed_price_is_dropped(prices, reason):
    [out] = reprice(ctx(), [researched(*((p, shop(n)) for n, p in enumerate(prices)))])
    assert out.dropped == f"{reason} (at the confirmed competitor price)"


def test_the_owners_thresholds_apply():
    r = researched((45.0, shop(1)), (50.0, shop(2)))
    [out] = reprice(ctx(thresholds=Thresholds(min_margin=0.6)), [r])
    assert out.dropped.startswith("margin")


def test_an_emerging_item_without_confirmed_prices_keeps_its_estimate():
    r = researched((45.0, shop(1)), signals=EMERGING)
    [out] = reprice(ctx(), [r])
    assert out.dropped is None and not out.repriced and out.researched == r


def test_an_emerging_item_can_also_fail_at_the_confirmed_price():
    [out] = reprice(ctx(), [researched((30.0, shop(1)), (32.0, shop(2)), signals=EMERGING)])
    assert out.dropped == "margin (at the confirmed competitor price)"


def test_an_item_with_a_competitor_price_is_left_alone():
    r = researched((90.0, shop(1)), (95.0, shop(2)), competitor=[45.0])
    [out] = reprice(ctx(), [r])
    assert out.dropped is None and not out.repriced and out.researched == r


def test_failed_research_is_left_to_the_critic_stage():
    # The critic stage rejects it as "research failed" without asking the model.
    r = researched(flags=[FAILED_FLAG])
    [out] = reprice(ctx(), [r])
    assert out.dropped is None and out.researched == r


def test_repricing_twice_gives_the_same_result():
    items = [researched((45.0, shop(1)), (50.0, shop(2))), researched(), researched(signals=EMERGING)]
    assert reprice(ctx(), items) == reprice(ctx(), items)


def test_two_ebay_sellers_are_two_sites_and_one_seller_twice_is_one():
    item = "https://www.ebay.com/itm/"
    r = researched((45.0, item + "1"), (49.0, item + "2"))
    prices = r.research.competitor_prices
    r.research.competitor_prices = [prices[0].model_copy(update={"seller": "anna"}),
                                    prices[1].model_copy(update={"seller": "anna"})]
    assert reprice(ctx(), [r])[0].dropped == NO_CONFIRMED_PRICE
    r.research.competitor_prices[1] = prices[1].model_copy(update={"seller": "bob"})
    [out] = reprice(ctx(), [r])
    assert out.dropped is None and out.researched.item.economics.price == 47.0
