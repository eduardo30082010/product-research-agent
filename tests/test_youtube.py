import copy
import json
import traceback
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from pra import http
from pra.http import make_client
from pra.sources.youtube import SEARCH_URL, quarter_counts, youtube_first_seen

# SourceError is looked up as http.SourceError at test time, not imported by name:
# tests/test_http.py reloads pra.http, which replaces the class for every later test.

FIX = Path(__file__).parent / "fixtures"
SEARCH = json.loads((FIX / "youtube_search.json").read_text(encoding="utf-8"))  # documented shape
QUOTA = json.loads((FIX / "youtube_quota_exceeded.json").read_text(encoding="utf-8"))
KEY_INVALID = json.loads((FIX / "youtube_key_invalid.json").read_text(encoding="utf-8"))

TODAY = date(2026, 11, 29)  # a Sunday
KEY = "AIzaFAKE-yt-key-7f3c9e1d-RECOGNISABLE"
QUERY = "posture corrector review"

# Window bounds for TODAY, newest first: [after, before).
WINDOWS = [
    ("2026-08-31T00:00:00Z", "2026-11-29T00:00:00Z"),  # 0-90 days back
    ("2026-06-02T00:00:00Z", "2026-08-31T00:00:00Z"),  # 90-180
    ("2026-03-04T00:00:00Z", "2026-06-02T00:00:00Z"),  # 180-270
    ("2025-11-29T00:00:00Z", "2026-03-04T00:00:00Z"),  # 270-365
]


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(http, "sleep", fake_sleep)


def page(n: int) -> dict:
    """A search.list reply with n video items, built from the fixture's first item."""
    body = copy.deepcopy(SEARCH)
    template = body["items"][0]
    items = []
    for i in range(n):
        item = copy.deepcopy(template)
        item["id"]["videoId"] = f"fixtureVid{i:03d}"
        items.append(item)
    body["items"] = items
    body["pageInfo"]["resultsPerPage"] = n
    return body


def by_window(counts: list[int]):
    """Answer each request by its publishedAfter bound; record the requests in order."""
    asked: list[httpx.Request] = []
    replies = {after: page(n) for (after, _), n in zip(WINDOWS, counts)}

    def answer(request):
        asked.append(request)
        return httpx.Response(200, json=replies[request.url.params["publishedAfter"]])

    route = respx.get(url__startswith=SEARCH_URL).mock(side_effect=answer)
    return route, asked


def leaked(err: BaseException, secret: str) -> bool:
    """True if the secret shows anywhere a log or report could print the error."""
    text = "".join(traceback.format_exception(err))
    return any(secret in s for s in (str(err), repr(err), text, *map(str, err.args)))


async def test_four_windows_newest_first():
    with respx.mock:
        route, asked = by_window([12, 8, 5, 3])
        async with make_client() as c:
            assert await quarter_counts(c, KEY, QUERY, TODAY) == [12, 8, 5, 3]
    assert route.call_count == 4
    bounds = [(r.url.params["publishedAfter"], r.url.params["publishedBefore"]) for r in asked]
    assert bounds == WINDOWS  # requested newest first, with the exact RFC 3339 UTC bounds
    for r in asked:
        p = r.url.params
        assert r.method == "GET"
        assert p["part"] == "snippet" and p["type"] == "video" and p["maxResults"] == "50"
        assert p["q"] == QUERY and p["key"] == KEY


async def test_fixture_reply_counts_its_items():
    with respx.mock:
        respx.get(url__startswith=SEARCH_URL).respond(json=SEARCH)
        async with make_client() as c:
            assert await quarter_counts(c, KEY, QUERY, TODAY) == [3, 3, 3, 3]


async def test_count_is_capped_at_50():
    with respx.mock:
        by_window([60, 50, 0, 1])
        async with make_client() as c:
            assert await quarter_counts(c, KEY, QUERY, TODAY) == [50, 50, 0, 1]


async def test_reply_without_items_counts_zero():
    """YouTube leaves `items` out when nothing matched; that is a real zero, not unknown."""
    empty = {k: v for k, v in SEARCH.items() if k != "items"}
    with respx.mock:
        respx.get(url__startswith=SEARCH_URL).respond(json=empty)
        async with make_client() as c:
            assert await quarter_counts(c, KEY, QUERY, TODAY) == [0, 0, 0, 0]


async def test_quota_exceeded_is_source_error_without_key():
    with respx.mock:
        route = respx.get(url__startswith=SEARCH_URL).respond(403, json=QUOTA)
        async with make_client() as c:
            with pytest.raises(http.SourceError) as err:
                await quarter_counts(c, KEY, QUERY, TODAY)
    assert route.call_count == 1  # 403 is not retried, and the other windows are not asked
    assert err.value.status == 403
    assert err.value.source == "youtube"
    assert "quota" in str(err.value).lower()
    assert not leaked(err.value, KEY)


@pytest.mark.parametrize(
    "reply, calls",
    [
        (httpx.Response(400, json=KEY_INVALID), 1),
        (httpx.Response(500, text="backend error"), 4),  # retried by get_json, then given up
        (httpx.ConnectError("refused"), 4),
    ],
    ids=["key-invalid", "server-error", "unreachable"],
)
async def test_other_failures_are_source_errors_without_key(reply, calls):
    with respx.mock:
        route = respx.get(url__startswith=SEARCH_URL).mock(side_effect=lambda request: _raise_or(reply))
        async with make_client() as c:
            with pytest.raises(http.SourceError) as err:
                await quarter_counts(c, KEY, QUERY, TODAY)
    assert route.call_count == calls
    assert err.value.source == "youtube"
    assert not leaked(err.value, KEY)


def _raise_or(reply):
    if isinstance(reply, Exception):
        raise reply
    return reply


async def test_failure_in_a_later_window_gives_no_partial_counts():
    """A missing window must not read as 0 videos: the whole lookup fails."""
    replies = iter([httpx.Response(200, json=page(7)), httpx.Response(403, json=QUOTA)])
    with respx.mock:
        route = respx.get(url__startswith=SEARCH_URL).mock(side_effect=lambda request: next(replies))
        async with make_client() as c:
            with pytest.raises(http.SourceError):
                await quarter_counts(c, KEY, QUERY, TODAY)
    assert route.call_count == 2


@pytest.mark.parametrize(
    "body",
    [["not", "an", "object"], {"items": "nope"}, {"items": None}, {"unrelated": 1}],
    ids=["list-body", "items-not-list", "items-null", "not-a-search-reply"],
)
async def test_unusable_reply_is_source_error(body):
    with respx.mock:
        respx.get(url__startswith=SEARCH_URL).respond(json=body)
        async with make_client() as c:
            with pytest.raises(http.SourceError) as err:
                await quarter_counts(c, KEY, QUERY, TODAY)
    assert err.value.source == "youtube"


@pytest.mark.parametrize("key", ["", None, "   "])
async def test_missing_key_makes_no_request(key):
    with respx.mock:
        route = respx.get(url__startswith=SEARCH_URL).respond(json=SEARCH)
        async with make_client() as c:
            with pytest.raises(http.SourceError) as err:
                await quarter_counts(c, key, QUERY, TODAY)
    assert route.call_count == 0
    assert "YOUTUBE_API_KEY" in str(err.value)


@pytest.mark.parametrize("query", ["", "   "])
async def test_blank_query_is_a_caller_bug(query):
    with respx.mock:
        route = respx.get(url__startswith=SEARCH_URL).respond(json=SEARCH)
        async with make_client() as c:
            with pytest.raises(ValueError):
                await quarter_counts(c, KEY, query, TODAY)
    assert route.call_count == 0


def test_first_seen():
    assert youtube_first_seen([4, 0, 0, 0], date(2026, 11, 29)) == date(2026, 8, 31)
    assert youtube_first_seen([0, 0, 0, 0], date(2026, 11, 29)) is None


def test_first_seen_is_start_of_oldest_window_with_videos():
    assert youtube_first_seen([9, 0, 2, 0], TODAY) == date(2026, 3, 4)
    assert youtube_first_seen([0, 1, 0, 0], TODAY) == date(2026, 6, 2)
    assert youtube_first_seen([5, 5, 5, 5], TODAY) == date(2025, 11, 29)
    assert youtube_first_seen([0, 0, 0, 1], TODAY) == date(2025, 11, 29)


def test_first_seen_without_counts_is_none():
    assert youtube_first_seen([], TODAY) is None
    assert youtube_first_seen(None, TODAY) is None


@pytest.mark.parametrize("counts", [[1, 2, 3], [1, 2, 3, 4, 5]])
def test_first_seen_rejects_wrong_window_count(counts):
    with pytest.raises(ValueError):
        youtube_first_seen(counts, TODAY)
