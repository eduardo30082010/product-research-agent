"""Repricing between research and the critic (spec sections 8 and 14, owner's decision 2026-12-02).

For an item without a competitor price, the price check reads the prices shop pages publish in
their product data (pricecheck.py). Code then decides, without any Claude call:

- Accepted prices from at least MIN_SITES different sites (each eBay seller counts as one): the median replaces the cost-based
  estimate (3 x cost), the economics and the pre-score are computed again, and the hard filters run
  again. An item that now fails is dropped with that reason.
- Fewer sites: the item keeps its estimate, which is allowed only in Emerging. An item that was
  shortlisted only for Proven is dropped as NO_CONFIRMED_PRICE.

Dropped items never reach the critic or a list. The result follows from the saved research records,
the run's exchange rate and the settings alone, so nothing is saved here: a resumed run computes it
again and gets the same prices.
"""

from __future__ import annotations

from dataclasses import dataclass

from pra.economics import compute_economics
from pra.filters import hard_filter
from pra.pricecheck import site_of
from pra.scoring import assign_list, prescore
from pra.stages import Ctx
from pra.stages.research import FAILED_FLAG, Researched

MIN_SITES = 2
NO_CONFIRMED_PRICE = "no confirmed competitor price"
AT_CONFIRMED_PRICE = "(at the confirmed competitor price)"  # added to a hard-filter reason


@dataclass
class Repriced:
    """One researched item after repricing. `dropped` is None, or why it goes no further."""

    researched: Researched  # with the economics the critic, the pick and the report use
    repriced: bool = False  # the confirmed competitor prices were used, also when the item then failed
    dropped: str | None = None


def _reprice_one(ctx: Ctx, r: Researched) -> Repriced:
    it = r.item
    # Failed research has no prices; the critic stage rejects it as FAILED_FLAG without a call.
    if it.economics.price_source != "fallback" or FAILED_FLAG in r.research.risk_flags:
        return Repriced(r)
    prices = [p for p in r.research.competitor_prices if p.currency == it.economics.currency]
    if len({(site_of(p.url), p.seller) for p in prices if site_of(p.url)}) < MIN_SITES:
        listed = assign_list(it.signals, ctx.today, price_source="fallback")
        return Repriced(r, dropped=None if listed else NO_CONFIRMED_PRICE)
    econ = compute_economics(it.offer, it.freight, it.country, [p.price for p in prices], ctx.fx, ctx.settings.costs)
    reason = hard_filter(it.offer, it.freight, econ, it.country, ctx.settings.thresholds)
    if reason is not None:
        return Repriced(r, repriced=True, dropped=f"{reason} {AT_CONFIRMED_PRICE}")
    item = it.model_copy(update={"economics": econ, "prescore": prescore(econ, it.signals)})
    return Repriced(r.model_copy(update={"item": item}), repriced=True)


def reprice(ctx: Ctx, researched: list[Researched]) -> list[Repriced]:
    """Every researched item, in order, with its confirmed price or the reason it is dropped."""
    return [_reprice_one(ctx, r) for r in researched]
