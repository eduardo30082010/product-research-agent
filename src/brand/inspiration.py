"""Inspiration stores: which competitor stores to learn from, ranked by free clues, with screenshots.

Clues (estimates, never proof): reviews on the product page (schema.org aggregateRating) and the
domain's age (RDAP). One request per page, no retries: a store that refuses is kept as not loaded.
Catalog size is not used: /products.json answers 429 from this PC (docs/spike-notes.md, spike C).
Mercado Livre listings are marketplace pages, so they are never fetched here.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import httpx

from brand.models import Brief, Inspiration, StoreSignals
from brand.shots import DESKTOP, MOBILE, ShotError, screenshot
from pra.http import SourceError, get_page
from pra.pricecheck import ld_blocks, ld_products, site_of

MAX_STORES = 5
PAGES_PER_STORE = 2
STORE_PROVIDERS = ("shopify", "pricecheck")
RDAP_TIMEOUT = 20.0
NO_STORE_NOTE = "No inspiration store could be read; directions will use the brief only."
# Hosts that give each shop a subdomain: there the shop is the subdomain, and the domain's age says nothing.
MULTI_TENANT = ("myshopify.com", "mycartpanda.com")


def store_site(url: str) -> str | None:
    """The shop a page belongs to: its registrable host, or its own subdomain on a multi-tenant host."""
    site = site_of(url)
    if site in MULTI_TENANT:
        return httpx.URL(url).host.removeprefix("www.")
    return site


def _count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 else None
    if isinstance(value, str):
        digits = value.replace(",", "").replace(".", "").replace(" ", "")
        return int(digits) if digits.isdigit() else None
    return None


def review_count(html: str) -> int | None:
    """The page's own product review count (reviewCount, else ratingCount); the largest of several."""
    counts = []
    for data in ld_blocks(html):
        for product in ld_products(data):
            rating = product.get("aggregateRating")
            if isinstance(rating, dict):
                n = _count(rating.get("reviewCount"))
                n = n if n is not None else _count(rating.get("ratingCount"))
                if n is not None:
                    counts.append(n)
    return max(counts, default=None)


async def domain_created(client: httpx.AsyncClient, site: str) -> date | None:
    """The registration date RDAP gives for the site, else None (not found, an error, no date)."""
    try:
        response = await client.get(f"https://rdap.org/domain/{site}", timeout=RDAP_TIMEOUT)
        if response.status_code != 200:
            return None
        for event in response.json().get("events", []):
            if event.get("eventAction") == "registration":
                return date.fromisoformat(str(event.get("eventDate", ""))[:10])
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    return None


def rank(stores: list[StoreSignals]) -> list[StoreSignals]:
    """Loaded stores first, then more reviews, then the older domain. Unknown counts as lowest."""
    def key(s: StoreSignals) -> tuple:
        age = -s.domain_created.toordinal() if s.domain_created else float("-inf")
        return (s.loaded, s.reviews if s.reviews is not None else -1, age)
    return sorted(stores, key=key, reverse=True)


async def _store(client: httpx.AsyncClient, site: str, product_url: str) -> StoreSignals:
    home_url = f"https://{httpx.URL(product_url).host}/"
    loaded_product: str | None = None
    reviews = None
    loaded = False
    for url in (product_url, home_url):
        try:
            _, text = await get_page(client, url)
        except SourceError:
            continue
        loaded = True
        if url == product_url:
            loaded_product = url
            reviews = review_count(text)
    age = None if site_of(home_url) in MULTI_TENANT else await domain_created(client, site)
    return StoreSignals(site=site, home_url=home_url, product_url=loaded_product, reviews=reviews,
                        domain_created=age, loaded=loaded)


async def _shoot(store: StoreSignals, out_dir: Path, shooter) -> list[str]:
    names = []
    pages = [("home", store.home_url)] + ([("product", store.product_url)] if store.product_url else [])
    for kind, url in pages:
        for label, size in (("desktop", DESKTOP), ("mobile", MOBILE)):
            name = f"{store.site}-{kind}-{label}.png"
            try:
                await shooter(url, out_dir / name, size=size)
            except ShotError:
                continue
            names.append(name)
    return names


async def collect(client: httpx.AsyncClient, brief: Brief, out_dir: Path, *, shooter=screenshot) -> Inspiration:
    """Rank the first MAX_STORES competitor sites of the brief, screenshot the loaded ones, and save
    the result as signals.json in out_dir."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    first_page: dict[str, str] = {}
    for page in brief.competitor_pages:
        site = store_site(page.url) if page.provider in STORE_PROVIDERS else None
        if site and site not in first_page and len(first_page) < MAX_STORES:
            first_page[site] = page.url
    stores = rank([await _store(client, site, url) for site, url in first_page.items()])
    for store in stores:
        if store.loaded:
            store.shots = await _shoot(store, out_dir, shooter)
    result = Inspiration(stores=stores, note="" if any(s.loaded for s in stores) else NO_STORE_NOTE)
    (out_dir / "signals.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return result
