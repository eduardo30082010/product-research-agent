"""Landed cost, contribution and break-even ROAS per product and country (spec section 8).

All arithmetic is here, in code. Models never compute money.

Unknown inputs: a freight quote without a cost cannot be priced, so
compute_economics returns None ("unknown") for it instead of guessing or
raising. The filter stage runs economics before hard_filter, passes the None
through, and hard_filter reports it as "missing data".
"""

from __future__ import annotations

import math
import statistics

from pra.config import Costs
from pra.models import Country, Economics, Freight, SupplierOffer

FALLBACK_MARKUP = 3.0


def compute_economics(
    offer: SupplierOffer,
    freight: Freight,
    country: Country,
    competitor_prices: list[float],
    fx_usd_brl: float,
    costs: Costs,
) -> Economics | None:
    """Return the unit economics in the country's currency, or None if unknown.

    None means the freight cost is unknown (CJ gave no quote for the route);
    the caller treats it as "missing data", never as a crash.

    competitor_prices must already be in the country's currency (USD for US,
    BRL for Brazil). fx_usd_brl converts the supplier's USD costs for Brazil
    and is ignored for the US.
    """
    if freight.cost_usd is None:
        return None
    if freight.country != country:
        raise ValueError(f"freight country {freight.country} does not match {country}")

    if country == "BR":
        if not (math.isfinite(fx_usd_brl) and fx_usd_brl > 0):
            raise ValueError(f"fx_usd_brl must be a positive number, got {fx_usd_brl}")
        rate, currency = fx_usd_brl, "BRL"
    else:
        rate, currency = 1.0, "USD"

    product_cost = offer.cost_usd * rate
    shipping = freight.cost_usd * rate

    if country == "US":
        import_tax = costs.us_duty_rate * product_cost
        icms = 0.0
    elif freight.ships_from != "BR":
        import_tax = costs.br_import_tax_rate * (product_cost + shipping)
        icms = costs.br_icms_rate * (product_cost + shipping + import_tax)
    else:
        import_tax = 0.0
        icms = 0.0

    valid_prices = [p for p in competitor_prices if math.isfinite(p) and p > 0]
    if valid_prices:
        price = statistics.median(valid_prices)
        price_source = "competitor_median"
    else:
        price = FALLBACK_MARKUP * (product_cost + shipping + import_tax + icms)
        price_source = "fallback"
    if price <= 0:
        raise ValueError("price must be positive to compute margin")

    payment_fees = costs.payment_fee_rate * price
    returns = costs.return_allowance_rate * price
    landed_cost = product_cost + shipping + import_tax + icms + payment_fees + returns
    contribution = price - landed_cost
    margin = contribution / price
    break_even_roas = price / contribution if contribution > 0 else math.inf

    return Economics(
        country=country,
        currency=currency,
        price=price,
        price_source=price_source,
        product_cost=product_cost,
        shipping=shipping,
        import_tax=import_tax,
        icms=icms,
        payment_fees=payment_fees,
        returns=returns,
        landed_cost=landed_cost,
        contribution=contribution,
        margin=margin,
        break_even_roas=break_even_roas,
    )
