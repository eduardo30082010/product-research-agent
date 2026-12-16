"""`pra deep <pick_id>`: a closer look at one saved pick, run by the owner (spec 2026-12-15).

Who sells the product, the price it sells for, and what the eBay sellers make from it each month,
so the owner can decide whether the pick is worth the effort:

- eBay (US picks): one search of up to 200 listings; one listing per seller whose title names the
  product, up to 30, each opened for its sold count and listing date (free, no Claude call).
  Sales per month are averages over each listing's life.
- Shops (US and BR): the daily price check, wider: 3 web searches, 20 pages, 20 prices.
- Code computes the average, the median and the economics at the median. Nothing is saved to the
  database; the report goes to reports/deep/. eBay usernames stay in memory only (eBay exemption).
"""

from __future__ import annotations

import asyncio
import math
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

from pra import db, notify
from pra.config import assert_plan_billing, load_settings
from pra.economics import compute_economics
from pra.http import SourceError
from pra.llm import ClaudeLLM, UsageLimitError
from pra.models import Pick, ShortlistItem, StoredPick
from pra.pricecheck import MAX_TITLE_CHARS, site_of
from pra.stages.report import UNKNOWN, _environment, _num, _pct, _roas, _safe_url, money, redact
from pra.stages.research import _NOT_ONE_ITEM, shop_prices
from pra.stages.track import lists_product

LIST_DAYS = 14  # `pra deep` without an id lists the picks of these last days
EXIT_DONE, EXIT_NO_PICK, EXIT_PAUSED, EXIT_FAILED, EXIT_CONFIG = 0, 2, 75, 1, 78
EBAY_LIMIT = 200  # eBay's largest page of search results
EBAY_SELLERS = 30
SEARCHES = 3
MAX_PAGES = 20
MAX_PRICES = 20
DAYS_PER_MONTH = 30.44


@dataclass
class EbaySeller:
    """One eBay seller's listing of the product. `number` stands in for the username, never saved."""

    number: int
    url: str
    title: str
    price: float
    sold: int | None
    listed_since: date | None
    units_month: float | None
    revenue_month: float | None


def sales_per_month(sold: int | None, created: date | None, price: float,
                    today: date) -> tuple[float | None, float | None]:
    """Units and revenue per month over the listing's life; a listing under a month old counts as one month."""
    if sold is None or created is None:
        return None, None
    units = sold / max((today - created).days / DAYS_PER_MONTH, 1.0)
    return units, units * price


async def ebay_sellers(ctx, pick: Pick) -> list[EbaySeller]:
    """US only: one listing per seller whose title names the product, best match first, with its sales."""
    if pick.country != "US":
        return []
    if ctx.ebay is None:
        ctx.errors.append("ebay: no eBay keys in .env, so the eBay sellers are left out")
        return []
    try:
        listings = await ctx.ebay.search(pick.candidate.name, limit=EBAY_LIMIT)
    except SourceError as e:
        ctx.errors.append(f"ebay: {e}")
        return []
    sellers: list[EbaySeller] = []
    seen: set[str] = set()  # usernames stay in memory: eBay data-deletion exemption
    for x in listings:
        if len(sellers) >= EBAY_SELLERS:
            break
        if x.seller in seen or _NOT_ONE_ITEM.search(x.title) or not lists_product(pick.candidate, x.title):
            continue
        seen.add(x.seller)
        number, sold, created, price = len(sellers) + 1, None, None, x.price
        if x.item_id:
            try:
                sales = await ctx.ebay.item(x.item_id)
                sold, created, price = sales.sold, sales.created, sales.price or x.price
            except SourceError as e:
                ctx.errors.append(f"ebay: sales of seller {number} not read ({e})")
        units, revenue = sales_per_month(sold, created, price, ctx.today)
        sellers.append(EbaySeller(number, x.url, x.title[:MAX_TITLE_CHARS], price, sold, created, units, revenue))
    return sellers


def _economics_view(e, currency: str) -> dict:
    if e is None:
        return {"price": UNKNOWN, "profit": UNKNOWN, "margin": UNKNOWN, "roas": UNKNOWN}
    return {"price": money(e.price, currency), "profit": money(e.contribution, currency), "margin": _pct(e.margin),
            "roas": _roas(e.break_even_roas)}


async def deep_research(ctx, stored: StoredPick, out_dir: Path) -> tuple[Path, Path]:
    """Research one pick and write out_dir/deep/<today>-pick-<id>.html and .md; return both paths."""
    pick = stored.pick
    currency = pick.economics.currency
    sellers = await ebay_sellers(ctx, pick)
    item = ShortlistItem(candidate=pick.candidate, country=pick.country, offer=pick.offer, freight=pick.freight,
                         economics=pick.economics, signals=pick.signals, prescore=pick.score.total)
    searches_before = ctx.searches_left
    limited: UsageLimitError | None = None
    try:
        found = await shop_prices(ctx, item, searches=SEARCHES, max_pages=MAX_PAGES, max_prices=MAX_PRICES)
    except UsageLimitError as e:  # the eBay part is still reported; the caller exits 75 after the report
        found, limited = None, e
        ctx.errors.append(f"shops: the Claude usage limit is reached ({e}), so the shops were not searched")
    shop, rejected = found if found is not None else ([], {})

    prices = [s.price for s in sellers] + [p.price for p in shop]
    econ = None
    if prices and (pick.country == "US" or math.isfinite(ctx.fx)):
        econ = compute_economics(pick.offer, pick.freight, pick.country, prices, ctx.fx, ctx.settings.costs)
    counted = [s for s in sellers if s.units_month is not None]
    view = {
        "name": pick.candidate.name,
        "id": stored.id,
        "date": ctx.today.isoformat(),
        "country": "United States" if pick.country == "US" else "Brazil",
        "currency": currency,
        "list_name": pick.list_name,
        "saved_on": stored.saved_on.isoformat(),
        "supplier_cost": money(pick.offer.cost_usd, "USD"),
        "count": len(prices),
        "average": money(statistics.fmean(prices), currency) if prices else UNKNOWN,
        "median": money(statistics.median(prices), currency) if prices else UNKNOWN,
        "low": money(min(prices), currency) if prices else UNKNOWN,
        "high": money(max(prices), currency) if prices else UNKNOWN,
        "before": _economics_view(pick.economics, currency),
        "after": _economics_view(econ, currency),
        "ebay_units": _num(sum(s.units_month for s in counted), 0) if counted else UNKNOWN,
        "ebay_revenue": money(sum(s.revenue_month for s in counted), currency) if counted else UNKNOWN,
        "ebay_counted": len(counted),
        "is_us": pick.country == "US",
        "sellers": [{
            "number": s.number, "url": s.url, "href": _safe_url(s.url), "title": s.title,
            "price": money(s.price, currency),
            "sold": f"{s.sold:,}" if s.sold is not None else UNKNOWN,
            "since": s.listed_since.isoformat() if s.listed_since else UNKNOWN,
            "units": _num(s.units_month, 1), "revenue": money(s.revenue_month, currency),
        } for s in sellers],
        "shops": [{"url": p.url, "site": site_of(p.url) or UNKNOWN, "href": _safe_url(p.url), "title": p.title or UNKNOWN,
                   "price": money(p.price, p.currency)} for p in shop],
        "shop_failed": found is None,
        "rejected": sorted(rejected.items()),
        "rejected_text": ", ".join(f"{reason} ({n})" for reason, n in sorted(rejected.items())),
        "searches": max(searches_before - ctx.searches_left, 0),
        # The Claude layer keeps why a call failed (max turns, an API error); research only says it did.
        "errors": list(ctx.errors) + list(getattr(ctx.llm, "errors", None) or []),
    }
    folder = Path(out_dir) / "deep"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{ctx.today.isoformat()}-pick-{stored.id}"
    html_path, md_path = folder / f"{stem}.html", folder / f"{stem}.md"
    html_path.write_text(redact(_environment(autoescape=True).get_template("deep.html.j2").render(**view)),
                         encoding="utf-8")
    md_path.write_text(redact(_environment(autoescape=False).get_template("deep.md.j2").render(**view)),
                       encoding="utf-8")
    if limited is not None:
        raise limited
    return html_path, md_path


def deep_summary(md_text: str) -> str:
    """The title and the summary lines of a deep report, for Telegram."""
    out, in_summary = [], False
    for line in md_text.splitlines():
        if line.startswith("# "):
            out.append(line[2:].strip())
        elif line.startswith("## "):
            in_summary = line.strip() == "## Summary"
        elif in_summary and line.startswith("- "):
            out.append(line[2:].strip())
    text = "\n".join(out)
    return text if len(text) <= notify.MAX_TEXT else text[: notify.MAX_TEXT - 1] + "…"


def main_deep(pick_id: int | None) -> int:
    """`pra deep`: list the recent picks, or research one and send its report to Telegram."""
    from pra import pipeline  # its paths and keys; imported here so tests can point them elsewhere
    from pra.sources.ebay import EbayClient

    load_dotenv(pipeline.ENV_PATH, override=False)
    conn = db.connect(pipeline.DB_PATH)
    try:
        if pick_id is None:
            picks, unreadable = db.picks_since(conn, date.today() - timedelta(days=LIST_DAYS))
            if unreadable:
                print(f"pra deep: {unreadable} saved pick{'s' if unreadable > 1 else ''} could not be read "
                      "(saved in an older format) and {'are' if unreadable > 1 else 'is'} not listed.")
            if not picks:
                print(f"pra deep: no picks in the last {LIST_DAYS} days.")
            for sp in picks:
                print(f"{sp.id:>6}  {sp.saved_on}  {sp.pick.country}  {sp.pick.list_name:<8}  {sp.pick.candidate.name}")
            if picks:
                print("Run 'uv run pra deep <id>' to research one of them.")
            return EXIT_DONE
        try:
            found = db.pick_by_id(conn, pick_id)
        except ValidationError:
            print(f"pra deep: saved pick {pick_id} cannot be read (saved in an older format).")
            return EXIT_NO_PICK
        if found is None:
            print(f"pra deep: there is no saved pick {pick_id}. Run 'uv run pra deep' to list the picks.")
            return EXIT_NO_PICK
        run_id, stored = found
        assert_plan_billing()
        try:
            settings = load_settings(pipeline.SETTINGS_PATH)
        except Exception as e:  # a TOML or value error in the owner's file: one line, not a traceback
            print(f"pra deep: {pipeline.SETTINGS_PATH} has an error ({type(e).__name__}: {str(e)[:200]}). "
                  f"Fix it and run again (exit code {EXIT_CONFIG}).")
            return EXIT_CONFIG
        fx = db.load_fx(conn, run_id)

        async def go() -> tuple[Path, Path]:
            client = pipeline.make_client()
            try:
                ebay_id, ebay_secret = pipeline._env("EBAY_CLIENT_ID"), pipeline._env("EBAY_CLIENT_SECRET")
                from pra.stages import Ctx

                ctx = Ctx(settings=settings, conn=conn, run_id=run_id, llm=ClaudeLLM(), http=client, cj=None,
                          ml=None, today=date.today(), fx=fx if fx is not None else math.nan,
                          searches_left=SEARCHES,
                          ebay=EbayClient(client, ebay_id, ebay_secret) if ebay_id and ebay_secret else None)
                return await deep_research(ctx, stored, pipeline.REPORTS_DIR)
            finally:
                await client.aclose()

        try:
            html, _ = asyncio.run(go())
        except UsageLimitError as e:
            partial = pipeline.REPORTS_DIR / "deep" / f"{date.today().isoformat()}-pick-{pick_id}.html"
            written = f" The eBay part is in {partial}." if partial.exists() else ""
            print(f"pra deep: the Claude usage limit is reached ({e}), so the shops were not searched.{written} "
                  f"Try again after it resets (exit code {EXIT_PAUSED}).")
            return EXIT_PAUSED
        except Exception as e:  # anything else: one line, never a secret
            print(f"pra deep: failed ({type(e).__name__}: {redact(str(e))[:200]}) (exit code {EXIT_FAILED}).")
            return EXIT_FAILED
        print(f"pra deep: report written to {html}")
        notify.notify(EXIT_DONE, f"pra deep: report for pick {pick_id}", pipeline.REPORTS_DIR, html=html,
                      summarize=deep_summary, url=pipeline._env("PRA_N8N_WEBHOOK_URL"),
                      secret=pipeline._env("PRA_N8N_SECRET"))
        return EXIT_DONE
    finally:
        conn.close()
