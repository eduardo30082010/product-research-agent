"""US competitor prices from eBay's Browse API (official; free with an eBay developer keyset).

- POST identity/v1/oauth2/token with the App ID and Cert ID as basic auth, form fields
  grant_type=client_credentials and scope=https://api.ebay.com/oauth/api_scope: an application
  token (2 hours). No eBay user signs in. One token per run; a 401 gets one new token.
- GET buy/browse/v1/item_summary/search?q=&limit=&filter= on marketplace EBAY_US:
  {itemSummaries: [{title, price: {value, currency}, itemWebUrl, seller: {username}}]}, best match first.
  The filter asks for new, fixed-price listings that ship to the US, priced in USD.
- GET buy/browse/v1/item/{itemId} (pra deep): {estimatedAvailabilities: [{estimatedSoldQuantity}],
  itemCreationDate, price}. The sold count covers the listing's whole life (checked live 2026-12-15).

eBay has no Brazil marketplace, so this is for US items only. Error text never carries a token or secret.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import quote

import httpx

from pra import http

BASE = "https://api.ebay.com/"
SCOPE = "https://api.ebay.com/oauth/api_scope"
LIMIT = 50  # listings read per search, best match first
FILTER = "buyingOptions:{FIXED_PRICE},conditions:{NEW},deliveryCountry:US,priceCurrency:USD"
SOURCE = "ebay"


@dataclass(frozen=True)
class Listing:
    title: str
    price: float
    url: str
    seller: str
    item_id: str = ""


@dataclass(frozen=True)
class ItemSales:
    """One listing's sales: sold over its whole life, the day it was listed, its price. None: not given."""

    sold: int | None
    created: date | None
    price: float | None


class EbayClient:
    def __init__(self, client: httpx.AsyncClient, client_id: str, client_secret: str) -> None:
        self.client = client
        self._auth = (client_id, client_secret)
        self._token: str | None = None

    async def _bearer(self, fresh: bool = False) -> str:
        if self._token is None or fresh:
            try:
                body = await http.post_json(self.client, BASE + "identity/v1/oauth2/token", auth=self._auth,
                                            data={"grant_type": "client_credentials", "scope": SCOPE})
            except http.SourceError as e:
                raise http.SourceError(f"eBay sign-in: {e}", status=e.status, source=SOURCE) from None
            token = body.get("access_token") if isinstance(body, dict) else None
            if not isinstance(token, str) or not token:
                raise http.SourceError("eBay sign-in: no access token in the answer", source=SOURCE)
            self._token = token
        return self._token

    async def _get(self, path: str, what: str, params: dict | None = None) -> object:
        for fresh in (False, True):
            headers = {"Authorization": f"Bearer {await self._bearer(fresh)}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"}
            try:
                return await http.get_json(self.client, BASE + path, params=params, headers=headers)
            except http.SourceError as e:
                if e.status != 401 or fresh:  # an expired token gets one new one
                    raise http.SourceError(f"eBay {what}: {e}", status=e.status, source=SOURCE) from None

    async def search(self, query: str, limit: int = LIMIT) -> list[Listing]:
        """New, fixed-price US listings for `query`, best match first. Raises SourceError when eBay fails."""
        body = await self._get("buy/browse/v1/item_summary/search", "search",
                               {"q": query, "limit": limit, "filter": FILTER})
        found = []
        for item in (body.get("itemSummaries") if isinstance(body, dict) else None) or []:
            listing = _listing(item)
            if listing is not None:
                found.append(listing)
        return found

    async def item(self, item_id: str) -> ItemSales:
        """One listing's sales and price. Raises SourceError when eBay fails."""
        body = await self._get(f"buy/browse/v1/item/{quote(item_id, safe='')}", "item")
        body = body if isinstance(body, dict) else {}
        counts = [a.get("estimatedSoldQuantity") for a in body.get("estimatedAvailabilities") or []
                  if isinstance(a, dict)]
        counts = [n for n in counts if isinstance(n, int) and not isinstance(n, bool)]
        created = body.get("itemCreationDate")
        try:
            day = date.fromisoformat(created[:10]) if isinstance(created, str) else None
        except ValueError:
            day = None
        return ItemSales(sum(counts) if counts else None, day, _usd(body.get("price")))


_NUMBER = re.compile(r"\d+(?:\.\d{1,2})?")


def _listing(item: object) -> Listing | None:
    """One search result, or None when it lacks a title, a link, a seller or a positive USD price."""
    if not isinstance(item, dict):
        return None
    seller = item.get("seller") if isinstance(item.get("seller"), dict) else {}
    title, url, name = item.get("title"), item.get("itemWebUrl"), seller.get("username")
    amount = _usd(item.get("price"))
    if amount is None:
        return None
    if not all(isinstance(x, str) and x.strip() for x in (title, url, name)) or not url.startswith("https://"):
        return None
    item_id = item.get("itemId") if isinstance(item.get("itemId"), str) else ""
    return Listing(title=" ".join(title.split()), price=amount, url=url, seller=name.strip(), item_id=item_id)


def _usd(price: object) -> float | None:
    """A positive USD amount from {value, currency}, else None."""
    price = price if isinstance(price, dict) else {}
    value = price.get("value")
    if price.get("currency") != "USD" or not isinstance(value, str) or not _NUMBER.fullmatch(value.strip()):
        return None
    amount = float(value)
    return amount if amount > 0 else None
