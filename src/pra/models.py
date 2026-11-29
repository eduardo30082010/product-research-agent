"""Shared records. Later tasks add their own records to this module."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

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
