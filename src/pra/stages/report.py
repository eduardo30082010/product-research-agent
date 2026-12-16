"""Report stage: ad test plan, Opus prose, and the HTML and Markdown report.

Code computes and formats every number. The model only writes the "why" text and
the top risks, and a guard drops any sentence where it still states a number.
Missing values render as "unknown". Secrets are redacted before anything is written.
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import date
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import BaseModel

from pra.config import Settings
from pra.models import AdTest, Economics, Evidence, HistoryRow, Pick, Signals

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
UNKNOWN = "unknown"
REDACTED = "REDACTED"
MIN_IMPRESSIONS = 2000
MAX_RISKS = 3

COUNTRIES = [("US", "United States", "USD"), ("BR", "Brazil", "BRL")]
LISTS = [("proven", "Proven and rising"), ("emerging", "Emerging (higher risk)")]
CATEGORY_LABELS = {
    "home": "Home",
    "fitness": "Fitness",
    "electronics_accessory": "Electronics accessory",
}
MISSING_EVIDENCE = {
    "proven": (
        "Missing evidence: steady demand over 12 months or more plus growth in the "
        "last 90 days, confirmed by at least two independent sources."
    ),
    "emerging": (
        "Missing evidence: a first signal within the last 90 days with fast growth."
    ),
}
YOUTUBE_STOPPED = "YouTube lookups stopped"  # in the run's error line (pipeline), read here
YOUTUBE_STOPPED_NOTE = (
    "YouTube stopped answering before every product was checked (see Errors), and a product without "
    "YouTube data cannot enter a list. This list may be short for that reason."
)
US_PROVEN_NOTE = (
    "There is no free US search trend history, so US Proven picks are rare. The agent's own "
    "history helps a little: a product that passed the filters in at least 4 earlier weeks with "
    "a completed run counts as one more source, which raises its confidence, and gets one more demand "
    "point, but own history never puts a product in a list by itself."
)

SECRET_ENV_NAMES = (
    "CJ_API_KEY",
    "YOUTUBE_API_KEY",
    "ML_CLIENT_ID",
    "ML_CLIENT_SECRET",
    "ML_REFRESH_TOKEN",
    "ANTHROPIC_API_KEY",
)
SECRET_NAME_PATTERN = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD)$", re.IGNORECASE)
MIN_SECRET_LEN = 6  # shorter values would mangle ordinary report text
QUERY_SECRET = re.compile(
    r"(?i)([?&](?:key|api_?key|access_?token|token|client_?secret|refresh_?token|client_?id)=)"
    r"[^&\s\"'<>#]+"
)


# --- formatting --------------------------------------------------------------

def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isnan(value)


def money(value: float | None, currency: str) -> str:
    """USD as $1,234.50 and BRL as R$1,234.50 (same separators in both)."""
    if not _is_number(value) or math.isinf(value):
        return UNKNOWN
    symbol = "R$" if currency == "BRL" else "$"
    sign = "-" if value < 0 else ""
    return f"{sign}{symbol}{abs(value):,.2f}"


def _num(value: float | None, digits: int = 1) -> str:
    if not _is_number(value) or math.isinf(value):
        return UNKNOWN
    return f"{value:,.{digits}f}"


def _count(value: int | None) -> str:
    if not _is_number(value):
        return UNKNOWN
    return f"{int(value):,}"


def _pct(value: float | None) -> str:
    if not _is_number(value) or math.isinf(value):
        return UNKNOWN
    return f"{value * 100:.1f}%"


def _roas(value: float | None) -> str:
    if _is_number(value) and math.isinf(value):
        return "no profit at this price"
    return _num(value, 2)


def _date(value: date | None) -> str:
    return value.isoformat() if value else UNKNOWN


def _text(value: str | None) -> str:
    return value if value else UNKNOWN


def _safe_url(url: str | None) -> str | None:
    """Only http(s) links become links; anything else renders as plain text."""
    if url and re.match(r"^https?://", url.strip(), re.IGNORECASE):
        return url.strip()
    return None


# --- ad test -----------------------------------------------------------------

def make_ad_test(economics: Economics, fx: float, settings: Settings) -> AdTest:
    """Budget in the country currency (BRL rounded to 10) and the pass rule from contribution."""
    budget = float(settings.caps.ad_test_budget_usd)
    if economics.currency == "BRL":
        if not (_is_number(fx) and fx > 0):
            raise ValueError(f"need a positive USD/BRL rate for a Brazil ad budget, got {fx!r}")
        budget = round(budget * fx, -1)
    rule = (
        f"Pass if cost per purchase ≤ {money(economics.contribution, economics.currency)} "
        f"after at least {MIN_IMPRESSIONS:,} impressions"
    )
    return AdTest(budget=budget, currency=economics.currency, pass_rule=rule)


# --- prose -------------------------------------------------------------------

class ProseItem(BaseModel):
    ref: str
    why: str = ""
    risks: list[str] = []


class ProseReply(BaseModel):
    items: list[ProseItem]


PROSE_PROMPT = """You write short notes for a product research report for a dropshipping store
selling to the United States and Brazil. For each product below, write:
- "why": two or three plain sentences on why this product is worth a small ad test,
  based only on the research notes given.
- "risks": up to three short lines naming the biggest risks (ad policy, legal, quality,
  competition, supplier).

Rules:
- Do not state any numbers, prices, percentages, counts, ratios or dates. Use words only.
  The report shows every number separately, computed by code from cited sources.
- Do not invent facts that are not in the notes.
- Return one item per product, using its "ref" exactly as given.

Products (JSON):
{products}"""


def _prose_input(ref: str, p: Pick) -> dict:
    r = p.research
    return {
        "ref": ref,
        "name": p.candidate.name,
        "category": CATEGORY_LABELS.get(p.candidate.category, p.candidate.category),
        "country": p.country,
        "list": dict(LISTS)[p.list_name],
        "confidence": p.confidence,
        "demand_summary": r.demand_summary,
        "competition_summary": r.competition_summary,
        "top_complaints": r.top_complaints,
        "supplier_notes": r.supplier_notes,
        "risk_flags": r.risk_flags,
    }


_DIGITS = re.compile(r"\d+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _has_foreign_number(text: str, allowed: set[str]) -> bool:
    return any(run not in allowed for run in _DIGITS.findall(text))


def _drop_numbers(text: str, allowed: set[str]) -> str:
    """Drop every sentence holding a digit run that is not part of the product name."""
    sentences = [s.strip() for s in _SENTENCE_END.split(text.strip()) if s.strip()]
    return " ".join(s for s in sentences if not _has_foreign_number(s, allowed))


async def write_prose(ctx, picks: list[Pick]) -> list[Pick]:
    """One Opus call fills `why` and `risks`. On an invalid reply the picks come back unchanged."""
    if not picks:
        return []
    refs = {f"p{i}": i for i in range(len(picks))}
    products = [_prose_input(ref, picks[i]) for ref, i in refs.items()]
    prompt = PROSE_PROMPT.format(products=json.dumps(products, ensure_ascii=False, indent=1))
    reply, used = await ctx.llm.ask_json(prompt, ProseReply, model=ctx.settings.models.critic)
    ctx.searches_left -= used
    if reply is None:
        ctx.errors.append("report: prose reply was invalid; picks shown without notes")
        return list(picks)
    by_ref = {item.ref: item for item in reply.items if item.ref in refs}
    out: list[Pick] = []
    for ref, i in refs.items():
        p = picks[i]
        item = by_ref.get(ref)
        if item is None:
            out.append(p)
            continue
        allowed = set(_DIGITS.findall(p.candidate.name))
        risks = [r.strip() for r in item.risks if r.strip() and not _has_foreign_number(r, allowed)]
        out.append(p.model_copy(update={
            "why": _drop_numbers(item.why, allowed),
            "risks": risks[:MAX_RISKS],
        }))
    return out


# --- view model --------------------------------------------------------------

def _evidence_rows(items: list[Evidence]) -> list[dict]:
    seen: set[str] = set()
    rows = []
    for e in items:
        if e.url in seen:
            continue
        seen.add(e.url)
        rows.append({
            "url": e.url,
            "href": _safe_url(e.url),
            "provider": _text(e.provider),
            "note": e.note,
            "retrieved": _date(e.retrieved),
        })
    return rows


def _supplier_retrieved(p: Pick, today: date) -> str:
    """Date of the CJ listing: its own evidence entry if one exists, else this run's date."""
    for e in [*p.candidate.sources, *p.research.evidence]:
        if e.url == p.offer.url:
            return _date(e.retrieved)
    return _date(today)


def _quarters(signals: Signals) -> str:
    q = signals.youtube_quarters
    if not q:
        return UNKNOWN
    return ", ".join(_count(n) for n in q)


def _seen_before(weeks: int | None) -> str:
    """Signals.history_weeks: earlier weeks with a completed run in which the product passed the filters."""
    if not _is_number(weeks) or weeks < 0:
        return UNKNOWN
    if weeks == 0:
        return "Not seen in earlier weeks"
    return f"Seen in {_count(weeks)} earlier {'week' if weeks == 1 else 'weeks'}"


def _stock(stock: dict[str, int]) -> str:
    if not stock:
        return UNKNOWN
    return ", ".join(f"{k}: {_count(v)}" for k, v in sorted(stock.items()))


def _pick_view(p: Pick, today: date) -> dict:
    e, cur = p.economics, p.economics.currency
    costs = [
        ("Product cost", money(e.product_cost, cur)),
        ("Shipping", money(e.shipping, cur)),
        ("Import tax", money(e.import_tax, cur)),
    ]
    if p.country == "BR":
        costs.append(("ICMS", money(e.icms, cur)))
    costs += [
        ("Payment fees", money(e.payment_fees, cur)),
        ("Return allowance", money(e.returns, cur)),
        ("Landed cost", money(e.landed_cost, cur)),
    ]
    # Research is asked for prices only when no store or marketplace gave one, so with a competitor
    # median these pages are what the median was computed from.
    pages = p.research.competitor_prices if e.price_source == "competitor_median" else []
    if pages:
        price_note = f"median of {_count(len(pages))} competitor prices found on public pages, listed below"
    elif e.price_source == "competitor_median":
        price_note = "median competitor price; see evidence links"
    else:
        price_note = ("estimated: 3 x cost (product, shipping and taxes), because no competitor price is "
                      "confirmed; unit economics is capped")
    s, sig = p.score, p.signals
    weight = f"{_num(p.offer.weight_kg, 2)} kg" if _is_number(p.offer.weight_kg) else UNKNOWN
    return {
        "name": p.candidate.name,
        "category": CATEGORY_LABELS.get(p.candidate.category, p.candidate.category),
        "confidence": p.confidence,
        "total": _num(s.total),
        "photo_href": _safe_url(p.offer.image_url),
        "photo_text": _text(p.offer.image_url),
        "supplier_href": _safe_url(p.offer.url),
        "supplier_text": _text(p.offer.url),
        "supplier_retrieved": _supplier_retrieved(p, today),
        "price": money(e.price, cur),
        "price_note": price_note,
        "price_pages": [{
            "price": money(c.price, c.currency),
            "title": _text(c.title),
            "url": c.url,
            "href": _safe_url(c.url),
            "retrieved": _date(c.retrieved),
        } for c in pages],
        "costs": costs,
        "profit": money(e.contribution, cur),
        "margin": _pct(e.margin),
        "roas": _roas(e.break_even_roas),
        "facts": [
            ("Weight", weight),
            ("Supplier stock", _stock(p.offer.stock_by_country)),
            ("Delivery", f"up to {_count(p.freight.days_max)} days" if _is_number(p.freight.days_max) else UNKNOWN),
            ("Ships from", _text(p.freight.ships_from)),
        ],
        "scores": [
            ("Demand and durability", _num(s.demand)),
            ("Unit economics", _num(s.economics)),
            ("Competition", _num(s.competition)),
            ("Supplier reliability", _num(s.supplier)),
            ("Risk", _num(s.risk)),
        ],
        "signals": [
            ("YouTube, estimated videos per 90 days, newest first", _quarters(sig)),
            ("Competitor stores selling it", _count(sig.store_count)),
            ("Mercado Livre units sold", _count(sig.ml_sold)),
            ("First seen", _date(sig.first_seen)),
            ("Own history", _seen_before(sig.history_weeks)),
            ("Independent sources", ", ".join(sorted(sig.providers)) or UNKNOWN),
        ],
        "why": _text(p.why),
        "risks": p.risks or p.research.risk_flags,
        "evidence": _evidence_rows([*p.candidate.sources, *p.research.evidence]),
        "ad_budget": money(p.ad_test.budget, p.ad_test.currency),
        "ad_rule": p.ad_test.pass_rule,
    }


def _list_note(n: int, list_key: str, country: str, limit: int, researched: int = 0, kept: int = 0,
               dropped: int = 0, youtube_stopped: bool = False) -> list[str]:
    """The note on a list with fewer than `limit` picks: why it is short.

    `researched` is how many products were researched for this list, `kept` how many of them the
    critic kept, `dropped` how many repricing dropped before the critic. A list that repricing or the
    critic emptied says so, without blaming missing evidence; the missing-evidence lines appear only
    when fewer products than the list holds got that far, and YouTube answered to the end.
    """
    if n >= limit:
        return []
    rejected = researched - kept - dropped
    causes = [f"{count} {what}" for count, what in ((dropped, "dropped at repricing"),
                                                    (rejected, "rejected by the critic")) if count > 0]
    if researched and not kept and not n:
        if not dropped:
            return [f"{researched} researched for this list, all rejected by the critic (reasons below)."]
        if not rejected:
            return [f"{researched} researched for this list, all dropped at repricing: no competitor price was "
                    "confirmed on public pages, or the product failed the filters at the confirmed price "
                    "(reasons below)."]
        return [f"{researched} researched for this list: {', '.join(causes)} (reasons below)."]
    word = "product" if n == 1 else "products"
    if causes:
        lines = [f"Only {n} {word} met the evidence bar and passed the critic this week: {researched} "
                 f"researched for this list, {', '.join(causes)} (reasons below)."]
    else:
        lines = [f"Only {n} {word} met the evidence bar this week."]
    if researched < limit and youtube_stopped:
        lines.append(YOUTUBE_STOPPED_NOTE)
    elif researched < limit:
        lines.append(MISSING_EVIDENCE[list_key])
        if list_key == "proven" and country == "US":
            lines.append(US_PROVEN_NOTE)
    return lines


def _history_view(rows: list[HistoryRow]) -> list[dict]:
    def latest(sig: Signals) -> str:
        return _count(sig.youtube_quarters[0]) if sig.youtube_quarters else UNKNOWN

    return [{
        "name": r.pick_name,
        "country": r.country,
        "age_weeks": _count(r.age_weeks),
        "youtube": f"{latest(r.then)} → {latest(r.now)}",
        "stores": f"{_count(r.then.store_count)} → {_count(r.now.store_count)}",
        "ml_sold": f"{_count(r.then.ml_sold)} → {_count(r.now.ml_sold)}",
        "stock_now": _count(r.stock_now),
    } for r in rows]


def _whole(value: Any) -> int:
    return int(value) if _is_number(value) and not math.isinf(value) and value > 0 else 0


def _usage_lines(usage: Any) -> list[str]:
    """One line per Claude model: calls, tokens in (and the cache reads and writes in it), tokens out.

    `usage` is ClaudeLLM.usage: per model, calls, input_tokens, output_tokens,
    cache_read_input_tokens and cache_creation_input_tokens. Tokens in counts all but the output.
    """
    if not isinstance(usage, dict):
        return []
    lines = []
    for model in sorted(usage):
        totals = usage[model] if isinstance(usage[model], dict) else {}
        calls = _whole(totals.get("calls"))
        cached = _whole(totals.get("cache_read_input_tokens"))
        written = _whole(totals.get("cache_creation_input_tokens"))
        tokens_in = _whole(totals.get("input_tokens")) + cached + written
        word = "call" if calls == 1 else "calls"
        lines.append(f"{model}: {calls:,} {word}, {tokens_in:,} tokens in ({cached:,} read from cache, "
                     f"{written:,} written to cache), {_whole(totals.get('output_tokens')):,} tokens out")
    return lines


FUNNEL = [
    ("candidates", "Candidates"),
    ("passed_filters", "Passed the filters (product and country pairs)"),
    ("with_youtube", "With YouTube data"),
    ("qualified", "Qualified for a list"),
    ("provisional", "Would qualify with a confirmed competitor price"),
    ("shortlisted", "Shortlisted"),
    ("researched", "Researched"),
    ("repriced", "Priced from public pages"),
    ("repriced_out", "Dropped at repricing"),
    ("kept", "Kept by the critic"),
    ("picked", "Picked"),
]


def _by_count(counts: dict[str, int]) -> list[tuple[str, int]]:
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _price_check_line(web_prices: Any) -> str | None:
    """How many competitor prices from public pages passed the evidence check, and why others did not."""
    if not isinstance(web_prices, dict):
        return None
    rejected = web_prices.get("rejected") or {}
    reasons = f" ({', '.join(f'{reason}: {_count(n)}' for reason, n in _by_count(rejected))})" if rejected else ""
    return f"{_count(web_prices.get('accepted'))} accepted, {_count(sum(rejected.values()))} rejected{reasons}"


def _researched_rows(summary: dict) -> list[dict]:
    """The researched products, each with its list and the critic's verdict and reason, or the reason
    repricing dropped it before the critic ("dropped")."""
    rows = summary.get("researched")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _researched_view(rows: list[dict]) -> list[dict]:
    lists = dict(LISTS)

    def verdict(row: dict) -> str:
        if row.get("dropped"):
            return "dropped at repricing"
        return UNKNOWN if row.get("kept") is None else ("kept" if row["kept"] else "rejected")

    return [{
        "name": _text(row.get("name")),
        "country": _text(row.get("country")),
        "list": lists.get(row.get("list_name"), UNKNOWN),
        "verdict": verdict(row),
        "reason": _text(row.get("reason")),
    } for row in rows]


def _summary_view(summary: dict) -> dict:
    filtered = summary.get("filtered_out") or {}
    repriced_out = summary.get("repriced_out") or {}
    funnel = summary.get("funnel")
    view = {
        "collected": _count(summary.get("collected")),
        "filtered_out": [(reason, _count(n)) for reason, n in _by_count(filtered)],
        "filtered_total": _count(sum(filtered.values())) if filtered else _count(0),
        "repriced_out": [(reason, _count(n)) for reason, n in _by_count(repriced_out)],
        "repriced_out_total": _count(sum(repriced_out.values())),
        "web_prices": _price_check_line(summary.get("web_prices")),
        "deep_dives": _count(summary.get("deep_dives")),
        "searches": _count(summary.get("searches")),
        "usage": _usage_lines(summary.get("usage")),
        "funnel": [(label, _count(funnel.get(key))) for key, label in FUNNEL] if isinstance(funnel, dict) else [],
        "researched": _researched_view(_researched_rows(summary)),
        "errors": [str(e) for e in (summary.get("errors") or [])],
        "fx": None,
    }
    if _is_number(summary.get("fx")):
        view["fx"] = {"rate": _num(summary["fx"], 4), "date": _date(summary.get("fx_date"))}
    return view


def build_view(
    picks: list[Pick], summary: dict, history: list[HistoryRow], today: date, settings: Settings,
    pick_ids: dict[tuple[str, str], int] | None = None,
) -> dict:
    """Template data. The list cap comes from settings.caps.picks_per_list; there is no default."""
    picks_per_list = settings.caps.picks_per_list
    researched = _researched_rows(summary)
    youtube_stopped = any(YOUTUBE_STOPPED in str(e) for e in (summary.get("errors") or []))
    countries = []
    for code, name, currency in COUNTRIES:
        lists = []
        for key, title in LISTS:
            chosen = sorted(
                (p for p in picks if p.country == code and p.list_name == key),
                key=lambda p: (-p.score.total, p.candidate.name),
            )[:picks_per_list]
            mine = [row for row in researched if row.get("country") == code and row.get("list_name") == key]
            lists.append({
                "title": title,
                "picks": [{**_pick_view(p, today), "id": (pick_ids or {}).get((p.candidate.id, p.country))}
                          for p in chosen],
                "note": _list_note(len(chosen), key, code, picks_per_list, researched=len(mine),
                                   kept=sum(1 for row in mine if row.get("kept")),
                                   dropped=sum(1 for row in mine if row.get("dropped")),
                                   youtube_stopped=youtube_stopped),
            })
        countries.append({"code": code, "name": name, "currency": currency, "lists": lists})
    return _redact_tree({
        "date": today.isoformat(),
        "countries": countries,
        "history": _history_view(history),
        "summary": _summary_view(summary),
    })


# --- secrets -----------------------------------------------------------------

def _secret_values() -> list[str]:
    names = set(SECRET_ENV_NAMES) | {n for n in os.environ if SECRET_NAME_PATTERN.search(n)}
    values = {os.environ.get(n, "") for n in names}
    return sorted((v for v in values if len(v) >= MIN_SECRET_LEN), key=len, reverse=True)


def redact(text: str) -> str:
    """Replace known secret values and secret-looking URL query parameters."""
    for value in _secret_values():
        text = text.replace(value, REDACTED)
    return QUERY_SECRET.sub(lambda m: m.group(1) + REDACTED, text)


def _redact_tree(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: _redact_tree(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(_redact_tree(v) for v in obj)
    return obj


# --- rendering ---------------------------------------------------------------

_MD_SPECIAL = re.compile(r"([\\`*\[\]<>|])")


def _md(value: Any) -> str:
    """Escape text for Markdown, on one line."""
    text = re.sub(r"\s*[\r\n]+\s*", " ", str(value))
    return _MD_SPECIAL.sub(r"\\\1", text)


def _md_url(url: str) -> str:
    for ch, code in ((" ", "%20"), ("<", "%3C"), (">", "%3E"), ("(", "%28"), (")", "%29"),
                     ("\n", "%0A"), ("\r", "%0D")):
        url = url.replace(ch, code)
    return url


def _environment(autoescape: bool) -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=autoescape,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["md"] = _md
    env.filters["md_url"] = _md_url
    return env


def render(
    picks: list[Pick],
    summary: dict,
    history: list[HistoryRow],
    out_dir: Path,
    today: date,
    settings: Settings,
    pick_ids: dict[tuple[str, str], int] | None = None,
) -> tuple[Path, Path]:
    """Write out_dir/YYYY-MM-DD/report.html and report.md; return both paths.

    `settings` is required so the owner's caps.picks_per_list always applies, both to
    how many picks each list shows and to when the short-list note appears. `pick_ids` maps
    (candidate id, country) to the saved pick id shown in each heading, for `pra deep`.
    """
    view = build_view(picks, summary, history, today, settings, pick_ids)
    folder = Path(out_dir) / today.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    html_path, md_path = folder / "report.html", folder / "report.md"
    html = _environment(autoescape=True).get_template("report.html.j2").render(**view)
    md = _environment(autoescape=False).get_template("report.md.j2").render(**view)
    html_path.write_text(redact(html), encoding="utf-8")
    md_path.write_text(redact(md), encoding="utf-8")
    return html_path, md_path
