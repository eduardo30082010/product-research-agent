"""Collect stage: CJ, Mercado Livre trends, competitor stores and one web research call."""

from __future__ import annotations

import json
import re
import tomllib
from datetime import date, datetime, timedelta, timezone

import pytest

import pra.stages.collect as collect_mod
from fakes import FakeRaw, UsageLimitSignal
from pra.config import Settings
from pra.filters import COMMODITY_RULE
from pra.http import SourceError
from pra.llm import ClaudeLLM, UsageLimitError
from pra.models import StoreItem
from pra.stages import Ctx
from pra.stages.collect import collect

TODAY = date(2026, 11, 29)
PROVIDERS = {"cj", "mercadolivre", "shopify", "web"}
SETTINGS = Settings(
    cj_categories={"home": {"Storage": "storage"}, "fitness": {"Yoga": "yoga"}, "electronics_accessory": {}},
    mercadolivre_categories={"fitness": "MLB1276"},
)


# --- fakes -----------------------------------------------------------------------


class RecordingRaw(FakeRaw):
    """FakeRaw that also records max_turns."""

    def __init__(self, replies):
        super().__init__(replies)
        self.max_turns: list[int] = []

    async def __call__(self, prompt, *, model, tools, max_turns):
        self.max_turns.append(max_turns)
        return await super().__call__(prompt, model=model, tools=tools, max_turns=max_turns)


class FakeCJ:
    """`by_category` maps a CJ category id to the (title, link) pairs `newest` gives. Other
    categories have one product without a title, which gives no lead."""

    def __init__(self, by_category=None, error=None, notes=()):
        self.by_category = by_category or {}
        self.error = error
        self.notes = list(notes)
        self.calls: list[tuple[str, tuple[float, float]]] = []
        self.errors: list[str] = []

    async def newest(self, category_id, cost, max_kg, size=30):
        assert max_kg == 2.0  # thresholds.max_weight_kg
        self.calls.append((category_id, cost))
        self.errors.extend(self.notes)
        if self.error:
            raise self.error
        return list(self.by_category.get(category_id, [offer("untitled", "")]))


class FakeML:
    def __init__(self, trends=None, error=None):
        self.trend_map = trends or {}
        self.error = error
        self.calls: list[str] = []

    async def trends(self, category_id):
        self.calls.append(category_id)
        if self.error:
            raise self.error
        return list(self.trend_map.get(category_id, []))


class FakeShopify:
    def __init__(self, catalogs=None, failing=()):
        self.catalogs = catalogs or {}
        self.failing = set(failing)
        self.calls: list[str] = []

    async def __call__(self, client, store_url, max_pages=4):
        self.calls.append(store_url)
        if store_url in self.failing:
            raise SourceError(f"{store_url.removeprefix('https://')}/products.json: HTTP 404", status=404)
        return list(self.catalogs.get(store_url, []))


def offer(pid, title):
    return title, f"https://cjdropshipping.com/product/item-p-{pid}.html"


def item(store, title, days_old, price=29.9):
    slug = title.lower().replace(" ", "-")
    return StoreItem(
        store=store, title=title, price=price,
        created_at=datetime(2026, 11, 29, 12, tzinfo=timezone.utc) - timedelta(days=days_old),
        url=f"{store}/products/{slug}",
    )


def web_reply(us=(), br=(), us_stores=(), br_stores=()):
    return json.dumps({
        "us": {"products": list(us), "stores": list(us_stores)},
        "br": {"products": list(br), "stores": list(br_stores)},
    })


def make_ctx(*, replies=(), cj=None, ml=None, stores=None, searches_left=40, settings=SETTINGS):
    return Ctx(
        settings=settings, conn=None, run_id=1, llm=ClaudeLLM(raw=RecordingRaw(replies)),
        http=object(), cj=cj or FakeCJ(), ml=ml or FakeML(), today=TODAY, fx=5.4,
        stores=stores or {"us": [], "br": []}, searches_left=searches_left,
    )


@pytest.fixture
def shopify(monkeypatch):
    fake = FakeShopify()
    monkeypatch.setattr(collect_mod, "fetch_catalog", fake)
    return fake


# --- tests -----------------------------------------------------------------------


async def test_collect_continues_when_source_fails(tmp_path, shopify):
    shopify.catalogs = {"https://shop-us.com": [
        item("https://shop-us.com", "Magnetic spice rack", 10, price=34.0),
        item("https://shop-us.com", "Old doormat", 200),
    ]}
    cj = FakeCJ({"storage": [offer("p1", "Stackable storage bin")], "yoga": [offer("p2", "Cork yoga block")]})
    ml = FakeML(error=SourceError("api.mercadolibre.com/trends/MLB/MLB1276: HTTP 403", status=403))
    ctx = make_ctx(cj=cj, ml=ml, stores={"us": ["https://shop-us.com"], "br": []}, searches_left=0)
    path = tmp_path / "competitor_stores.toml"

    leads = await collect(ctx, stores_path=path)

    assert {l.title for l in leads} == {"Stackable storage bin", "Cork yoga block", "Magnetic spice rack"}
    assert {l.source.provider for l in leads} == {"cj", "shopify"}
    store_lead = next(l for l in leads if l.source.provider == "shopify")
    assert store_lead.country == "US" and store_lead.price == 34.0
    assert all(l.country is None for l in leads if l.source.provider == "cj")
    assert cj.calls == [("storage", (6, 30)), ("yoga", (6, 30))]
    assert {l.source.note for l in leads if l.source.provider == "cj"} == {
        "CJ new arrival in Storage (home)", "CJ new arrival in Yoga (fitness)"}
    assert ml.calls == ["MLB1276"]
    assert len(ctx.errors) == 1 and "mercadolivre" in ctx.errors[0]
    assert ctx.llm.raw.calls == 0  # no search budget, no web call
    assert not path.exists()


async def test_collect_spends_search_budget(tmp_path, shopify):
    reply = web_reply(
        us=[{"name": "Under-sink organizer", "url": "https://www.amazon.com/movers/home", "category": "home"}],
        br=[{"name": "Garrafa térmica", "url": "https://www.mercadolivre.com.br/mais-vendidos", "category": "home"}],
    )
    ctx = make_ctx(replies=[(reply, 6)])

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert ctx.searches_left == 34
    raw = ctx.llm.raw
    assert raw.models == [SETTINGS.models.research]
    assert raw.tools == [["WebSearch"]]
    assert raw.max_turns == [8]
    assert "40" in raw.prompts[0]  # remaining search budget is stated
    web = {(l.title, l.country, l.source.url) for l in leads if l.source.provider == "web"}
    assert web == {
        ("Under-sink organizer", "US", "https://www.amazon.com/movers/home"),
        ("Garrafa térmica", "BR", "https://www.mercadolivre.com.br/mais-vendidos"),
    }


@pytest.mark.parametrize("searches_left", [40, 3])
async def test_web_search_allowance_fits_turn_cap_and_retry(tmp_path, shopify, searches_left):
    # Each sequential search takes a turn and the JSON answer needs one more, so the
    # allowance named in the prompt must leave room for the answer within max_turns.
    # The allowance stays at half the stage's share (kept from when a retry re-ran the
    # whole call), which is conservative now that the retry has no tools.
    ctx = make_ctx(replies=[("no json", 0), web_reply()], searches_left=searches_left)

    await collect(ctx, stores_path=tmp_path / "stores.toml")

    raw = ctx.llm.raw
    # A bad first reply is repaired by a call with no tools and one turn (llm.ask_json),
    # so only tool-using calls spend searches and must name the allowance.
    repairs = [i for i, tools in enumerate(raw.tools) if not tools]
    assert repairs == [1] and raw.max_turns[1] == 1
    for i, (prompt, turns) in enumerate(zip(raw.prompts, raw.max_turns, strict=True)):
        if i in repairs:
            continue
        named = re.findall(r"Use at most (\d+)", prompt)
        assert named, "the prompt must name this call's search allowance"
        allowance = int(named[0])
        assert 1 <= allowance <= turns - 2
        assert 2 * allowance <= min(searches_left, collect_mod.WEB_SEARCH_SHARE)
        assert f"{searches_left} web searches left" in prompt  # the run total is still stated


async def test_search_budget_never_goes_below_zero(tmp_path, shopify):
    ctx = make_ctx(replies=[(web_reply(), 6)], searches_left=3)
    await collect(ctx, stores_path=tmp_path / "stores.toml")
    assert ctx.searches_left == 0


async def test_web_reply_is_capped_and_needs_http_urls(tmp_path, shopify):
    products = [{"name": f"Rising thing {i}", "url": f"https://example.com/{i}"} for i in range(35)]
    products[0]["url"] = "javascript:alert(1)"
    products[1]["url"] = None
    stores = [f"https://store{i}.com" for i in range(12)]
    ctx = make_ctx(replies=[web_reply(us=products, us_stores=stores)])

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    web = [l for l in leads if l.source.provider == "web"]
    assert len(web) == 28  # first 30 kept, 2 of them have no usable URL
    assert all(l.source.url.startswith("https://") for l in web)
    assert shopify.calls == stores[:10]


async def test_discovered_stores_fetched_and_saved(tmp_path, shopify):
    path = tmp_path / "competitor_stores.toml"
    path.write_text(
        "# Owner notes: keep this comment\n"
        'us = ["https://known-us.com"]\n'
        "br = []\n"
        "discovered = [\n"
        '  "https://old-find.com", # keep me\n'
        "]\n",
        encoding="utf-8",
    )
    shopify.catalogs = {
        "https://known-us.com": [item("https://known-us.com", "Door hook rack", 5)],
        "https://new-us.com": [item("https://new-us.com", "Wall shelf", 5)],
        "https://new-br.com.br": [item("https://new-br.com.br", "Organizador de gaveta", 5, price=89.9)],
        "https://old-find.com": [item("https://old-find.com", "Faixa elastica", 5, price=59.9)],
    }
    shopify.failing = {"https://notshopify.com"}
    reply = web_reply(
        us_stores=["https://known-us.com/collections/all", "https://new-us.com/products/x",
                   "http://NEW-US.com", "https://notshopify.com"],
        br_stores=["new-br.com.br", "https://old-find.com", "http://127.0.0.1", "http://localhost:8080"],
    )
    ctx = make_ctx(replies=[reply, reply], stores={"us": ["https://known-us.com"], "br": []})

    leads = await collect(ctx, stores_path=path)

    assert sorted(shopify.calls) == sorted([
        "https://known-us.com", "https://new-us.com", "https://notshopify.com",
        "https://new-br.com.br", "https://old-find.com",
    ])
    by_title = {l.title: l for l in leads if l.source.provider == "shopify"}
    assert by_title["Wall shelf"].country == "US"
    assert by_title["Organizador de gaveta"].country == "BR"
    assert by_title["Faixa elastica"].country == "BR"
    assert len(ctx.errors) == 1 and "notshopify.com" in ctx.errors[0]
    text = path.read_text(encoding="utf-8")
    assert "# Owner notes: keep this comment" in text and "# keep me" in text
    data = tomllib.loads(text)
    assert data["us"] == ["https://known-us.com"]
    assert data["discovered"] == ["https://old-find.com", "https://new-us.com", "https://new-br.com.br"]

    await collect(ctx, stores_path=path)  # the same stores found again are not added twice
    assert tomllib.loads(path.read_text(encoding="utf-8"))["discovered"] == data["discovered"]


async def test_discovered_list_created_when_file_or_key_missing(tmp_path, shopify):
    shopify.catalogs = {"https://new-us.com": []}
    reply = web_reply(us_stores=["https://new-us.com"])

    missing = tmp_path / "missing.toml"
    await collect(make_ctx(replies=[reply]), stores_path=missing)
    assert tomllib.loads(missing.read_text(encoding="utf-8")) == {"discovered": ["https://new-us.com"]}

    no_key = tmp_path / "no_key.toml"
    no_key.write_text('us = ["https://a.com"]\n\n[notes]\nowner = "me"\n', encoding="utf-8")
    await collect(make_ctx(replies=[reply]), stores_path=no_key)
    assert tomllib.loads(no_key.read_text(encoding="utf-8")) == {
        "us": ["https://a.com"], "notes": {"owner": "me"}, "discovered": ["https://new-us.com"],
    }


async def test_broken_stores_file_is_left_alone(tmp_path, shopify):
    shopify.catalogs = {"https://new-us.com": []}
    path = tmp_path / "stores.toml"
    path.write_text("discovered = [ not toml", encoding="utf-8")
    ctx = make_ctx(replies=[web_reply(us_stores=["https://new-us.com"])])

    await collect(ctx, stores_path=path)

    assert path.read_text(encoding="utf-8") == "discovered = [ not toml"
    assert len(ctx.errors) == 1 and "stores.toml" in ctx.errors[0]


async def test_every_lead_carries_evidence(tmp_path, shopify):
    shopify.catalogs = {"https://loja-br.com.br": [item("https://loja-br.com.br", "Tapete de yoga", 30, price=99.0)]}
    cj = FakeCJ({"storage": [offer("p1", "Stackable storage bin")]})
    ml = FakeML({"MLB1276": ["kit elastico treino"]})
    reply = web_reply(us=[{"name": "Foam roller", "url": "https://www.tiktok.com/discover/foam-roller"}])
    ctx = make_ctx(replies=[reply], cj=cj, ml=ml, stores={"us": [], "br": ["https://loja-br.com.br"]})

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert {l.source.provider for l in leads} == PROVIDERS
    for l in leads:
        assert l.source.retrieved == TODAY
        assert l.source.provider in PROVIDERS
        assert l.source.url.startswith("https://")
    trend = next(l for l in leads if l.source.provider == "mercadolivre")
    assert trend.title == "kit elastico treino" and trend.country == "BR"
    assert "mercadolivre.com.br" in trend.source.url


async def test_errors_are_redacted_and_cj_notes_drained(tmp_path, shopify):
    cj = FakeCJ({"storage": [offer("p1", "Stackable storage bin")]},
                notes=["CJ product p9 skipped: CJ: x/product/query: token=SECRET456"])
    ml = FakeML(error=SourceError("trends failed access_token=SECRET123", status=401))
    ctx = make_ctx(cj=cj, ml=ml, searches_left=0)

    await collect(ctx, stores_path=tmp_path / "stores.toml")

    joined = "\n".join(ctx.errors)
    assert "SECRET123" not in joined and "SECRET456" not in joined
    assert "p9" in joined
    assert cj.errors == []  # drained, so a later reader does not report them twice


async def test_failing_cj_is_skipped_for_rest_of_run(tmp_path, shopify):
    cj = FakeCJ(error=SourceError("CJ: developers.cjdropshipping.com/api2.0/v1/product/listV2: HTTP 503 after 4 attempts"))
    ml = FakeML({"MLB1276": ["corda de pular"]})
    ctx = make_ctx(cj=cj, ml=ml, searches_left=0)

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert cj.calls == [("storage", (6, 30))]
    assert [l.title for l in leads] == ["corda de pular"]
    assert len(ctx.errors) == 1 and "cj" in ctx.errors[0].lower()


async def test_invalid_web_reply_is_recorded(tmp_path, shopify):
    cj = FakeCJ({"storage": [offer("p1", "Stackable storage bin")]})
    ctx = make_ctx(replies=[("no json", 2), ("still none", 1)], cj=cj)

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert [l.title for l in leads] == ["Stackable storage bin"]
    assert ctx.searches_left == 37
    assert len(ctx.errors) == 1 and "web" in ctx.errors[0]


FOAM = {"name": "Foam roller", "url": "https://www.tiktok.com/discover/foam-roller", "category": "fitness"}
FLASK = {"name": "Garrafa térmica", "url": "https://www.mercadolivre.com.br/mais-vendidos", "category": "home"}


async def test_wrong_shaped_web_reply_is_repaired_then_recorded(tmp_path, shopify):
    """A reply without "us" and "br" must not read as "nothing found": one repair call, then an error line."""
    cj = FakeCJ({"storage": [offer("p1", "Stackable storage bin")]})
    ctx = make_ctx(replies=[(json.dumps({"products": [FOAM]}), 2), json.dumps({"US": {"products": [FOAM]}})], cj=cj)

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert [l.title for l in leads] == ["Stackable storage bin"]
    raw = ctx.llm.raw
    assert raw.calls == 2 and raw.tools[1] == []  # one repair call, with no tools
    assert "Field required" in raw.prompts[1]  # it names the missing keys
    assert len(ctx.errors) == 1 and "web" in ctx.errors[0]


async def test_web_reply_missing_a_country_is_repaired(tmp_path, shopify):
    partial = json.dumps({"us": {"products": [FOAM], "stores": []}})
    ctx = make_ctx(replies=[(partial, 2), web_reply(us=[FOAM], br=[FLASK])])

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    web = {(l.title, l.country) for l in leads if l.source.provider == "web"}
    assert web == {("Foam roller", "US"), ("Garrafa térmica", "BR")}
    assert ctx.llm.raw.calls == 2 and ctx.errors == []


async def test_usage_limit_propagates_before_other_sources(tmp_path, shopify):
    cj = FakeCJ({"storage": [offer("p1", "Stackable storage bin")]})
    ctx = make_ctx(replies=[UsageLimitSignal()], cj=cj)

    with pytest.raises(UsageLimitError):
        await collect(ctx, stores_path=tmp_path / "stores.toml")
    assert cj.calls == []


async def test_duplicate_leads_are_collapsed(tmp_path, shopify):
    same = offer("p1", "Stackable storage bin")
    settings = Settings(cj_categories={"home": {"Storage": "storage", "Bins": "bins"}}, mercadolivre_categories={})
    cj = FakeCJ({"storage": [same], "bins": [same]})
    ctx = make_ctx(cj=cj, searches_left=0, settings=settings)

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert len(leads) == 1


async def test_empty_cj_category_is_reported_and_the_next_one_is_read(tmp_path, shopify):
    """CJ answers a wrong category id with an empty list, not an error."""
    settings = Settings(cj_categories={"home": {"Gone": "old-id", "Storage": "storage"}}, cj_cost_usd=(8, 20))
    cj = FakeCJ({"old-id": [], "storage": [offer("p1", "Stackable storage bin")]})
    ctx = make_ctx(cj=cj, searches_left=0, settings=settings)

    leads = await collect(ctx, stores_path=tmp_path / "stores.toml")

    assert [l.title for l in leads] == ["Stackable storage bin"]
    assert cj.calls == [("old-id", (8, 20)), ("storage", (8, 20))]
    assert len(ctx.errors) == 1 and "Gone" in ctx.errors[0] and "cj_categories" in ctx.errors[0]


async def test_web_prompt_leaves_out_commodities(tmp_path, shopify):
    """The grouping call would drop such leads, so the web call must not spend searches on them."""
    ctx = make_ctx(replies=[web_reply()])
    await collect(ctx, stores_path=tmp_path / "stores.toml")
    assert COMMODITY_RULE in ctx.llm.raw.prompts[0]
