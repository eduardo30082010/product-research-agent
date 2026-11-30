import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from pra import http
from pra.config import DEFAULT_SETTINGS_PATH, load_settings
from pra.http import make_client
from pra.models import MLItem
from pra.sources.mercadolivre import BASE, MLClient

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
CLIENT_ID = "1234567890123456"
SECRET = "fixtureClientSecretValue0001"
ENV_REFRESH = "TG-envrefresh0001-1234567"
NEW_ACCESS = "APP_USR-0000000000000000-112912-fixtureaccess0002-1234567"
NEW_REFRESH = "TG-fixturerefresh0002-1234567"
UNAUTHORIZED = {"message": "invalid access token", "error": "not_found", "status": 401, "cause": []}


def load(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def write_token(path: Path, access: str, refresh: str, expires_at: datetime) -> None:
    path.write_text(json.dumps({"access_token": access, "refresh_token": refresh,
                                "expires_at": expires_at.isoformat()}), encoding="utf-8")


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(http, "sleep", fake_sleep)


@pytest.fixture
def mock():
    with respx.mock(base_url=BASE, assert_all_called=False) as m:
        m.post("oauth/token", name="oauth").respond(json=load("ml_token.json"))
        m.get("trends/MLB/MLB1574", name="trends").respond(json=load("ml_trends_MLB1574.json"))
        m.get("sites/MLB/search", name="search").respond(json=load("ml_search.json"))
        yield m


@pytest.fixture
async def client():
    async with make_client() as c:
        yield c


def ml(client, tmp_path, *, refresh=ENV_REFRESH, now=NOW, client_id=CLIENT_ID, secret=SECRET) -> MLClient:
    return MLClient(client, client_id, secret, refresh, token_path=tmp_path / "ml_token.json", now=lambda: now)


def secrets_in(text: str) -> list[str]:
    return [s for s in (SECRET, ENV_REFRESH, NEW_ACCESS, NEW_REFRESH, "APP_USR-old", "TG-file") if s in text]


async def test_ml_token_refresh_then_trends(mock, client, tmp_path):
    """Plan test: a 401 on the cached token refreshes once, then trends returns 3 phrases."""
    write_token(tmp_path / "ml_token.json", "APP_USR-old", "TG-file", NOW + timedelta(hours=3))
    mock["trends"].mock(side_effect=[
        httpx.Response(401, json=UNAUTHORIZED),
        httpx.Response(200, json=load("ml_trends_MLB1574.json")),
    ])
    c = ml(client, tmp_path)
    assert await c.trends("MLB1574") == ["cadeira escritorio", "guarda roupa", "torneira banheiro"]
    assert mock["oauth"].call_count == 1
    assert form(mock["oauth"].calls.last.request) == {
        "grant_type": "refresh_token", "client_id": CLIENT_ID, "client_secret": SECRET, "refresh_token": "TG-file",
    }
    first, second = (call.request.headers["Authorization"] for call in mock["trends"].calls)
    assert (first, second) == ("Bearer APP_USR-old", f"Bearer {NEW_ACCESS}")
    assert c.errors == []


async def test_ml_unavailable_returns_empty_and_logs(mock, client, tmp_path):
    """Plan test: a 403 endpoint returns [] and records one redacted error."""
    mock["trends"].respond(403, json=load("ml_forbidden.json"))
    c = ml(client, tmp_path)
    assert await c.trends("MLB1574") == []
    assert len(c.errors) == 1
    assert "trends" in c.errors[0] and "403" in c.errors[0]
    assert secrets_in(c.errors[0]) == []


async def test_ml_refresh_rotation_is_persisted_and_preferred(mock, client, tmp_path):
    """ML refresh tokens are single use: the newest one is saved and used on the next run."""
    await ml(client, tmp_path).trends("MLB1574")
    assert form(mock["oauth"].calls.last.request)["refresh_token"] == ENV_REFRESH
    saved = json.loads((tmp_path / "ml_token.json").read_text(encoding="utf-8"))
    assert saved["access_token"] == NEW_ACCESS and saved["refresh_token"] == NEW_REFRESH
    assert datetime.fromisoformat(saved["expires_at"]) == NOW + timedelta(seconds=21600)

    later = NOW + timedelta(hours=7)  # access token expired; .env still holds the used token
    await ml(client, tmp_path, now=later).trends("MLB1574")
    assert mock["oauth"].call_count == 2
    assert form(mock["oauth"].calls.last.request)["refresh_token"] == NEW_REFRESH


async def test_ml_fresh_cached_access_token_skips_refresh(mock, client, tmp_path):
    write_token(tmp_path / "ml_token.json", "APP_USR-old", "TG-file", NOW + timedelta(hours=1))
    c = ml(client, tmp_path)
    await c.trends("MLB1574")
    await c.trends("MLB1574")
    assert mock["oauth"].call_count == 0
    assert mock["trends"].calls.last.request.headers["Authorization"] == "Bearer APP_USR-old"


async def test_ml_token_near_expiry_is_refreshed_first(mock, client, tmp_path):
    write_token(tmp_path / "ml_token.json", "APP_USR-old", "TG-file", NOW + timedelta(minutes=2))
    await ml(client, tmp_path).trends("MLB1574")
    assert mock["oauth"].call_count == 1
    assert mock["trends"].call_count == 1
    assert mock["trends"].calls.last.request.headers["Authorization"] == f"Bearer {NEW_ACCESS}"


async def test_ml_401_after_refresh_returns_empty(mock, client, tmp_path):
    mock["trends"].respond(401, json=UNAUTHORIZED)
    c = ml(client, tmp_path)
    assert await c.trends("MLB1574") == []
    assert mock["oauth"].call_count == 2  # first token, then one forced refresh after the 401
    assert mock["trends"].call_count == 2
    assert len(c.errors) == 1 and "401" in c.errors[0]


async def test_ml_404_returns_empty(mock, client, tmp_path):
    mock.get("trends/MLB/MLB0", name="missing").respond(404, json={"message": "not found", "status": 404})
    c = ml(client, tmp_path)
    assert await c.trends("MLB0") == []
    assert len(c.errors) == 1 and "404" in c.errors[0]


async def test_ml_forbidden_endpoint_is_not_called_again(mock, client, tmp_path):
    """A 403 is a policy denial for the whole endpoint; later searches skip the request."""
    mock["search"].respond(403, json=load("ml_forbidden.json"))
    c = ml(client, tmp_path)
    assert await c.search("organizador de gaveta") == []
    assert await c.search("suporte celular") == []
    assert mock["search"].call_count == 1
    assert len(c.errors) == 1


async def test_ml_search_maps_fixture(mock, client, tmp_path):
    items = await ml(client, tmp_path).search("organizador de gaveta", limit=5)
    assert items == [
        MLItem(title="Organizador De Gaveta Multiuso Kit 6 Peças", price_brl=89.9, sold=500,
               url="https://produto.mercadolivre.com.br/MLB-0000000001-organizador-de-gaveta-multiuso-kit-6-pecas-_JM"),
        MLItem(title="Divisória Organizadora Para Gaveta Ajustável", price_brl=129.0, sold=None,
               url="https://produto.mercadolivre.com.br/MLB-0000000002-divisoria-organizadora-para-gaveta-ajustavel-_JM"),
    ]  # no price and non-BRL results are skipped; a missing sold_quantity is None, not 0
    q = mock["search"].calls.last.request.url.params
    assert (q["q"], q["limit"]) == ("organizador de gaveta", "5")


async def test_ml_search_limit_is_capped(mock, client, tmp_path):
    await ml(client, tmp_path).search("x", limit=500)
    assert mock["search"].calls.last.request.url.params["limit"] == "50"


async def test_ml_blank_query_makes_no_request(mock, client, tmp_path):
    assert await ml(client, tmp_path).search("  ") == []
    assert mock["search"].call_count == 0 and mock["oauth"].call_count == 0


async def test_ml_refresh_rejected_raises_once_without_secrets(mock, client, tmp_path):
    mock["oauth"].respond(400, json=load("ml_invalid_grant.json"))
    c = ml(client, tmp_path)
    with pytest.raises(http.SourceError) as err:
        await c.trends("MLB1574")
    assert "refresh" in str(err.value).lower() and secrets_in(str(err.value)) == []
    with pytest.raises(http.SourceError):
        await c.search("x")
    assert mock["oauth"].call_count == 1  # a rejected grant is not retried on every call
    assert mock["trends"].call_count == 0 and mock["search"].call_count == 0


async def test_ml_stale_saved_token_falls_back_to_env_token(mock, client, tmp_path):
    """Owner re-authorised and put a new token in .env: the stale saved one must not block the run."""
    write_token(tmp_path / "ml_token.json", "APP_USR-old", "TG-file", NOW - timedelta(hours=1))

    def oauth(request):
        if form(request)["refresh_token"] == "TG-file":
            return httpx.Response(400, json=load("ml_invalid_grant.json"))
        return httpx.Response(200, json=load("ml_token.json"))

    mock["oauth"].mock(side_effect=oauth)
    c = ml(client, tmp_path)
    assert len(await c.trends("MLB1574")) == 3
    assert [form(call.request)["refresh_token"] for call in mock["oauth"].calls] == ["TG-file", ENV_REFRESH]
    assert json.loads((tmp_path / "ml_token.json").read_text(encoding="utf-8"))["refresh_token"] == NEW_REFRESH


async def test_ml_missing_credentials_raises_without_request(mock, client, tmp_path):
    c = ml(client, tmp_path, client_id="", secret="", refresh="")
    with pytest.raises(http.SourceError, match="ML_CLIENT_ID"):
        await c.trends("MLB1574")
    assert mock["oauth"].call_count == 0 and mock["trends"].call_count == 0


async def test_ml_outage_raises_source_error(mock, client, tmp_path):
    write_token(tmp_path / "ml_token.json", "APP_USR-old", "TG-file", NOW + timedelta(hours=1))
    mock["trends"].respond(503)
    c = ml(client, tmp_path)
    with pytest.raises(http.SourceError) as err:
        await c.trends("MLB1574")
    assert err.value.source == "mercadolivre"
    assert mock["trends"].call_count == 4


async def test_ml_unexpected_reply_raises_source_error(mock, client, tmp_path):
    mock["trends"].respond(json={"unexpected": True})
    with pytest.raises(http.SourceError):
        await ml(client, tmp_path).trends("MLB1574")


async def test_ml_concurrent_calls_refresh_once(mock, client, tmp_path):
    """A refresh token works once; two parallel calls must not both spend it."""
    async def slow_oauth(request):
        await asyncio.sleep(0.01)  # yield, so the second call runs while the first refresh is in flight
        return httpx.Response(200, json=load("ml_token.json"))

    mock["oauth"].mock(side_effect=slow_oauth)
    c = ml(client, tmp_path)
    results = await asyncio.gather(c.trends("MLB1574"), c.search("organizador"))
    assert len(results[0]) == 3 and len(results[1]) == 2
    assert mock["oauth"].call_count == 1


async def test_ml_token_save_failure_is_noted(mock, client, tmp_path):
    blocked = tmp_path / "is_a_folder"
    blocked.mkdir()
    c = MLClient(client, CLIENT_ID, SECRET, ENV_REFRESH, token_path=blocked, now=lambda: NOW)
    assert len(await c.trends("MLB1574")) == 3
    assert len(c.errors) == 1 and "could not save" in c.errors[0]
    assert secrets_in(c.errors[0]) == []
    assert not (tmp_path / "is_a_folder.tmp").exists()


def test_settings_have_ml_category_ids():
    cats = load_settings(DEFAULT_SETTINGS_PATH).mercadolivre_categories
    assert set(cats) == {"home", "fitness", "electronics_accessory"}
    assert all(re.fullmatch(r"MLB\d+", v) for v in cats.values())
