"""Pipeline: stage order, checkpoints, resume after a usage limit, exit codes, and `pra run`.

Every source and every Claude call is a fake. The fake Claude answers each reply schema from
the data block in the prompt, so the tests do not depend on the exact order of model calls.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from pra import db, pipeline, pricecheck
from pra.config import Caps, ConfigError, Settings
from pra.http import SourceError
from pra.llm import ClaudeLLM, PlanAuthError, ToolResult, UsageLimitError
from pra.models import Candidate, Evidence, Freight, MLItem, StoreItem, SupplierOffer
from pra.sources.cj import CJClient
from pra.sources.mercadolivre import MLClient
from pra.stages import Ctx
from pra.stages import collect as collect_mod
from pra.stages import track as track_mod
from pra.stages.research import Researched

NOW = datetime(2026, 11, 29, 2, 0)
TODAY = NOW.date()
HTTP = object()  # stands in for the shared httpx client
YT_KEY = "yt-test-key"
US_STORE = "https://us-store.example.com"
BR_STORE = "https://br-store.example.com"
OLD = datetime(2025, 1, 10, 12, 0)  # store products this old are not collect leads

# name -> category, English keywords, Portuguese search terms, CJ product weight (None: CJ has
# no supplier), YouTube counts
WORLD = {
    "Posture Corrector": dict(category="fitness", keywords=["posture corrector", "back brace"],
                              pt=["corretor postural"], weight=0.3, youtube=[12, 6, 5, 4]),  # proven in US and BR
    "Cable Organizer": dict(category="electronics_accessory", keywords=["cable organizer", "cord holder"],
                            pt=["organizador de cabos"], weight=0.2, youtube=[8, 0, 0, 0]),  # emerging in US and BR
    "Phone Stand": dict(category="electronics_accessory", keywords=["phone stand", "phone holder"],
                        pt=["suporte de celular"], weight=3.0, youtube=[5, 5, 5, 5]),  # too heavy
    "Yoga Mat": dict(category="fitness", keywords=["yoga mat", "exercise mat"],
                     pt=["tapete de yoga"], weight=1.0, youtube=[9, 8, 7, 6]),  # the model check excludes it
    "Door Stopper": dict(category="home", keywords=["door stopper", "door wedge"],
                         pt=["trava de porta"], weight=None, youtube=[3, 3, 3, 3]),  # no CJ supplier
}
ALIASES = {"corretor postural": "Posture Corrector"}

CATALOGS = {
    US_STORE: [
        StoreItem(store=US_STORE, title="Posture Corrector Pro", price=45.0, created_at=OLD,
                  url=f"{US_STORE}/products/posture-corrector-pro"),
        StoreItem(store=US_STORE, title="Cable Organizer Box", price=45.0, created_at=OLD,
                  url=f"{US_STORE}/products/cable-organizer-box"),
        StoreItem(store=US_STORE, title="Garden Hose", price=30.0, created_at=OLD,
                  url=f"{US_STORE}/products/garden-hose"),
    ],
    BR_STORE: [  # a Brazilian store titles its products in Portuguese
        StoreItem(store=BR_STORE, title="Corretor Postural Original", price=300.0, created_at=OLD,
                  url=f"{BR_STORE}/products/corretor-postural"),
    ],
}
# A US store whose title for the posture corrector names neither the product nor a keyword.
BRACE_STORE = "https://brace-store.example.com"
BRACE = StoreItem(store=BRACE_STORE, title="Upper Back Posture Support Brace", price=42.0, created_at=OLD,
                  url=f"{BRACE_STORE}/products/upper-back-brace")

SETTINGS = Settings(cj_categories={}, mercadolivre_categories={})
ML_NOTE = "Mercado Livre not configured: Brazil trend and price signals skipped"


def slug(text: str) -> str:
    return "-".join(text.lower().split())


def block(prompt: str, tag: str):
    return json.loads(re.search(rf"<{tag}>(.*)</{tag}>", prompt, re.DOTALL).group(1))


# --- fake Claude --------------------------------------------------------------------


class FakeClaude:
    """Answers each reply schema from the prompt. Records calls by schema name.

    limits={"ResearchReply": 2} raises UsageLimitError on the 2nd research call; boom={"CriticReply":
    exc} raises exc on every critic call, boom={"ResearchReply": (2, exc)} only on the 2nd; schema
    names in `fail` give no answer the way ClaudeLLM does for a failed call (None, plus a line in
    `errors`); schema names in `forbid` must not be asked at all; products named in `excluded` fail
    the model check, and products named in `reject` are rejected by the critic. The title match
    picks listings whose title holds the product name or a keyword, plus the titles in
    also_match[name]. match="silent" answers the title match for no product, match="invalid" gives
    no valid reply. Like ClaudeLLM, `usage` adds up calls and tokens per model (100 in, 10 out and
    1,000 read from cache per call).

    `prices` maps (product, country) to the (price, url, currency) rows the price check answers. The web tools "returned" each of them, except a row with a 4th
    value: that is the page text they returned instead.
    """

    def __init__(self, *, limits=None, forbid=(), excluded=("Yoga Mat",), match="normal", also_match=None,
                 boom=None, fail=(), reject=(), prices=None):
        self.limits = dict(limits or {})
        self.forbid = set(forbid)
        self.excluded = set(excluded)
        self.reject = set(reject)
        self.match = match
        self.also_match = {name: {t.lower() for t in titles} for name, titles in (also_match or {}).items()}
        self.boom = dict(boom or {})
        self.fail = set(fail)
        self.calls: list[str] = []
        self.models: list[tuple[str, str]] = []
        self.researched: list[tuple[str, str]] = []
        self.checked: list[str] = []  # products the exclusion check answered
        self.errors: list[str] = []
        self.usage: dict[str, dict[str, int]] = {}
        self.prices = dict(prices or {})
        self.priced: list[tuple[str, str]] = []  # products research was asked competitor prices for
        self.criticised: list[tuple[str, str]] = []  # products the critic was asked about
        self.last_tool_results: list[ToolResult] = []

    async def ask_json(self, prompt, schema, *, model, tools=None, max_turns=1):
        name = schema.__name__
        self.last_tool_results = []
        self.calls.append(name)
        self.models.append((name, model))
        if name in self.forbid:
            raise AssertionError(f"{name} must not be asked on this run")
        totals = self.usage.setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                               "cache_read_input_tokens": 0})
        for key, n in (("calls", 1), ("input_tokens", 100), ("output_tokens", 10), ("cache_read_input_tokens", 1000)):
            totals[key] += n
        if self.limits.get(name) == self.calls.count(name):
            raise UsageLimitError(f"fake plan limit during {name}")
        if name in self.boom:
            boom = self.boom[name]
            if not isinstance(boom, tuple):
                raise boom
            if boom[0] == self.calls.count(name):
                raise boom[1]
        if name in self.fail:
            self.errors.append(f"{model} call failed, so it gave no answer: CLIConnectionError: fake CLI crash")
            return None, 0
        result = getattr(self, "_" + name)(prompt)
        data, used = result if isinstance(result, tuple) else (result, 0)
        if data is None:  # what ClaudeLLM returns after a failed repair retry
            return None, used
        return schema.model_validate(data), used

    def _WebReply(self, prompt):
        products = [{"name": n.lower(), "url": f"https://trends.example.com/{slug(n)}", "category": spec["category"]}
                    for n, spec in WORLD.items()]
        br = [{"name": "Corretor postural", "url": "https://trends.example.com.br/corretor", "category": "fitness"}]
        return {"us": {"products": products, "stores": []}, "br": {"products": br, "stores": []}}, 3

    def _GroupReply(self, prompt):
        groups: dict[str, list[int]] = {}
        for lead in block(prompt, "leads"):
            title = lead["title"].casefold()
            canon = ALIASES.get(title) or next((n for n in WORLD if n.casefold() == title), None)
            if canon:
                groups.setdefault(canon, []).append(lead["i"])
        return {"products": [{"name": n, "category": WORLD[n]["category"], "keywords": WORLD[n]["keywords"],
                              "lead_indexes": idx} for n, idx in groups.items()]}

    def _TermsReply(self, prompt):
        return {"products": [{"ref": p["ref"], "terms": WORLD[p["name"]]["pt"]} for p in block(prompt, "products")]}

    def _MatchReply(self, prompt):
        if self.match == "invalid":
            return None
        if self.match == "silent":
            return {"products": []}
        rows = []
        for product in block(prompt, "products"):
            wants = [product["name"].lower(), *(k.lower() for k in product["keywords"])]
            extra = self.also_match.get(product["name"], set())
            rows.append({"ref": product["ref"],
                         "matches": [x["i"] for x in product["listings"]
                                     if any(w in x["title"].lower() for w in wants) or x["title"].lower() in extra]})
        return {"products": rows}

    def _ExclusionCheck(self, prompt):
        name = block(prompt, "product")["name"]
        self.checked.append(name)
        if name in self.excluded:
            return {"excluded": True, "unsure": False, "reason": "looks like a branded design"}
        return {"excluded": False, "unsure": False, "reason": "home or fitness product, no battery"}

    def _ResearchReply(self, prompt):
        facts = block(prompt, "product")
        self.researched.append((facts["name"], facts["country"]))
        return {
            "demand_summary": "Steady review videos.",
            "competition_summary": "A few stores sell it.",
            "top_complaints": ["strap wears out"],
            "supplier_notes": "Listing has buyer photos.",
            "supplier_has_reviews": True,
            "risk_flags": [],
            "sources": [{"url": f"https://reviews.example.com/{slug(facts['name'])}", "note": "reviews"}],
        }, 2

    def _PriceReply(self, prompt):
        facts = block(prompt, "product")
        product = (facts["name"], facts["country"])
        self.priced.append(product)
        rows = self.prices.get(product, [])
        # Each row is (price, url, currency) or (price, url, currency, the page's whole text).
        for row in rows:
            SHOP_PAGES[row[1]] = row[3] if len(row) > 3 else shop_page(f"{product[0]} listing", row[0], row[2])
        links = json.dumps([{"title": f"{product[0]} listing", "url": row[1]} for row in rows])
        self.last_tool_results = [ToolResult(text=f"Web search results. Links: {links}")]
        return {"pages": [{"url": row[1], "title": f"{product[0]} listing"} for row in rows]}, 1

    def _CriticReply(self, prompt):
        self.criticised = [(r["name"], r["country"]) for r in block(prompt, "products")]
        return {"verdicts": [{"candidate_id": r["candidate_id"], "country": r["country"],
                              "case_against": "Crowded.", "keep": r["name"] not in self.reject,
                              "reason": ("Too many look-alike listings." if r["name"] in self.reject
                                         else "Survives the case.")}
                             for r in block(prompt, "products")]}

    def _ProseReply(self, prompt):
        products = json.loads(prompt.split("Products (JSON):\n", 1)[1])
        return {"items": [{"ref": p["ref"], "why": "Steady demand and simple to ship.",
                           "risks": ["Crowded ad auctions"]} for p in products]}


# --- fake sources -------------------------------------------------------------------


def make_offer(name: str, weight: float | None) -> SupplierOffer:
    return SupplierOffer(
        cj_pid="P-" + slug(name), cj_vid="V-" + slug(name), title=f"{name} adjustable",
        cost_usd=8.0, weight_kg=weight, stock_by_country={"CN": 1500},
        image_url=f"https://img.example.com/{slug(name)}.jpg",
        url=f"https://cjdropshipping.com/product/{slug(name)}-p-{slug(name)}.html",
    )


def own_link(pid: str) -> str:
    return f"https://cjdropshipping.com/product/lead-p-{pid}.html"


def own_offer(pid: str, **update) -> SupplierOffer:
    """The CJ product of a lead: its title need not share a word with the candidate's name."""
    return make_offer("Upper Back Brace", 0.3).model_copy(
        update={"cj_pid": pid, "cj_vid": f"V-{pid}", "url": own_link(pid), **update})


DECOY = SupplierOffer(cj_pid="P-decoy", cj_vid="V-decoy", title="Garden Gnome Statue", cost_usd=3.0,
                      weight_kg=0.5, stock_by_country={"CN": 5000}, image_url=None,
                      url="https://cjdropshipping.com/product/garden-gnome-p-decoy.html")


class FakeCJ:
    def __init__(self, *, forbid=False, no_offers=False, search_error=None, freight_error=None, freight_boom=None,
                 decoy_only=(), name_misses=(), down=False, fail_for=(), stockless_offers=False, own=None):
        self.forbid = forbid
        # CJ category products by pid: (title, offer), where the offer can be None (gone) or an exception.
        self.own = dict(own or {})
        self.product_calls: list[tuple[str, float]] = []
        self.search_floors: set[float] = set()
        # Live CJ: product/query variants carry "inventories": null, so offers come back with no
        # stock; only product/stock/queryByVid knows it.
        self.stockless_offers = stockless_offers
        self.stock_calls: list[str] = []
        self.no_offers = no_offers
        self.decoy_only = set(decoy_only)  # products whose CJ search finds only an unrelated product
        self.name_misses = {n.lower() for n in name_misses}  # products a search for the bare name does not find
        self.down = down  # every search raises SourceError
        self.fail_for = {k.lower() for k in fail_for}  # search texts that raise SourceError
        self.search_error = search_error  # text in a search keyword that raises SourceError (case ignored)
        self.freight_error = freight_error  # (vid, country) that raises SourceError
        self.freight_boom = freight_boom  # exception raised by every freight call
        self.errors: list[str] = []
        self.search_calls: list[str] = []
        self.freight_calls: list[tuple[str, str]] = []

    async def newest(self, category_id, cost, max_kg, size=30):
        return [(title, own_link(pid)) for pid, (title, _) in self.own.items()]

    async def product(self, pid, min_cost=0):
        self.product_calls.append((pid, min_cost))
        if self.forbid:
            raise AssertionError("CJ products must not be read on this run")
        offer = self.own[pid][1]
        if isinstance(offer, Exception):
            raise offer
        return offer

    async def search(self, keyword, page=1, size=20, min_cost=0):
        self.search_calls.append(keyword)
        self.search_floors.add(min_cost)
        if self.forbid:
            raise AssertionError("CJ search must not run on this run")
        if (self.down or keyword.lower() in self.fail_for
                or (self.search_error and self.search_error.lower() in keyword.lower())):
            raise SourceError("CJ product/listV2: HTTP 503 after 4 attempts", status=503, source="cj")
        if self.no_offers or keyword.lower() in self.name_misses:
            return []
        for name, spec in WORLD.items():
            if name.lower() in keyword.lower() and spec["weight"] is not None:
                if name in self.decoy_only:
                    return [DECOY]
                offers = [DECOY, make_offer(name, spec["weight"])]  # best title match is second
                if self.stockless_offers:
                    offers = [o.model_copy(update={"stock_by_country": {}}) for o in offers]
                return offers
        return []

    async def freight(self, vid, country, *, stock=None):
        self.freight_calls.append((vid, country))
        if self.forbid:
            raise AssertionError("CJ freight must not run on this run")
        if self.freight_boom is not None:
            raise self.freight_boom
        if (vid, country) == self.freight_error:
            raise SourceError("CJ freight: HTTP 503 from developers.cjdropshipping.com", status=503)
        return Freight(country=country, cost_usd=6.0, days_max=9, ships_from="CN")

    async def stock(self, vid):
        self.stock_calls.append(vid)
        return {"CN": 1500}


class FakeML:
    def __init__(self, *, forbid=False, fail_for=()):
        self.forbid = forbid
        self.fail_for = set(fail_for)
        self.errors: list[str] = []
        self.search_calls: list[str] = []

    async def trends(self, category_id):
        return []

    async def search(self, query, limit=20):
        self.search_calls.append(query)
        if self.forbid:
            raise AssertionError("Mercado Livre search must not run on this run")
        if query in self.fail_for:
            raise SourceError("Mercado Livre search: HTTP 503 meli outage", status=503, source="mercadolivre")
        return [
            MLItem(title=f"{query} premium", price_brl=350.0, sold=120,
                   url=f"https://produto.mercadolivre.com.br/MLB-{slug(query)}"),
            MLItem(title="Capa de chuva", price_brl=20.0, sold=5,
                   url="https://produto.mercadolivre.com.br/MLB-capa"),
        ]


class FakeShopify:
    """A catalog value that is an exception is raised."""

    def __init__(self, catalogs=None, *, forbid=False):
        self.catalogs = CATALOGS if catalogs is None else catalogs
        self.forbid = forbid
        self.calls: list[str] = []

    async def __call__(self, client, store_url, max_pages=4):
        self.calls.append(store_url)
        if self.forbid:
            raise AssertionError("store catalogs must not be read on this run")
        result = self.catalogs.get(store_url, [])
        if isinstance(result, Exception):
            raise result
        return list(result)


class FakeYouTube:
    def __init__(self, *, forbid=False, fail_status=None):
        self.forbid = forbid
        self.fail_status = fail_status
        self.calls: list[str] = []

    async def __call__(self, client, api_key, query, today):
        self.calls.append(query)
        if self.forbid:
            raise AssertionError("YouTube must not be asked on this run")
        if self.fail_status is not None:
            raise SourceError(f"YouTube search: HTTP {self.fail_status}, daily quota exceeded or API key "
                              "not allowed", status=self.fail_status, source="youtube")
        spec = WORLD.get(query)
        return list(spec["youtube"]) if spec else [1, 1, 0, 0]


@pytest.fixture(autouse=True)
def _no_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


SHOP_PAGES: dict[str, str] = {}  # the shop pages the price check opens, by address


def shop_page(name: str, price: float, currency: str) -> str:
    node = {"@type": "Product", "name": name, "offers": {"@type": "Offer", "price": price, "priceCurrency": currency}}
    return f'<script type="application/ld+json">{json.dumps(node)}</script>'


async def fake_get_page(client, url):
    if url not in SHOP_PAGES:
        raise SourceError(f"{url}: HTTP 403", status=403)
    return url, SHOP_PAGES[url]


@pytest.fixture
def web(monkeypatch):
    """Fake store catalogs, YouTube and shop pages for every module that reads them."""
    SHOP_PAGES.clear()
    monkeypatch.setattr(pricecheck, "get_page", fake_get_page)
    shop = FakeShopify()  # collect and signals share one run's catalogs, so one fake answers both
    fakes = SimpleNamespace(shop=shop, yt=FakeYouTube(), collect_shop=shop,
                            track_shop=FakeShopify(), track_yt=FakeYouTube())
    monkeypatch.setattr(pipeline, "fetch_catalog", fakes.shop)
    monkeypatch.setattr(pipeline, "quarter_counts", fakes.yt)
    monkeypatch.setattr(collect_mod, "fetch_catalog", fakes.collect_shop)
    monkeypatch.setattr(track_mod, "fetch_catalog", fakes.track_shop)
    monkeypatch.setattr(track_mod, "quarter_counts", fakes.track_yt)
    return fakes


# Model calls made before the research stage (collect, normalize and filter).
BEFORE_RESEARCH = frozenset({"WebReply", "GroupReply", "TermsReply", "MatchReply", "ExclusionCheck"})


def forbid_web(monkeypatch):
    """Store catalogs and YouTube must not be read again (a resumed run past the signals stage)."""
    shop, yt = FakeShopify(forbid=True), FakeYouTube(forbid=True)
    monkeypatch.setattr(pipeline, "fetch_catalog", shop)
    monkeypatch.setattr(pipeline, "quarter_counts", yt)
    monkeypatch.setattr(collect_mod, "fetch_catalog", shop)
    return shop, yt


def factory(llm, cj, ml, *, fx=5.0, settings=SETTINGS, youtube_key=YT_KEY, stores=None, asynchronous=False):
    def make(conn, run):
        return Ctx(settings=settings, conn=conn, run_id=run.id, llm=llm, http=HTTP, cj=cj, ml=ml,
                   today=run.started_at.date(), fx=fx, youtube_key=youtube_key,
                   stores=stores or {"us": [US_STORE], "br": [BR_STORE]},
                   searches_left=settings.caps.web_searches, youtube_left=settings.caps.youtube_products)

    async def make_async(conn, run):
        return make(conn, run)

    return make_async if asynchronous else make


async def run_once(tmp_path, llm, cj, ml, *, now=NOW, **kw):
    conn = db.connect(tmp_path / "pra.db")
    try:
        code = await pipeline.run_pipeline(factory(llm, cj, ml, **kw), now, conn=conn,
                                           out_dir=tmp_path / "reports", stores_path=tmp_path / "stores.toml")
    finally:
        conn.close()
    return code


def open_db(tmp_path):
    return db.connect(tmp_path / "pra.db")


def stage_done(conn, run_id=1):
    return conn.execute("SELECT stage_done FROM runs WHERE id = ?", (run_id,)).fetchone()[0]


def report_md(tmp_path, day: date = TODAY) -> str:
    return (tmp_path / "reports" / day.isoformat() / "report.md").read_text(encoding="utf-8")


def picks_in_db(conn, run_id=1) -> list[tuple[str, str]]:
    return sorted(conn.execute("SELECT candidate_id, country FROM picks WHERE run_id = ?", (run_id,)).fetchall())


def picks_by_name(conn, run_id=1) -> dict[tuple[str, str], dict]:
    rows = conn.execute("SELECT json FROM picks WHERE run_id = ?", (run_id,)).fetchall()
    picks = [json.loads(text) for (text,) in rows]
    return {(p["candidate"]["name"], p["country"]): p for p in picks}


def logged(conn, run_id=1) -> str:
    return " ".join(message for _, message in db.errors_for(conn, run_id))


# --- full runs ----------------------------------------------------------------------


async def test_full_run_writes_report(tmp_path, web, capsys):
    llm, cj, ml = FakeClaude(), FakeCJ(), FakeML()
    assert await run_once(tmp_path, llm, cj, ml) == 0

    folder = tmp_path / "reports" / TODAY.isoformat()
    assert (folder / "report.html").exists() and (folder / "report.md").exists()
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    assert stage_done(conn) == "report"
    picks = picks_by_name(conn)
    assert {k: (p["list_name"], p["confidence"]) for k, p in picks.items()} == {
        ("Posture Corrector", "US"): ("proven", "high"),
        ("Posture Corrector", "BR"): ("proven", "high"),
        ("Cable Organizer", "US"): ("emerging", "high"),
        ("Cable Organizer", "BR"): ("emerging", "high"),
    }
    posture_us, posture_br = picks[("Posture Corrector", "US")], picks[("Posture Corrector", "BR")]
    assert posture_us["offer"]["cj_pid"] == "P-posture-corrector"  # the offer whose title matches, not the first
    assert posture_us["economics"]["price"] == 45.0 and posture_br["economics"]["price"] == 350.0
    assert posture_us["signals"]["store_count"] == 1 and posture_us["signals"]["ml_sold"] is None
    assert posture_br["signals"]["ml_sold"] == 120  # only the matched Mercado Livre listing counts
    # The Brazilian store's Portuguese title counts through the Portuguese search term.
    assert posture_br["signals"]["store_count"] == 1
    assert set(posture_br["signals"]["providers"]) == {"cj", "youtube", "shopify", "mercadolivre", "web"}
    assert posture_us["signals"]["first_seen"] is not None and posture_us["why"]
    # The Brazil pick keeps its Portuguese term, so tracking measures the store count the same way.
    assert "corretor postural" in posture_br["candidate"]["keywords"]
    assert "corretor postural" not in posture_us["candidate"]["keywords"]

    md = report_md(tmp_path)
    assert "Posture Corrector" in md and "Cable Organizer" in md
    assert "weight: 2" in md and "excluded: 2" in md and "no supplier: 2" in md
    assert "Candidates collected: 5" in md
    assert "Deep dives: 4" in md
    assert "Web searches used: 11" in md  # 3 in collect, 2 per deep dive
    assert "$45.00" in md and "R$350.00" in md  # competitor medians from the store and Mercado Livre
    assert f"{US_STORE}/products/posture-corrector-pro" in md  # each price carries its source
    assert "https://produto.mercadolivre.com.br/MLB-corretor-postural" in md
    assert "MLB-capa" not in md and DECOY.url not in md  # unmatched listings and offers are not evidence
    # The selection funnel and each researched product's verdict (review I5).
    for line in ("- Candidates: 5", "- Passed the filters (product and country pairs): 4", "- With YouTube data: 4",
                 "- Qualified for a list: 4", "- Shortlisted: 4", "- Researched: 4", "- Kept by the critic: 4",
                 "- Picked: 4"):
        assert line in md.splitlines(), line
    assert "| Posture Corrector | US | Proven and rising | kept | Survives the case. |" in md
    assert "| Cable Organizer | BR | Emerging (higher risk) | kept | Survives the case. |" in md

    # Batched model calls: one Portuguese-terms call and one title-match call (Haiku), one
    # exclusion check per candidate that passed the hard filter in a country, one research call
    # per shortlisted item.
    assert llm.calls.count("TermsReply") == 1 and llm.calls.count("MatchReply") == 1
    assert ("TermsReply", SETTINGS.models.extract) in llm.models
    assert ("MatchReply", SETTINGS.models.extract) in llm.models
    assert llm.calls.count("ExclusionCheck") == 3
    assert llm.calls.count("ResearchReply") == 4
    assert llm.calls.count("CriticReply") == 1 and llm.calls.count("ProseReply") == 1
    # One CJ search per candidate with its name, and a second with its first two keywords joined only
    # when the name finds no offer (the door stopper); YouTube once per distinct passing candidate;
    # each store catalog read once.
    assert cj.search_calls == [*WORLD, "door stopper door wedge"]
    assert sorted(web.yt.calls) == ["Cable Organizer", "Posture Corrector"]
    assert sorted(web.shop.calls) == [BR_STORE, US_STORE]
    # Mercado Livre is searched in Portuguese, once per product that still needs a Brazil price:
    # not the phone stand (failed on weight before any price lookup) or the door stopper (no supplier).
    assert sorted(ml.search_calls) == ["corretor postural", "organizador de cabos", "tapete de yoga"]

    out = capsys.readouterr().out
    assert str(folder / "report.html") in out


async def test_critic_rejections_are_shown_with_their_reasons(tmp_path, web):
    # Review I5: the lists the critic emptied say so, with the critic's reasons in the summary.
    assert await run_once(tmp_path, FakeClaude(reject={"Cable Organizer"}), FakeCJ(), FakeML()) == 0
    md = report_md(tmp_path)
    assert "| Cable Organizer | US | Emerging (higher risk) | rejected | Too many look-alike listings. |" in md
    assert "| Cable Organizer | BR | Emerging (higher risk) | rejected | Too many look-alike listings. |" in md
    for country in ("## United States", "## Brazil"):
        emerging = md.split(country, 1)[1].split("### Emerging", 1)[1].split("\n## ", 1)[0]
        assert "1 researched for this list, all rejected by the critic (reasons below)." in emerging
        assert "Missing evidence" not in emerging
    assert "- Kept by the critic: 2" in md.splitlines() and "- Picked: 2" in md.splitlines()
    conn = open_db(tmp_path)
    assert {name for name, _ in picks_by_name(conn)} == {"Posture Corrector"}


async def test_usage_limit_pauses_then_resumes(tmp_path, web, monkeypatch):
    first = FakeClaude(limits={"ResearchReply": 2})
    assert await run_once(tmp_path, first, FakeCJ(), FakeML()) == 75
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused"
    assert stage_done(conn) == "shortlist"
    assert len(first.researched) == 1
    conn.close()

    # Second process, 5 hours later: everything up to the shortlist comes from the checkpoints.
    shop, yt = forbid_web(monkeypatch)
    second = FakeClaude(forbid=BEFORE_RESEARCH)
    cj, ml = FakeCJ(forbid=True), FakeML(forbid=True)
    assert await run_once(tmp_path, second, cj, ml, now=NOW + timedelta(hours=5)) == 0

    assert cj.search_calls == [] and cj.freight_calls == [] and ml.search_calls == []
    assert shop.calls == [] and yt.calls == []
    assert len(second.researched) == 3
    assert first.researched[0] not in second.researched  # item 1 is not researched again
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    assert len(picks_in_db(conn)) == 4
    md = report_md(tmp_path)
    assert "Deep dives: 4" in md
    assert "Web searches used: 11" in md  # the resumed run keeps the spent budget


async def test_resume_after_critic_reuses_verdicts(tmp_path, web):
    first = FakeClaude(limits={"ProseReply": 1})
    ml = FakeML(fail_for={"organizador de cabos"})
    assert await run_once(tmp_path, first, FakeCJ(), ml) == 75
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused"
    assert stage_done(conn) == "critic"
    assert picks_in_db(conn) == []  # picks are stored only with their prose
    conn.close()

    second = FakeClaude(forbid=BEFORE_RESEARCH | {"ResearchReply", "CriticReply"})
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), FakeML(forbid=True),
                          now=NOW + timedelta(hours=5)) == 0
    assert second.calls == ["ProseReply"]
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    picks = picks_by_name(conn)
    assert len(picks) == 4
    # Cable organizer BR has no competitor price: still Emerging (spec 14), but low confidence.
    cable_br = picks[("Cable Organizer", "BR")]
    assert cable_br["economics"]["price_source"] == "fallback" and cable_br["confidence"] == "low"
    md = report_md(tmp_path)
    assert "Steady demand and simple to ship." in md
    assert "meli outage" in md  # an error from the first process still reaches the summary


async def test_usage_limit_in_filter_resumes_without_repeating_cj(tmp_path, web):
    first_cj = FakeCJ()
    assert await run_once(tmp_path, FakeClaude(limits={"ExclusionCheck": 1}), first_cj, FakeML()) == 75
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused" and stage_done(conn) == "normalize"
    conn.close()
    assert len(first_cj.search_calls) == 6  # 5 names, and the door stopper's two keywords

    # The supplier lookups were saved per candidate, so the resumed filter does not repeat them.
    cj = FakeCJ(forbid=True)
    second = FakeClaude(forbid={"WebReply", "GroupReply"})
    assert await run_once(tmp_path, second, cj, FakeML(), now=NOW + timedelta(hours=5)) == 0
    assert cj.search_calls == [] and cj.freight_calls == []
    conn = open_db(tmp_path)
    assert len(picks_in_db(conn)) == 4
    md = report_md(tmp_path)
    assert "Web searches used: 11" in md  # the 3 searches collect spent in the first process count


async def test_usage_limit_in_filter_does_not_repeat_model_calls(tmp_path, web):
    first = FakeClaude(limits={"ExclusionCheck": 3})  # the 3rd exclusion check hits the plan limit
    assert await run_once(tmp_path, first, FakeCJ(), FakeML()) == 75
    assert first.calls.count("TermsReply") == 1 and first.calls.count("MatchReply") == 1
    assert first.checked == ["Posture Corrector", "Cable Organizer"]

    # The terms, title matches and exclusion verdicts were saved as they returned: the resumed
    # filter asks only the check that was cut off, and searches Mercado Livre no more.
    second = FakeClaude(forbid={"WebReply", "GroupReply", "TermsReply", "MatchReply"})
    ml = FakeML(forbid=True)
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), ml, now=NOW + timedelta(hours=5)) == 0
    assert second.checked == ["Yoga Mat"]
    assert ml.search_calls == []
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    picks = picks_by_name(conn)
    assert len(picks) == 4
    assert picks[("Posture Corrector", "BR")]["economics"]["price"] == 350.0  # the saved match still prices it
    assert "https://produto.mercadolivre.com.br/MLB-corretor-postural" in report_md(tmp_path)


async def test_crash_resumes_from_the_last_finished_stage(tmp_path, web, monkeypatch, capsys):
    crash = RuntimeError("Command failed with exit code 1 (claude CLI)")  # a transient SDK or CLI failure
    # Exit code 75, like a pause: Task Scheduler starts the run again and it resumes (review I1).
    assert await run_once(tmp_path, FakeClaude(boom={"CriticReply": crash}), FakeCJ(), FakeML()) == 75
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused"  # kept open for the next start, unlike a closed run
    assert stage_done(conn) == "research"
    conn.close()
    out = capsys.readouterr().out
    assert "again to resume" in out and "exit code 75" in out

    # The next start (a Task Scheduler retry or a manual run) reuses every checkpoint: the four
    # deep dives already paid for are not asked again.
    forbid_web(monkeypatch)
    second = FakeClaude(forbid=BEFORE_RESEARCH | {"ResearchReply"})
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), FakeML(forbid=True),
                          now=NOW + timedelta(hours=5)) == 0
    assert second.calls == ["CriticReply", "ProseReply"]
    conn = open_db(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert db.status_of(conn, 1) == "done" and len(picks_in_db(conn)) == 4
    md = report_md(tmp_path)
    assert "Command failed with exit code 1" in md  # the crash is listed in the run summary
    assert "Traceback" not in md  # as one line; the traceback stays in the database


async def test_run_that_keeps_crashing_is_closed_after_three_tries(tmp_path, web, capsys):
    for attempt in (1, 2, 3):
        cj = FakeCJ(freight_boom=RuntimeError("freight parser bug"))
        code = await run_once(tmp_path, FakeClaude(), cj, FakeML(), now=NOW + timedelta(hours=5 * attempt))
        assert code == (1 if attempt == 3 else 75)  # 1 only once the run is closed
        conn = open_db(tmp_path)
        assert db.status_of(conn, 1) == ("failed" if attempt == 3 else "paused")
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        conn.close()
    out = capsys.readouterr().out
    assert "starts a new run" in out and "exit code 1" in out

    # A bug that fails the same way every time does not loop: the closed run is not resumed.
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML(), now=NOW + timedelta(hours=20)) == 0
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "failed" and db.status_of(conn, 2) == "done"
    assert picks_in_db(conn, 1) == []  # picks are stored only with the report that shows them


async def test_crash_after_picks_are_chosen_stores_them_only_with_the_report(tmp_path, web, monkeypatch):
    def broken_render(*args, **kwargs):
        raise OSError("disk full")

    render = pipeline.report_stage.render
    monkeypatch.setattr(pipeline.report_stage, "render", broken_render)
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML()) == 75
    conn = open_db(tmp_path)
    assert stage_done(conn) == "track" and picks_in_db(conn) == []  # no report showed them yet
    conn.close()

    monkeypatch.setattr(pipeline.report_stage, "render", render)
    assert await run_once(tmp_path, FakeClaude(forbid=BEFORE_RESEARCH | {"ResearchReply", "CriticReply",
                                                                         "ProseReply"}),
                          FakeCJ(forbid=True), FakeML(forbid=True), now=NOW + timedelta(hours=5)) == 0
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done" and len(picks_in_db(conn)) == 4


async def test_store_catalogs_are_read_once_per_run(tmp_path, web):
    # Shopify answers HTTP 429 to a second /products.json read minutes after the first one.
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML()) == 0
    assert web.shop.calls and len(web.shop.calls) == len(set(web.shop.calls))


async def test_crash_while_saving_picks_stores_none(tmp_path, web, monkeypatch):
    save, calls = pipeline.db.save_pick, []

    def save_then_fail(conn, rid, pick):
        calls.append(pick)
        if len(calls) == 2:
            raise sqlite3.OperationalError("disk I/O error")
        return save(conn, rid, pick)

    monkeypatch.setattr(pipeline.db, "save_pick", save_then_fail)
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML()) == 75
    conn = open_db(tmp_path)
    assert stage_done(conn) == "track" and picks_in_db(conn) == []
    conn.close()


async def test_sign_in_problem_mid_research_stops_with_78_and_resumes_after_the_fix(tmp_path, web, monkeypatch,
                                                                                    capsys):
    expired = PlanAuthError("Not logged in · Please run /login")
    first = FakeClaude(boom={"ResearchReply": (2, expired)})
    assert await run_once(tmp_path, first, FakeCJ(), FakeML()) == 78
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused"  # kept open: once signed in again, the run goes on
    assert stage_done(conn) == "shortlist"
    # The item whose call met the sign-in problem is not stored as "research failed" (the research
    # stage turns any other failed call into that), and the stop is not counted as a crash.
    assert [r.research.risk_flags for r in db.load_items(conn, 1, "research", Researched)] == [[]]
    assert db.load_items(conn, 1, pipeline.FAILURES, pipeline.Failures) == []
    assert "Not logged in" in logged(conn)
    conn.close()
    out = capsys.readouterr().out
    assert "exit code 78" in out and "claude.exe" in out and "/login" in out

    # Signed in again, the next start resumes: nothing before research runs again, and only the
    # three items not yet researched are asked.
    forbid_web(monkeypatch)
    second = FakeClaude(forbid=BEFORE_RESEARCH)
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), FakeML(forbid=True),
                          now=NOW + timedelta(hours=5)) == 0
    assert len(second.researched) == 3
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done" and len(picks_in_db(conn)) == 4
    assert "research failed" not in report_md(tmp_path)


async def test_config_problem_found_by_a_claude_call_exits_78(tmp_path, web, capsys):
    refused = ConfigError("ANTHROPIC_BASE_URL is set, so Claude calls would not go to your Claude Pro sign-in.")
    llm = FakeClaude(boom={"WebReply": refused})
    assert await run_once(tmp_path, llm, FakeCJ(), FakeML()) == 78
    assert llm.calls == ["WebReply"]
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused"
    assert "ANTHROPIC_BASE_URL" in logged(conn)
    assert "ANTHROPIC_BASE_URL" in capsys.readouterr().out


async def test_a_claude_call_that_failed_is_listed_in_the_run_summary(tmp_path, web):
    llm = FakeClaude(fail={"CriticReply"})  # ClaudeLLM gives no answer for a crashed call (review I2)
    assert await run_once(tmp_path, llm, FakeCJ(), FakeML()) == 0
    md = report_md(tmp_path)
    assert "claude-opus-5-5 call failed, so it gave no answer: CLIConnectionError" in md
    assert "critic: no valid reply" in md
    assert llm.errors == []  # moved to the run's errors, so a later stage does not list them again
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done" and picks_in_db(conn) == []


async def test_claude_usage_in_the_summary_includes_a_paused_process(tmp_path, web, monkeypatch):
    first = FakeClaude(limits={"ResearchReply": 2})
    assert await run_once(tmp_path, first, FakeCJ(), FakeML()) == 75
    forbid_web(monkeypatch)
    second = FakeClaude(forbid=BEFORE_RESEARCH)
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), FakeML(forbid=True),
                          now=NOW + timedelta(hours=5)) == 0

    calls: dict[str, int] = {}  # every call either process made, the one that met the limit too
    for _, model in first.models + second.models:
        calls[model] = calls.get(model, 0) + 1
    assert set(calls) == {SETTINGS.models.extract, SETTINGS.models.research, SETTINGS.models.critic}
    md = report_md(tmp_path)
    for model, n in calls.items():
        assert (f"{model}: {n:,} calls, {n * 1100:,} tokens in ({n * 1000:,} read from cache, 0 written to cache), "
                f"{n * 10:,} tokens out") in md
    conn = open_db(tmp_path)
    saved = db.load_items(conn, 1, pipeline.BUDGET, pipeline.Budget)[-1].usage
    assert {model: totals["calls"] for model, totals in saved.items()} == calls


async def test_store_whose_listing_set_the_price_counts_as_selling_it(tmp_path, web):
    catalogs = {**CATALOGS, BRACE_STORE: [BRACE]}
    web.shop.catalogs = web.track_shop.catalogs = catalogs
    stores = {"us": [BRACE_STORE], "br": [BR_STORE]}
    llm = FakeClaude(also_match={"Posture Corrector": [BRACE.title]})
    assert await run_once(tmp_path, llm, FakeCJ(), FakeML(), now=NOW - timedelta(days=28), stores=stores) == 0

    conn = open_db(tmp_path)
    posture = picks_by_name(conn)[("Posture Corrector", "US")]
    conn.close()
    assert posture["economics"]["price"] == 42.0  # the matched listing set the price ...
    assert posture["signals"]["store_count"] == 1  # ... so its store sells the product
    assert "shopify" in posture["signals"]["providers"]

    # Four weeks later the store still lists it: then and now are measured the same way.
    llm = FakeClaude(also_match={"Posture Corrector": [BRACE.title]})
    assert await run_once(tmp_path, llm, FakeCJ(), FakeML(), stores=stores) == 0
    row = next(line for line in report_md(tmp_path).splitlines() if line.startswith("| Posture Corrector | US | 4 |"))
    assert "| 1 → 1 |" in row


def test_matched_listing_counts_its_store():
    candidate = Candidate(id="c1", name="Posture Corrector", category="fitness", keywords=["posture corrector"],
                          sources=[Evidence(url=BRACE.url, retrieved=TODAY, provider="shopify")])
    other = BRACE.model_copy(update={"url": f"{BRACE_STORE}/products/other"})
    assert track_mod.stores_selling(candidate, [[BRACE], [other]]) == 1
    web_only = candidate.model_copy(update={"sources": [Evidence(url=BRACE.url, retrieved=TODAY, provider="web")]})
    assert track_mod.stores_selling(web_only, [[BRACE]]) == 0


async def test_brazil_lookups_use_portuguese_terms(tmp_path, web, monkeypatch):
    monkeypatch.setattr(pipeline, "MATCH_BATCH", 2)
    br_shop = "https://loja.example.com.br"
    web.shop.catalogs = {**CATALOGS, br_shop: [
        StoreItem(store=br_shop, title="Organizador de Cabos Magnético", price=59.9, created_at=OLD,
                  url=f"{br_shop}/products/organizador"),
    ]}
    llm, ml = FakeClaude(), FakeML()
    assert await run_once(tmp_path, llm, FakeCJ(), ml, stores={"us": [US_STORE], "br": [BR_STORE, br_shop]}) == 0

    # Posture corrector, cable organizer and yoga mat need a Brazil price: two batches of two.
    assert llm.calls.count("TermsReply") == 2
    assert sorted(ml.search_calls) == ["corretor postural", "organizador de cabos", "tapete de yoga"]
    conn = open_db(tmp_path)
    picks = picks_by_name(conn)
    assert picks[("Cable Organizer", "BR")]["signals"]["store_count"] == 1  # a Portuguese title
    assert picks[("Cable Organizer", "US")]["signals"]["store_count"] == 1


async def test_no_portuguese_terms_without_a_brazil_source(tmp_path, web):
    llm = FakeClaude()
    assert await run_once(tmp_path, llm, FakeCJ(), None, stores={"us": [US_STORE], "br": []}) == 0
    assert "TermsReply" not in llm.calls  # nothing in Brazil to search
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"


async def test_cj_results_for_another_product_mean_no_supplier(tmp_path, web):
    cj = FakeCJ(decoy_only={"Posture Corrector"})  # CJ finds only a garden gnome for it
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML()) == 0

    assert not any(vid == DECOY.cj_vid for vid, _ in cj.freight_calls)
    md = report_md(tmp_path)
    assert "no supplier: 4" in md  # the door stopper and the posture corrector, in both countries
    assert DECOY.url not in md and "Garden Gnome" not in md
    conn = open_db(tmp_path)
    assert {name for name, _ in picks_by_name(conn)} == {"Cable Organizer"}


async def test_cj_falls_back_to_the_first_two_keywords_and_a_resume_asks_neither_again(tmp_path, web):
    # Review M3: CJ is searched with the product name; only when that finds no offer, once more with
    # the first two keywords joined. Both answers are in the saved supply, so a resumed filter
    # repeats neither search.
    cj = FakeCJ(name_misses={"Posture Corrector"})
    assert await run_once(tmp_path, FakeClaude(limits={"ExclusionCheck": 1}), cj, FakeML()) == 75
    assert cj.search_calls[:2] == ["Posture Corrector", "posture corrector back brace"]
    assert cj.search_calls.count("cable organizer cord holder") == 0  # the name found it

    second = FakeCJ(forbid=True)
    assert await run_once(tmp_path, FakeClaude(forbid={"WebReply", "GroupReply"}), second, FakeML(),
                          now=NOW + timedelta(hours=5)) == 0
    assert second.search_calls == [] and second.freight_calls == []
    conn = open_db(tmp_path)
    picks = picks_by_name(conn)
    assert picks[("Posture Corrector", "US")]["offer"]["cj_pid"] == "P-posture-corrector"


async def test_cj_outage_stops_cj_for_the_rest_of_the_filter(tmp_path, web):
    # Review M4: after 3 CJ failures in a row the filter stops asking CJ, instead of waiting out
    # the retries of every remaining candidate.
    cj = FakeCJ(down=True)
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML()) == 0
    assert cj.search_calls == ["Posture Corrector", "Cable Organizer", "Phone Stand"]

    md = report_md(tmp_path)
    assert "missing data: 6" in md and "CJ unavailable: 4" in md  # yoga mat and door stopper, both countries
    assert md.count("CJ failed 3 times in a row") == 1
    assert "2 candidate(s) marked 'CJ unavailable'" in md
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    # The skipped candidates are not checkpointed: a resumed filter would ask CJ for them again.
    assert len(db.load_items(conn, 1, pipeline.SUPPLY, pipeline.Supply)) == 3


async def test_cj_breaker_counts_failures_in_a_row_only(tmp_path, web):
    cj = FakeCJ(fail_for={"Posture Corrector", "Cable Organizer", "Yoga Mat", "Door Stopper"})
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML()) == 0
    assert cj.search_calls == list(WORLD)  # the phone stand's answer broke the run of failures
    md = report_md(tmp_path)
    assert "CJ unavailable" not in md and "CJ failed 3 times in a row" not in md


async def test_cj_freight_failures_count_towards_the_breaker(tmp_path, web):
    freight_down = SourceError("CJ freight: HTTP 503 from developers.cjdropshipping.com", status=503)
    cj = FakeCJ(freight_boom=freight_down, search_error="cable organizer")
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML()) == 0
    # Posture corrector: the search answers, both freight quotes fail (2 in a row); the cable
    # organizer's search fails (3 in a row), so the other three candidates are not asked.
    assert cj.search_calls == ["Posture Corrector", "Cable Organizer"]
    md = report_md(tmp_path)
    assert "CJ unavailable: 6" in md and "3 candidate(s) marked 'CJ unavailable'" in md


CJ_LEADS = Settings(cj_categories={"fitness": {"Fitness": "F1"}}, mercadolivre_categories={})


async def test_a_cj_lead_keeps_its_own_product(tmp_path, web):
    cj = FakeCJ(own={"P1": ("Posture Corrector", own_offer("P1"))})
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML(), settings=CJ_LEADS) == 0
    assert cj.product_calls == [("P1", 6)]  # the cost floor goes with it
    assert cj.search_calls == [*list(WORLD)[1:], "door stopper door wedge"]  # the others: searched by name
    assert cj.search_floors == {6}
    picks = picks_by_name(open_db(tmp_path))
    assert picks[("Posture Corrector", "US")]["offer"]["cj_pid"] == "P1"


async def test_of_several_cj_leads_the_stocked_product_is_used(tmp_path, web):
    cj = FakeCJ(own={
        "GONE": ("Posture Corrector", None),
        "THIN": ("Posture Corrector", own_offer("THIN", stock_by_country={"CN": 3, "GB": 9000})),  # GB never ships
        "FULL": ("Posture Corrector", own_offer("FULL", stock_by_country={})),  # the stock lookup gives CN: 1500
        "MORE": ("Posture Corrector", own_offer("MORE")),
    })
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML(), settings=CJ_LEADS) == 0
    assert [pid for pid, _ in cj.product_calls] == ["GONE", "THIN", "FULL"]
    assert cj.stock_calls == ["V-FULL"]
    assert picks_by_name(open_db(tmp_path))[("Posture Corrector", "US")]["offer"]["cj_pid"] == "FULL"


async def test_without_a_stocked_cj_lead_the_first_product_is_judged(tmp_path, web):
    thin = {pid: ("Posture Corrector", own_offer(pid, stock_by_country={"CN": 3})) for pid in ("A", "B", "C", "D")}
    cj = FakeCJ(own=thin)
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML(), settings=CJ_LEADS) == 0
    assert [pid for pid, _ in cj.product_calls] == ["A", "B", "C"]  # at most CJ_OWN
    assert "stock: 2" in report_md(tmp_path)
    assert {vid for vid, _ in cj.freight_calls if vid.startswith("V-") and len(vid) == 3} == {"V-A"}


async def test_a_cj_lead_that_is_gone_is_not_swapped_for_a_search_result(tmp_path, web):
    cj = FakeCJ(own={"P1": ("Posture Corrector", None)})
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML(), settings=CJ_LEADS) == 0
    assert "Posture Corrector" not in cj.search_calls
    assert "no supplier: 4" in report_md(tmp_path)  # it and the door stopper, in both countries


async def test_cj_lead_failures_are_unknown_supply_and_count_towards_the_breaker(tmp_path, web):
    down = SourceError("CJ product/query: HTTP 503 after 4 attempts", status=503, source="cj")
    cj = FakeCJ(own={pid: ("Posture Corrector", down) for pid in ("A", "B", "C")})
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML(), settings=CJ_LEADS) == 0
    assert cj.search_calls == []  # 3 failures in a row: CJ is not asked again in this stage
    md = report_md(tmp_path)
    assert "missing data: 2" in md and "CJ unavailable: 8" in md
    assert "CJ product A for" in md


async def test_source_error_mid_filter_is_recorded_and_run_continues(tmp_path, web):
    down = "https://down-store.example.com"
    web.shop.catalogs = {**CATALOGS, down: SourceError("Shopify: down-store.example.com/products.json: HTTP 503 "
                                                       "after 4 attempts", status=503, source="shopify")}
    cj = FakeCJ(search_error="yoga", freight_error=("V-cable-organizer", "US"))
    ml = FakeML(fail_for={"corretor postural"})
    llm = FakeClaude()
    stores = {"us": [down, US_STORE], "br": [BR_STORE]}
    assert await run_once(tmp_path, llm, cj, ml, stores=stores) == 0

    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    errors = logged(conn)
    assert "meli outage" in errors and "freight" in errors and "CJ search for 'Yoga Mat' failed" in errors
    assert web.shop.calls.count(down) == 1  # a failed store is not asked again in the same run
    md = report_md(tmp_path)
    assert "meli outage" in md and "CJ search for" in md
    assert f"store catalog {down} failed" in md
    # Yoga mat in both countries (supplier unknown) and cable organizer US (no freight quote).
    assert "missing data: 3" in md and "no supplier: 2" in md
    assert llm.calls.count("ExclusionCheck") == 2  # yoga mat never passed the hard filter
    picks = picks_by_name(conn)
    assert ("Cable Organizer", "US") not in picks
    # Posture corrector BR fell back to a cost-based price, so it cannot be Proven.
    assert ("Posture Corrector", "BR") not in picks
    assert ("Posture Corrector", "US") in picks


async def test_zero_candidates_still_writes_report(tmp_path, web):
    llm = FakeClaude()
    assert await run_once(tmp_path, llm, FakeCJ(no_offers=True), FakeML(), asynchronous=True) == 0

    md = report_md(tmp_path)
    assert md.count("Only 0 products met the evidence bar this week.") == 4
    assert "no supplier: 10" in md
    assert llm.calls == ["WebReply", "GroupReply"]  # nothing left to match, check, research or describe
    assert web.yt.calls == [] and len(web.shop.calls) == len(set(web.shop.calls))  # only collect read them
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done" and picks_in_db(conn) == []


async def test_no_exchange_rate_skips_brazil_only(tmp_path, web):
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML(), fx=math.nan) == 0
    conn = open_db(tmp_path)
    assert {c for _, c in picks_in_db(conn)} == {"US"}
    assert "no exchange rate: 5" in report_md(tmp_path)


async def test_missing_mercado_livre_gives_one_clear_note(tmp_path, web):
    settings = Settings(cj_categories={}, mercadolivre_categories={"home": "MLB1574"})
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), None, settings=settings) == 0

    md = report_md(tmp_path)
    assert md.count(ML_NOTE) == 1
    assert "no Mercado Livre client" not in md  # collect does not add a second note
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done"
    assert sum("Mercado Livre" in message for _, message in db.errors_for(conn, 1)) == 1
    picks = picks_by_name(conn)
    # Brazil prices fall back to cost-based estimates: Emerging stays possible, Proven does not.
    assert set(picks) == {("Posture Corrector", "US"), ("Cable Organizer", "US"), ("Cable Organizer", "BR")}
    assert picks[("Cable Organizer", "BR")]["signals"]["ml_sold"] is None


async def test_missing_youtube_key_refuses_before_any_claude_call(tmp_path, web, capsys):
    # Without YouTube no product can qualify for a list, so the report would be empty by
    # construction: the run refuses instead of spending plan usage on it (review M9).
    llm = FakeClaude()
    assert await run_once(tmp_path, llm, FakeCJ(forbid=True), FakeML(forbid=True), youtube_key=None) == 78
    assert llm.calls == []
    assert web.yt.calls == [] and web.shop.calls == [] and web.collect_shop.calls == []
    assert not (tmp_path / "reports").exists()
    assert "YOUTUBE_API_KEY" in capsys.readouterr().out


@pytest.mark.parametrize("status", [403, 429])
async def test_youtube_key_or_quota_error_stops_lookups(tmp_path, web, monkeypatch, status):
    yt = FakeYouTube(fail_status=status)
    monkeypatch.setattr(pipeline, "quarter_counts", yt)
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML()) == 0

    assert len(yt.calls) == 1  # it will not fix itself within the run
    md = report_md(tmp_path)
    assert f"HTTP {status}" in md and "YouTube lookups stopped" in md
    # The lists are empty because YouTube stopped, so they do not blame the products.
    assert "YouTube stopped answering" in md and "Missing evidence" not in md
    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "done" and picks_in_db(conn) == []


@pytest.mark.parametrize("match, note", [
    ("silent", "competitor title match gave no answer for 5 product(s)"),
    ("invalid", "competitor title match had no valid reply"),
])
async def test_title_match_failure_falls_back_to_cost_based_prices(tmp_path, web, match, note):
    assert await run_once(tmp_path, FakeClaude(match=match), FakeCJ(), FakeML()) == 0

    assert note in report_md(tmp_path)
    conn = open_db(tmp_path)
    picks = picks_by_name(conn)
    # No competitor price is verified, so nothing is Proven; cable organizer stays Emerging, low confidence.
    assert set(picks) == {("Cable Organizer", "US"), ("Cable Organizer", "BR")}
    assert all(p["economics"]["price_source"] == "fallback" and p["confidence"] == "low" for p in picks.values())
    assert all(p["signals"]["ml_sold"] is None for p in picks.values())


async def test_title_matching_is_batched(tmp_path, web, monkeypatch):
    monkeypatch.setattr(pipeline, "MATCH_BATCH", 2)
    llm = FakeClaude()
    assert await run_once(tmp_path, llm, FakeCJ(), FakeML()) == 0
    # Posture corrector, cable organizer and yoga mat need prices: 2 calls of up to 2 products each.
    assert llm.calls.count("MatchReply") == 2
    conn = open_db(tmp_path)
    assert len(picks_in_db(conn)) == 4


async def test_signals_keeps_youtube_lookups_for_past_picks_due(tmp_path, web):
    settings = Settings(cj_categories={}, mercadolivre_categories={}, caps=Caps(youtube_products=4))
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML(), now=NOW - timedelta(days=28),
                          settings=settings) == 0
    web.yt.calls.clear()

    # This week three products pass (the model check excludes none), and last month's two are due.
    assert await run_once(tmp_path, FakeClaude(excluded=()), FakeCJ(), FakeML(), settings=settings) == 0
    assert len(web.yt.calls) == 2  # 4 lookups in all, 2 kept for tracking
    assert sorted(web.track_yt.calls) == ["Cable Organizer", "Posture Corrector"]
    md = report_md(tmp_path)
    assert "| Posture Corrector | US | 4 | 12 → 12 |" in md
    assert "| Cable Organizer | BR | 4 | 8 → 8 |" in md


async def test_resumed_run_keeps_youtube_budget_for_tracking(tmp_path, web, monkeypatch):
    settings = Settings(cj_categories={}, mercadolivre_categories={}, caps=Caps(youtube_products=2))
    earlier = NOW - timedelta(days=28)
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML(), now=earlier, settings=settings) == 0

    # This week's run looks up one product in signals (the other half of the cap is kept for the
    # two products due for tracking), then pauses during research.
    assert await run_once(tmp_path, FakeClaude(limits={"ResearchReply": 1}), FakeCJ(), FakeML(),
                          settings=settings) == 75
    track_yt = FakeYouTube()
    monkeypatch.setattr(track_mod, "quarter_counts", track_yt)
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML(), now=NOW + timedelta(hours=5),
                          settings=settings) == 0

    assert track_yt.calls == ["Posture Corrector"]  # the resumed process did not get a fresh budget
    conn = open_db(tmp_path)
    assert db.status_of(conn, 2) == "done" and stage_done(conn, 2) == "report"
    md = report_md(tmp_path)
    assert "| Posture Corrector | US | 4 | 12 → 12 |" in md  # last month's picks are tracked before the report
    assert "| Cable Organizer | US | 4 | 8 → unknown |" in md
    assert "2 past product(s) are due for a YouTube re-check" in md


async def test_unexpected_error_exits_75_and_logs_redacted(tmp_path, web, monkeypatch, capsys):
    monkeypatch.setenv("CJ_API_KEY", "cj-secret-value-123")
    cj = FakeCJ(freight_boom=RuntimeError("boom with cj-secret-value-123"))
    assert await run_once(tmp_path, FakeClaude(), cj, FakeML()) == 75  # resumable: the next start goes on

    conn = open_db(tmp_path)
    assert db.status_of(conn, 1) == "paused"  # the next start resumes it (up to three crashes)
    errors = logged(conn)
    assert "RuntimeError" in errors and "boom" in errors and "Traceback" in errors
    assert "cj-secret-value-123" not in errors
    out = capsys.readouterr().out
    assert "failed" in out and "cj-secret-value-123" not in out


def test_result_line_survives_a_legacy_console(monkeypatch):
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", stream)
    pipeline._say("pra run: failed: cost ≤ R$10")
    stream.flush()
    assert stream.buffer.getvalue().decode("cp1252").strip() == "pra run: failed: cost \\u2264 R$10"


async def test_run_pipeline_opens_the_default_database(tmp_path, web, monkeypatch):
    monkeypatch.setattr(pipeline, "DB_PATH", tmp_path / "default" / "pra.db")
    code = await pipeline.run_pipeline(factory(FakeClaude(), FakeCJ(), FakeML()), NOW,
                                       out_dir=tmp_path / "reports", stores_path=tmp_path / "stores.toml")
    assert code == 0
    conn = db.connect(tmp_path / "default" / "pra.db")
    assert db.status_of(conn, 1) == "done"


# --- pra run ------------------------------------------------------------------------

KEY_NAMES = ("CJ_API_KEY", "YOUTUBE_API_KEY", "ML_CLIENT_ID", "ML_CLIENT_SECRET", "ML_REFRESH_TOKEN",
             "ANTHROPIC_API_KEY")


def _forbid(*args, **kwargs):
    raise AssertionError("must not be called when main_run refuses to start")


def _isolate_paths(monkeypatch, tmp_path, env_text=None):
    env = tmp_path / ".env"
    if env_text is not None:
        env.write_text(env_text, encoding="utf-8")
    monkeypatch.setattr(pipeline, "ENV_PATH", env)
    monkeypatch.setattr(pipeline, "DB_PATH", tmp_path / "data" / "pra.db")
    monkeypatch.setattr(pipeline, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(pipeline, "STORES_PATH", tmp_path / "stores.toml")
    monkeypatch.setattr(pipeline, "SETTINGS_PATH", tmp_path / "settings.toml")  # missing: defaults


def _undo_env(monkeypatch, *names):
    """load_dotenv writes os.environ directly; make monkeypatch remove these names afterwards."""
    for name in names:
        monkeypatch.setenv(name, "placeholder")
        monkeypatch.delenv(name)


def _capture_run(monkeypatch, *, ptax=None):
    """Replace run_pipeline with one that builds the context twice (a resumed process reuses the rate)."""
    seen: dict = {"ptax_days": []}

    async def fake_ptax(client, day):
        seen["ptax_days"].append(day)
        if ptax is not None:
            raise ptax
        return 5.43, date(2026, 11, 27)

    async def fake_run_pipeline(ctx_factory, now, *, conn, out_dir, stores_path):
        run = db.start_or_resume_run(conn, now)
        seen["run"] = run
        seen["ctx"] = await ctx_factory(conn, run)
        seen["again"] = await ctx_factory(conn, run)
        seen.update(out_dir=out_dir, stores_path=stores_path, fx_saved=db.load_fx(conn, run.id))
        return 0

    monkeypatch.setattr(pipeline, "ptax_usd_brl", fake_ptax)
    monkeypatch.setattr(pipeline, "run_pipeline", fake_run_pipeline)
    return seen


@pytest.mark.parametrize(("name", "value"), [
    ("ANTHROPIC_API_KEY", "sk-ant-test"),
    ("ANTHROPIC_BASE_URL", "http://127.0.0.1:9/from-the-desktop-app"),
])
def test_refuses_with_api_key(tmp_path, monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    _isolate_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(pipeline, "ClaudeLLM", _forbid)
    monkeypatch.setattr(pipeline, "run_pipeline", _forbid)
    monkeypatch.setattr(pipeline, "make_client", _forbid)
    monkeypatch.setattr(pipeline.db, "connect", _forbid)

    assert pipeline.main_run() == 78  # a setup problem: retrying cannot help
    err = capsys.readouterr().err
    assert name in err and value not in err
    assert not (tmp_path / "data").exists()


def test_main_run_notifies_once_with_its_exit_code(tmp_path, monkeypatch):
    _isolate_paths(monkeypatch, tmp_path, "PRA_N8N_WEBHOOK_URL=http://localhost:5678/webhook/pra-run\n"
                                          "PRA_N8N_SECRET=s3cr3t\n")
    _undo_env(monkeypatch, "CJ_API_KEY", "PRA_N8N_WEBHOOK_URL", "PRA_N8N_SECRET")
    calls = []
    monkeypatch.setattr(pipeline.notify, "notify", lambda *a, **k: calls.append((a, k)))

    assert pipeline.main_run() == 78  # CJ_API_KEY is missing
    assert len(calls) == 1
    (code, line, reports), kw = calls[0]
    assert code == 78 and "CJ_API_KEY" in line and reports == tmp_path / "reports"
    assert kw == {"url": "http://localhost:5678/webhook/pra-run", "secret": "s3cr3t"}


def test_refuses_when_env_file_sets_api_key(tmp_path, monkeypatch, capsys):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nANTHROPIC_API_KEY=sk-ant-from-file\n")
    monkeypatch.setattr(pipeline, "ClaudeLLM", _forbid)
    monkeypatch.setattr(pipeline, "run_pipeline", _forbid)
    monkeypatch.setattr(pipeline, "make_client", _forbid)
    monkeypatch.setattr(pipeline.db, "connect", _forbid)

    assert pipeline.main_run() == 78
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_refuses_without_cj_key(tmp_path, monkeypatch, capsys):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "YOUTUBE_API_KEY=yt-test-key\n")
    monkeypatch.setattr(pipeline, "ClaudeLLM", _forbid)
    monkeypatch.setattr(pipeline, "run_pipeline", _forbid)
    monkeypatch.setattr(pipeline, "make_client", _forbid)
    monkeypatch.setattr(pipeline.db, "connect", _forbid)

    assert pipeline.main_run() == 78
    err = capsys.readouterr().err
    assert "CJ_API_KEY" in err and "yt-test-key" not in err


def test_refuses_without_youtube_key(tmp_path, monkeypatch, capsys):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\n")
    monkeypatch.setattr(pipeline, "ClaudeLLM", _forbid)
    monkeypatch.setattr(pipeline, "run_pipeline", _forbid)
    monkeypatch.setattr(pipeline, "make_client", _forbid)
    monkeypatch.setattr(pipeline.db, "connect", _forbid)

    assert pipeline.main_run() == 78
    err = capsys.readouterr().err
    assert "YOUTUBE_API_KEY" in err and "cj-test-key" not in err
    assert not (tmp_path / "data").exists()


def test_refuses_with_an_unreadable_settings_file(tmp_path, monkeypatch, capsys):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nYOUTUBE_API_KEY=yt-test-key\n")
    (tmp_path / "settings.toml").write_text("[costs\nus_duty_rate = 0.25\n", encoding="utf-8")
    monkeypatch.setattr(pipeline, "ClaudeLLM", _forbid)
    monkeypatch.setattr(pipeline, "run_pipeline", _forbid)
    monkeypatch.setattr(pipeline, "make_client", _forbid)
    monkeypatch.setattr(pipeline.db, "connect", _forbid)

    assert pipeline.main_run() == 78
    assert "settings.toml" in capsys.readouterr().err


def test_main_run_builds_real_context(tmp_path, monkeypatch):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nYOUTUBE_API_KEY=yt-test-key\n"
                   "ML_CLIENT_ID=ml-id\nML_CLIENT_SECRET=ml-secret\nML_REFRESH_TOKEN=ml-refresh\n")
    (tmp_path / "stores.toml").write_text(
        'us = ["https://us-one.example.com"]\n'
        'br = ["https://br-one.example.com"]\n'
        "discovered = [\n"
        '  "https://found-us.example.com", # US, found 2026-11-22\n'
        '  "https://found-br.example.com", # BR, found 2026-11-22\n'
        '  "https://untagged.example.com",\n'
        "  # US stores the owner added by hand:\n"
        "  'https://hand-br.example.com', # br\n"
        "]\n",
        encoding="utf-8",
    )
    seen = _capture_run(monkeypatch)

    assert pipeline.main_run() == 0
    ctx, run = seen["ctx"], seen["run"]
    assert isinstance(ctx.llm, ClaudeLLM)
    assert isinstance(ctx.cj, CJClient) and ctx.cj.api_key == "cj-test-key"
    assert ctx.cj.max_days == {"US": 12, "BR": 15} and ctx.cj.min_stock == 200
    assert ctx.cj.token_path == tmp_path / "data" / "cj_token.json"
    assert isinstance(ctx.ml, MLClient)
    assert (ctx.ml.client_id, ctx.ml.client_secret, ctx.ml.refresh_token) == ("ml-id", "ml-secret", "ml-refresh")
    assert ctx.ml.token_path == tmp_path / "data" / "ml_token.json"
    assert ctx.youtube_key == "yt-test-key"
    assert ctx.stores == {"us": ["https://us-one.example.com", "https://found-us.example.com"],
                          "br": ["https://br-one.example.com", "https://found-br.example.com",
                                 "https://hand-br.example.com"]}
    assert [e for e in ctx.errors if "discovered store" in e] == [
        "competitor stores: discovered store https://untagged.example.com has no '# US' or '# BR' "
        "comment, so it is not used; add one"
    ]  # the comment line below it does not tag it
    assert ctx.fx == 5.43 and seen["again"].fx == 5.43 and seen["fx_saved"] == 5.43
    assert seen["ptax_days"] == [run.started_at.date()]  # fetched once, then reused
    assert ctx.today == run.started_at.date()
    assert ctx.searches_left == 40 and ctx.youtube_left == 24
    assert ctx.http.is_closed  # main_run closes the shared client
    assert seen["out_dir"] == tmp_path / "reports" and seen["stores_path"] == tmp_path / "stores.toml"
    assert (tmp_path / "data" / "pra.db").exists()


def hold_lock(path):
    """Lock the run lock file the way another `pra run` process would. Returns the open descriptor."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def let_go(fd):
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    os.close(fd)


def test_second_process_leaves_a_running_run_alone(tmp_path, monkeypatch, capsys):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nYOUTUBE_API_KEY=yt-test-key\n")
    real = {name: getattr(pipeline, name) for name in ("ClaudeLLM", "make_client")}
    real_connect = db.connect
    for name in real:
        monkeypatch.setattr(pipeline, name, _forbid)
    monkeypatch.setattr(pipeline, "run_pipeline", _forbid)
    monkeypatch.setattr(pipeline.db, "connect", _forbid)

    first = hold_lock(tmp_path / "data" / "pra.lock")  # a run in progress in another process
    try:
        assert pipeline.main_run() == 75
    finally:
        let_go(first)
    assert "another pra run is in progress" in capsys.readouterr().err
    assert not (tmp_path / "data" / "pra.db").exists()  # the run was not touched

    # Once that process has exited, the next start runs, and frees the lock when it ends.
    for name, value in real.items():
        monkeypatch.setattr(pipeline, name, value)
    monkeypatch.setattr(pipeline.db, "connect", real_connect)
    _capture_run(monkeypatch)
    assert pipeline.main_run() == 0
    let_go(hold_lock(tmp_path / "data" / "pra.lock"))


def test_main_run_without_optional_keys(tmp_path, monkeypatch):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nYOUTUBE_API_KEY=yt-test-key\nML_CLIENT_ID=ml-id\n")
    seen = _capture_run(monkeypatch)

    assert pipeline.main_run() == 0
    ctx = seen["ctx"]
    assert ctx.ml is None  # no secret and no refresh token: Mercado Livre is not configured
    assert ctx.stores == {"us": [], "br": []}  # no competitor-stores file yet


def test_main_run_uses_saved_ml_token_without_env_refresh_token(tmp_path, monkeypatch):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nYOUTUBE_API_KEY=yt-test-key\n"
                   "ML_CLIENT_ID=ml-id\nML_CLIENT_SECRET=ml-secret\n")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "ml_token.json").write_text('{"refresh_token": "saved"}', encoding="utf-8")
    seen = _capture_run(monkeypatch)

    assert pipeline.main_run() == 0
    assert isinstance(seen["ctx"].ml, MLClient)


def test_main_run_without_exchange_rate_skips_brazil(tmp_path, monkeypatch):
    _undo_env(monkeypatch, *KEY_NAMES)
    _isolate_paths(monkeypatch, tmp_path, "CJ_API_KEY=cj-test-key\nYOUTUBE_API_KEY=yt-test-key\n")
    seen = _capture_run(monkeypatch, ptax=SourceError("PTAX: no USD/BRL rate published", source="bcb-ptax"))

    assert pipeline.main_run() == 0
    ctx = seen["ctx"]
    assert math.isnan(ctx.fx)
    assert any("PTAX" in e and "Brazil" in e for e in ctx.errors)
    assert seen["fx_saved"] is None  # a missing rate is not stored, so a resumed run tries again


def test_cli_run_exits_with_pipeline_code(monkeypatch):
    from pra import cli

    monkeypatch.setattr(pipeline, "main_run", lambda: 75)
    with pytest.raises(SystemExit) as exc:
        cli.main(["run"])
    assert exc.value.code == 75


async def test_offers_without_stock_get_it_from_the_stock_lookup(tmp_path, web):
    """Live CJ product details have no inventories, so every offer arrives with empty stock.
    The pipeline must ask CJ's stock lookup for the offer it uses (once per product, not per
    search result) instead of rejecting every product as 'missing data'."""
    llm, cj, ml = FakeClaude(), FakeCJ(stockless_offers=True), FakeML()
    assert await run_once(tmp_path, llm, cj, ml) == 0
    conn = open_db(tmp_path)
    picks = picks_by_name(conn)
    assert ("Posture Corrector", "US") in picks and ("Cable Organizer", "BR") in picks
    assert picks[("Posture Corrector", "US")]["offer"]["stock_by_country"] == {"CN": 1500}
    assert "missing data" not in report_md(tmp_path)
    assert len(cj.stock_calls) == len(set(cj.stock_calls))  # one lookup per offer used
    assert "V-decoy" not in cj.stock_calls  # never for a search result that was not chosen


# --- competitor prices from public pages (owner decision 2026-12-02) ---------------------

NO_STORES = {"us": [], "br": []}  # no competitor store and no Mercado Livre: every price is an estimate
POSTURE_US, POSTURE_BR = ("Posture Corrector", "US"), ("Posture Corrector", "BR")
CABLE_US, CABLE_BR = ("Cable Organizer", "US"), ("Cable Organizer", "BR")
US_PRICES = [(45.0, "https://www.shop-a.com/p", "USD"), (49.0, "https://shop-b.com/p", "USD")]
BR_PRICES = [(350.0, "https://loja-a.com.br/p", "BRL"), (360.0, "https://loja-b.com.br/p", "BRL")]


async def run_unpriced(tmp_path, llm, **kw):
    return await run_once(tmp_path, llm, FakeCJ(), None, stores=NO_STORES, **kw)


async def test_items_without_a_price_are_researched_and_confirmed_prices_make_proven_picks(tmp_path, web):
    llm = FakeClaude(prices={POSTURE_US: US_PRICES, POSTURE_BR: BR_PRICES})
    assert await run_unpriced(tmp_path, llm) == 0

    # The posture corrector would be Proven with a competitor price, so it is shortlisted too.
    assert sorted(llm.researched) == sorted([POSTURE_US, POSTURE_BR, CABLE_US, CABLE_BR])
    assert sorted(llm.priced) == sorted(llm.researched)
    conn = open_db(tmp_path)
    picks = picks_by_name(conn)
    assert {k: (p["list_name"], p["economics"]["price_source"]) for k, p in picks.items()} == {
        POSTURE_US: ("proven", "competitor_median"), POSTURE_BR: ("proven", "competitor_median"),
        CABLE_US: ("emerging", "fallback"), CABLE_BR: ("emerging", "fallback")}
    us, br = picks[POSTURE_US], picks[POSTURE_BR]
    assert us["economics"]["price"] == 47.0 and br["economics"]["price"] == 355.0
    # 8.00 product + 6.00 shipping + 2.40 duty, plus 9% fees and returns on the confirmed price
    assert us["economics"]["margin"] == pytest.approx(1 - 16.4 / 47.0 - 0.09)
    assert us["ad_test"]["pass_rule"].startswith("Pass if cost per purchase ≤ $26.37")
    assert us["confidence"] != "low" and picks[CABLE_US]["confidence"] == "low"
    # Price pages are evidence for the price; they do not add an independent source by themselves.
    assert set(us["signals"]["providers"]) == {"cj", "youtube", "web"}

    md = report_md(tmp_path)
    assert "median of 2 competitor prices found on public pages" in md
    assert "estimated: 3 x cost" in md
    for _, url, _ in US_PRICES + BR_PRICES:
        assert url in md
    for line in ("- Qualified for a list: 2", "- Would qualify with a confirmed competitor price: 2",
                 "- Shortlisted: 4", "- Researched: 4", "- Priced from public pages: 2", "- Dropped at repricing: 0",
                 "- Kept by the critic: 4", "- Picked: 4"):
        assert line in md.splitlines(), line
    assert "- Competitor prices from public pages: 4 accepted, 0 rejected" in md.splitlines()
    assert "Web searches used: 15" in md  # 3 to collect, 1 per price check, 2 per deep dive


async def test_prices_from_one_site_or_invented_prices_confirm_nothing(tmp_path, web):
    one_site = [(45.0, "https://www.shop-a.com/p", "USD"), (49.0, "https://eu.shop-a.com/q", "USD")]
    invented = [(350.0, "https://loja-a.com.br/p", "BRL"), (360.0, "https://loja-b.com.br/p", "BRL", "R$ 1.360,00")]
    llm = FakeClaude(prices={POSTURE_US: one_site, POSTURE_BR: invented})
    assert await run_unpriced(tmp_path, llm) == 0

    assert sorted(llm.criticised) == sorted([CABLE_US, CABLE_BR])  # Opus is not asked about dropped items
    conn = open_db(tmp_path)
    assert set(picks_by_name(conn)) == {CABLE_US, CABLE_BR}
    md = report_md(tmp_path)
    for country in ("US", "BR"):
        assert (f"| Posture Corrector | {country} | Proven and rising | dropped at repricing | "
                "no confirmed competitor price |") in md
    lines = md.splitlines()
    start = lines.index("- Dropped at repricing: 2")
    assert lines[start + 1] == "  - no confirmed competitor price: 2"
    assert ("- Competitor prices from public pages: 3 accepted, 1 rejected (no price data on the page: 1)") in lines
    us_proven = md.split("### Proven and rising", 1)[1].split("### Emerging", 1)[0]
    assert "1 researched for this list, all dropped at repricing" in us_proven
    assert "no competitor price was confirmed" in us_proven and "rejected by the critic" not in us_proven


async def test_a_repriced_item_that_fails_the_margin_never_reaches_the_critic_or_a_list(tmp_path, web):
    cheap = [(30.0, "https://shop-a.com/p", "USD"), (32.0, "https://shop-b.com/p", "USD")]
    llm = FakeClaude(prices={POSTURE_US: cheap, POSTURE_BR: BR_PRICES, CABLE_US: cheap})
    assert await run_unpriced(tmp_path, llm) == 0
    assert sorted(llm.criticised) == sorted([POSTURE_BR, CABLE_BR])
    conn = open_db(tmp_path)
    assert set(picks_by_name(conn)) == {POSTURE_BR, CABLE_BR}
    md = report_md(tmp_path)
    assert "  - margin (at the confirmed competitor price): 2" in md.splitlines()
    assert ("| Cable Organizer | US | Emerging (higher risk) | dropped at repricing | "
            "margin (at the confirmed competitor price) |") in md
    assert "#### " not in md.split("## United States", 1)[1].split("## Brazil", 1)[0]


async def test_brazil_item_rejects_dollar_prices(tmp_path, web):
    dollars = [(45.0, "https://shop-a.com/p", "USD"), (49.0, "https://shop-b.com/p", "USD")]
    llm = FakeClaude(prices={POSTURE_US: US_PRICES, POSTURE_BR: dollars})
    assert await run_unpriced(tmp_path, llm) == 0
    conn = open_db(tmp_path)
    assert POSTURE_US in picks_by_name(conn) and POSTURE_BR not in picks_by_name(conn)
    assert "2 rejected (price in another currency: 2)" in report_md(tmp_path)


async def test_no_critic_call_when_every_item_was_dropped(tmp_path, web, monkeypatch):
    monkeypatch.setitem(WORLD, "Cable Organizer", {**WORLD["Cable Organizer"], "youtube": [12, 6, 5, 4]})
    llm = FakeClaude(forbid={"CriticReply", "ProseReply"})
    assert await run_unpriced(tmp_path, llm) == 0
    assert llm.calls.count("PriceReply") == 4 and "ResearchReply" not in llm.calls  # no deep dive is spent
    assert "- Deep dives: 0" in report_md(tmp_path).splitlines()
    md = report_md(tmp_path)
    assert "- Dropped at repricing: 4" in md.splitlines()
    assert md.count("2 researched for this list, all dropped at repricing") == 2


@pytest.mark.parametrize("limit", ["CriticReply", "ProseReply"])
async def test_resume_gives_the_same_prices_without_asking_research_again(tmp_path, web, monkeypatch, limit):
    prices = {POSTURE_US: US_PRICES, POSTURE_BR: [(350.0, "https://loja-a.com.br/p", "BRL")]}
    other = tmp_path / "uninterrupted"
    other.mkdir()
    assert await run_unpriced(other, FakeClaude(prices=prices)) == 0
    straight = picks_by_name(open_db(other))

    first = FakeClaude(limits={limit: 1}, prices=prices)
    assert await run_unpriced(tmp_path, first) == 75
    assert len(first.priced) == 4 and POSTURE_BR not in first.researched  # one site: no deep dive

    forbid_web(monkeypatch)
    second = FakeClaude(forbid=BEFORE_RESEARCH | {"PriceReply", "ResearchReply"})
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), None, stores=NO_STORES,
                          now=NOW + timedelta(hours=5)) == 0
    assert second.researched == []
    if limit == "CriticReply":
        assert sorted(second.criticised) == sorted([POSTURE_US, CABLE_US, CABLE_BR])
    resumed = picks_by_name(open_db(tmp_path))
    md = report_md(tmp_path)
    assert "- Competitor prices from public pages: 3 accepted, 0 rejected" in md.splitlines()
    assert "| Posture Corrector | BR | Proven and rising | dropped at repricing |" in md

    assert set(resumed) == set(straight) == {POSTURE_US, CABLE_US, CABLE_BR}
    for key in straight:
        assert resumed[key]["economics"] == straight[key]["economics"]
        assert resumed[key]["research"] == straight[key]["research"]


async def test_research_checkpoints_from_before_this_feature_still_resume(tmp_path, web):
    first = FakeClaude(limits={"CriticReply": 1})
    assert await run_once(tmp_path, first, FakeCJ(), FakeML()) == 75
    conn = open_db(tmp_path)
    rows = conn.execute("SELECT seq, json FROM stage_items WHERE stage = 'research'").fetchall()
    assert len(rows) == 4
    with conn:
        for seq, text in rows:
            old = json.loads(text)
            del old["research"]["competitor_prices"], old["prices_rejected"]
            conn.execute("UPDATE stage_items SET json = ? WHERE seq = ?", (json.dumps(old), seq))
    conn.close()
    second = FakeClaude(forbid=BEFORE_RESEARCH | {"ResearchReply"})
    assert await run_once(tmp_path, second, FakeCJ(forbid=True), FakeML(forbid=True),
                          now=NOW + timedelta(hours=5)) == 0
    assert len(picks_by_name(open_db(tmp_path))) == 4


def test_shortlist_keeps_its_ranking_and_cap_with_provisional_items():
    from test_reprice import EMERGING, PROVEN, researched

    def entry(name, prescore, **kw):
        it = researched(**kw).item
        return it.model_copy(update={"prescore": prescore,
                                     "candidate": it.candidate.model_copy(update={"id": name, "name": name})})

    faded = PROVEN.model_copy(update={"youtube_quarters": [3, 6, 5, 4]})  # no list at any price
    scored = [entry("emerging", 50.0, signals=EMERGING), entry("provisional", 70.0, signals=PROVEN),
              entry("faded", 99.0, signals=faded), entry("priced", 60.0, signals=PROVEN, competitor=[45.0])]
    ctx = SimpleNamespace(today=TODAY, settings=Settings())
    assert [it.candidate.name for it in pipeline._shortlist(ctx, scored)] == ["provisional", "priced", "emerging"]
    ctx.settings = Settings(caps=Caps(deep_dives=2))
    assert [it.candidate.name for it in pipeline._shortlist(ctx, scored)] == ["provisional", "priced"]


def test_shortlist_skips_items_researched_in_the_last_days():
    from test_reprice import PROVEN, researched

    def entry(name, prescore):
        it = researched(signals=PROVEN).item
        return it.model_copy(update={"prescore": prescore,
                                     "candidate": it.candidate.model_copy(update={"id": name, "name": name})})

    scored = [entry("old", 90.0), entry("new", 80.0)]
    ctx = SimpleNamespace(today=TODAY, settings=Settings(caps=Caps(deep_dives=1)))
    skip = {db.item_id_of(scored[0])}
    assert [it.candidate.name for it in pipeline._shortlist(ctx, scored, skip)] == ["new"]


async def test_researched_since_lists_other_runs_from_the_last_days(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    ids = {}
    for name, days_ago in (("eight", 8), ("six", 6), ("now", 0)):
        run = db.start_or_resume_run(conn, NOW - timedelta(days=days_ago))
        db.save_items(conn, run.id, "research", [Caps()], ids=[f"{name}:US"])
        db.finish_run(conn, run.id, "done")
        ids[name] = run.id
    since = NOW.date() - timedelta(days=pipeline.RESEARCH_REPEAT_DAYS)
    assert db.researched_since(conn, ids["now"], since) == {"six:US"}  # not its own run, not 8 days ago


async def test_report_shows_saved_pick_ids(tmp_path, web):
    assert await run_once(tmp_path, FakeClaude(), FakeCJ(), FakeML()) == 0
    shown = sorted(int(n) for n in re.findall(r"^#### \d+\. .+ \(pick (\d+)\)$", report_md(tmp_path), re.M))
    conn = open_db(tmp_path)
    assert shown and shown == sorted(i for (i,) in conn.execute("SELECT id FROM picks"))
