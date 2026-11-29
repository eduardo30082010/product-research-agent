"""Track stage: re-check past picks 4, 8 and 12 weeks after they were saved.

A pick saved 28, 56 or 84 days ago (give or take 3 days) gets fresh signals, all
collected by code:
- YouTube quarter counts for the candidate's keywords. Each lookup counts against the
  run's YouTube product cap (`ctx.youtube_left`), which the main signals stage drew on first.
- Store count: how many competitor stores for the pick's country list a product whose
  title contains the candidate name (case ignored). Each store catalog is fetched at most
  once per call.
- CJ stock now: units over all warehouses of the pick's variant.

Mercado Livre sold counts and the first-seen date are not re-collected, so they stay None
("not looked up") in the fresh signals. A source that fails is noted in `ctx.errors` and
the pick is still tracked without it.

Each pick and age is stored once as a snapshot, when at least one signal source answered.
A pick that already has its snapshot is not looked up again; its row is rebuilt from the
snapshot, with stock_now unknown because snapshots hold signals only. When no store
catalog could be read, store_count is 0 and "shopify" is missing from the providers.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pra import db
from pra.http import SourceError
from pra.models import HistoryRow, Pick, Signals, StoredPick, StoreItem
from pra.stages import Ctx

AGES = ((28, 4), (56, 8), (84, 12))  # days since the pick was saved, age in weeks
TOLERANCE_DAYS = 3
YOUTUBE = "youtube"  # provider names in Signals.providers
STORES = "shopify"

# A store URL mapped to its catalog, or to None when the fetch failed.
Catalogs = dict[str, list[StoreItem] | None]


async def quarter_counts(client: Any, api_key: str, query: str, today: date) -> list[int]:
    """pra.sources.youtube.quarter_counts, imported on first use. Tests replace this name."""
    from pra.sources import youtube

    return await youtube.quarter_counts(client, api_key, query, today)


async def fetch_catalog(client: Any, store_url: str, max_pages: int = 4) -> list[StoreItem]:
    """pra.sources.shopify.fetch_catalog, imported on first use. Tests replace this name."""
    from pra.sources import shopify

    return await shopify.fetch_catalog(client, store_url, max_pages)


async def track(ctx: Ctx) -> list[HistoryRow]:
    """History rows for every pick due at 4, 8 or 12 weeks, youngest age first."""
    catalogs: Catalogs = {}
    rows: list[HistoryRow] = []
    for days, age_weeks in AGES:
        for stored in db.picks_aged(ctx.conn, days, ctx.today, TOLERANCE_DAYS):
            rows.append(await _track_one(ctx, stored, age_weeks, catalogs))
    return rows


async def _track_one(ctx: Ctx, stored: StoredPick, age_weeks: int, catalogs: Catalogs) -> HistoryRow:
    pick = stored.pick
    saved = db.load_snapshot(ctx.conn, stored.id, age_weeks)
    if saved is not None:
        return _row(pick, age_weeks, saved, stock_now=None)

    providers: set[str] = set()
    quarters = await _youtube_quarters(ctx, pick)
    if quarters is not None:
        providers.add(YOUTUBE)
    store_count = await _store_count(ctx, pick, catalogs)
    if store_count is not None:
        providers.add(STORES)
    now = Signals(youtube_quarters=quarters, store_count=store_count or 0, providers=providers)
    stock_now = await _stock_now(ctx, pick)
    if providers:  # nothing observed: store nothing, so a later run in the window retries
        db.save_snapshot(ctx.conn, stored.id, age_weeks, now)
    return _row(pick, age_weeks, now, stock_now)


def _row(pick: Pick, age_weeks: int, now: Signals, stock_now: int | None) -> HistoryRow:
    return HistoryRow(pick_name=pick.candidate.name, country=pick.country, age_weeks=age_weeks,
                      then=pick.signals, now=now, stock_now=stock_now)


async def _youtube_quarters(ctx: Ctx, pick: Pick) -> list[int] | None:
    """Fresh quarter counts, or None without a key, past the cap, or on failure."""
    if not ctx.youtube_key or ctx.youtube_left <= 0:
        return None
    ctx.youtube_left -= 1  # counted when tried: a failed lookup may already have used quota
    name = pick.candidate.name
    query = " ".join(k for k in pick.candidate.keywords if k.strip()) or name
    try:
        return list(await quarter_counts(ctx.http, ctx.youtube_key, query, ctx.today))
    except SourceError as e:
        ctx.errors.append(f"track: YouTube lookup for {name!r} failed: {e}")
        return None


async def _store_count(ctx: Ctx, pick: Pick, catalogs: Catalogs) -> int | None:
    """Competitor stores whose catalog lists the product, or None when no catalog could be read."""
    urls = list(dict.fromkeys(ctx.stores.get(pick.country.lower(), [])))
    needle = pick.candidate.name.strip().casefold()
    read = 0
    count = 0
    for url in urls:
        items = await _catalog(ctx, url, catalogs)
        if items is None:
            continue
        read += 1
        if needle and any(needle in item.title.casefold() for item in items):
            count += 1
    return count if read else None


async def _catalog(ctx: Ctx, url: str, catalogs: Catalogs) -> list[StoreItem] | None:
    if url not in catalogs:
        try:
            catalogs[url] = list(await fetch_catalog(ctx.http, url))
        except SourceError as e:
            catalogs[url] = None
            ctx.errors.append(f"track: store catalog {url} failed: {e}")
    return catalogs[url]


async def _stock_now(ctx: Ctx, pick: Pick) -> int | None:
    """Units in stock over all warehouses, or None on failure or an empty reply."""
    vid = pick.offer.cj_vid
    try:
        stock = await ctx.cj.stock(vid)
    except SourceError as e:
        ctx.errors.append(f"track: CJ stock for {pick.candidate.name!r} ({vid}) failed: {e}")
        return None
    return sum(stock.values()) if stock else None
