from __future__ import annotations

from datetime import date
from pathlib import Path

from brand.inputs import brief_from, competitor_pages, slug_for
from pra.models import CompetitorPrice, Economics, Freight, Pick

FIXTURE = Path(__file__).parent / "fixtures" / "brand_pick.json"


def sample_pick() -> Pick:
    return Pick.model_validate_json(FIXTURE.read_text(encoding="utf-8"))


def test_competitor_pages_keeps_store_listings_and_pricecheck_pages():
    pages = competitor_pages(sample_pick())
    assert [p.provider for p in pages] == ["shopify", "shopify", "mercadolivre", "pricecheck"]
    assert not any("cjdropshipping" in p.url or "youtube" in p.url for p in pages)


def test_competitor_pages_one_entry_per_url():
    pick = sample_pick()
    shop_url = pick.candidate.sources[1].url
    pick.research.competitor_prices.append(
        CompetitorPrice(price=40.0, currency="USD", url=shop_url, retrieved=date(2026, 12, 7)))
    pages = competitor_pages(pick)
    assert [p.url for p in pages].count(shop_url) == 1
    assert next(p for p in pages if p.url == shop_url).provider == "shopify"


def test_slug_for():
    assert slug_for(12, "Under-Desk Cable Management Tray") == "b12-under-desk-cable"
    assert slug_for(7, "Organizador de Gaveta Ação") == "b7-organizador-de-gaveta"


def test_brief_from_two_countries():
    us = sample_pick()
    br = sample_pick().model_copy(update={
        "country": "BR",
        "economics": Economics(country="BR", currency="BRL", price=129.9, price_source="competitor_median",
                               product_cost=35, shipping=20, import_tax=0, icms=0, payment_fees=5, returns=6,
                               landed_cost=66, contribution=63.9, margin=0.49, break_even_roas=2.03),
        "freight": Freight(country="BR", cost_usd=5.0, days_max=14, ships_from="CN"),
    })
    brief = brief_from([(12, us), (13, br)], "b12-under-desk-cable")
    assert brief.pick_ids == [12, 13]
    assert [(m.country, m.price, m.currency, m.days_max, m.pick_id) for m in brief.markets] == [
        ("US", 39.99, "USD", 8, 12), ("BR", 129.9, "BRL", 14, 13)]
    assert brief.product_name == "Under-Desk Cable Management Tray"
    assert brief.top_complaints == us.research.top_complaints
    assert len(brief.competitor_pages) == 4
