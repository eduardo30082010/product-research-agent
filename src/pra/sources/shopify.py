"""Competitor catalogs from a Shopify store's public `/products.json`.

`GET {origin}/products.json?limit=250&page=N` answers `{"products": [...]}`; each product has
title, handle, created_at (ISO 8601 with offset) and variants[] whose price is a decimal string in
the store's currency. No key is needed; the shared HTTP client keeps to 1 request per second.
"""

from __future__ import annotations

import ipaddress
import math
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import idna  # the IDNA 2008 codec httpx itself uses (an httpx dependency), so both accept the same hosts

# http.SourceError and http.get_json are looked up at call time, like http.sleep, so this module
# stays in step with pra.http if a test reloads it (tests/test_http.py does).
from pra import http
from pra.models import StoreItem

PAGE_SIZE = 250  # Shopify's maximum page size
SOURCE = "shopify"


async def fetch_catalog(client: httpx.AsyncClient, store_url: str, max_pages: int = 4) -> list[StoreItem]:
    """Products of one store, up to `max_pages` pages, stopping at the first empty page.

    Price is the first variant's price. Products without a title, handle, creation date or a
    price above 0 are skipped. A store that is not Shopify (HTML, 404, JSON without a products
    list), a failed page or an unsafe URL raises SourceError.
    """
    origin = store_origin(store_url)
    url = f"{origin}/products.json"
    items: list[StoreItem] = []
    seen: set[Any] = set()
    for page in range(1, max_pages + 1):
        try:
            body = await http.get_json(client, url, params={"limit": PAGE_SIZE, "page": page})
        except http.SourceError as e:
            raise http.SourceError(f"Shopify: {e}", status=e.status, source=SOURCE) from None
        products = body.get("products") if isinstance(body, dict) else None
        if not isinstance(products, list):
            raise http.SourceError(f"Shopify: {urlsplit(origin).netloc} is not a Shopify store (no products list)",
                              source=SOURCE)
        if not products:
            break
        new = 0
        for product in products:
            if not isinstance(product, dict):
                continue
            key = product.get("id") or product.get("handle")
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            new += 1
            item = _item(product, origin)
            if item is not None:
                items.append(item)
        if new == 0:  # the store ignores `page` and repeats itself
            break
    return items


def store_origin(store_url: str) -> str:
    """`scheme://host[:port]` of a store URL, host IDNA-encoded; a bare domain means https.

    Store URLs can come from web search, so only http(s) to a public host name or address is allowed.
    Unsafe or malformed URLs (unbalanced brackets, a bad IDNA label or port, a character the HTTP
    client refuses) raise SourceError, so one bad entry fails only that store.
    """
    raw = (store_url or "").strip()
    if not raw:
        raise http.SourceError("Shopify: empty store URL", source=SOURCE)
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        host = _ascii_host((parts.hostname or "").lower())
        port = parts.port
    except (ValueError, UnicodeError):  # idna.IDNAError is a UnicodeError
        raise http.SourceError("Shopify: invalid store URL", source=SOURCE) from None
    if scheme not in ("http", "https") or not host:
        raise http.SourceError(f"Shopify: not an http(s) store URL: {scheme}://{host}", source=SOURCE)
    if host == "localhost" or host.endswith(".localhost") or _private_address(host):
        raise http.SourceError(f"Shopify: refusing a local or private store address: {host}", source=SOURCE)
    netloc = f"[{host}]" if ":" in host else host
    origin = f"{scheme}://{netloc}" + (f":{port}" if port else "")
    try:
        httpx.URL(origin).host  # what every request does first; .host also decodes an xn-- name
    except (httpx.InvalidURL, ValueError, UnicodeError):
        raise http.SourceError("Shopify: invalid store URL", source=SOURCE) from None
    return origin


def _ascii_host(host: str) -> str:
    """The host name as httpx sends it: IDNA 2008 for a non-ASCII name.

    Raises UnicodeError (idna.IDNAError) for a name that is not valid IDNA, including an
    "xn--" label that is not valid Punycode.
    """
    if not host.isascii():
        return idna.encode(host).decode("ascii")
    for label in host.split("."):
        if label.startswith("xn--"):
            idna.decode(label)
    return host


def _private_address(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not ip.is_global


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _created(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _item(product: dict, origin: str) -> StoreItem | None:
    title = product.get("title")
    handle = product.get("handle")
    variants = product.get("variants")
    first = variants[0] if isinstance(variants, list) and variants and isinstance(variants[0], dict) else {}
    price = _price(first.get("price"))
    created = _created(product.get("created_at"))
    if not isinstance(title, str) or not title.strip() or not isinstance(handle, str) or not handle.strip():
        return None
    if price is None or created is None:
        return None
    return StoreItem(store=origin, title=title.strip(), price=price, created_at=created,
                     url=f"{origin}/products/{quote(handle.strip(), safe='')}")
