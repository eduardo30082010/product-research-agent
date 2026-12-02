"""Evidence check for competitor prices that deep research read on public pages (spec section 14).

The model only reports prices; this code decides which ones count. An invented price is the worst
failure of this agent, so every doubt rejects the price. A price is accepted only when:

- its currency is the country's (USD for the US, BRL for Brazil), and its value is a positive number;
- its link is an http(s) page that a web tool result of the same Claude call is from (an opened page, or
  one search hit), or that a search result names; a page an opened page only links to does not count;
- its number appears in that same tool result, as a whole number token and not inside a link. A
  number without exactly two decimals (25 or 1,299) also needs a currency or the word "price" next
  to it, because "25 reviews" is not a price. A number with another currency next to it does not count;
- the model did not write that number, or that link, in the tool call itself: search results repeat the
  query and a redirect notice repeats the prompt, so an answer cannot confirm what the model asked;
- no other page was already confirmed by the same place in the text.
"""

from __future__ import annotations

import html
import math
import re
from collections import Counter
from collections.abc import Iterator
from datetime import date
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ValidatorFunctionWrapHandler, field_validator

from pra.llm import ToolResult
from pra.models import CompetitorPrice, Country

MAX_PRICES = 6  # accepted prices kept per product
MAX_TITLE_CHARS = 160
CURRENCIES = {"US": "USD", "BR": "BRL"}

# Why a price was rejected; counted in one line of the run summary.
NO_VALUE = "no usable price"
WRONG_CURRENCY = "wrong currency"
NO_LINK = "no usable link"
REPEATED = "repeated"
NO_PAGE = "page not in the web tool results"
NO_NUMBER = "price not on that page"


class PriceRow(BaseModel):
    """One price as the model reports it. Everything is optional: an odd row is rejected, not the reply."""

    price: float | None = None
    currency: str | None = None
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


def _split_links(text: str) -> tuple[set[str], str]:
    """The pages a text names, and the text without their addresses (so their digits are not prices)."""
    keys: set[str] = set()

    def cut(match: re.Match[str]) -> str:
        url, depth = match.group(), 0
        for i, char in enumerate(url):
            depth += (char == "(") - (char == ")")
            if depth < 0:  # the bracket around a link: [title](https://...)
                url = url[:i]
                break
        url = url.rstrip(".,;:!?*")
        if (key := _key(url)) is not None:
            keys.add(key)
        return " " + match.group()[len(url):]

    return keys, _URL.sub(cut, html.unescape(text).replace("\\$", "$"))


# --- numbers -----------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<!\d)(?<!\d[.,])\d+(?:[.,]\d+)*")  # always the whole run: 124.99, never its 24.99
_VALUE = re.compile(r"(\d+|\d{1,3}(?:,\d{3})+(?!,)|\d{1,3}(?:\.\d{3})+(?!\.))(?:[.,](\d{1,2}))?")
_CODES = "USD|BRL|EUR|GBP|CAD|AUD|NZD|MXN|ARS|CLP|COP|INR|JPY|CNY|RMB|CHF|SEK|NOK|DKK|PLN|HKD|SGD|AED|ZAR"
_GAP = r"""[\s*_"':=]{0,4}"""
_BEFORE = re.compile(
    rf"(?:((?:[A-Z]{{1,3}}|(?<![A-Za-z])(?:US|R|C|AU|NZ|HK|MX)\s)?\$|[€£¥₹])|(?<![A-Za-z])({_CODES})){_GAP}\Z")
# A currency followed by a number belongs to that number: in "BRL 89.90 USD 24.99" the 89.90 is in BRL.
_AFTER = re.compile(
    rf"[\s*_]{{0,3}}(?:({_CODES}|reais|(?:US\s)?dollars?|dólares)(?![A-Za-z])|([€£]))(?!\s?\d)")
_PRICE_WORD = re.compile(rf"(?:price|preço|preco){_GAP}\Z", re.IGNORECASE)
_MARKS = {"$": "USD", "US$": "USD", "U$": "USD", "USD$": "USD", "USD": "USD", "DOLLAR": "USD", "DOLLARS": "USD",
          "USDOLLAR": "USD", "USDOLLARS": "USD", "DÓLARES": "USD",
          "R$": "BRL", "BRL": "BRL", "BRL$": "BRL", "REAIS": "BRL"}


def _same_number(text: str, price: float) -> Iterator[tuple[int, int, int]]:
    """(start, end, decimals) of every whole number token in `text` with this value."""
    for found in _NUMBER.finditer(text):
        parsed = _VALUE.fullmatch(found.group())
        if parsed is None:  # 24.99.1, 1,24.99: a version, a date or a list, not one number
            continue
        whole, decimals = re.sub(r"[.,]", "", parsed.group(1)), parsed.group(2) or ""
        if abs(float(f"{whole}.{decimals or 0}") - price) < 0.0005:
            yield *found.span(), len(decimals)


def _places(text: str, price: float, currency: str) -> Iterator[int]:
    """Where `text` states this price, in this currency or with none next to it."""
    for start, end, decimals in _same_number(text, price):
        before, next_char = text[max(0, start - 16):start], text[end:end + 1]
        if text[end:end + 2].lstrip().startswith("%"):
            continue
        mark = _AFTER.match(text, end) or _BEFORE.search(before)
        if mark is not None:
            written = re.sub(r"\s", "", mark.group(1) or mark.group(2)).upper()
            if _MARKS.get(written) == currency:
                yield start
        elif before[-1:].isalnum() or next_char.isalpha():  # X24.99, 24.99mm
            continue
        elif decimals == 2 or _PRICE_WORD.search(before):
            yield start


# --- the check ---------------------------------------------------------------------------


def check_prices(
    rows: list[PriceRow], country: Country, results: list[ToolResult], today: date
) -> tuple[list[CompetitorPrice], Counter[str]]:
    """The prices the web tool results of the same call confirm (at most MAX_PRICES), and why others were not.

    `results` must hold only what the tools returned during the call that gave `rows`.
    """
    currency = CURRENCIES[country]
    pages: list[tuple[set[str], str, str]] = []  # the pages a result covers, its text, the model's own words
    for result in results:
        named, text = _split_links(result.text)
        asked_for, asked = _split_links(result.asked)
        own = _key(result.url) if result.url else None
        pages.append(({own} if own else named - asked_for, text, asked))

    accepted: list[CompetitorPrice] = []
    rejected: Counter[str] = Counter()
    seen: set[tuple[str, float]] = set()
    used: dict[tuple[int, int], str] = {}  # place in a result -> the page it confirmed a price for

    def confirmed(key: str, price: float) -> bool:
        for n, (keys, text, asked) in enumerate(pages):
            if key not in keys or next(_same_number(asked, price), None) is not None:
                continue
            for place in _places(text, price, currency):
                if used.setdefault((n, place), key) == key:
                    return True
        return False

    for row in rows:
        if len(accepted) == MAX_PRICES:
            break
        price, url = row.price, (row.url or "").strip()
        key = _key(url)
        if price is None or not math.isfinite(price) or price <= 0:
            rejected[NO_VALUE] += 1
        elif (row.currency or "").strip().upper() != currency:
            rejected[WRONG_CURRENCY] += 1
        elif key is None:
            rejected[NO_LINK] += 1
        elif (key, price) in seen:
            rejected[REPEATED] += 1
        elif not any(key in keys for keys, _, _ in pages):
            rejected[NO_PAGE] += 1
        elif not confirmed(key, price):
            rejected[NO_NUMBER] += 1
        else:
            seen.add((key, price))
            title = " ".join((row.title or "").split())[:MAX_TITLE_CHARS]
            accepted.append(CompetitorPrice(price=price, currency=currency, url=url, title=title, retrieved=today))
    return accepted, rejected
