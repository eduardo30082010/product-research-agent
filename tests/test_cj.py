import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx

from pra import http
from pra.http import SourceError, make_client
from pra.sources.cj import BASE, CJClient, _product_url, product_id

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
KEY = "CJ0000000@api@fixturekey"
PID = "000B9312-456A-4D31-94BD-B083E2A198E8"
VID = "D4057F56-3F09-4541-8461-9D76D014846D"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def ok(data) -> dict:
    return {"code": 200, "result": True, "message": "Success", "data": data, "requestId": "r"}


def option(name: str, price: float, aging: str) -> dict:
    return {"logisticAging": aging, "logisticPrice": price, "logisticPriceCn": price * 6.5, "logisticName": name}


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(http, "sleep", fake_sleep)
    return slept


@pytest.fixture
def mock():
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        m.post("authentication/getAccessToken", name="token").respond(json=load("cj_token.json"))
        m.post("authentication/refreshAccessToken", name="refresh").respond(json=load("cj_refresh.json"))
        m.get("product/listV2", name="list").respond(json=load("cj_list_v2.json"))
        m.get("product/query", name="detail").respond(json=load("cj_product_query.json"))
        m.get("product/stock/queryByVid", name="stock").respond(json=load("cj_stock_by_vid.json"))
        m.post("logistic/freightCalculate", name="freight").respond(json=load("cj_freight.json"))
        yield m


@pytest.fixture
async def cj(tmp_path):
    async with make_client() as c:
        yield CJClient(c, KEY, token_path=tmp_path / "cj_token.json", now=lambda: NOW)


async def test_cj_search_maps_fixture(mock, cj):
    offers = await cj.search("posture corrector")
    o = offers[0]
    assert o.cj_vid and o.cost_usd > 0
    assert (o.cj_pid, o.cj_vid, o.title) == (PID, VID, "Small trailer model")
    assert o.cost_usd == 58.09 and o.weight_kg == pytest.approx(1.58)
    assert o.stock_by_country == {"CN": 12912}
    assert o.image_url.startswith("https://cf.cjdropshipping.com/")
    assert o.url == f"https://cjdropshipping.com/product/small-trailer-model-p-{PID}.html"
    q = mock["list"].calls.last.request.url.params
    assert (q["keyWord"], q["page"]) == ("posture corrector", "1")
    assert mock["detail"].calls.last.request.url.params["pid"] == PID
    assert mock["list"].calls.last.request.headers["CJ-Access-Token"] == "fixture-access-token-0001"


async def test_cj_missing_weight_is_none(mock, cj):
    """Review Focus 1 input: CJ data without weight maps to None, never a crash or a guess."""
    body = load("cj_product_query.json")
    del body["data"]["productWeight"]
    for v in body["data"]["variants"]:
        del v["variantWeight"]
    mock["detail"].respond(json=body)
    offers = await cj.search("posture corrector")
    assert offers[0].weight_kg is None


async def test_cj_zero_weight_is_none(mock, cj):
    body = load("cj_product_query.json")
    body["data"]["productWeight"] = 0
    body["data"]["variants"][0]["variantWeight"] = 0
    mock["detail"].respond(json=body)
    assert (await cj.search("x"))[0].weight_kg is None


async def test_cj_missing_inventory_is_empty_stock(mock, cj):
    body = load("cj_product_query.json")
    del body["data"]["variants"][0]["inventories"]
    mock["detail"].respond(json=body)
    assert (await cj.search("x"))[0].stock_by_country == {}


async def test_cj_picks_variant_with_most_stock(mock, cj):
    body = load("cj_product_query.json")
    small = copy.deepcopy(body["data"]["variants"][0])
    small.update(vid="SMALL-STOCK", variantSellPrice=40.0)
    small["inventories"][0]["totalInventory"] = 5
    body["data"]["variants"].insert(0, small)
    mock["detail"].respond(json=body)
    assert (await cj.search("x"))[0].cj_vid == VID


async def test_cj_skips_product_whose_detail_fails(mock, cj):
    listing = load("cj_list_v2.json")
    gone = copy.deepcopy(listing["data"]["content"][0]["productList"][0])
    gone["id"] = "GONE-PID"
    listing["data"]["content"][0]["productList"].insert(0, gone)
    mock["list"].respond(json=listing)

    def detail(request):
        if request.url.params["pid"] == "GONE-PID":
            return httpx.Response(200, json={"code": 1602002, "result": False,
                                             "message": "Product has been removed from shelves", "data": None})
        return httpx.Response(200, json=load("cj_product_query.json"))

    mock["detail"].mock(side_effect=detail)
    offers = await cj.search("x")
    assert [o.cj_pid for o in offers] == [PID]
    assert len(cj.errors) == 1 and "GONE-PID" in cj.errors[0]


async def test_cj_newest_lists_a_category_without_details(mock, cj):
    rows = [{"pid": "P1", "productNameEn": "Retractable drying rack", "sellPrice": "7.29 -- 8.33"},
            {"pid": "P2", "productNameEn": None}, {"productNameEn": "No id"}]
    mock.get("product/list").respond(json=ok({"pageNum": 1, "pageSize": 30, "total": 3, "list": rows}))
    assert await cj.newest("CAT-1", (6, 30), 2.0) == [
        ("Retractable drying rack", "https://cjdropshipping.com/product/retractable-drying-rack-p-P1.html")]
    q = mock.calls.last.request.url.params
    assert dict(q) == {"categoryId": "CAT-1", "minPrice": "6", "maxPrice": "30", "pageNum": "1", "pageSize": "60",
                       "orderBy": "createAt", "sort": "desc"}
    assert mock["detail"].call_count == 0


async def test_cj_newest_skips_what_cannot_ship_or_is_too_heavy(mock, cj):
    """Such products never pass the filters, and they would take the places of those that can."""
    def row(pid, codes, grams):
        return {"pid": pid, "productNameEn": pid, "shippingCountryCodes": codes, "productWeight": grams}

    rows = [row("UK", ["GB"], "300.00"), row("HEAVY", ["CN", "CN_US"], "2300.00"), row("OK-1", ["CN", "CN_US"], "2000.00"),
            row("RANGE", ["CN_US", "US"], "100.00-3600.00"), row("UNKNOWN", None, None), row("LATE", ["CN"], "10.00")]
    mock.get("product/list").respond(json=ok({"list": rows}))
    assert [title for title, _ in await cj.newest("CAT-1", (6, 30), 2.0, size=3)] == ["OK-1", "RANGE", "UNKNOWN"]


async def test_cj_product_by_id(mock, cj):
    o = await cj.product(PID)
    assert (o.cj_pid, o.cj_vid, o.cost_usd) == (PID, VID, 58.09)
    assert mock["detail"].calls.last.request.url.params["pid"] == PID and mock["list"].call_count == 0


@pytest.mark.parametrize("code", [1602001, 1602002])
async def test_cj_product_that_is_gone_is_none_not_a_failure(mock, cj, code):
    mock["detail"].respond(json={"code": code, "result": False, "message": "Product not found", "data": None})
    assert await cj.product(PID) is None


async def test_cj_product_failure_raises(mock, cj):
    mock["detail"].respond(json=load("cj_error.json"))
    with pytest.raises(SourceError):
        await cj.product(PID)


async def test_cj_floor_skips_spare_part_variants(mock, cj):
    """Without stock data the cheapest variant wins, and that can be a spare part."""
    body = load("cj_product_query.json")
    part = copy.deepcopy(body["data"]["variants"][0])
    part.update(vid="SPARE-PART", variantSellPrice=0.5)
    body["data"]["variants"].append(part)
    for v in body["data"]["variants"]:
        v["inventories"] = None
    mock["detail"].respond(json=body)
    assert (await cj.product(PID)).cj_vid == "SPARE-PART"
    assert (await cj.product(PID, min_cost=6)).cj_vid == VID
    assert await cj.product(PID, min_cost=60) is None
    assert (await cj.search("x", min_cost=6))[0].cj_vid == VID


async def test_cj_search_sends_the_floor(mock, cj):
    await cj.search("x")
    assert "startSellPrice" not in mock["list"].calls.last.request.url.params
    await cj.search("x", min_cost=6)
    assert mock["list"].calls.last.request.url.params["startSellPrice"] == "6"


def test_product_id_reads_the_link():
    for pid in (PID, "2611300338491634100"):
        assert product_id(_product_url(pid, "Wall-P-Hook p 2")) == pid
    assert product_id("https://cjdropshipping.com/search/yoga.html") is None
    assert product_id("https://shop.example.com/x-p-1.html") is None


async def test_cj_error_code_raises_source_error(mock, cj):
    mock["list"].respond(json=load("cj_error.json"))
    with pytest.raises(SourceError, match="1600100"):
        await cj.search("x")


async def test_cj_rate_code_is_retried(mock, cj, no_wait):
    mock["stock"].mock(side_effect=[
        httpx.Response(200, json={"code": 1600200, "result": False, "message": "Too much request", "data": None}),
        httpx.Response(200, json=load("cj_stock_by_vid.json")),
    ])
    assert await cj.stock(VID) == {"CN": 10877, "US": 36}
    assert 2 in no_wait


async def test_cj_api_key_never_in_error(mock, cj):
    mock["token"].respond(json={"code": 1600005, "result": False, "data": None,
                                "message": f"APIkey is wrong: {KEY}"})
    with pytest.raises(SourceError) as err:
        await cj.stock(VID)
    assert KEY not in str(err.value)


async def test_cj_without_api_key_raises(mock, tmp_path):
    async with make_client() as c:
        cj = CJClient(c, "", token_path=tmp_path / "t.json", now=lambda: NOW)
        with pytest.raises(SourceError, match="CJ_API_KEY"):
            await cj.stock(VID)
    assert mock["token"].call_count == 0


async def test_cj_token_cached_in_file(mock, tmp_path):
    path = tmp_path / "sub" / "cj_token.json"
    async with make_client() as c:
        await CJClient(c, KEY, token_path=path, now=lambda: NOW).stock(VID)
        await CJClient(c, KEY, token_path=path, now=lambda: NOW).stock(VID)
    assert mock["token"].call_count == 1
    assert json.loads(path.read_text(encoding="utf-8"))["accessToken"] == "fixture-access-token-0001"
    assert mock["stock"].calls.last.request.headers["CJ-Access-Token"] == "fixture-access-token-0001"


async def test_cj_expired_access_token_is_refreshed(mock, tmp_path):
    path = tmp_path / "cj_token.json"
    path.write_text(json.dumps({
        "accessToken": "old", "accessTokenExpiryDate": "2026-11-29T11:30:00+00:00",
        "refreshToken": "fixture-refresh-token-0001", "refreshTokenExpiryDate": "2027-05-28T09:16:33+08:00",
    }), encoding="utf-8")
    async with make_client() as c:
        await CJClient(c, KEY, token_path=path, now=lambda: NOW).stock(VID)
    assert mock["refresh"].call_count == 1 and mock["token"].call_count == 0
    assert json.loads(mock["refresh"].calls.last.request.content) == {"refreshToken": "fixture-refresh-token-0001"}
    assert mock["stock"].calls.last.request.headers["CJ-Access-Token"] == "fixture-access-token-0002"
    assert json.loads(path.read_text(encoding="utf-8"))["accessToken"] == "fixture-access-token-0002"


async def test_cj_rejected_token_reauthenticates_once(mock, tmp_path):
    path = tmp_path / "cj_token.json"
    path.write_text(json.dumps({
        "accessToken": "revoked", "accessTokenExpiryDate": "2027-05-28T09:16:33+08:00",
        "refreshToken": "r", "refreshTokenExpiryDate": "2027-05-28T09:16:33+08:00",
    }), encoding="utf-8")
    mock["stock"].mock(side_effect=[
        httpx.Response(200, json={"code": 1600001, "result": False, "message": "Invalid API key or access token",
                                  "data": None}),
        httpx.Response(200, json=load("cj_stock_by_vid.json")),
    ])
    async with make_client() as c:
        assert await CJClient(c, KEY, token_path=path, now=lambda: NOW).stock(VID) == {"CN": 10877, "US": 36}
    assert mock["token"].call_count == 1
    assert mock["stock"].calls.last.request.headers["CJ-Access-Token"] == "fixture-access-token-0001"


async def test_cj_stock_maps_fixture(mock, cj):
    assert await cj.stock(VID) == {"CN": 10877, "US": 36}
    assert mock["stock"].calls.last.request.url.params["vid"] == VID


async def test_cj_freight_cheapest_within_limit(mock, cj):
    f = await cj.freight(VID, "US", stock={"CN": 12912})
    assert (f.country, f.cost_usd, f.days_max, f.ships_from) == ("US", 4.71, 5, "CN")
    body = json.loads(mock["freight"].calls.last.request.content)
    assert body == {"startCountryCode": "CN", "endCountryCode": "US", "products": [{"quantity": 1, "vid": VID}]}
    assert mock["stock"].call_count == 0


async def test_cj_freight_falls_back_to_fastest(mock, cj):
    mock["freight"].respond(json=ok([option("Slow", 1.0, "15-25"), option("Less slow", 3.0, "12-14")]))
    f = await cj.freight(VID, "US", stock={"CN": 500})
    assert (f.cost_usd, f.days_max, f.ships_from) == (3.0, 14, "CN")


async def test_cj_freight_from_brazil_warehouse_with_stock(mock, cj):
    def answer(request):
        start = json.loads(request.content)["startCountryCode"]
        if start == "BR":
            return httpx.Response(200, json=ok([option("Correios", 3.10, "3-8")]))
        return httpx.Response(200, json=ok([option("CJPacket Ordinary", 6.80, "9-15")]))

    mock["freight"].mock(side_effect=answer)
    f = await cj.freight(VID, "BR", stock={"CN": 100, "BR": 300})
    assert (f.cost_usd, f.days_max, f.ships_from) == (3.10, 8, "BR")
    assert mock["freight"].call_count == 2


async def test_cj_freight_without_brazil_stock_ships_from_abroad(mock, cj):
    mock["freight"].respond(json=ok([option("CJPacket Ordinary", 6.80, "9-15")]))
    f = await cj.freight(VID, "BR", stock={"CN": 100, "BR": 0})
    assert (f.cost_usd, f.days_max, f.ships_from) == (6.80, 15, "CN")
    assert mock["freight"].call_count == 1


async def test_cj_freight_without_options_is_unknown(mock, cj):
    mock["freight"].respond(json=ok([]))
    f = await cj.freight(VID, "US", stock={"CN": 100})
    assert (f.cost_usd, f.days_max, f.ships_from) == (None, None, "CN")


async def test_cj_freight_looks_up_stock_when_not_given(mock, cj):
    f = await cj.freight(VID, "US")  # stock fixture: CN 10877, US 36 (below min_stock 200)
    assert mock["stock"].call_count == 1
    starts = [json.loads(c.request.content)["startCountryCode"] for c in mock["freight"].calls]
    assert starts == ["CN"]
    assert (f.cost_usd, f.days_max, f.ships_from) == (4.71, 5, "CN")


def by_start(quotes: dict[str, list[dict]]):
    """A freightCalculate side effect that answers per startCountryCode."""
    def answer(request):
        return httpx.Response(200, json=ok(quotes[json.loads(request.content)["startCountryCode"]]))
    return answer


@pytest.mark.parametrize("country", ["US", "BR"])
async def test_cj_freight_ignores_token_local_stock(mock, cj, country):
    """A local warehouse below min_stock must not become ships_from: the stock filter would reject it."""
    mock["freight"].mock(side_effect=by_start({
        country: [option("Local", 3.00, "2-5")],
        "CN": [option("CJPacket", 4.71, "7-10")],
    }))
    f = await cj.freight(VID, country, stock={"CN": 10877, country: 3 if country == "BR" else 36})
    assert (f.cost_usd, f.days_max, f.ships_from) == (4.71, 10, "CN")
    starts = [json.loads(c.request.content)["startCountryCode"] for c in mock["freight"].calls]
    assert starts == ["CN"]


async def test_cj_freight_local_stock_at_min_stock_is_quoted(mock, cj):
    mock["freight"].mock(side_effect=by_start({
        "US": [option("Local", 3.00, "2-5")],
        "CN": [option("CJPacket", 4.71, "7-10")],
    }))
    f = await cj.freight(VID, "US", stock={"CN": 10877, "US": 200})
    assert (f.cost_usd, f.days_max, f.ships_from) == (3.00, 5, "US")


async def test_cj_freight_min_stock_is_configurable(mock, tmp_path):
    async with make_client() as c:
        cj = CJClient(c, KEY, token_path=tmp_path / "t.json", min_stock=30, now=lambda: NOW)
        mock["freight"].mock(side_effect=by_start({
            "US": [option("Local", 3.00, "2-5")],
            "CN": [option("CJPacket", 4.71, "7-10")],
        }))
        f = await cj.freight(VID, "US", stock={"CN": 10877, "US": 36})
    assert f.ships_from == "US"


async def test_cj_freight_prefers_start_with_enough_stock(mock, cj):
    """CN is cheaper but holds too few units; the stocked US warehouse is the one that can sell."""
    mock["freight"].mock(side_effect=by_start({
        "US": [option("Local", 6.00, "2-5")],
        "CN": [option("CJPacket", 3.00, "7-10")],
    }))
    f = await cj.freight(VID, "US", stock={"CN": 5, "US": 500})
    assert (f.cost_usd, f.days_max, f.ships_from) == (6.00, 5, "US")


async def test_cj_freight_brazil_prefers_local_warehouse_over_cheaper_import(mock, cj):
    """From CN, Brazil adds 60% import tax and 17% ICMS on product + shipping; from BR, neither."""
    mock["freight"].mock(side_effect=by_start({
        "BR": [option("Correios", 8.00, "3-8")],
        "CN": [option("CJPacket Ordinary", 5.00, "9-15")],
    }))
    f = await cj.freight(VID, "BR", stock={"CN": 10877, "BR": 500})
    assert (f.cost_usd, f.days_max, f.ships_from) == (8.00, 8, "BR")


async def test_cj_freight_brazil_local_too_slow_falls_back_to_import(mock, cj):
    mock["freight"].mock(side_effect=by_start({
        "BR": [option("Correios slow", 2.00, "16-20")],
        "CN": [option("CJPacket Ordinary", 5.00, "9-15")],
    }))
    f = await cj.freight(VID, "BR", stock={"CN": 10877, "BR": 500})
    assert (f.cost_usd, f.days_max, f.ships_from) == (5.00, 15, "CN")
