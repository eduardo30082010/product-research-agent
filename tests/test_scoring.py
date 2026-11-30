from datetime import date, timedelta

import pytest

from pra.models import Economics, Freight, Research, ScoreBreakdown, Signals, SupplierOffer
from pra.scoring import (
    assign_list,
    youtube_capped,
    breakdown,
    competition_score,
    confidence,
    demand_score,
    economics_score,
    prescore,
    risk_score,
    supplier_score,
    total_score,
)

TODAY = date(2026, 11, 29)
CM = "competitor_median"


def econ(margin=0.5, price_source="competitor_median"):
    return Economics(
        country="US", currency="USD", price=40.0, price_source=price_source,
        product_cost=8.0, shipping=6.0, import_tax=2.4, icms=0.0, payment_fees=1.6,
        returns=2.0, landed_cost=20.0, contribution=20.0, margin=margin, break_even_roas=2.0,
    )


def sig(quarters=None, providers=("cj", "youtube"), store_count=0, ml_sold=None, first_seen=None):
    return Signals(
        youtube_quarters=quarters, store_count=store_count, ml_sold=ml_sold,
        first_seen=first_seen, providers=set(providers),
    )


def offer(stock):
    return SupplierOffer(
        cj_pid="p1", cj_vid="v1", title="Posture corrector", cost_usd=8.0, weight_kg=0.3,
        stock_by_country=stock, image_url=None, url="https://cjdropshipping.com/p1",
    )


def freight(days=7, ships_from="CN"):
    return Freight(country="US", cost_usd=6.0, days_max=days, ships_from=ships_from)


# --- economics ---

def test_economics_fallback_capped_at_5():
    assert economics_score(econ(margin=0.7)) == pytest.approx(10.0)
    assert economics_score(econ(margin=0.7, price_source="fallback")) == pytest.approx(5.0)
    assert economics_score(econ(margin=0.4, price_source="fallback")) == pytest.approx(2.5)


def test_economics_clamped():
    assert economics_score(econ(margin=0.1)) == 0.0
    assert economics_score(econ(margin=0.95)) == 10.0
    assert economics_score(econ(margin=float("nan"))) == 0.0


# --- demand ---

def test_demand_durable_and_growth():
    # durable 4, growth 5/3.33 = 1.5 -> 6 + 4 * 0.75 = 9
    assert demand_score(sig([5, 4, 3, 3])) == pytest.approx(9.0)
    # ml_sold >= 100 adds 1, then clamped at 10
    assert demand_score(sig([5, 4, 3, 3], ml_sold=100)) == pytest.approx(10.0)
    assert demand_score(sig([5, 4, 3, 3], ml_sold=99)) == pytest.approx(9.0)


def test_demand_without_youtube_is_zero_not_crash():
    assert demand_score(sig(None)) == 0.0
    assert demand_score(sig(None, ml_sold=500)) == pytest.approx(1.0)


# --- competition, supplier, risk ---

def test_competition():
    assert competition_score(sig(store_count=0)) == 10.0
    assert competition_score(sig(store_count=3)) == 7.0
    assert competition_score(sig(store_count=25)) == 0.0


def test_unknown_store_count_scores_no_competition_points():
    assert competition_score(sig(store_count=None)) == 0.0


def test_supplier_uses_ship_from_stock_then_total():
    r = Research(supplier_has_reviews=True)
    assert supplier_score(offer({"CN": 1500}), freight(7, "CN"), r) == pytest.approx(10.0)
    # no stock listed for ships_from -> sum of all warehouses (150 + 100 = 250 -> 2 points)
    assert supplier_score(offer({"US": 150, "BR": 100}), freight(12, "CN"), r) == pytest.approx(7.0)
    assert supplier_score(offer({}), freight(None, "CN"), Research()) == 0.0
    assert supplier_score(offer({"CN": 199}), freight(13, "CN"), Research(supplier_has_reviews=False)) == 0.0


def test_risk():
    assert risk_score(Research()) == 10.0
    assert risk_score(Research(risk_flags=["trademark"])) == 7.0
    assert risk_score(Research(risk_flags=["a", "b", "c", "d"])) == 0.0


# --- aggregate ---

def test_total_of_all_ten_is_100():
    b = ScoreBreakdown(demand=10, economics=10, competition=10, supplier=10, risk=10, total=0)
    assert total_score(b) == pytest.approx(100.0)


def test_total_counts_missing_supplier_and_risk_as_zero():
    b = ScoreBreakdown(demand=10, economics=10, competition=10, total=0)
    assert total_score(b) == pytest.approx(70.0)


def test_prescore_scaled_to_100():
    s = sig([10, 3, 3, 3], ml_sold=200, store_count=0)
    assert prescore(econ(margin=0.7), s) == pytest.approx(100.0)
    assert prescore(econ(margin=0.3), sig(None, store_count=10)) == 0.0


def test_breakdown_before_and_after_research():
    s = sig([5, 4, 3, 3], store_count=3)
    before = breakdown(econ(0.5), s, offer({"CN": 1500}), freight(7), None)
    assert before.supplier is None and before.risk is None
    assert before.demand == pytest.approx(9.0) and before.economics == pytest.approx(5.0)
    assert before.total == pytest.approx((30 * 9 + 25 * 5 + 15 * 7) / 10)
    after = breakdown(econ(0.5), s, offer({"CN": 1500}), freight(7), Research(supplier_has_reviews=True))
    assert after.supplier == pytest.approx(10.0) and after.risk == pytest.approx(10.0)
    assert after.total == pytest.approx(before.total + 30.0)


# --- lists ---

def test_proven():
    assert assign_list(sig([5, 4, 3, 3]), TODAY, price_source=CM) == "proven"


def test_not_proven_when_one_quarter_thin():
    assert assign_list(sig([5, 4, 3, 2]), TODAY, price_source=CM) is None


def test_not_proven_with_one_provider():
    assert assign_list(sig([5, 4, 3, 3], providers=["youtube"]), TODAY, price_source=CM) is None


def test_emerging():
    first = TODAY - timedelta(days=90)
    assert assign_list(sig([8, 0, 0, 0], first_seen=first), TODAY, price_source=CM) == "emerging"


def test_not_emerging_when_too_small_or_too_old():
    assert assign_list(sig([2, 0, 0, 0], first_seen=TODAY - timedelta(days=30)), TODAY, price_source=CM) is None
    assert assign_list(sig([8, 0, 0, 0], first_seen=TODAY - timedelta(days=91)), TODAY, price_source=CM) is None
    assert assign_list(sig([8, 0, 0, 0], first_seen=None), TODAY, price_source=CM) is None


def test_no_list_without_youtube_evidence():
    assert assign_list(sig(None, providers=["cj", "ml", "stores"], first_seen=TODAY), TODAY, price_source=CM) is None


def test_fallback_price_never_proven():
    assert assign_list(sig([5, 4, 3, 3]), TODAY, price_source="fallback") is None
    first = TODAY - timedelta(days=10)
    assert assign_list(sig([8, 0, 0, 0], first_seen=first), TODAY, price_source="fallback") == "emerging"


# --- confidence ---

def test_confidence():
    assert confidence({"cj", "youtube"}, price_source=CM) == "medium"
    assert confidence({"cj", "youtube", "mercadolivre"}, price_source=CM) == "high"
    assert confidence({"cj"}, price_source=CM) == "low"
    assert confidence(set(), price_source=CM) == "low"
    assert confidence({"CJ", "cj", " "}, price_source=CM) == "low"


def test_fallback_price_is_low_confidence():
    assert confidence({"cj", "youtube", "mercadolivre"}, price_source="fallback") == "low"


# --- review finding: price source must be passed, never defaulted ---

def test_assign_list_requires_price_source():
    # A caller that leaves out the price source must fail loudly, not skip the
    # spec 14 rule (fallback price only in Emerging).
    with pytest.raises(TypeError):
        assign_list(sig([5, 4, 3, 3], providers=["cj", "youtube", "stores"]), TODAY)
    with pytest.raises(ValueError):
        assign_list(sig([5, 4, 3, 3]), TODAY, price_source=None)


def test_confidence_requires_price_source():
    with pytest.raises(TypeError):
        confidence({"cj", "youtube", "stores"})
    with pytest.raises(ValueError):
        confidence({"cj", "youtube", "stores"}, price_source=None)


# --- review finding: YouTube counts stop at the 50-result cap ---
# A count of 50 means "50 or more", so growth from capped counts is only a bound.

THREE = ("cj", "youtube", "stores")


def test_capped_counts_are_not_read_as_flat_growth():
    # [50, 50, 50, 50]: growth is unknown, not 1.0, so it earns no growth points
    assert demand_score(sig([50, 50, 50, 50])) == pytest.approx(6.0)
    assert assign_list(sig([50, 50, 50, 50], providers=THREE), TODAY, price_source=CM) is None
    # one fewer video in the oldest quarter does not make growth measurable
    assert assign_list(sig([50, 50, 50, 49], providers=THREE), TODAY, price_source=CM) is None
    assert demand_score(sig([50, 50, 50, 49])) == pytest.approx(6.0)


def test_capped_newest_quarter_is_a_lower_bound():
    # Q0 >= 50 against older quarters below the cap: growth is at least 50 / 20 = 2.5
    assert assign_list(sig([50, 30, 20, 10], providers=THREE), TODAY, price_source=CM) == "proven"
    assert demand_score(sig([50, 30, 20, 10])) == pytest.approx(10.0)
    # growth at least 50 / 49 > 1.0 is still proven growth
    assert assign_list(sig([50, 49, 49, 49]), TODAY, price_source=CM) == "proven"


def test_capped_older_quarter_with_lower_newest_is_not_rising():
    # Q1 >= 50 and Q0 = 45: growth cannot be shown, so not proven
    assert assign_list(sig([45, 50, 10, 10], providers=THREE), TODAY, price_source=CM) is None


def test_youtube_capped_flag():
    assert youtube_capped(sig([50, 50, 50, 50])) is True
    assert youtube_capped(sig([5, 50, 3, 3])) is True
    assert youtube_capped(sig([49, 49, 49, 49])) is False
    assert youtube_capped(sig(None)) is False
