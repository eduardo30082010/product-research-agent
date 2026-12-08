"""From picks to a brief: the product, its markets and the competitor pages to learn from."""

from __future__ import annotations

import re
import unicodedata

from brand.models import Brief, CompetitorPage, Market
from pra.models import Pick

STORE_PROVIDERS = ("shopify", "mercadolivre")


def competitor_pages(pick: Pick) -> list[CompetitorPage]:
    """Store and Mercado Livre listings from the pick's evidence, then the shop pages its price check
    read. One entry per URL; the first provider wins."""
    pages: list[CompetitorPage] = []
    seen: set[str] = set()
    found = [(e.url, e.provider, e.note) for e in pick.candidate.sources if e.provider in STORE_PROVIDERS]
    found += [(p.url, "pricecheck", p.title) for p in pick.research.competitor_prices]
    for url, provider, note in found:
        if url not in seen:
            seen.add(url)
            pages.append(CompetitorPage(url=url, provider=provider, note=note))
    return pages


def _ascii_words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", folded)


def slug_for(pick_id: int, product_name: str) -> str:
    """`b<pick id>-` and the product's first 3 words: the brand's permanent folder and key name."""
    return "-".join([f"b{pick_id}", *_ascii_words(product_name)[:3]])


def brief_from(group: list[tuple[int, Pick]], slug: str) -> Brief:
    """The brief for a pick and its other-country pick; product facts come from the first one."""
    first = group[0][1]
    return Brief(
        slug=slug,
        pick_ids=[pid for pid, _ in group],
        product_name=first.candidate.name,
        category=first.candidate.category,
        keywords=first.candidate.keywords,
        image_url=first.offer.image_url,
        supplier_url=first.offer.url,
        markets=[Market(country=p.country, price=p.economics.price, currency=p.economics.currency,
                        days_max=p.freight.days_max, pick_id=pid) for pid, p in group],
        demand_summary=first.research.demand_summary,
        top_complaints=first.research.top_complaints,
        risk_flags=first.research.risk_flags,
        competitor_pages=competitor_pages(first),
    )
