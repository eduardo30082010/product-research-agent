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
from pra.sources.youtube import SEARCH_URL, quarter_counts, relevance_terms, youtube_first_seen

# SourceError is looked up as http.SourceError at test time, not imported by name:
# tests/test_http.py reloads pra.http, which replaces the class for every later test.

FIX = Path(__file__).parent / "fixtures"
SEARCH = json.loads((FIX / "youtube_search.json").read_text(encoding="utf-8"))  # documented shape
QUOTA = json.loads((FIX / "youtube_quota_exceeded.json").read_text(encoding="utf-8"))
KEY_INVALID = json.loads((FIX / "youtube_key_invalid.json").read_text(encoding="utf-8"))

TODAY = date(2026, 11, 29)  # a Sunday
KEY = "AIzaFAKE-yt-key-7f3c9e1d-RECOGNISABLE"
QUERY = "posture corrector"  # the pipeline searches the product name (stages.track.youtube_query)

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
    return by_window_body([page(n) for n in counts])


def by_window_body(bodies: list[dict]):
    """Answer each window's request (found by its publishedAfter bound) with its body, newest first."""
    asked: list[httpx.Request] = []
    replies = {after: body for (after, _), body in zip(WINDOWS, bodies, strict=True)}

    def answer(request):
        asked.append(request)
        return httpx.Response(200, json=replies[request.url.params["publishedAfter"]])

    route = respx.get(url__startswith=SEARCH_URL).mock(side_effect=answer)
    return route, asked


def video(title, published="2026-11-20T15:04:11Z", n: int = 0) -> dict:
    """One search.list result shaped like the fixture's first item. published None leaves it out."""
    item = copy.deepcopy(SEARCH["items"][0])
    item["id"]["videoId"] = f"fixtureVid{n:03d}"
    item["snippet"]["title"] = title
    if published is None:
        del item["snippet"]["publishedAt"]
    else:
        item["snippet"]["publishedAt"] = published
    return item


def reply(items: list) -> dict:
    """A search.list reply holding these results."""
    body = copy.deepcopy(SEARCH)
    body["items"] = items
    body["pageInfo"]["resultsPerPage"] = len(items)
    return body


EMPTY = reply([])


async def counts_for(bodies: list[dict], query: str = QUERY) -> list[int]:
    with respx.mock:
        by_window_body(bodies)
        async with make_client() as c:
            return await quarter_counts(c, KEY, query, TODAY)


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
        # Newest first, so a full page covers the newest part of its window; English results.
        assert p["order"] == "date" and p["relevanceLanguage"] == "en"


async def test_fixture_reply_counts_its_items():
    with respx.mock:
        respx.get(url__startswith=SEARCH_URL).respond(json=SEARCH)
        async with make_client() as c:
            assert await quarter_counts(c, KEY, QUERY, TODAY) == [3, 3, 3, 3]


# --- review finding I3: a full page (50 results) is scaled to relevant videos per 90 days ---


async def test_full_page_is_scaled_to_videos_per_90_days():
    """50 results fill the page before the window ends, so the page's time span gives the rate.

    Results come newest first. The newest window ends on 2026-11-29 and its oldest result is from
    2026-10-30, so the page covers 30 days: 40 relevant videos in 30 days are 120 per 90 days.
    Window 1 ends on 2026-08-31: 50 relevant videos back to 2026-07-17 (45 days) are 100.
    """
    newest = [video(f"Posture corrector review {i}", "2026-11-20T10:00:00Z", i) for i in range(40)]
    newest += [video(f"Garden hose unboxing {i}", "2026-11-05T10:00:00Z", i) for i in range(40, 49)]
    newest.append(video("Garden hose unboxing 49", "2026-10-30T08:00:00Z", 49))
    older = [video(f"My posture corrector, week {i}", "2026-08-01T10:00:00Z", i) for i in range(49)]
    older.append(video("My posture corrector, week 49", "2026-07-17T23:59:59Z", 49))
    assert await counts_for([reply(newest), reply(older), EMPTY, EMPTY]) == [120, 100, 0, 0]


async def test_short_page_counts_its_relevant_titles():
    """Fewer than 50 results hold the whole window: the value is the relevant count."""
    items = [video(f"Posture corrector day {i}", n=i) for i in range(9)]
    items += [video(f"Yoga mat review {i}", n=i) for i in range(9, 12)]
    assert await counts_for([reply(items), page(3), EMPTY, EMPTY]) == [9, 3, 0, 0]


async def test_full_page_without_readable_dates_counts_relevant_titles():
    items = [video(f"Posture corrector {i}", None, i) for i in range(20)]
    items += [video(f"Posture corrector {i}", "last Tuesday", i) for i in range(20, 40)]
    items += [video(f"Garden hose {i}", None, i) for i in range(40, 48)]
    items.append(video("Garden hose 48", "0001-01-01T00:00:00+05:00", 48))  # before year 1 in UTC
    items.append(video("Garden hose 49", 1764000000, 49))  # not a string
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY]) == [40, 0, 0, 0]


async def test_full_page_span_runs_to_the_oldest_readable_date():
    items = [video(f"Posture corrector {i}", None, i) for i in range(48)]
    items.append(video("Posture corrector 48", "2026-11-19T23:00:00+00:00", 48))
    # 2026-11-14 03:00 in UTC: 15 days before the window end, so 50 relevant are 300 per 90 days.
    items.append(video("Posture corrector 49", "2026-11-13T22:00:00.250-05:00", 49))
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY]) == [300, 0, 0, 0]


async def test_full_page_span_is_at_least_one_day():
    items = [video(f"Posture corrector {i}", "2026-11-29T00:00:00Z", i) for i in range(50)]  # on the bound
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY]) == [4500, 0, 0, 0]


async def test_titles_are_html_unescaped():
    """YouTube escapes titles: "&amp;" is "&", not the word "amp"; "&#97;" is the letter "a"."""
    counts = await counts_for([
        reply([video("Guitar &amp; Bass Stand")]),
        reply([video("Guit&#97;r Amp Stand")]),
        reply([video("Guitar amp stands &#8211; top 5")]),
        reply([video("Guitar Amp Stand &quot;review&quot;")]),
    ], query="Guitar Amp Stand")
    assert counts == [0, 1, 1, 1]


async def test_terms_match_whole_words_with_plural_endings():
    titles = ["Yoga mats compared", "YOGA MAT", "Best mat for yoga", "Yoga mattress review", "Yoga only",
              "yogamat"]
    items = [video(t, n=i) for i, t in enumerate(titles)]
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY], query="Yoga Mat") == [3, 0, 0, 0]
    items = [video(t, n=i) for i, t in enumerate(["Dish brushes, set of 3", "Brush for dishes", "Dish rack"])]
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY], query="Dish Brush") == [2, 0, 0, 0]


async def test_query_without_terms_counts_every_video():
    items = [video(f"Clip {i}", n=i) for i in range(5)] + [{"kind": "youtube#searchResult"}]
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY], query="3 in 1 kit") == [6, 0, 0, 0]


async def test_results_without_a_readable_title_do_not_count():
    items = [video("Posture corrector"), {"id": {"kind": "youtube#video"}}, "junk", {"snippet": {"title": None}},
             {"snippet": "nope"}]
    assert await counts_for([reply(items), EMPTY, EMPTY, EMPTY]) == [1, 0, 0, 0]


async def test_first_seen_comes_from_relevant_videos():
    """An old window holding only unrelated videos does not make the product look old."""
    unrelated = reply([video(f"Garden hose {i}", n=i) for i in range(4)])
    counts = await counts_for([page(5), EMPTY, page(2), unrelated])
    assert counts == [5, 0, 2, 0]
    assert youtube_first_seen(counts, TODAY) == date(2026, 3, 4)


def test_relevance_terms():
    assert relevance_terms("Posture Corrector") == ["posture", "corrector"]
    assert relevance_terms("Resistance Band Set with Handles for the Gym and Home") == [
        "resistance", "band", "handles", "gym", "home"]
    assert relevance_terms("3-in-1 USB-C Cable Organizer, 10 pcs (New Kit)") == ["usb", "cable", "organizer"]
    assert relevance_terms("Suporte de Celular para Mesa com Ventosa") == ["suporte", "celular", "mesa", "ventosa"]
    assert relevance_terms("Organizador Ação ação") == ["organizador", "ação"]
    assert relevance_terms("De Para Com Kit Set") == []
    assert relevance_terms("") == []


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


async def test_daily_search_limit_says_so():
    """The "Search Queries per day" limit comes back as 429, not as 403 (live reply, 2026-12-03)."""
    with respx.mock:
        route = respx.get(url__startswith=SEARCH_URL).respond(429, json={"error": {"code": 429}})
        async with make_client() as c:
            with pytest.raises(http.SourceError) as err:
                await quarter_counts(c, KEY, QUERY, TODAY)
    assert route.call_count == 4  # get_json retries a 429 first
    assert err.value.status == 429
    assert "HTTP 429" in str(err.value) and "daily search limit" in str(err.value)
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
