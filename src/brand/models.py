"""Records the brand agent saves between stages."""

from __future__ import annotations

from datetime import date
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


class StoreSignals(BaseModel):
    """Free clues to how well a competitor store does. Estimates, not proof; None means unknown."""

    site: str
    home_url: str
    product_url: str | None
    reviews: int | None
    domain_created: date | None
    loaded: bool
    shots: list[str] = []


class Inspiration(BaseModel):
    """The competitor stores the directions learn from, best first."""

    stores: list[StoreSignals]
    note: str = ""


class TrademarkCheck(BaseModel):
    office: Literal["USPTO", "INPI"]
    status: Literal["clear", "conflict", "unknown"]
    url: str


class NameCheck(BaseModel):
    """What the free checks say about one brand name. None means unknown, never free."""

    name: str
    label: str
    com: bool | None
    com_br: bool | None
    similar_to: str | None
    trademarks: list[TrademarkCheck]
    checked: date
