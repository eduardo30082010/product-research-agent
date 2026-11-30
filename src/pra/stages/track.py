"""Track stage: re-check past picks 4, 8 and 12 weeks after they were saved.

A pick saved 28, 56 or 84 days ago (give or take 3 days) gets fresh signals, all
collected by code:
- YouTube quarter counts for `youtube_query(candidate)`. Each lookup counts against the
  run's YouTube product cap (`ctx.youtube_left`), which the main signals stage drew on first.
- Store count: `stores_selling(candidate, catalogs)` over the competitor stores for the
  pick's country.
- CJ stock now: units over all warehouses of the pick's variant.

`youtube_query` and `stores_selling` are the shared definitions of these two signals. The
signals stage, which measures `then`, must use them too, or then -> now compares two
different measurements.

Within one call every lookup is made at most once: a store catalog per URL, a YouTube lookup
per query and a CJ stock check per variant. The same product can be due more than once (picked
for the US and Brazil, or in several weekly runs), and a repeat reuses the first answer or
failure, so it spends no extra YouTube quota or cap.

Mercado Livre sold counts and the first-seen date are not re-collected, so they stay None
("not looked up") in the fresh signals. When no store catalog for the pick's country could be
read (none configured, or every fetch failed), store_count is None and "shopify" is missing from
the providers. A source that fails is noted once in `ctx.errors` and the pick is still tracked
without it.

Each pick and age is stored once as a snapshot, when at least one signal source answered.
A pick that already has its snapshot is not looked up again; its row is rebuilt from the
snapshot, with stock_now unknown because snapshots hold signals only.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pra import db
from pra.filters import keyword_excluded
from pra.http import SourceError
from pra.models import Candidate, HistoryRow, Pick, Signals, StoredPick, StoreItem
from pra.stages import Ctx

AGES = ((28, 4), (56, 8), (84, 12))  # days since the pick was saved, age in weeks
TOLERANCE_DAYS = 3
YOUTUBE = "youtube"  # provider names in Signals.providers
STORES = "shopify"


# --- shared signal definitions (also used by the signals stage) ---

def youtube_query(candidate: Candidate) -> str:
    """The YouTube search text for a product: its canonical name, spaces collapsed.

    A blank name falls back to the first non-blank keyword; "" when there is none.
    """
    for text in (candidate.name, *candidate.keywords):
        query = " ".join(text.split())
        if query:
            return query
    return ""


def lists_product(candidate: Candidate, title: str) -> bool:
    """True when a store item title names the product.

    The candidate name or any of its keywords must appear as whole words, case ignored, with
    simple English plurals of the last word ("posture correctors"); the same matching as
    `filters.keyword_excluded`. Keywords carry the non-English terms: the pipeline's filter
    stage adds Portuguese search terms to a Brazil item's keywords, so Portuguese titles in
    Brazilian stores match.
    """
    return keyword_excluded(title, [candidate.name, *candidate.keywords]) is not None


def store_listing(candidate: Candidate, items: Iterable[StoreItem]) -> StoreItem | None:
    """The first listing in one store's catalog that is the product, or None.

    A listing is the product when its URL is in the candidate's store evidence (provider
    "shopify": a listing the title-match model called the same product, or a store lead that
    normalize grouped into it) or when its title names the product (`lists_product`).
    """
    known = {e.url for e in candidate.sources if e.provider == STORES}
    return next((i for i in items if i.url in known or lists_product(candidate, i.title)), None)


def stores_selling(candidate: Candidate, catalogs: Iterable[Iterable[StoreItem]]) -> int:
    """How many of the given store catalogs (one per store) list the product (`store_listing`).

    A store counts once however many matching listings it has. Pass only catalogs that were
    read: a store that could not be read is unknown, not a store that does not sell it.
    """
    return sum(1 for items in catalogs if store_listing(candidate, items) is not None)


# --- stage ---

async def quarter_counts(client: Any, api_key: str, query: str, today: date) -> list[int]:
    """pra.sources.youtube.quarter_counts, imported on first use. Tests replace this name."""
    from pra.sources import youtube

    return await youtube.quarter_counts(client, api_key, query, today)


async def fetch_catalog(client: Any, store_url: str, max_pages: int = 4) -> list[StoreItem]:
    """pra.sources.shopify.fetch_catalog, imported on first use. Tests replace this name."""
    from pra.sources import shopify

    return await shopify.fetch_catalog(client, store_url, max_pages)


@dataclass
class _Lookups:
    """Answers already fetched in this call. None records a failed lookup."""

    catalogs: dict[str, list[StoreItem] | None] = field(default_factory=dict)  # by store URL
    youtube: dict[str, list[int] | None] = field(default_factory=dict)  # by query
    stock: dict[str, int | None] = field(default_factory=dict)  # by CJ variant id


async def track(ctx: Ctx) -> list[HistoryRow]:
    """History rows for every pick due at 4, 8 or 12 weeks, youngest age first."""
    seen = _Lookups()
    rows: list[HistoryRow] = []
    for days, age_weeks in AGES:
        for stored in db.picks_aged(ctx.conn, days, ctx.today, TOLERANCE_DAYS):
            rows.append(await _track_one(ctx, stored, age_weeks, seen))
    return rows


async def _track_one(ctx: Ctx, stored: StoredPick, age_weeks: int, seen: _Lookups) -> HistoryRow:
    pick = stored.pick
    saved = db.load_snapshot(ctx.conn, stored.id, age_weeks)
    if saved is not None:
        return _row(pick, age_weeks, saved, stock_now=None)

    providers: set[str] = set()
    quarters = await _youtube_quarters(ctx, pick, seen)
    if quarters is not None:
        providers.add(YOUTUBE)
    store_count = await _store_count(ctx, pick, seen)
    if store_count is not None:
        providers.add(STORES)
    now = Signals(youtube_quarters=quarters, store_count=store_count, providers=providers)
    stock_now = await _stock_now(ctx, pick, seen)
    if providers:  # nothing observed: store nothing, so a later run in the window retries
        db.save_snapshot(ctx.conn, stored.id, age_weeks, now)
    return _row(pick, age_weeks, now, stock_now)


def _row(pick: Pick, age_weeks: int, now: Signals, stock_now: int | None) -> HistoryRow:
    return HistoryRow(pick_name=pick.candidate.name, country=pick.country, age_weeks=age_weeks,
                      then=pick.signals, now=now, stock_now=stock_now)


async def _youtube_quarters(ctx: Ctx, pick: Pick, seen: _Lookups) -> list[int] | None:
    """Fresh quarter counts, or None without a key, past the cap, or on failure."""
    query = youtube_query(pick.candidate)
    if query in seen.youtube:
        return seen.youtube[query]
    if not query or not ctx.youtube_key or ctx.youtube_left <= 0:
        return None
    ctx.youtube_left -= 1  # counted when tried: a failed lookup may already have used quota
    try:
        seen.youtube[query] = list(await quarter_counts(ctx.http, ctx.youtube_key, query, ctx.today))
    except SourceError as e:
        seen.youtube[query] = None
        ctx.errors.append(f"track: YouTube lookup for {query!r} failed: {e}")
    return seen.youtube[query]


async def _store_count(ctx: Ctx, pick: Pick, seen: _Lookups) -> int | None:
    """Competitor stores whose catalog lists the product, or None when no catalog could be read."""
    urls = list(dict.fromkeys(ctx.stores.get(pick.country.lower(), [])))
    read: list[list[StoreItem]] = []
    for url in urls:
        items = await _catalog(ctx, url, seen)
        if items is not None:
            read.append(items)
    return stores_selling(pick.candidate, read) if read else None


async def _catalog(ctx: Ctx, url: str, seen: _Lookups) -> list[StoreItem] | None:
    if url not in seen.catalogs:
        try:
            seen.catalogs[url] = list(await fetch_catalog(ctx.http, url))
        except SourceError as e:
            seen.catalogs[url] = None
            ctx.errors.append(f"track: store catalog {url} failed: {e}")
    return seen.catalogs[url]


async def _stock_now(ctx: Ctx, pick: Pick, seen: _Lookups) -> int | None:
    """Units in stock over all warehouses, or None on failure or an empty reply."""
    vid = pick.offer.cj_vid
    if vid not in seen.stock:
        try:
            stock = await ctx.cj.stock(vid)
        except SourceError as e:
            stock = None
            ctx.errors.append(f"track: CJ stock for {pick.candidate.name!r} ({vid}) failed: {e}")
        seen.stock[vid] = sum(stock.values()) if stock else None
    return seen.stock[vid]
