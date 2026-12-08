"""Records the brand agent saves between stages."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from pra.models import Country


class CompetitorPage(BaseModel):
    """A page that sells the product: a competitor store listing, a Mercado Livre listing, or a shop
    page the price check read."""

    url: str
    provider: Literal["shopify", "mercadolivre", "pricecheck"]
    note: str = ""


class Market(BaseModel):
    """One country the product sells in, from that country's pick."""

    country: Country
    price: float
    currency: Literal["USD", "BRL"]
    days_max: int | None
    pick_id: int


class Brief(BaseModel):
    """What the brand is built around: the product, its markets and the pages that already sell it."""

    slug: str
    pick_ids: list[int]
    product_name: str
    category: str
    keywords: list[str]
    image_url: str | None
    supplier_url: str
    markets: list[Market]
    demand_summary: str
    top_complaints: list[str]
    risk_flags: list[str]
    competitor_pages: list[CompetitorPage]
