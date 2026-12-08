from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
import respx

from brand import inspiration
from brand.inputs import brief_from
from brand.models import CompetitorPage, StoreSignals
from brand.shots import ShotError
from pra import http
from test_brand_inputs import sample_pick



@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(http, "sleep", no_sleep)


def _ld(*blocks: str) -> str:
    scripts = "".join(f'<script type="application/ld+json">{b}</script>' for b in blocks)
    return f"<html><head>{scripts}</head><body></body></html>"


def _product(rating: dict) -> str:
    return json.dumps({"@context": "https://schema.org", "@type": "Product", "name": "Tray",
                       "aggregateRating": {"@type": "AggregateRating", **rating}})


# --- review_count ---

def test_review_count_reads_aggregate_rating():
    assert inspiration.review_count(_ld(_product({"ratingValue": 4.6, "reviewCount": 312}))) == 312


def test_review_count_rating_count_fallback():
    assert inspiration.review_count(_ld(_product({"ratingValue": 4.6, "ratingCount": 88}))) == 88


def test_review_count_string_with_thousands():
    assert inspiration.review_count(_ld(_product({"reviewCount": "1,234"}))) == 1234


def test_review_count_in_graph():
    block = json.dumps({"@graph": [{"@type": "Organization"}, json.loads(_product({"reviewCount": 9}))]})
    assert inspiration.review_count(_ld(block)) == 9


def test_review_count_none_without_product():
    assert inspiration.review_count(_ld(json.dumps({"@type": "Organization", "name": "Shop"}))) is None
    assert inspiration.review_count("<html></html>") is None


def test_review_count_broken_json_block_is_skipped():
    assert inspiration.review_count(_ld("{not json", _product({"reviewCount": 41}))) == 41


# --- domain_created ---

@respx.mock
async def test_domain_created_from_rdap():
    respx.get("https://rdap.org/domain/deskhaven.com").respond(
        200, json={"events": [{"eventAction": "registration", "eventDate": "2019-03-04T10:00:00Z"}]})
    async with http.make_client() as client:
        assert await inspiration.domain_created(client, "deskhaven.com") == date(2019, 3, 4)


@respx.mock
async def test_domain_created_unknown_on_404():
    respx.get("https://rdap.org/domain/deskhaven.com").respond(404)
    async with http.make_client() as client:
        assert await inspiration.domain_created(client, "deskhaven.com") is None


@respx.mock
async def test_domain_created_unknown_on_timeout():
    respx.get("https://rdap.org/domain/deskhaven.com").mock(side_effect=httpx.ConnectTimeout("slow"))
    async with http.make_client() as client:
        assert await inspiration.domain_created(client, "deskhaven.com") is None


# --- rank ---

def _store(site, *, loaded=True, reviews=None, created=None):
    return StoreSignals(site=site, home_url=f"https://{site}/", product_url=None, reviews=reviews,
                        domain_created=created, loaded=loaded)


def test_rank_order():
    stores = [_store("down.com", loaded=False, reviews=5000),
              _store("few.com", reviews=50),
              _store("young.com", reviews=900, created=date(2024, 1, 1)),
              _store("old.com", reviews=900, created=date(2015, 1, 1)),
              _store("unknown.com")]
    assert [s.site for s in inspiration.rank(stores)] == ["old.com", "young.com", "few.com", "unknown.com",
                                                          "down.com"]


# --- collect ---

PAGE = _ld(_product({"reviewCount": 120}))


def _brief(urls: list[str]):
    pages = [CompetitorPage(url=u, provider="shopify") for u in urls]
    pages.append(CompetitorPage(url="https://produto.mercadolivre.com.br/MLB-1-x", provider="mercadolivre"))
    return brief_from([(1, sample_pick())], "b1-x").model_copy(update={"competitor_pages": pages})


def _shooter(calls):
    async def shoot(url, out, *, size):
        calls.append((url, out.name, size))
        return out
    return shoot


@respx.mock
async def test_collect_groups_by_site_and_caps_requests(tmp_path):
    urls = [f"https://www.shop{i}.com/products/tray" for i in range(7)] + ["https://shop0.com/products/other"]
    pages = respx.get(url__regex=r"https://(www\.)?shop\d\.com/.*").respond(
        200, html=PAGE, headers={"content-type": "text/html"})
    rdap = respx.get(url__startswith="https://rdap.org/").respond(404)
    ml = respx.get(url__startswith="https://produto.mercadolivre.com.br/").respond(200, html="")
    async with http.make_client() as client:
        result = await inspiration.collect(client, _brief(urls), tmp_path, shooter=_shooter([]))
    assert [s.site for s in result.stores] == [f"shop{i}.com" for i in range(5)]
    assert pages.call_count == inspiration.MAX_STORES * inspiration.PAGES_PER_STORE
    assert rdap.call_count == inspiration.MAX_STORES
    assert ml.call_count == 0
    assert all(s.reviews == 120 for s in result.stores)


@respx.mock
async def test_collect_store_with_429_kept_unloaded(tmp_path):
    urls = ["https://busy.com/products/tray", "https://calm.com/products/tray"]
    respx.get(url__startswith="https://busy.com/").respond(429)
    respx.get(url__startswith="https://calm.com/").respond(200, html=PAGE, headers={"content-type": "text/html"})
    respx.get(url__startswith="https://rdap.org/").respond(404)
    async with http.make_client() as client:
        result = await inspiration.collect(client, _brief(urls), tmp_path, shooter=_shooter([]))
    assert [(s.site, s.loaded) for s in result.stores] == [("calm.com", True), ("busy.com", False)]
    assert result.note == ""


@respx.mock
async def test_collect_no_store_loads(tmp_path):
    respx.get(url__startswith="https://busy.com/").respond(429)
    respx.get(url__startswith="https://rdap.org/").respond(404)
    async with http.make_client() as client:
        result = await inspiration.collect(client, _brief(["https://busy.com/products/tray"]), tmp_path,
                                           shooter=_shooter([]))
    assert [s.loaded for s in result.stores] == [False]
    assert result.note == "No inspiration store could be read; directions will use the brief only."
    assert json.loads((tmp_path / "signals.json").read_text(encoding="utf-8"))["note"] == result.note


@respx.mock
async def test_collect_screenshots_top_stores(tmp_path):
    urls = ["https://calm.com/products/tray", "https://busy.com/products/tray"]
    respx.get(url__startswith="https://busy.com/").respond(429)
    respx.get(url__startswith="https://calm.com/").respond(200, html=PAGE, headers={"content-type": "text/html"})
    respx.get(url__startswith="https://rdap.org/").respond(404)
    calls = []
    async with http.make_client() as client:
        result = await inspiration.collect(client, _brief(urls), tmp_path, shooter=_shooter(calls))
    assert sorted(name for _, name, _ in calls) == [
        "calm.com-home-desktop.png", "calm.com-home-mobile.png",
        "calm.com-product-desktop.png", "calm.com-product-mobile.png"]
    assert len(result.stores[0].shots) == 4


@respx.mock
async def test_collect_failed_shot_is_skipped(tmp_path):
    respx.get(url__startswith="https://calm.com/").respond(200, html=PAGE, headers={"content-type": "text/html"})
    respx.get(url__startswith="https://rdap.org/").respond(404)

    async def broken(url, out, *, size):
        raise ShotError(f"{url}: timeout")
    async with http.make_client() as client:
        result = await inspiration.collect(client, _brief(["https://calm.com/products/tray"]), tmp_path,
                                           shooter=broken)
    assert result.stores[0].loaded and result.stores[0].shots == []


@respx.mock
async def test_collect_keeps_each_myshopify_store_apart(tmp_path):
    urls = ["https://alpha.myshopify.com/products/tray", "https://beta.myshopify.com/products/tray"]
    respx.get(url__regex=r"https://(alpha|beta)\.myshopify\.com/.*").respond(
        200, html=PAGE, headers={"content-type": "text/html"})
    rdap = respx.get(url__startswith="https://rdap.org/").respond(
        200, json={"events": [{"eventAction": "registration", "eventDate": "2006-01-01T00:00:00Z"}]})
    calls = []
    async with http.make_client() as client:
        result = await inspiration.collect(client, _brief(urls), tmp_path, shooter=_shooter(calls))
    assert sorted(s.site for s in result.stores) == ["alpha.myshopify.com", "beta.myshopify.com"]
    assert all(s.domain_created is None for s in result.stores)  # myshopify.com's age says nothing
    assert rdap.call_count == 0
    assert len({name for _, name, _ in calls}) == len(calls)
