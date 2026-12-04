"""Sub-scores, pre-score, total, list assignment and confidence. Plain code, no model.

Every sub-score is 0-10 and clamped. Formulas (shown in the report's score breakdown):

- demand: durable_quarters = YouTube quarters with at least 3 videos;
  growth = Q0 / max(mean(Q1..Q3), 1).
  demand = 6 * durable_quarters / 4 + 4 * min(growth / 2, 1), plus 1 if Mercado Livre
  sold >= 100, plus 1 if the product passed the filters in at least 4 earlier weeks
  with a completed run (own history). No YouTube lookup (quarters None) means durable_quarters = 0
  and growth = 0. Own history never puts a product in a list by itself.
  A quarter's value is its relevant videos; sources/youtube.py scales a full result page
  to videos per 90 days, so a value can pass 50 and is used like any other.
- economics: 10 * (margin - 0.3) / 0.4, capped at 5 when the price is the fallback
  (no competitor price found).
- competition: 10 - competitor store count.
- supplier: 4 if stock >= 1000, 2 if stock >= 200, else 0; plus 3 if delivery <= 7 days,
  2 if <= 12 days, else 0; plus 3 if research found supplier reviews.
- risk: 10 - 3 per risk flag from research.

Weights: demand 30, economics 25, competition 15, supplier 15, risk 15.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Iterable, Literal

from pra.models import Economics, Freight, Research, ScoreBreakdown, Signals, SupplierOffer

PriceSource = Literal["competitor_median", "fallback"]

W_DEMAND, W_ECONOMICS, W_COMPETITION, W_SUPPLIER, W_RISK = 30, 25, 15, 15, 15

DURABLE_MIN_COUNT = 3  # videos in a quarter for it to count as steady demand
HISTORY_MIN_WEEKS = 4  # earlier weeks with a completed run a product passed the filters in, for the history point
EMERGING_DAYS = 90
EMERGING_MIN_GROWTH = 2.0
EMERGING_MIN_Q0 = 6


def _clamp(x: float) -> float:
    if math.isnan(x):
        return 0.0
    return max(0.0, min(10.0, float(x)))


def _youtube(signals: Signals) -> tuple[int, float] | None:
    """(durable_quarters, growth), or None when YouTube was not looked up."""
    q = signals.youtube_quarters
    if not q:
        return None
    durable = sum(1 for c in q[:4] if c >= DURABLE_MIN_COUNT)
    older = q[1:4]
    mean_older = sum(older) / len(older) if older else 0.0
    growth = q[0] / max(mean_older, 1.0)
    return durable, growth


def _check_price_source(price_source: object) -> None:
    """The price source is required so the spec 14 fallback rule cannot be skipped."""
    if price_source not in ("competitor_median", "fallback"):
        raise ValueError(
            f"price_source must be 'competitor_median' or 'fallback', got {price_source!r}"
        )


def _distinct(providers: Iterable[str]) -> int:
    """Count independent providers; two signals from one provider count once."""
    return len({p.strip().lower() for p in providers if p and p.strip()})


def demand_score(signals: Signals) -> float:
    durable, growth = _youtube(signals) or (0, 0.0)
    score = 6 * durable / 4 + 4 * min(growth / 2, 1.0)
    if signals.ml_sold is not None and signals.ml_sold >= 100:
        score += 1
    if signals.history_weeks is not None and signals.history_weeks >= HISTORY_MIN_WEEKS:
        score += 1
    return _clamp(score)


def economics_score(econ: Economics) -> float:
    score = _clamp(10 * (econ.margin - 0.3) / 0.4)
    if econ.price_source == "fallback":
        score = min(score, 5.0)
    return score


def competition_score(signals: Signals) -> float:
    if signals.store_count is None:  # no store catalog read: unknown is not evidence
        return 0.0
    return _clamp(10 - signals.store_count)


def supplier_score(offer: SupplierOffer, freight: Freight, research: Research) -> float:
    stock = offer.stock_by_country.get(freight.ships_from) or sum(offer.stock_by_country.values())
    score = 4 if stock >= 1000 else 2 if stock >= 200 else 0
    days = freight.days_max
    if days is not None:
        score += 3 if days <= 7 else 2 if days <= 12 else 0
    if research.supplier_has_reviews:
        score += 3
    return _clamp(score)


def risk_score(research: Research) -> float:
    return _clamp(10 - 3 * len(research.risk_flags))


def prescore(econ: Economics, signals: Signals) -> float:
    """Weighted demand, economics and competition, scaled to 0-100."""
    weighted = (
        W_DEMAND * demand_score(signals)
        + W_ECONOMICS * economics_score(econ)
        + W_COMPETITION * competition_score(signals)
    )
    return weighted / (W_DEMAND + W_ECONOMICS + W_COMPETITION) * 10


def total_score(b: ScoreBreakdown) -> float:
    """All five parts scaled to 0-100. Supplier or risk not yet scored counts as 0."""
    weighted = (
        W_DEMAND * b.demand
        + W_ECONOMICS * b.economics
        + W_COMPETITION * b.competition
        + W_SUPPLIER * (b.supplier or 0.0)
        + W_RISK * (b.risk or 0.0)
    )
    return weighted / (W_DEMAND + W_ECONOMICS + W_COMPETITION + W_SUPPLIER + W_RISK) * 10


def breakdown(
    econ: Economics,
    signals: Signals,
    offer: SupplierOffer,
    freight: Freight,
    research: Research | None,
) -> ScoreBreakdown:
    """Score breakdown; supplier and risk stay None until research exists."""
    b = ScoreBreakdown(
        demand=demand_score(signals),
        economics=economics_score(econ),
        competition=competition_score(signals),
        supplier=supplier_score(offer, freight, research) if research is not None else None,
        risk=risk_score(research) if research is not None else None,
        total=0.0,
    )
    b.total = total_score(b)
    return b


def assign_list(
    signals: Signals,
    today: date,
    *,
    price_source: PriceSource,
) -> Literal["proven", "emerging"] | None:
    """Proven and rising, Emerging, or None (not reported). Rules are never loosened.

    No YouTube lookup means no list. A fallback price (no competitor price) is allowed
    only in Emerging (spec section 14). `price_source` is required (pass
    `economics.price_source`); leaving it out raises instead of skipping that rule.
    """
    _check_price_source(price_source)
    yt = _youtube(signals)
    if yt is None:
        return None
    durable, growth = yt
    if (
        durable == 4
        and growth > 1.0
        and _distinct(signals.providers) >= 2
        and price_source != "fallback"
    ):
        return "proven"
    q0 = signals.youtube_quarters[0]
    if (
        signals.first_seen is not None
        and signals.first_seen >= today - timedelta(days=EMERGING_DAYS)
        and growth >= EMERGING_MIN_GROWTH
        and q0 >= EMERGING_MIN_Q0
    ):
        return "emerging"
    return None


def confidence(
    providers: Iterable[str],
    *,
    price_source: PriceSource,
) -> Literal["high", "medium", "low"]:
    """High with 3+ independent providers, medium with 2, low otherwise or on a fallback price.

    `price_source` is required (pass `economics.price_source`); a fallback price is always low.
    """
    _check_price_source(price_source)
    if price_source == "fallback":
        return "low"
    n = _distinct(providers)
    return "high" if n >= 3 else "medium" if n == 2 else "low"

