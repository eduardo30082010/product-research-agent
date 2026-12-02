"""Evidence check for competitor prices that deep research read on public pages (spec section 14).

The model only reports prices; this code decides which ones count. An invented price is the worst
failure of this agent, so every doubt rejects the price. A price is accepted only when:

- its currency is the country's (USD for the US, BRL for Brazil), and its value is a positive number;
- its link is a public http(s) page that is not for shoppers in another country;
- a web tool result of the same Claude call comes from that page: the opened page, or one search hit with
  its own text. Plain search text (links, then words about all of them) ties no number to a link, so it
  confirms nothing. A page that did not open in that call confirms nothing either;
- its number appears in that result as a whole number token, not inside a link, with a currency or the
  word "price" next to it, and with no other currency near it. In Brazil a number without a currency
  counts only on a .br site;
- the words next to the number do not give it another meaning: an instalment, an old price, a discount,
  shipping, a minimum order, a range, a price per unit, a rating or a measure. A number that the page
  calls an old price once is not accepted from another place on that page;
- the model did not write that number in the tool call itself: the answer often repeats the question.

Each page gives one price, the lowest confirmed one, so pack sizes and variants cannot outvote other sites.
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
OTHER_COUNTRY = "page for another country"
REFUSED = "page did not open"
NO_PAGE = "page not in the web tool results"
NO_NUMBER = "price not on that page"
REPEATED = "page already has a price"
COPY = "copy of a page on another host"

# Archives, caches, translators and reader proxies serve copies of other sites' pages. Using one
# would be a way around a shop that refuses the agent, so none of them can confirm a price.
_COPY_HOSTS = ("archive.org", "archive.ph", "archive.today", "archive.is", "archive.li", "archive.vn",
               "archive.md", "archive.fo", "webcache.googleusercontent.com", "translate.goog",
               "translate.google.com", "cachedview.com", "cc.bingj.com", "r.jina.ai", "12ft.io",
               "removepaywall.com", "textise.net", "proxysite.com", "croxyproxy.com")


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


def _readable(text: str) -> str:
    """A tool result's text without web addresses, so their digits are not prices."""
    return _URL.sub(" ", html.unescape(text).replace("\\$", "$"))


# --- numbers and currencies --------------------------------------------------------------

_NUMBER = re.compile(r"(?<!\d)(?<!\d[.,])\d+(?:[.,]\d+)*")  # always the whole run: 124.99, never its 24.99
_VALUE = re.compile(r"(\d+|\d{1,3}(?:,\d{3})+(?!,)|\d{1,3}(?:\.\d{3})+(?!\.))(?:[.,](\d{1,2}))?")

_CODES = ("(?i:USD|BRL|EUR|GBP|CAD|AUD|NZD|MXN|ARS|CLP|COP|INR|JPY|CNY|RMB|CHF|SEK|NOK|DKK|PLN|HKD|SGD|AED|ZAR"
          "|PEN|UYU|TRY|ILS|THB|PHP|MYR|IDR|KRW|TWD)")
_SYMBOL = "[£¥€₹₩₽₺₫₱₪₴฿]"
_SIGN = (rf"(?:(?<![A-Za-z])(?:{_CODES}|US|R|AR|AU|CA|C|CL|HK|MX|NZ|SG)\s|(?<![A-Za-z]){_CODES}|[A-Z]{{1,3}})?\$"
         rf"|{_SYMBOL}")
_NAMES = (r"(?i:reais|dollars?|d[óo]lar(?:es)?|euros?|pesos|sterling|rupees?|r[úu]pias|yen|yuan|francs?|rands?"
          r"|canad(?:ian|ense)s?|australian[oa]?s?|new\s+zealand|mexican[oa]?s?|singapore|hong\s+kong)")
_CURRENCY = re.compile(rf"{_SIGN}|(?<![A-Za-z])(?:{_CODES}|{_NAMES})(?![A-Za-z])")
_GAP = r"""[\s*_"':=]{0,4}"""
_BEFORE = re.compile(rf"(?:{_SIGN}|(?<![A-Za-z]){_CODES}){_GAP}\Z")
# A currency followed by a number belongs to that number: in "BRL 89.90 USD 24.99" the 89.90 is in BRL.
_AFTER = re.compile(
    rf"[\s*_]{{0,3}}(?:(?:{_CODES}|(?i:reais|dollars?|d[óo]lares))(?![A-Za-z])|{_SYMBOL})(?!\s?\d)")
_PRICE_WORD = re.compile(
    r"""(?:price[ds]?|pre[çc]os?|valor)(?:\s+(?:is|of|at|now|de|é|por))*[\s*_"':=|]{1,5}\Z""", re.IGNORECASE)
_EXPLICIT_USD = frozenset({"US$", "U$", "USD$", "USD"})
_MARKS = {**dict.fromkeys([*_EXPLICIT_USD, "$", "DOLLAR", "DOLLARS", "DÓLAR", "DÓLARES", "DOLAR", "DOLARES"], "USD"),
          **dict.fromkeys(["R$", "BRL$", "BRL", "REAIS"], "BRL")}
# A plain "$" on a page that names another dollar or peso anywhere can be that one.
_OTHER_DOLLAR = re.compile(
    r"(?<![A-Za-z])(?:(?:CAD|AUD|NZD|HKD|SGD|MXN|ARS|CLP|COP)(?![A-Za-z])|(?:CA|C|AU|A|NZ|HK|S|MX)\$"
    r"|(?i:(?:canadian|australian|new\s+zealand|hong\s+kong|singapore|mexican)\s+(?:dollars?|pesos?|prices?)|pesos)"
    r"(?![A-Za-z]))")
_NEAR = 30  # characters on each side of a number where another currency is a doubt

# --- what the words next to an amount say about it ----------------------------------------

_W = "(?<![A-Za-zÀ-ÿ])"  # start and end of a word; "_" and digits are not part of one
_E = "(?![A-Za-zÀ-ÿ])"
# From a word to the amount: directly ("list price is $49.99") or across a few words ("shipping costs about $5.99").
_LINK = (r"(?:[\s_-]*(?:price|pre[çc]o|value|valor))?"
         r"(?:\s+(?:is|was|of|at|as|de|em|for|era|shows?|sells?|sold|priced|costs?|listed))*"
         r"""[\s*_"':=(|>-]{0,6}\Z""")
_REACH = r"(?:[^\d$€£.,;!?)|\n]{0,24}|[\s|:*_-]{0,6})\Z"  # another line or table cell is another subject
_HIGH_END = r"(?:[$€£]\s?[\d.,]*\d|\d[.,]\d{2})[\s*_]*"  # the amount a range starts with

_OLD_BEFORE = re.compile(
    rf"~~[*_]*\Z|{_W}(?:was|were|era|antes|before(?:\s+(?:the\s+)?(?:discount|sale))?|old|former(?:ly)?|previous(?:ly)?"
    r"|anterior|antigo|cheio|de\s+tabela|sugerido|original(?:ly)?(?:\s+(?:priced|sold|listed))?|list(?=[\s_-]*price)"
    r"|(?:recommended|suggested)(?:\s+retail)?(?=[\s_-]*price)|msrp|r\.?r\.?p\.?|srp|compare[\s_-]*at|strike\w*|struck"
    r"|crossed[\s-]*out|(?:down|reduced|discounted|dropped|lowered|cut|slashed)\s+from|instead\s+of|em\s+vez)" + _LINK,
    re.IGNORECASE)
_OLD_AFTER = re.compile(
    r"[\s*_]*(?:→|->|=>)|(?:[^\S\n]|[*_(\[-]){0,3}(?:was|original(?:ly)?(?=\s*(?:[).,;]|price|\Z))|old|crossed"
    rf"|struck|strike\w*|list\s+price|msrp|rrp|riscado|antes){_E}"
    # "$24.99 (was $49.99)": the word belongs to the next amount
    r"(?!(?:\s+price)?(?:\s+(?:is|was|of|at|priced))*[\s:*_]*(?:[A-Z]{0,3}\$|[€£]|[A-Z]{3})?\s?\d)", re.IGNORECASE)
_DE = re.compile(rf"{_W}de\s*(:?)[\s*_]*\Z", re.IGNORECASE)  # "De R$ 499,00 por R$ 249,00"
_POR = re.compile(rf".{{0,40}}?{_W}por{_E}", re.IGNORECASE | re.DOTALL)

_OTHER_BEFORE = re.compile("|".join([
    r"[-−–+]\Z|\+\s\Z",
    # 12x de R$ 9,99, but not "10x sem juros ou R$ 249,00"
    rf"\d\s*[x×]{_E}(?:(?!{_W}(?:ou|or){_E})[^\d$€£.,;!?)|\n]){{0,24}}\Z",
    r"(?<![\d.,$])(?<!\$\s)\d{1,2}\s+(?:for|por)\s*\Z",  # 2 for $44.99
    _HIGH_END + rf"(?:[-−–—]|(?:to|a|and|e|at[ée]){_E})\s*\Z",
    rf"(?<!pre[çc]o\s)(?<!valor\s)(?<!partir\s){_W}de[\s*_]*\Z",  # parcelas de, desconto de, acima de
    rf"{_W}(?:over|above|under|below|up\s+to|at\s+least|more\s+than|less\s+than|min(?:imum)?\.?|m[íi]nim[oa]|acima"
    r"|abaixo|at[ée]|between|entre|rang(?:e|es|ed|ing)(?:\s+(?:from|between))?|averag(?:e|es|ing)|m[ée]dia|around|about"
    r"|approx(?:\.|imately)?|roughly|cerca|typical(?:ly)?|usual(?:ly)?|normal(?:ly)?|regular(?:ly)?|retail(?:s|ing)?"
    r"|high(?:est)?|unit(?=[\s_-]*price)|per\s+\w+|unit[áa]ri[oa]|wholesale|atacado|as\s+low\s+as"
    r"|rated|rating|nota)" + _LINK,
    rf"{_W}(?:payments?|instal?lments?|parcelas?|vezes|pay\s+in\s+\d+|sav(?:e|ings?)|discount|economi\w+|desconto"
    r"|coupon|cupom|voucher|cash\s*back|gift\s*(?:card|wrap\w*)|fees?|tax(?:es|as?)?|impostos?|deposit|warranty|garantia"
    r"|insurance|protection\s+plan|used|usad[oa]|refurbished|renewed|recondicionad[oa]|open[\s-]*box|pre[\s-]*owned"
    r"|second[\s-]*hand|(?<!free\s)(?:shipping|delivery|postage|handling)|(?:frete|entrega|envio)(?!\s+gr[áa]tis))"
    + _REACH,
]), re.IGNORECASE)
_OTHER_AFTER = re.compile(
    r"\+|(?:[^\S\n]|[*_)-]){0,3}(?:/\s*\d*\s*[A-Za-zÀ-ÿ]|[x×]\s*\d|(?:to|a|at[ée])\s+[A-Z]{0,3}\s?[$€£]?\s?\d"
    r"|(?:per|each|ea|cada|por\s+(?:m[êe]s|unidade|pe[çc]a|item|par|kg|metro)|a\s+month|ao\s+m[êe]s|monthly"
    r"|mensa(?:l|is)|off|less|discount|savings|cash\s*back|coupon|cupom|voucher|credit|gift|fee|taxa?|deposit"
    r"|(?:de|em)\s+(?:desconto|cr[ée]dito|juros)|(?:sem|com)\s+juros"
    r"|(?:for\s+|de\s+)?(?:(?:standard|express|flat[\s-]*rate)\s+)?(?:shipping|delivery|postage|frete|entrega)"
    r"|or\s+more|ou\s+mais|and\s+(?:up|above|over)|minimum|m[íi]nimo|out\s+of|stars?|estrelas?|reviews?|ratings?|sold"
    rf"|vendid[oa]s?|cm|mm|km|lbs?|oz|kg|ml|ft|inch(?:es)?|pounds?|ounces?){_E}(?!\s*:))", re.IGNORECASE)
# After a currency a short word is an ordinary one ("$24.99 in black"); after a bare number it can be a unit.
_UNIT = re.compile(r"[^\S\n]*[^\W\d_]{1,3}(?![^\W\d_])")


def _same_number(text: str, price: float) -> Iterator[tuple[int, int]]:
    """(start, end) of every whole number token in `text` with this value."""
    for found in _NUMBER.finditer(text):
        parsed = _VALUE.fullmatch(found.group())
        if parsed is None:  # 24.99.1, 1,24.99: a version, a date or a list, not one number
            continue
        whole, decimals = re.sub(r"[.,]", "", parsed.group(1)), parsed.group(2) or ""
        if abs(float(f"{whole}.{decimals or 0}") - price) < 0.0005:
            yield found.span()


def _sells_at(text: str, price: float, currency: str, *, marked_only: bool) -> bool:
    """Whether `text` states this as a selling price in this currency.

    `marked_only`: the currency must be next to the number; the word "price" is not enough.
    """
    found = False
    other_dollar = currency == "USD" and _OTHER_DOLLAR.search(text) is not None
    for start, end in _same_number(text, price):
        before, after = text[max(0, start - 80):start], text[end:end + 80]
        sign, name = _BEFORE.search(before), _AFTER.match(after)
        if after.lstrip().startswith("%"):
            continue
        if sign is None and name is None and (
                marked_only or before[-1:].isalnum() or after[:1].isalpha()  # X24.99, 24.99mm
                or not _PRICE_WORD.search(before) or _UNIT.match(after)):
            continue
        near = {re.sub(r"\s", "", mark.group()).upper()
                for side in (before[-_NEAR:], after[:_NEAR]) for mark in _CURRENCY.finditer(side)}
        if any(_MARKS.get(mark) != currency for mark in near):
            continue
        if other_dollar and not near & _EXPLICIT_USD:
            continue
        before = before[:sign.start()] if sign else before
        after = after[name.end():] if name else after
        de = _DE.search(before)
        if _OLD_BEFORE.search(before) or _OLD_AFTER.match(after) or (de and (de.group(1) or _POR.match(after))):
            return False
        if not _OTHER_BEFORE.search(before) and not _OTHER_AFTER.match(after):
            found = True
    return found


# --- the check ---------------------------------------------------------------------------


def check_prices(
    rows: list[PriceRow], country: Country, results: list[ToolResult], today: date
) -> tuple[list[CompetitorPrice], Counter[str]]:
    """The prices the web tool results of the same call confirm (at most MAX_PRICES), and why others were not.

    `results` must hold only what the tools returned during the call that gave `rows`.
    """
    currency = CURRENCIES[country]
    pages: dict[str, list[tuple[str, str]]] = {}  # address -> (text a tool returned from it, the model's question)
    refused: set[str] = set()
    for result in results:
        key = _key(result.url) if result.url else None
        if key is None:  # plain search text: nothing in it ties a number to one page
            continue
        if result.refused:
            refused.add(_page(key))
        else:
            pages.setdefault(key, []).append((_readable(result.text), result.asked))

    def confirmed(url: str, key: str, price: float) -> bool:
        marked_only = country == "BR" and not (_host(url) or "").endswith(".br")
        return any(next(_same_number(asked, price), None) is None
                   and _sells_at(text, price, currency, marked_only=marked_only) for text, asked in pages[key])

    accepted: dict[str, CompetitorPrice] = {}  # one price per page
    rejected: Counter[str] = Counter()
    for row in rows:
        price, url = row.price, (row.url or "").strip()
        key = _key(url)
        if price is None or not math.isfinite(price) or price <= 0:
            rejected[NO_VALUE] += 1
        elif (row.currency or "").strip().upper() != currency:
            rejected[WRONG_CURRENCY] += 1
        elif key is None:
            rejected[NO_LINK] += 1
        elif _is_copy(url):
            rejected[COPY] += 1
        elif _other_country(url, country):
            rejected[OTHER_COUNTRY] += 1
        elif _page(key) in refused:
            rejected[REFUSED] += 1
        elif key not in pages:
            rejected[NO_PAGE] += 1
        elif not confirmed(url, key, price):
            rejected[NO_NUMBER] += 1
        else:
            page = _page(key)
            title = " ".join((row.title or "").split())[:MAX_TITLE_CHARS]
            entry = CompetitorPrice(price=price, currency=currency, url=url, title=title, retrieved=today)
            if page in accepted:
                rejected[REPEATED] += 1
                if price < accepted[page].price:
                    accepted[page] = entry
            elif len(accepted) < MAX_PRICES:
                accepted[page] = entry
    return list(accepted.values()), rejected
