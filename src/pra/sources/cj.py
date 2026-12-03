"""CJ Dropshipping API v2: supplier products, stock per warehouse country, freight to US and BR.

Endpoints (https://developers.cjdropshipping.com/en/api/api2/), all under BASE:
- POST authentication/getAccessToken {apiKey}; POST authentication/refreshAccessToken {refreshToken}.
  Tokens live about 180 days; cached in a local JSON file. Other calls send header CJ-Access-Token.
- GET product/listV2?keyWord=&page=&size=  (50 points) search; items in data.content[].productList[].
- GET product/list?categoryId=&minPrice=&maxPrice=&pageNum=&pageSize=&orderBy=&sort=  items in
  data.list[] (productWeight in g or a range, shippingCountryCodes of the warehouses). It covers
  far more products than listV2. An unknown category gives an empty list.
- GET product/query?pid=  (10 points) detail with variants[] (vid, variantWeight in g,
  variantSellPrice in USD, inventories[] {countryCode, totalInventory}).
- GET product/stock/queryByVid?vid=  (10 points) data[] {countryCode, totalInventoryNum}.
- POST logistic/freightCalculate {startCountryCode, endCountryCode, products: [{quantity, vid}]}
  (10 points) data[] {logisticName, logisticPrice USD, logisticAging "min-max" days}.
Replies are HTTP 200 with a body `code`; 200 is success. Free accounts get 1 request per second
and 50,000 points per day.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from pra import http
from pra.config import ROOT
from pra.http import SourceError, get_json, post_json
from pra.models import Country, Freight, SupplierOffer

BASE = "https://developers.cjdropshipping.com/api2.0/v1/"
DEFAULT_TOKEN_PATH = ROOT / "data" / "cj_token.json"
DEFAULT_MAX_DAYS: dict[str, int] = {"US": 12, "BR": 15}  # Settings.thresholds.max_days_us / max_days_br
DEFAULT_MIN_STOCK = 200  # Settings.thresholds.min_stock
TOKEN_MARGIN = timedelta(hours=1)  # renew a token this long before it expires
AUTH_ERRORS = {1600001, 1600002}  # invalid or missing access token
RATE_ERRORS = {1600200}  # "Too much request"
WAREHOUSES = {"CN", "US", "BR"}  # freight() ships from China or from the customer's country
GONE_ERRORS = {1602001, 1602002}  # product not found, or removed from shelves
SOURCE = "cj"


class ProductGone(SourceError):
    """CJ answered that it no longer has the product."""


@dataclass
class _Option:
    start: str
    price: float | None
    days: int | None


class CJClient:
    """CJ API v2 client. `errors` collects per-product problems that were skipped, not raised."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str | None,
        *,
        token_path: Path | None = None,
        max_days: dict[str, int] | None = None,
        min_stock: int = DEFAULT_MIN_STOCK,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.api_key = api_key or ""
        self.token_path = Path(token_path) if token_path else DEFAULT_TOKEN_PATH
        self.max_days = {**DEFAULT_MAX_DAYS, **(max_days or {})}
        self.min_stock = min_stock
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.errors: list[str] = []
        self._token: dict | None = None
        self._token_lock = asyncio.Lock()

    # --- public API ---

    async def newest(self, category_id: str, cost: tuple[float, float], max_kg: float,
                     size: int = 30) -> list[tuple[str, str]]:
        """(title, product link) of the newest products in a CJ category, supplier cost within `cost` (USD).

        Twice `size` are read, to leave out those over `max_kg` and those only in a warehouse that
        ships to neither country. Unknown weights and warehouses stay in: the filters check them.
        """
        data = await self._call("GET", "product/list", params={
            "categoryId": category_id, "minPrice": cost[0], "maxPrice": cost[1],
            "pageNum": 1, "pageSize": size * 2, "orderBy": "createAt", "sort": "desc",
        })
        return [(p["productNameEn"], _product_url(p["pid"], p["productNameEn"]))
                for p in _dicts(data.get("list") if isinstance(data, dict) else None)
                if p.get("pid") and p.get("productNameEn")
                and (_number(p.get("productWeight")) or 0) <= max_kg * 1000
                and (not p.get("shippingCountryCodes") or WAREHOUSES & set(p["shippingCountryCodes"]))][:size]

    async def product(self, pid: str, min_cost: float = 0) -> SupplierOffer | None:
        """The offer for one CJ product; None when it is gone or has no variant priced at `min_cost` or more."""
        try:
            detail = await self._call("GET", "product/query", params={"pid": pid})
        except ProductGone:
            return None
        return _offer(detail if isinstance(detail, dict) else {}, {"id": pid}, min_cost)

    async def search(self, keyword: str, page: int = 1, size: int = 20, min_cost: float = 0) -> list[SupplierOffer]:
        """Products matching `keyword`, one offer per product (its best-stocked variant).

        One listV2 call, then one product/query per product. A product whose detail fails or
        has no variant priced at `min_cost` or more is skipped and noted in `self.errors`.
        """
        params = {"keyWord": keyword, "page": page, "size": size}
        if min_cost:
            params["startSellPrice"] = min_cost
        data = await self._call("GET", "product/listV2", params=params)
        listings = [
            p for block in _dicts((data or {}).get("content") if isinstance(data, dict) else None)
            for p in _dicts(block.get("productList"))
        ]
        offers: list[SupplierOffer] = []
        for listing in listings:
            pid = listing.get("id")
            if not pid:
                continue
            try:
                detail = await self._call("GET", "product/query", params={"pid": pid})
            except SourceError as e:
                self.errors.append(f"CJ product {pid} skipped: {e}")
                continue
            offer = _offer(detail if isinstance(detail, dict) else {}, listing, min_cost)
            if offer is None:
                self.errors.append(f"CJ product {pid} skipped: no variant with a usable price")
                continue
            offers.append(offer)
        return offers

    async def stock(self, vid: str) -> dict[str, int]:
        """Units in stock per warehouse country code, e.g. {"CN": 10877, "US": 36}."""
        data = await self._call("GET", "product/stock/queryByVid", params={"vid": vid})
        stock: dict[str, int] = {}
        for row in _dicts(data):
            cc = row.get("countryCode")
            n = _number(row.get("totalInventoryNum"))
            if n is None:
                n = _number(row.get("storageNum"))  # deprecated name for the same total
            if cc and n is not None:
                stock[cc] = stock.get(cc, 0) + int(n)
        return stock

    async def freight(self, vid: str, country: Country, *, stock: dict[str, int] | None = None) -> Freight:
        """Shipping for one unit to `country`.

        Quotes from a warehouse in `country` when it holds at least `min_stock` units, and from
        China. Only options from a warehouse with at least `min_stock` units compete, unless no
        warehouse has that many; a thinner one would fail the stock filter as ships_from.
        Brazil takes a Brazilian-warehouse option within the delivery limit first: shipping from
        abroad adds import tax and ICMS on product plus shipping. Otherwise the cheapest option
        within the country's delivery limit wins, else the fastest. No option means cost and days
        are None (unknown). Pass `stock` (an offer's stock_by_country) to save a stock lookup.
        """
        if stock is None:
            stock = await self.stock(vid)
        starts = ([country] if stock.get(country, 0) >= self.min_stock else []) + ["CN"]
        options: list[_Option] = []
        failures: list[SourceError] = []
        for start in starts:
            body = {"startCountryCode": start, "endCountryCode": country, "products": [{"quantity": 1, "vid": vid}]}
            try:
                data = await self._call("POST", "logistic/freightCalculate", json=body)
            except SourceError as e:
                failures.append(e)
                continue
            for o in _dicts(data):
                options.append(_Option(start, _number(o.get("logisticPrice")), _days_max(o.get("logisticAging"))))
        if not options and failures:
            raise failures[0]
        stocked = [o for o in options if stock.get(o.start, 0) >= self.min_stock]
        candidates = stocked or options
        limit = self.max_days[country]
        best = None
        if country == "BR":
            best = _cheapest_within([o for o in candidates if o.start == "BR"], limit)
        best = best or _choose(candidates, limit)
        if best is None:
            return Freight(country=country, cost_usd=None, days_max=None, ships_from="CN")
        return Freight(country=country, cost_usd=best.price, days_max=best.days, ships_from=best.start)

    # --- transport and auth ---

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        reauthed = False
        rate_retries = 0
        while True:
            headers = {"CJ-Access-Token": await self._access_token()}
            try:
                if method == "GET":
                    body = await get_json(self.client, BASE + path, headers=headers, **kwargs)
                else:
                    body = await post_json(self.client, BASE + path, headers=headers, **kwargs)
            except SourceError as e:
                if e.status == 401 and not reauthed:
                    await self._drop_token()
                    reauthed = True
                    continue
                raise SourceError(self._scrub(f"CJ: {e}"), status=e.status, source=SOURCE) from None
            code = body.get("code") if isinstance(body, dict) else None
            if code == 200:
                return body.get("data")
            if code in AUTH_ERRORS and not reauthed:
                await self._drop_token()
                reauthed = True
                continue
            if code in RATE_ERRORS and rate_retries < len(http.BACKOFF):
                await http.sleep(http.BACKOFF[rate_retries])
                rate_retries += 1
                continue
            message = body.get("message", "") if isinstance(body, dict) else "unexpected reply"
            error = ProductGone if code in GONE_ERRORS else SourceError
            raise error(self._scrub(f"CJ {path}: code {code} {message}".strip()), source=SOURCE)

    async def _access_token(self) -> str:
        if not self.api_key:
            raise SourceError("CJ: CJ_API_KEY is not set", source=SOURCE)
        async with self._token_lock:
            now = self.now()
            tok = self._token or self._load_token()
            if tok and tok.get("accessToken") and _fresh(tok.get("accessTokenExpiryDate"), now):
                self._token = tok
                return tok["accessToken"]
            data = None
            if tok and tok.get("refreshToken") and _fresh(tok.get("refreshTokenExpiryDate"), now):
                try:
                    data = await self._auth("authentication/refreshAccessToken", {"refreshToken": tok["refreshToken"]})
                except SourceError:
                    data = None  # fall back to a new token from the API key
            if data is None:
                data = await self._auth("authentication/getAccessToken", {"apiKey": self.api_key})
            new = {
                "accessToken": data["accessToken"],
                "accessTokenExpiryDate": data.get("accessTokenExpiryDate"),
                "refreshToken": data.get("refreshToken") or (tok or {}).get("refreshToken"),
                "refreshTokenExpiryDate": data.get("refreshTokenExpiryDate") or (tok or {}).get("refreshTokenExpiryDate"),
            }
            self._save_token(new)
            self._token = new
            return new["accessToken"]

    async def _auth(self, path: str, payload: dict) -> dict:
        try:
            body = await post_json(self.client, BASE + path, json=payload)
        except SourceError as e:
            raise SourceError(self._scrub(f"CJ: {e}"), status=e.status, source=SOURCE) from None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(body, dict) or body.get("code") != 200 or not isinstance(data, dict) or not data.get("accessToken"):
            code = body.get("code") if isinstance(body, dict) else None
            message = body.get("message", "") if isinstance(body, dict) else ""
            raise SourceError(self._scrub(f"CJ authentication failed: code {code} {message}".strip()), source=SOURCE)
        return data

    async def _drop_token(self) -> None:
        async with self._token_lock:
            self._token = None
            try:
                self.token_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _load_token(self) -> dict | None:
        try:
            tok = json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return tok if isinstance(tok, dict) else None

    def _save_token(self, tok: dict) -> None:
        try:
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(json.dumps(tok, indent=2), encoding="utf-8")
        except OSError:
            pass  # cache is an optimisation; the token still works for this run

    def _scrub(self, text: str) -> str:
        return text.replace(self.api_key, "***") if self.api_key else text


# --- mapping helpers ---


def _dicts(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _number(value: Any) -> float | None:
    """A float from a number or numeric string; None for missing, empty, ranges or text."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _positive(value: Any) -> float | None:
    n = _number(value)
    return n if n is not None and n > 0 else None


def _days_max(aging: Any) -> int | None:
    """Upper bound of a CJ delivery estimate such as "7-17" or "5"."""
    if isinstance(aging, (int, float)) and not isinstance(aging, bool):
        return int(aging)
    if not isinstance(aging, str):
        return None
    days = [int(n) for n in re.findall(r"\d+", aging)]
    return max(days) if days else None


def _variant_stock(variant: dict) -> dict[str, int]:
    stock: dict[str, int] = {}
    for inv in _dicts(variant.get("inventories")):
        cc = inv.get("countryCode")
        n = _number(inv.get("totalInventory"))
        if cc and n is not None:
            stock[cc] = stock.get(cc, 0) + int(n)
    return stock


def _product_url(pid: str, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "product"
    return f"https://cjdropshipping.com/product/{slug}-p-{pid}.html"


def product_id(url: str) -> str | None:
    """The CJ product id in a link made by _product_url, else None."""
    m = re.fullmatch(r"https://cjdropshipping\.com/product/.*-p-([^/]+)\.html", url)
    return m and m.group(1)


def _offer(detail: dict, listing: dict, min_cost: float = 0) -> SupplierOffer | None:
    """Map a product/query detail to one offer: the variant with most stock, then the lowest price.

    Variants under `min_cost` do not count: without stock data the cheapest one would win, and
    that can be a spare part.
    """
    variants = [v for v in _dicts(detail.get("variants"))
                if v.get("vid") and (_positive(v.get("variantSellPrice")) or -1) >= min_cost]
    if not variants:
        return None
    best = max(variants, key=lambda v: (sum(_variant_stock(v).values()), -_positive(v.get("variantSellPrice"))))
    pid = detail.get("pid") or listing.get("id")
    title = detail.get("productNameEn") or listing.get("nameEn") or ""
    grams = _positive(best.get("variantWeight")) or _positive(detail.get("productWeight"))
    return SupplierOffer(
        cj_pid=pid,
        cj_vid=best["vid"],
        title=title,
        cost_usd=_positive(best.get("variantSellPrice")),
        weight_kg=round(grams / 1000, 4) if grams else None,
        stock_by_country=_variant_stock(best),
        image_url=detail.get("bigImage") or best.get("variantImage") or listing.get("bigImage") or None,
        url=_product_url(pid, title),
    )


def _fresh(expiry: Any, now: datetime) -> bool:
    if not isinstance(expiry, str):
        return False
    try:
        when = datetime.fromisoformat(expiry)
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when - TOKEN_MARGIN > now


def _cheapest_within(options: list[_Option], limit: int) -> _Option | None:
    within = [o for o in options if o.price is not None and o.days is not None and o.days <= limit]
    return min(within, key=lambda o: (o.price, o.days)) if within else None


def _choose(options: list[_Option], limit: int) -> _Option | None:
    """Cheapest option within `limit` days, else the fastest, else the cheapest with unknown days."""
    best = _cheapest_within(options, limit)
    if best is not None:
        return best
    priced = [o for o in options if o.price is not None]
    timed = [o for o in priced if o.days is not None]
    if timed:
        return min(timed, key=lambda o: (o.days, o.price))
    if priced:
        return min(priced, key=lambda o: o.price)
    return None
