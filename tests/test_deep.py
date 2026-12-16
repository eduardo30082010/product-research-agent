"""`pra deep`: one pick's sellers, prices, economics at the median and eBay sales per month."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from fakes import FakeLLM, UsageLimitSignal
from pra import db
from pra.config import Settings
from pra.deep import EbaySeller, deep_research, deep_summary, ebay_sellers, sales_per_month
from pra.http import SourceError
from pra.models import StoredPick
from pra.sources.ebay import ItemSales, Listing
from pra.stages import Ctx
from test_report import pick
from test_research import SHOP_A, SHOP_B, found, offer, shops

TODAY = date(2026, 12, 15)


class FakeEbay:
    def __init__(self, listings=(), sales=None, error=None, item_error=None):
        self.listings, self.sales, self.error, self.item_error = list(listings), sales or {}, error, item_error
        self.limits, self.items = [], []

    async def search(self, query, limit=50):
        self.limits.append(limit)
        if self.error:
            raise self.error
        return self.listings

    async def item(self, item_id):
        self.items.append(item_id)
        if self.item_error and item_id in self.item_error:
            raise SourceError("eBay item: HTTP 500")
        return self.sales.get(item_id, ItemSales(None, None, None))


def listing(seller, price=40.0, title="Posture Corrector Adjustable", n=0):
    return Listing(title=title, price=price, url=f"https://www.ebay.com/itm/{n or abs(hash(seller)) % 10**9}",
                   seller=seller, item_id=f"v1|{seller}{n}|0")


def make_ctx(tmp_path, *, ebay=None, replies=(), http=None, fx=5.41):
    conn = db.connect(tmp_path / "a.db")
    run_id = db.start_or_resume_run(conn, datetime(2026, 12, 14, 5, 30)).id
    return Ctx(settings=Settings(), conn=conn, run_id=run_id, llm=FakeLLM(list(replies)), http=http, cj=None,
               ml=None, today=TODAY, fx=fx, searches_left=3, ebay=ebay)


def test_sales_per_month():
    units, revenue = sales_per_month(1512, date(2026, 2, 10), 7.99, TODAY)
    assert units == pytest.approx(1512 / (308 / 30.44)) and revenue == pytest.approx(units * 7.99)
    assert sales_per_month(30, date(2026, 12, 10), 10.0, TODAY) == (30.0, 300.0)  # under a month counts as one
    assert sales_per_month(30, date(2027, 1, 10), 10.0, TODAY) == (30.0, 300.0)  # a date in the future too
    assert sales_per_month(None, date(2026, 2, 10), 7.99, TODAY) == (None, None)
    assert sales_per_month(1512, None, 7.99, TODAY) == (None, None)


async def test_ebay_sellers_one_per_seller_max_30(tmp_path):
    listings = [listing(f"s{n % 35}", n=n + 1) for n in range(40)]
    ebay = FakeEbay(listings)
    sellers = await ebay_sellers(make_ctx(tmp_path, ebay=ebay), pick())
    assert [s.number for s in sellers] == list(range(1, 31))
    assert ebay.limits == [200] and len(ebay.items) == 30


async def test_ebay_sellers_skip_packs_and_non_matches(tmp_path):
    ebay = FakeEbay([listing("a", title="Posture Corrector 2 Pack", n=1), listing("b", title="Yoga Mat", n=2),
                     listing("c", n=3)])
    sellers = await ebay_sellers(make_ctx(tmp_path, ebay=ebay), pick())
    assert [s.url for s in sellers] == ["https://www.ebay.com/itm/3"]


async def test_ebay_item_failure_is_unknown(tmp_path):
    sales = {"v1|b2|0": ItemSales(60, date(2026, 10, 16), 45.0)}
    ebay = FakeEbay([listing("a", n=1), listing("b", n=2)], sales=sales, item_error={"v1|a1|0"})
    ctx = make_ctx(tmp_path, ebay=ebay)
    first, second = await ebay_sellers(ctx, pick())
    assert first.sold is None and first.units_month is None and first.price == 40.0
    assert second.sold == 60 and second.price == 45.0 and second.listed_since == date(2026, 10, 16)
    assert second.units_month == pytest.approx(60 / (60 / 30.44))
    assert len(ctx.errors) == 1 and "seller 1" in ctx.errors[0]


async def test_br_pick_has_no_ebay(tmp_path):
    ebay = FakeEbay([listing("a", n=1)])
    assert await ebay_sellers(make_ctx(tmp_path, ebay=ebay), pick(country="BR")) == []
    assert ebay.limits == []


def stored(p=None, pick_id=7):
    return StoredPick(id=pick_id, saved_on=date(2026, 12, 14), pick=p or pick())


async def test_deep_report_numbers_and_no_usernames(tmp_path):
    sales = {"v1|anna1|0": ItemSales(120, date(2026, 6, 18), 40.0), "v1|bob2|0": ItemSales(None, None, 44.0)}
    ebay = FakeEbay([listing("anna", n=1), listing("bob", 44.0, n=2)], sales=sales)
    http_ = shops({SHOP_A: offer(46.0), SHOP_B: offer("50.00")})
    ctx = make_ctx(tmp_path, ebay=ebay, replies=[found(SHOP_A, SHOP_B, searches=3)], http=http_)

    html, md = await deep_research(ctx, stored(), tmp_path / "reports")

    assert html == tmp_path / "reports" / "deep" / "2026-12-15-pick-7.html" and md.with_suffix(".html") == html
    text, page = md.read_text(encoding="utf-8"), html.read_text(encoding="utf-8")
    assert "Median: $45.00" in text and "Average: $45.00" in text and "Prices found: 4" in text
    assert "seller 1" in text and "https://www.ebay.com/itm/1" in text and SHOP_A in text
    assert "unknown" in text  # seller 2 has no sold count
    for name in ("anna", "bob"):
        assert name not in text and name not in page
    assert "Use exactly 3 web searches" in ctx.llm.raw.prompts[0]


async def test_deep_without_prices_is_unknown(tmp_path):
    ctx = make_ctx(tmp_path, ebay=FakeEbay(error=SourceError("eBay search: HTTP 500")),
                   replies=[RuntimeError("boom")])
    html, md = await deep_research(ctx, stored(), tmp_path / "reports")
    text = md.read_text(encoding="utf-8")
    assert "Prices found: 0" in text and "Median: unknown" in text and "Profit per order at the median: unknown" in text
    assert html.exists()


async def test_deep_unknown_freight(tmp_path):
    p = pick()
    p = p.model_copy(update={"freight": p.freight.model_copy(update={"cost_usd": None})})
    ctx = make_ctx(tmp_path, ebay=FakeEbay([listing("a", n=1)]), replies=[RuntimeError("boom")])
    _, md = await deep_research(ctx, stored(p), tmp_path / "reports")
    assert "Profit per order at the median: unknown" in md.read_text(encoding="utf-8")


async def test_deep_br_without_rate(tmp_path):
    ctx = make_ctx(tmp_path, replies=[found(SHOP_A, searches=3)], http=shops({SHOP_A: offer(200.0, "BRL")}),
                   fx=float("nan"))
    br = pick(country="BR")
    _, md = await deep_research(ctx, stored(br), tmp_path / "reports")
    text = md.read_text(encoding="utf-8")
    assert "Prices found: 1" in text and "Profit per order at the median: unknown" in text


async def test_deep_summary(tmp_path):
    sales = {"v1|a1|0": ItemSales(300, date(2026, 9, 15), 40.0)}
    ctx = make_ctx(tmp_path, ebay=FakeEbay([listing("a", n=1)], sales=sales), replies=[RuntimeError("boom")])
    _, md = await deep_research(ctx, stored(), tmp_path / "reports")
    text = deep_summary(md.read_text(encoding="utf-8"))
    assert "Posture Corrector (pick 7)" in text and "Median: $40.00" in text
    assert "eBay sales per month: 100" in text


def test_seller_record_has_no_username():
    assert "seller" not in {f for f in EbaySeller.__dataclass_fields__}


async def test_md_sections_are_separated(tmp_path):
    http_ = shops({SHOP_A: offer(46.0)})
    ctx = make_ctx(tmp_path, replies=[found(SHOP_A, "https://shop-x.com/p", searches=3)], http=http_)
    _, md = await deep_research(ctx, stored(), tmp_path / "reports")
    assert "\n\n## Run" in md.read_text(encoding="utf-8")


async def test_usage_limit_keeps_the_ebay_part(tmp_path):
    from pra.llm import UsageLimitError

    ctx = make_ctx(tmp_path, ebay=FakeEbay([listing("a", n=1)]), replies=[UsageLimitSignal()])
    with pytest.raises(UsageLimitError):
        await deep_research(ctx, stored(), tmp_path / "reports")
    text = (tmp_path / "reports" / "deep" / "2026-12-15-pick-7.md").read_text(encoding="utf-8")
    assert "seller 1" in text and "usage limit" in text


async def test_failed_call_shows_its_reason(tmp_path):
    ctx = make_ctx(tmp_path, replies=[RuntimeError("boom-detail")])
    _, md = await deep_research(ctx, stored(), tmp_path / "reports")
    assert "boom-detail" in md.read_text(encoding="utf-8")


async def test_wider_search_gets_more_turns(tmp_path):
    ctx = make_ctx(tmp_path, replies=[found(SHOP_A, searches=3)], http=shops({SHOP_A: offer(46.0)}))
    await deep_research(ctx, stored(), tmp_path / "reports")
    assert "You have at most 5 turns" in ctx.llm.raw.prompts[0]


async def test_shop_table_names_the_site(tmp_path):
    ctx = make_ctx(tmp_path, replies=[found(SHOP_A, searches=3)], http=shops({SHOP_A: offer(46.0)}))
    html, md = await deep_research(ctx, stored(), tmp_path / "reports")
    assert "| shop-a.com |" in md.read_text(encoding="utf-8")
    assert "<td>shop-a.com</td>" in html.read_text(encoding="utf-8")
