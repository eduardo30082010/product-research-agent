"""Track stage: fresh signals for picks saved 4, 8 and 12 weeks ago."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from pra import db
from pra.config import Settings
from pra.http import SourceError
from pra.models import (
    AdTest,
    Candidate,
    Economics,
    Evidence,
    Freight,
    Pick,
    Research,
    ScoreBreakdown,
    Signals,
    StoreItem,
    SupplierOffer,
)
from pra.stages import Ctx
from pra.stages import track as track_mod
from pra.stages.report import build_view
from pra.stages.track import track

TODAY = date(2026, 11, 29)
HTTP = object()  # stands in for the shared httpx client
YT_KEY = "yt-test-key"
THEN = Signals(youtube_quarters=[9, 6, 4, 2], store_count=2, ml_sold=None,
               first_seen=date(2025, 12, 1), providers={"cj", "youtube"})


# --- fakes ---

class FakeYouTube:
    """Replaces pra.stages.track.quarter_counts."""

    def __init__(self, counts=(12, 8, 5, 3), fail=False):
        self.counts = list(counts)
        self.fail = fail
        self.calls: list[tuple] = []

    async def __call__(self, client, api_key, query, today):
        self.calls.append((client, api_key, query, today))
        if self.fail:
            raise SourceError("youtube: 503 from www.googleapis.com/youtube/v3/search", status=503)
        return list(self.counts)


class FakeShopify:
    """Replaces pra.stages.track.fetch_catalog. A catalog value that is an exception is raised."""

    def __init__(self, catalogs):
        self.catalogs = catalogs
        self.calls: list[str] = []

    async def __call__(self, client, store_url, max_pages=4):
        assert client is HTTP
        self.calls.append(store_url)
        result = self.catalogs[store_url]
        if isinstance(result, Exception):
            raise result
        return list(result)


class FakeCJ:
    def __init__(self, stock=None, fail=False):
        self.stock_by = {"CN": 900, "US": 100} if stock is None else stock
        self.fail = fail
        self.calls: list[str] = []

    async def stock(self, vid):
        self.calls.append(vid)
        if self.fail:
            raise SourceError("cj: 503 from developers.cjdropshipping.com/api2.0/v1/product/stock/queryByVid",
                              status=503)
        return dict(self.stock_by)


def item(store, title, price=29.0):
    return StoreItem(store=store, title=title, price=price,
                     created_at=datetime(2026, 9, 1, 12, 0), url=f"{store}/products/x")


# --- records and database ---

def make_pick(name="Posture Corrector", country="US", vid="V1", keywords=None):
    currency = "USD" if country == "US" else "BRL"
    return Pick(
        candidate=Candidate(
            id=name.lower().replace(" ", "-"),
            name=name,
            category="fitness",
            keywords=keywords if keywords is not None else [name.lower()],
            sources=[Evidence(url="https://example.com/lead", retrieved=TODAY, provider="web")],
        ),
        country=country,
        list_name="proven",
        offer=SupplierOffer(cj_pid="P1", cj_vid=vid, title=name, cost_usd=8.0, weight_kg=0.4,
                            stock_by_country={"CN": 1200}, image_url=None,
                            url="https://cjdropshipping.com/product/p1.html"),
        freight=Freight(country=country, cost_usd=6.0, days_max=9, ships_from="CN"),
        economics=Economics(country=country, currency=currency, price=40.0,
                            price_source="competitor_median", product_cost=8.0, shipping=6.0,
                            import_tax=2.4, icms=0.0, payment_fees=1.6, returns=2.0,
                            landed_cost=20.0, contribution=20.0, margin=0.5, break_even_roas=2.0),
        signals=THEN,
        research=Research(),
        score=ScoreBreakdown(demand=7.0, economics=5.0, competition=8.0, supplier=8.0, risk=7.0,
                             total=70.0),
        confidence="medium",
        ad_test=AdTest(budget=50.0, currency=currency, pass_rule="cost per purchase <= contribution"),
    )


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "pra.db")
    yield c
    c.close()  # an open file blocks tmp cleanup on Windows


def save_aged(conn, days_ago, **pick_kw) -> int:
    """Save a pick in a finished run that started `days_ago` days before TODAY."""
    run = db.start_or_resume_run(conn, datetime.combine(TODAY - timedelta(days=days_ago), time(2, 0)))
    pick_id = db.save_pick(conn, run.id, make_pick(**pick_kw))
    db.finish_run(conn, run.id, "done")
    return pick_id


def make_ctx(conn, *, cj=None, stores=None, youtube_key=YT_KEY, youtube_left=24):
    run = db.start_or_resume_run(conn, datetime.combine(TODAY, time(2, 0)))
    return Ctx(
        settings=Settings(), conn=conn, run_id=run.id, llm=None, http=HTTP,
        cj=cj if cj is not None else FakeCJ(), ml=None, today=TODAY, fx=5.41,
        youtube_key=youtube_key,
        stores=stores if stores is not None else {"us": [], "br": []},
        youtube_left=youtube_left,
    )


@pytest.fixture
def youtube(monkeypatch):
    fake = FakeYouTube()
    monkeypatch.setattr(track_mod, "quarter_counts", fake)
    return fake


@pytest.fixture
def shopify(monkeypatch):
    fake = FakeShopify({})
    monkeypatch.setattr(track_mod, "fetch_catalog", fake)
    return fake


# --- plan cases ---

async def test_pick_saved_27_days_ago_is_tracked_at_4_weeks(conn, youtube, shopify):
    pick_id = save_aged(conn, 27, keywords=["posture corrector", "back brace"])
    shopify.catalogs = {
        "https://a.example": [item("a", "Adjustable POSTURE corrector"), item("a", "Posture Corrector XL")],
        "https://b.example": [item("b", "Desk lamp")],
    }
    cj = FakeCJ(stock={"CN": 900, "US": 100})
    ctx = make_ctx(conn, cj=cj, stores={"us": ["https://a.example", "https://b.example"], "br": []})

    rows = await track(ctx)

    assert len(rows) == 1
    row = rows[0]
    assert (row.pick_name, row.country, row.age_weeks) == ("Posture Corrector", "US", 4)
    assert row.then == THEN
    assert row.now.youtube_quarters == [12, 8, 5, 3]
    assert row.now.store_count == 1  # one store sells it, however many listings it has
    assert row.now.providers == {"youtube", "shopify"}
    assert row.now.ml_sold is None and row.now.first_seen is None  # not re-collected
    assert row.stock_now == 1000
    assert youtube.calls == [(HTTP, YT_KEY, "Posture Corrector", TODAY)]
    assert cj.calls == ["V1"]
    assert ctx.youtube_left == 23
    assert db.load_snapshot(conn, pick_id, 4) == row.now
    assert ctx.errors == []


async def test_pick_saved_33_days_ago_is_not_tracked(conn, youtube, shopify):
    save_aged(conn, 33)
    cj = FakeCJ()
    ctx = make_ctx(conn, cj=cj, stores={"us": ["https://a.example"], "br": []})

    assert await track(ctx) == []
    assert youtube.calls == [] and shopify.calls == [] and cj.calls == []
    assert ctx.youtube_left == 24


async def test_cj_failure_gives_unknown_stock_and_row_is_still_returned(conn, youtube, shopify):
    pick_id = save_aged(conn, 28)
    ctx = make_ctx(conn, cj=FakeCJ(fail=True))

    rows = await track(ctx)

    assert len(rows) == 1
    assert rows[0].stock_now is None
    assert rows[0].now.youtube_quarters == [12, 8, 5, 3]
    assert len(ctx.errors) == 1 and "CJ stock" in ctx.errors[0] and "Posture Corrector" in ctx.errors[0]
    assert db.load_snapshot(conn, pick_id, 4) == rows[0].now


# --- ages, caps, sources ---

async def test_picks_at_8_and_12_weeks(conn, youtube, shopify):
    save_aged(conn, 84, name="Foam Roller")
    save_aged(conn, 54, name="Yoga Strap", country="BR")
    save_aged(conn, 40, name="Not Due")

    rows = await track(make_ctx(conn))

    assert [(r.pick_name, r.country, r.age_weeks) for r in rows] == [
        ("Yoga Strap", "BR", 8), ("Foam Roller", "US", 12),
    ]


async def test_each_store_catalog_is_fetched_once_and_only_for_countries_tracked(conn, youtube, shopify):
    save_aged(conn, 28, name="Posture Corrector")
    save_aged(conn, 27, name="Neck Stretcher")
    shopify.catalogs = {
        "https://a.example": [item("a", "posture corrector"), item("a", "Neck stretcher pro")],
        "https://b.example": [item("b", "Cervical NECK STRETCHER")],
        "https://br.example": [item("br", "Corretor postural")],
    }
    stores = {"us": ["https://a.example", "https://b.example", "https://a.example"],
              "br": ["https://br.example"]}

    rows = await track(make_ctx(conn, stores=stores))

    assert sorted(shopify.calls) == ["https://a.example", "https://b.example"]
    assert {r.pick_name: r.now.store_count for r in rows} == {"Posture Corrector": 1, "Neck Stretcher": 2}


async def test_failed_store_is_noted_once_and_others_still_count(conn, youtube, shopify):
    save_aged(conn, 28, name="Posture Corrector")
    save_aged(conn, 29, name="Neck Stretcher")
    shopify.catalogs = {
        "https://down.example": SourceError("shopify: 404 from down.example/products.json", status=404),
        "https://b.example": [item("b", "Posture corrector"), item("b", "neck stretcher")],
    }
    ctx = make_ctx(conn, stores={"us": ["https://down.example", "https://b.example"], "br": []})

    rows = await track(ctx)

    assert shopify.calls.count("https://down.example") == 1
    assert [r.now.store_count for r in rows] == [1, 1]
    assert all("shopify" in r.now.providers for r in rows)
    assert len(ctx.errors) == 1 and "https://down.example" in ctx.errors[0]


async def test_no_stores_reachable_leaves_shopify_out_of_providers(conn, youtube, shopify):
    save_aged(conn, 28)
    shopify.catalogs = {"https://down.example": SourceError("shopify: down", status=503)}

    rows = await track(make_ctx(conn, stores={"us": ["https://down.example"], "br": []}))

    assert rows[0].now.store_count is None  # not looked up, so never shown as 0 stores
    assert rows[0].now.providers == {"youtube"}


async def test_youtube_cap_is_shared_and_stops_lookups(conn, youtube, shopify):
    save_aged(conn, 28, name="Posture Corrector")
    save_aged(conn, 28, name="Neck Stretcher")
    ctx = make_ctx(conn, youtube_left=1)

    rows = await track(ctx)

    assert [r.now.youtube_quarters for r in rows] == [[12, 8, 5, 3], None]
    assert rows[1].now.providers == set()
    assert len(youtube.calls) == 1
    assert ctx.youtube_left == 0


async def test_no_youtube_key_skips_youtube(conn, youtube, shopify):
    save_aged(conn, 28)
    ctx = make_ctx(conn, youtube_key=None)

    rows = await track(ctx)

    assert rows[0].now.youtube_quarters is None
    assert youtube.calls == []
    assert ctx.youtube_left == 24


async def test_youtube_failure_is_noted_and_counts_against_cap(conn, youtube, shopify):
    save_aged(conn, 28)
    youtube.fail = True
    ctx = make_ctx(conn)

    rows = await track(ctx)

    assert rows[0].now.youtube_quarters is None
    assert "youtube" not in rows[0].now.providers
    assert ctx.youtube_left == 23  # the quota may already be spent
    assert len(ctx.errors) == 1 and "YouTube" in ctx.errors[0]


async def test_empty_keywords_search_youtube_by_name(conn, youtube, shopify):
    save_aged(conn, 28, keywords=[])

    await track(make_ctx(conn))

    assert youtube.calls[0][2] == "Posture Corrector"


async def test_empty_cj_stock_reply_is_unknown(conn, youtube, shopify):
    save_aged(conn, 28)

    rows = await track(make_ctx(conn, cj=FakeCJ(stock={})))

    assert rows[0].stock_now is None


async def test_nothing_observed_saves_no_snapshot_so_a_rerun_retries(conn, youtube, shopify):
    pick_id = save_aged(conn, 28)
    youtube.fail = True
    ctx = make_ctx(conn, stores={"us": [], "br": []})

    rows = await track(ctx)

    assert rows[0].now.providers == set() and rows[0].now.youtube_quarters is None
    assert db.load_snapshot(conn, pick_id, 4) is None

    youtube.fail = False
    rows = await track(ctx)

    assert rows[0].now.youtube_quarters == [12, 8, 5, 3]
    assert db.load_snapshot(conn, pick_id, 4) == rows[0].now


async def test_existing_snapshot_is_reused_without_lookups(conn, youtube, shopify):
    pick_id = save_aged(conn, 28)
    stored = Signals(youtube_quarters=[20, 9, 5, 3], store_count=4, providers={"youtube", "shopify"})
    db.save_snapshot(conn, pick_id, 4, stored)
    cj = FakeCJ()
    ctx = make_ctx(conn, cj=cj, stores={"us": ["https://a.example"], "br": []})

    rows = await track(ctx)

    assert len(rows) == 1
    assert rows[0].now == stored and rows[0].then == THEN and rows[0].age_weeks == 4
    assert rows[0].stock_now is None  # snapshots hold signals only
    assert youtube.calls == [] and shopify.calls == [] and cj.calls == []
    assert ctx.youtube_left == 24


# --- review findings: repeated lookups, BR titles, unknown store count, shared helpers ---

async def test_same_product_tracked_twice_is_looked_up_once(conn, youtube, shopify):
    save_aged(conn, 28, country="US")
    save_aged(conn, 28, country="BR")  # same candidate, picked for both countries
    save_aged(conn, 56, name="Foam Roller", vid="V9")
    cj = FakeCJ(stock={"CN": 900, "US": 100})
    ctx = make_ctx(conn, cj=cj, youtube_left=2)

    rows = await track(ctx)

    assert [(r.pick_name, r.country) for r in rows] == [
        ("Posture Corrector", "US"), ("Posture Corrector", "BR"), ("Foam Roller", "US"),
    ]
    assert [c[2] for c in youtube.calls] == ["Posture Corrector", "Foam Roller"]
    assert all(r.now.youtube_quarters == [12, 8, 5, 3] for r in rows)
    assert ctx.youtube_left == 0  # one slot per distinct query
    assert cj.calls == ["V1", "V9"]
    assert [r.stock_now for r in rows] == [1000, 1000, 1000]


async def test_failed_lookup_is_not_repeated_for_the_same_query_or_variant(conn, youtube, shopify):
    save_aged(conn, 28, country="US")
    save_aged(conn, 28, country="BR")
    youtube.fail = True
    cj = FakeCJ(fail=True)
    ctx = make_ctx(conn, cj=cj)

    rows = await track(ctx)

    assert [r.now.youtube_quarters for r in rows] == [None, None]
    assert [r.stock_now for r in rows] == [None, None]
    assert len(youtube.calls) == 1 and cj.calls == ["V1"]
    assert ctx.youtube_left == 23
    assert len(ctx.errors) == 2  # one YouTube and one CJ note, not one per pick


async def test_br_pick_matches_portuguese_store_titles_by_keyword(conn, youtube, shopify):
    save_aged(conn, 28, country="BR", keywords=["posture corrector", "corretor postural"])
    shopify.catalogs = {
        "https://br1.example": [item("br1", "Corretor Postural Ajustável", 89.9)],
        "https://br2.example": [item("br2", "Corretores posturais")],  # Portuguese plural: no match
        "https://br3.example": [item("br3", "Tapete de yoga")],
    }
    stores = {"us": [], "br": ["https://br1.example", "https://br2.example", "https://br3.example"]}

    rows = await track(make_ctx(conn, stores=stores))

    assert rows[0].now.store_count == 1
    assert "shopify" in rows[0].now.providers


async def test_store_match_uses_whole_words_from_name_and_keywords(conn, youtube, shopify):
    save_aged(conn, 28, keywords=["back brace"])
    shopify.catalogs = {
        "https://a.example": [item("a", "Posture Correctors for men")],  # name, English plural
        "https://b.example": [item("b", "Lumbar back brace")],  # keyword only
        "https://c.example": [item("c", "Back bracelet charm")],  # 'brace' inside a word
        "https://d.example": [item("d", "Postured corrector-free chair")],
    }
    stores = {"us": list(shopify.catalogs), "br": []}

    rows = await track(make_ctx(conn, stores=stores))

    assert rows[0].now.store_count == 2


async def test_no_store_configured_gives_unknown_store_count(conn, youtube, shopify):
    save_aged(conn, 28)

    rows = await track(make_ctx(conn, stores={"us": [], "br": []}))

    assert rows[0].now.store_count is None
    assert "shopify" not in rows[0].now.providers


async def test_report_shows_unread_store_count_as_unknown(conn, youtube, shopify):
    save_aged(conn, 28)

    rows = await track(make_ctx(conn, stores={"us": [], "br": []}))
    history = build_view([], {}, rows, TODAY, Settings())["history"]

    assert history[0]["stores"] == "2 → unknown"


def test_youtube_query_is_the_candidate_name():
    pick = make_pick(name="  Posture   Corrector ", keywords=["back brace", "shoulder support"])
    assert track_mod.youtube_query(pick.candidate) == "Posture Corrector"
    blank = make_pick(name="Posture Corrector", keywords=["", " back  brace "]).candidate
    blank = blank.model_copy(update={"name": "  "})
    assert track_mod.youtube_query(blank) == "back brace"


def test_stores_selling_counts_stores_not_listings():
    candidate = make_pick(keywords=["corretor postural"]).candidate
    catalogs = [
        [item("a", "Posture corrector"), item("a", "Posture Corrector XL")],
        [item("b", "Corretor postural"), item("b", "Desk lamp")],
        [item("c", "Desk lamp")],
        [],
    ]
    assert track_mod.stores_selling(candidate, catalogs) == 2
    assert track_mod.stores_selling(candidate, []) == 0


async def test_track_uses_the_shared_query(conn, youtube, shopify):
    keywords = ["back brace", "shoulder support"]
    save_aged(conn, 28, keywords=keywords)

    await track(make_ctx(conn))

    assert youtube.calls[0][2] == track_mod.youtube_query(make_pick(keywords=keywords).candidate)
