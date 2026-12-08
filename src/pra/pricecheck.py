"""Competitor prices for an item without one: code reads them from shop pages (spec section 14).

The price check's model call only searches and names shop pages from its search results; it opens none,
because shops refuse Claude's page fetcher (2026-12-07 run: every page answered 403 or 429). This code
opens each page from this PC and reads the price the shop publishes for machines: its schema.org
Product data (JSON-LD) or its product:price meta tags. No model ever states a number, so no price can
be invented. A price is kept only when:

- its page appears in the search results of the same call, is a public http(s) page that is not a copy
  of another host's page, and is not for shoppers in another country (also after redirects);
- the page opens at the first try: a shop that refuses is skipped, never worked around;
- the page's own data gives a positive price in the country's currency (USD for the US, BRL for Brazil)
  for an offer that is not out of stock, used or refurbished.

Each page gives one price, the lowest offer, so pack sizes and variants cannot outvote other sites.
"""

from __future__ import annotations

import html
import json
import math
import re
from collections import Counter
from datetime import date
from urllib.parse import unquote, urlsplit

import httpx
from pydantic import BaseModel, ValidatorFunctionWrapHandler, field_validator

from pra.http import SourceError, get_page
from pra.models import CompetitorPrice, Country

MAX_PRICES = 6  # accepted prices kept per product
MAX_PAGES = 8  # pages the model may name, and code opens, per product
MAX_TITLE_CHARS = 160
CURRENCIES = {"US": "USD", "BR": "BRL"}

# Why a page gave no price; counted in one line of the run summary.
NO_LINK = "no usable link"
OTHER_COUNTRY = "page for another country"
NO_PAGE = "page not in the search results"
COPY = "copy of a page on another host"
REPEATED = "page already listed"
REFUSED = "page did not open"
NO_PRICE = "no price data on the page"
WRONG_CURRENCY = "price in another currency"

# Archives, caches, translators and reader proxies serve copies of other sites' pages. Using one
# would be a way around a shop that refuses the agent, so none of them can give a price.
_COPY_HOSTS = ("archive.org", "archive.ph", "archive.today", "archive.is", "archive.li", "archive.vn",
               "archive.md", "archive.fo", "webcache.googleusercontent.com", "translate.goog",
               "translate.google.com", "cachedview.com", "cc.bingj.com", "r.jina.ai", "12ft.io",
               "removepaywall.com", "textise.net", "proxysite.com", "croxyproxy.com")


class PageRow(BaseModel):
    """One page the model names. Everything is optional: an odd row is rejected, not the reply."""

    url: str | None = None
    title: str | None = None

    @field_validator("*", mode="wrap")
    @classmethod
    def _unreadable_is_unknown(cls, value: object, handler: ValidatorFunctionWrapHandler):
        try:
            return handler(value)
        except ValueError:
            return None


# --- links and sites ---------------------------------------------------------------------

_URL = re.compile(r"""https?://[^\s"'<>`|\\\[\]{}]+""", re.IGNORECASE)
# Labels under which a country's registry gives out names, as in loja.com.br or shop.co.uk.
_SECOND_LEVEL = frozenset({"com", "co", "net", "org", "gov", "edu", "ac"})
_SECOND_LEVEL_BR = _SECOND_LEVEL | {"ind", "art", "eco", "app", "blog", "dev", "log", "tec", "emp", "srv", "far",
                                    "esp", "tur", "inf", "agr"}
# Two-letter domains that shops everywhere use. Directly under them only: shop.com.co is Colombian.
_GENERIC = frozenset({"ai", "cc", "co", "fm", "gg", "io", "la", "ly", "me", "sh", "so", "to", "tv", "vc", "ws"})
# A subdomain or first folder that picks a country, as in ca.shop.com or shop.com/ca/ (en-ca is handled apart).
_MARKETS = frozenset({"ar", "au", "br", "ca", "cl", "gb", "hk", "ie", "in", "mx", "nz", "sg", "uk", "us", "za"})
_LOCALE = re.compile(r"([a-z]{2})[-_]([a-z]{2})")


def _host(url: str) -> str | None:
    """The host of a public http(s) page, else None (not a web address, a local name or an IP address)."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or "." not in host or host.rsplit(".", 1)[1].isdigit():
        return None
    return host


def site_of(url: str) -> str | None:
    """The registrable host of a page: www and other subdomains do not make a different site."""
    host = _host(url)
    if host is None:
        return None
    labels = host.split(".")
    second_level = _SECOND_LEVEL_BR if labels[-1] == "br" else _SECOND_LEVEL
    size = 3 if len(labels[-1]) == 2 and labels[-2] in second_level else 2
    return ".".join(labels[-size:])


def _key(url: str) -> str | None:
    """A page address for comparing: http or https, www, a fragment and a last slash do not matter."""
    url = html.unescape(url)
    host = _host(url)
    if host is None:
        return None
    parts = urlsplit(url.strip())
    return f"{host.removeprefix('www.')}{unquote(parts.path).rstrip('/')}?{unquote(parts.query)}"


def _page(key: str) -> str:
    """A page without its query: ?variant=2 is another variant of the same page."""
    return key.split("?", 1)[0]


def _is_copy(url: str) -> bool:
    host = _host(url) or ""
    return any(host == h or host.endswith("." + h) for h in _COPY_HOSTS)


def _other_country(url: str, country: Country) -> bool:
    """Whether a page is for shoppers in another country, by its domain, subdomain or first folders."""
    own = country.lower()
    labels = (_host(url) or "").split(".")
    top = labels[-1]
    if len(top) == 2 and top != own and (top not in _GENERIC or labels[-2] in _SECOND_LEVEL):
        return True
    for part in labels[:-2] + urlsplit(url).path.lower().split("/")[1:3]:
        locale = _LOCALE.fullmatch(part)
        if own not in locale.groups() if locale else part in _MARKETS - {own}:
            return True
    return False


# --- the price a page publishes ----------------------------------------------------------

_LD = re.compile(r"""<script\b[^>]*\btype\s*=\s*["']?application/ld\+json[^>]*>(.*?)</script\s*>""",
                 re.IGNORECASE | re.DOTALL)
_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
# 24.99, 1,299.00, 89,90 (Brazil), 1.299,90: the last separator before 1 or 2 digits is the decimal point.
_AMOUNT = re.compile(r"(\d{1,3}(?:([.,])\d{3})+|\d+)(?:([.,])(\d{1,2}))?")
_NOT_NEW_OR_GONE = re.compile(r"outofstock|soldout|discontinued|used|refurbished|damaged", re.IGNORECASE)
_NOT_THE_PRICE = re.compile(r"listprice|strikethrough|msrp|suggested|minimum|maximum", re.IGNORECASE)


def _amount(value: object) -> float | None:
    """A positive price from a number or a written amount, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif (isinstance(value, str) and (m := _AMOUNT.fullmatch(value.strip()))
          and (m.group(2) is None or m.group(2) != m.group(3))):  # 1,299,00 is no amount
        number = float(re.sub(r"[.,]", "", m.group(1)) + "." + (m.group(4) or "0"))
    else:
        return None
    return number if math.isfinite(number) and number > 0 else None


def _types(node: dict) -> set[str]:
    kinds = node.get("@type")
    return {k.rsplit("/", 1)[-1] for k in (kinds if isinstance(kinds, list) else [kinds]) if isinstance(k, str)}


def _nodes(value: object) -> list[dict]:
    return [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, dict)]


def ld_blocks(text: str) -> list[object]:
    """The parsed JSON of every application/ld+json block of a page; a block that does not parse is skipped."""
    blocks: list[object] = []
    for block in _LD.findall(text):
        try:
            blocks.append(json.loads(block.strip(), strict=False))
        except ValueError:
            continue
    return blocks


def ld_products(data: object) -> list[dict]:
    """The page's own products: top-level Product nodes, also in @graph and as ProductGroup variants.

    Products nested elsewhere (related or similar items) are other products, so they are left out.
    """
    tops = [n for node in _nodes(data) for n in (node, *_nodes(node.get("@graph")))]
    found = []
    for node in tops:
        if "Product" in _types(node):
            found.append(node)
        elif "ProductGroup" in _types(node):
            found += [v for v in _nodes(node.get("hasVariant")) if "Product" in _types(v)]
    return found


def _offers(product: dict) -> list[tuple[float, str]]:
    """(price, currency) of each offer of one product that is for sale new."""
    found = []
    pending = _nodes(product.get("offers"))
    while pending:
        offer = pending.pop()
        pending += _nodes(offer.get("offers"))  # an AggregateOffer can list its offers too
        if any(_NOT_NEW_OR_GONE.search(str(offer.get(k) or "")) for k in ("availability", "itemCondition")):
            continue
        currency = offer.get("priceCurrency")
        amount = _amount(offer.get("price", offer.get("lowPrice")))
        if amount is None:  # the price can sit in a price specification instead
            for spec in _nodes(offer.get("priceSpecification")):
                if not _NOT_THE_PRICE.search(str(spec.get("priceType") or "")) and "Unit" not in "".join(_types(spec)):
                    amount, currency = _amount(spec.get("price")), spec.get("priceCurrency", currency)
                    break
        if amount is not None:
            found.append((amount, str(currency or "").strip().upper()))
    return found


def page_price(text: str, currency: str) -> tuple[float, str] | str:
    """(the lowest price in `currency`, the product's name) from a page's own product data, else why not.

    JSON-LD first; the product:price meta tags only when the page has no JSON-LD offer.
    """
    offers: list[tuple[float, str]] = []
    name = ""
    for data in ld_blocks(text):
        for product in ld_products(data):
            offers += _offers(product)
            if not name and isinstance(product.get("name"), str):
                name = html.unescape(product["name"])
    if not offers:
        meta: dict[str, str] = {}
        for tag in _META.findall(text):
            attrs = {m.group(1).lower(): html.unescape(next(g for g in m.groups()[1:] if g is not None))
                     for m in _ATTR.finditer(tag)}
            meta.setdefault((attrs.get("property") or attrs.get("name") or "").lower(), attrs.get("content", ""))
        for prefix in ("product:price", "og:price"):
            amount = _amount(meta.get(f"{prefix}:amount"))
            if amount is not None:
                offers.append((amount, meta.get(f"{prefix}:currency", "").strip().upper()))
        name = name or meta.get("og:title", "")
    if not offers:
        return NO_PRICE
    mine = [amount for amount, cur in offers if cur == currency]
    return (min(mine), name) if mine else WRONG_CURRENCY


# --- the check ---------------------------------------------------------------------------


async def read_prices(client: httpx.AsyncClient, rows: list[PageRow], country: Country, searched: str,
                      today: date) -> tuple[list[CompetitorPrice], Counter[str]]:
    """The prices the named pages publish (at most MAX_PRICES), and why the other pages gave none.

    `searched` is the text of the same call's search results: a page it does not name is not opened.
    """
    currency = CURRENCIES[country]
    listed = {key for key in map(_key, _URL.findall(searched)) if key}
    accepted: list[CompetitorPrice] = []
    rejected: Counter[str] = Counter()
    opened: set[str] = set()
    for row in rows[:MAX_PAGES]:
        if len(accepted) >= MAX_PRICES:
            break
        url = (row.url or "").strip()
        key = _key(url)
        if key is None:
            rejected[NO_LINK] += 1
        elif _is_copy(url):
            rejected[COPY] += 1
        elif _other_country(url, country):
            rejected[OTHER_COUNTRY] += 1
        elif key not in listed:
            rejected[NO_PAGE] += 1
        elif _page(key) in opened:
            rejected[REPEATED] += 1
        else:
            opened.add(_page(key))
            try:
                final, text = await get_page(client, url)
            except SourceError:
                rejected[REFUSED] += 1
                continue
            if _is_copy(final) or _other_country(final, country):  # a redirect to another country's shop
                rejected[OTHER_COUNTRY] += 1
                continue
            found = page_price(text, currency)
            if isinstance(found, str):
                rejected[found] += 1
                continue
            price, name = found
            title = " ".join((name or row.title or "").split())[:MAX_TITLE_CHARS]
            accepted.append(CompetitorPrice(price=price, currency=currency, url=url, title=title, retrieved=today))
    return accepted, rejected
