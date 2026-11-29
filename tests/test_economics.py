import math

import pytest

from pra.config import Costs
from pra.economics import compute_economics
from pra.models import Economics, Freight, SupplierOffer

COSTS = Costs()


def offer(cost: float = 8.0) -> SupplierOffer:
    return SupplierOffer(
        cj_pid="p1",
        cj_vid="v1",
        cost_usd=cost,
        weight_kg=0.5,
        stock_by_country={"CN": 1000},
        image_url=None,
        url="https://cjdropshipping.com/product/p1",
    )


def freight(country, cost_usd, ships_from, days_max=10) -> Freight:
    return Freight(country=country, cost_usd=cost_usd, days_max=days_max, ships_from=ships_from)


# --- The plan's four cases ---

def test_us_exactly_at_threshold():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [40.0], 5.0, COSTS)
    assert e.import_tax == pytest.approx(2.4) and e.landed_cost == pytest.approx(20.0)
    assert e.margin == pytest.approx(0.5) and e.break_even_roas == pytest.approx(2.0)


def test_br_from_abroad():
    e = compute_economics(offer(cost=8), freight("BR", 6, "CN"), "BR", [300.0], 5.0, COSTS)
    assert (e.product_cost + e.shipping) == pytest.approx(70.0)
    assert e.import_tax == pytest.approx(42.0) and e.icms == pytest.approx(19.04)
    assert e.landed_cost == pytest.approx(158.04) and e.margin == pytest.approx(0.4732, abs=1e-4)


def test_br_domestic_no_tax():
    e = compute_economics(offer(cost=8), freight("BR", 6, "BR"), "BR", [300.0], 5.0, COSTS)
    assert e.import_tax == 0 and e.icms == 0 and e.break_even_roas == pytest.approx(300 / 203)


def test_fallback_price():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [], 5.0, COSTS)
    assert e.price_source == "fallback" and e.price == pytest.approx(3 * 16.4)


# --- Edge cases the plan leaves to the builder ---

def test_us_fields_currency_and_price_source():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [40.0], 5.0, COSTS)
    assert e.country == "US" and e.currency == "USD" and e.price_source == "competitor_median"
    assert e.product_cost == 8 and e.shipping == 6 and e.icms == 0
    assert e.payment_fees == pytest.approx(1.6) and e.returns == pytest.approx(2.0)
    assert e.contribution == pytest.approx(20.0)


def test_br_is_in_brl_and_fallback_uses_converted_costs():
    e = compute_economics(offer(cost=8), freight("BR", 6, "CN"), "BR", [], 5.0, COSTS)
    assert e.currency == "BRL" and e.price_source == "fallback"
    assert e.price == pytest.approx(3 * (70.0 + 42.0 + 19.04))


def test_us_ignores_fx_rate():
    a = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [40.0], 5.0, COSTS)
    b = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [40.0], 6.1, COSTS)
    assert a == b


def test_price_is_median_of_competitors():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [30.0, 50.0, 40.0, 100.0], 5.0, COSTS)
    assert e.price == pytest.approx(45.0) and e.price_source == "competitor_median"


def test_non_positive_competitor_prices_are_ignored():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [0.0, -5.0, math.nan, 40.0], 5.0, COSTS)
    assert e.price == pytest.approx(40.0) and e.price_source == "competitor_median"
    f = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [0.0], 5.0, COSTS)
    assert f.price_source == "fallback"


def test_contribution_at_or_below_zero_gives_infinite_roas():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [10.0], 5.0, COSTS)
    assert e.contribution < 0 and e.margin < 0 and e.break_even_roas == math.inf


def test_infinite_roas_survives_json_checkpoint():
    e = compute_economics(offer(cost=8), freight("US", 6, "CN"), "US", [10.0], 5.0, COSTS)
    assert Economics.model_validate_json(e.model_dump_json()).break_even_roas == math.inf


# --- Review finding: unknown freight cost must not crash the filter stage ---
# The plan runs economics before hard_filter (Task 13 filter stage), so a CJ quote
# with no price must come back as "unknown" (None), never as an exception.

def test_missing_freight_cost_is_unknown_not_crash():
    assert compute_economics(offer(cost=8), freight("US", None, "CN"), "US", [40.0], 5.0, COSTS) is None


def test_missing_br_freight_cost_is_unknown_not_crash():
    # Common for some BR routes: CJ's calculator returns no price for the pair.
    assert compute_economics(offer(cost=8), freight("BR", None, "CN"), "BR", [300.0], 5.0, COSTS) is None
    assert compute_economics(offer(cost=8), freight("BR", None, "BR"), "BR", [], 5.0, COSTS) is None


def test_missing_freight_days_still_prices():
    # Unknown delivery days do not affect money; hard_filter reports them as "missing data".
    e = compute_economics(offer(cost=8), freight("US", 6, "CN", days_max=None), "US", [40.0], 5.0, COSTS)
    assert e is not None and e.landed_cost == pytest.approx(20.0)


def test_freight_country_must_match():
    with pytest.raises(ValueError, match="country"):
        compute_economics(offer(cost=8), freight("BR", 6, "CN"), "US", [40.0], 5.0, COSTS)


def test_br_needs_positive_fx_rate():
    with pytest.raises(ValueError, match="fx"):
        compute_economics(offer(cost=8), freight("BR", 6, "CN"), "BR", [300.0], 0.0, COSTS)
