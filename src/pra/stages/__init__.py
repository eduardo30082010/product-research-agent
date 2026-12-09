"""Pipeline stages and their shared run context."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pra.config import Settings
from pra.llm import LLM


@dataclass
class Ctx:
    settings: Settings
    conn: sqlite3.Connection
    run_id: int
    llm: LLM
    http: Any  # httpx.AsyncClient
    cj: Any  # pra.sources.cj.CJClient
    ml: Any  # pra.sources.mercadolivre.MLClient
    today: date
    fx: float  # PTAX USD/BRL sell rate for this run
    youtube_key: str | None = None
    stores: dict[str, list[str]] = field(default_factory=lambda: {"us": [], "br": []})
    searches_left: int = 40
    youtube_left: int = 24
    errors: list[str] = field(default_factory=list)
    ebay: Any = None  # pra.sources.ebay.EbayClient; None without eBay keys
