"""Shared records. Later tasks add their own records to this module."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

Country = Literal["US", "BR"]
Category = Literal["home", "fitness", "electronics_accessory"]


class Evidence(BaseModel):
    url: str
    retrieved: date
    provider: str
    note: str = ""


class Candidate(BaseModel):
    id: str
    name: str
    category: Category
    keywords: list[str]
    sources: list[Evidence]


class SupplierOffer(BaseModel):
    cj_pid: str
    cj_vid: str
    title: str = ""
    cost_usd: float
    weight_kg: float | None
    stock_by_country: dict[str, int]
    image_url: str | None
    url: str


class Freight(BaseModel):
    country: Country
    cost_usd: float | None
    days_max: int | None
    ships_from: str


# --- Records shared across tasks (defined up front so tasks can be built in parallel) ---

class Economics(BaseModel):
    """All money in the country's currency (USD for US, BRL for Brazil)."""

    # break_even_roas is inf when contribution <= 0; keep it as Infinity in JSON checkpoints.
    model_config = ConfigDict(ser_json_inf_nan="constants")

    country: Country
    currency: Literal["USD", "BRL"]
    price: float
    price_source: Literal["competitor_median", "fallback"]
    product_cost: float
    shipping: float
    import_tax: float
    icms: float
    payment_fees: float
    returns: float
    landed_cost: float
    contribution: float
    margin: float
    break_even_roas: float


class Signals(BaseModel):
    """Demand and competition signals. None means not looked up or unavailable."""

    youtube_quarters: list[int] | None = None  # 4 counts, newest first: 0-90, 90-180, 180-270, 270-365 days
    store_count: int | None = 0  # None = no competitor store catalog could be read
    ml_sold: int | None = None
    first_seen: date | None = None
    providers: set[str] = set()
    history_weeks: int | None = None  # earlier weeks with a completed run in which this product passed the filters


class ScoreBreakdown(BaseModel):
    demand: float
    economics: float
    competition: float
    supplier: float | None = None  # filled after deep research
    risk: float | None = None  # filled after deep research
    total: float


class CompetitorPrice(BaseModel):
    """A selling price a shop page publishes in its product data, read by code in pricecheck.py.
    In the country's currency."""

    price: float
    currency: Literal["USD", "BRL"]
    url: str
    title: str = ""
    retrieved: date
    seller: str = ""  # the eBay seller's number within one product (1, 2 ...), never the username; empty for a shop's own page


class Research(BaseModel):
    demand_summary: str = ""
    competition_summary: str = ""
    top_complaints: list[str] = []
    supplier_notes: str = ""
    supplier_has_reviews: bool | None = None
    risk_flags: list[str] = []
    evidence: list[Evidence] = []
    competitor_prices: list[CompetitorPrice] = []  # only asked for items without a competitor price


class Verdict(BaseModel):
    candidate_id: str
    keep: bool
    reason: str


class ShortlistItem(BaseModel):
    candidate: Candidate
    country: Country
    offer: SupplierOffer
    freight: Freight
    economics: Economics
    signals: Signals
    prescore: float


class AdTest(BaseModel):
    budget: float
    currency: Literal["USD", "BRL"]
    pass_rule: str


class Pick(BaseModel):
    candidate: Candidate
    country: Country
    list_name: Literal["proven", "emerging"]
    offer: SupplierOffer
    freight: Freight
    economics: Economics
    signals: Signals
    research: Research
    score: ScoreBreakdown
    confidence: Literal["high", "medium", "low"]
    why: str = ""
    risks: list[str] = []
    ad_test: AdTest


class StoredPick(BaseModel):
    id: int
    saved_on: date
    pick: Pick


class RawLead(BaseModel):
    title: str
    source: Evidence
    country: Country | None = None
    price: float | None = None


class MLItem(BaseModel):
    title: str
    price_brl: float
    sold: int | None
    url: str


class StoreItem(BaseModel):
    store: str
    title: str
    price: float
    created_at: datetime
    url: str


class HistoryRow(BaseModel):
    pick_name: str
    country: Country
    age_weeks: int
    then: Signals
    now: Signals
    stock_now: int | None
