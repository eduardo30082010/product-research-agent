"""YouTube Data API v3: video counts per 90-day window, the durability signal.

Endpoint: GET https://www.googleapis.com/youtube/v3/search (search.list) with part=snippet,
type=video, maxResults=50, q, publishedAfter, publishedBefore and key. Each call costs 100 quota
units, so 4 windows cost 400 units per product; the free 10,000 units a day cover the
24-product cap (Settings.caps.youtube_products) with room for one retry run.

A count is the number of items on the first result page, so it stops at 50 and 50 means
"50 or more" (see pra.scoring.YOUTUBE_COUNT_CAP). The caller picks the query text, for example
"<product> review".

Failures raise SourceError with source "youtube" and never a partial result: a window that could
not be read is unknown, not 0 videos. Messages never hold the API key: pra.http drops the query
string, and the key is masked here as well.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import httpx

# Through the module, not `from pra.http import ...`: names are looked up at call time, so the
# class raised by get_json and the class caught here are always the same one.
from pra import http

SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
SOURCE = "youtube"
MAX_RESULTS = 50  # one result page; search.list allows at most 50
SEARCH_KIND = "youtube#searchListResponse"
# (newest, oldest) days back for each window, newest window first.
WINDOW_DAYS: tuple[tuple[int, int], ...] = ((0, 90), (90, 180), (180, 270), (270, 365))


def quarter_windows(today: date) -> list[tuple[date, date]]:
    """[start, end) dates of the 4 windows, newest first. End of the newest window is today."""
    return [(today - timedelta(days=oldest), today - timedelta(days=newest)) for newest, oldest in WINDOW_DAYS]


async def quarter_counts(client: httpx.AsyncClient, api_key: str | None, query: str, today: date) -> list[int]:
    """Videos matching `query` in each window, newest first: 0-90, 90-180, 180-270, 270-365 days back.

    One search.list call per window, made in that order; the first failure stops the lookup.
    Raises SourceError (no request made) when the key is missing, ValueError when `query` is blank.
    """
    key = (api_key or "").strip()
    if not key:
        raise http.SourceError("YouTube: YOUTUBE_API_KEY is not set", source=SOURCE)
    q = (query or "").strip()
    if not q:
        raise ValueError("quarter_counts needs a non-blank query")

    counts: list[int] = []
    for start, end in quarter_windows(today):
        params = {
            "part": "snippet",
            "type": "video",
            "maxResults": MAX_RESULTS,
            "q": q,
            "publishedAfter": _rfc3339(start),
            "publishedBefore": _rfc3339(end),
            "key": key,
        }
        try:
            body = await http.get_json(client, SEARCH_URL, params=params)
        except http.SourceError as e:
            raise http.SourceError(_mask(_describe(e), key), status=e.status, source=SOURCE) from None
        counts.append(_count(body))
    return counts


def youtube_first_seen(counts: list[int] | None, today: date) -> date | None:
    """Start date of the oldest window with at least one video; None when every count is 0.

    No counts (None or empty: YouTube not looked up) also gives None.
    """
    if not counts:
        return None
    if len(counts) != len(WINDOW_DAYS):
        raise ValueError(f"expected {len(WINDOW_DAYS)} window counts, got {len(counts)}")
    for (start, _end), n in reversed(list(zip(quarter_windows(today), counts))):
        if n > 0:
            return start
    return None


def _rfc3339(d: date) -> str:
    return f"{d:%Y-%m-%d}T00:00:00Z"


def _count(body: Any) -> int:
    if not isinstance(body, dict):
        raise http.SourceError("YouTube search: reply is not a JSON object", source=SOURCE)
    if "items" not in body:
        if body.get("kind") == SEARCH_KIND:  # a search reply with no matches
            return 0
        raise http.SourceError("YouTube search: reply is not a search result list", source=SOURCE)
    items = body["items"]
    if not isinstance(items, list):
        raise http.SourceError("YouTube search: reply items is not a list", source=SOURCE)
    return min(len(items), MAX_RESULTS)


def _describe(e: Exception) -> str:
    status = getattr(e, "status", None)
    if status == 403:  # quotaExceeded, or the key may not call the YouTube API
        return "YouTube search: HTTP 403, daily quota exceeded or API key not allowed"
    if status == 400:  # keyInvalid comes back as 400, as do bad parameters
        return "YouTube search: HTTP 400, API key not valid or bad request"
    return f"YouTube: {e}"


def _mask(text: str, key: str) -> str:
    return text.replace(key, "***")
