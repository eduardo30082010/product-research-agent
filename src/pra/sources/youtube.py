"""YouTube Data API v3: relevant videos per 90-day window, the durability signal.

Endpoint: GET https://www.googleapis.com/youtube/v3/search (search.list) with part=snippet,
type=video, maxResults=50, order=date, relevanceLanguage=en, q, publishedAfter, publishedBefore
and key. One call per window, each costing 100 quota units, so 4 windows cost 400 units per
product and the 24-product cap (Settings.caps.youtube_products) uses 9,600 of the free 10,000
units a day. Google also allows 100 searches a day per project (seen live on 2026-12-03, sent as
HTTP 429): the cap uses 96. The quota day starts at midnight US Pacific time.

The query is the product name. YouTube also returns videos that only loosely match it, so a video
counts only when its title (HTML entities decoded, case ignored) holds every relevance term of the
query (`relevance_terms`) as a whole word, also with a trailing "s" or "es". A query with no terms
counts every video.

A window's value:
- A page with fewer than 50 results holds the whole window: the value is its relevant count.
- A full page (50 results, the most search.list returns) stops before the window does. Results
  come newest first (order=date), so the page covers the days from the window's end back to its
  oldest video: span_days = (window end - oldest publishedAt date, UTC), at least 1, and the
  value is round(relevant * 90 / span_days), an estimate of relevant videos per 90 days that can
  pass 50. Without a readable publishedAt the value is the relevant count.

Failures raise SourceError with source "youtube" and never a partial result: a window that could
not be read is unknown, not 0 videos. Messages never hold the API key: pra.http drops the query
string, and the key is masked here as well.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone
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
RATE_DAYS = 90  # a full page's relevant count is scaled to videos per this many days

MIN_TERM_LETTERS = 3
STOPWORDS = frozenset({"for", "and", "the", "with", "kit", "set", "pcs", "new", "de", "para", "com"})
_WORD = re.compile(r"[^\W\d_]+")  # a run of letters, in any script
PLURAL_ENDINGS = ("", "s", "es")


def relevance_terms(name: str) -> list[str]:
    """Words a video title must hold to count for this product, each once, in order.

    The name's words of 3 or more letters, lowercased, without filler words (STOPWORDS).
    """
    terms: list[str] = []
    for word in _WORD.findall((name or "").lower()):
        if len(word) >= MIN_TERM_LETTERS and word not in STOPWORDS and word not in terms:
            terms.append(word)
    return terms


def quarter_windows(today: date) -> list[tuple[date, date]]:
    """[start, end) dates of the 4 windows, newest first. End of the newest window is today."""
    return [(today - timedelta(days=oldest), today - timedelta(days=newest)) for newest, oldest in WINDOW_DAYS]


async def quarter_counts(client: httpx.AsyncClient, api_key: str | None, query: str, today: date) -> list[int]:
    """Relevant videos for `query` in each window, newest first: 0-90, 90-180, 180-270, 270-365 days back.

    One search.list call per window, made in that order; the first failure stops the lookup.
    A full page is scaled to videos per 90 days (see the module docstring).
    Raises SourceError (no request made) when the key is missing, ValueError when `query` is blank.
    """
    key = (api_key or "").strip()
    if not key:
        raise http.SourceError("YouTube: YOUTUBE_API_KEY is not set", source=SOURCE)
    q = (query or "").strip()
    if not q:
        raise ValueError("quarter_counts needs a non-blank query")

    terms = relevance_terms(q)
    counts: list[int] = []
    for start, end in quarter_windows(today):
        params = {
            "part": "snippet",
            "type": "video",
            "order": "date",
            "relevanceLanguage": "en",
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
        counts.append(_window_value(_items(body), end, terms))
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


def _items(body: Any) -> list:
    """The reply's result list; [] for a search reply with no matches."""
    if not isinstance(body, dict):
        raise http.SourceError("YouTube search: reply is not a JSON object", source=SOURCE)
    if "items" not in body:
        if body.get("kind") == SEARCH_KIND:  # a search reply with no matches
            return []
        raise http.SourceError("YouTube search: reply is not a search result list", source=SOURCE)
    items = body["items"]
    if not isinstance(items, list):
        raise http.SourceError("YouTube search: reply items is not a list", source=SOURCE)
    return items


def _window_value(items: list, end: date, terms: list[str]) -> int:
    """Relevant videos in a window that ends on `end`; a full page is scaled to videos per 90 days."""
    snippets = [_snippet(item) for item in items]
    relevant = sum(1 for s in snippets if _relevant(s.get("title"), terms))
    if len(items) < MAX_RESULTS:
        return relevant  # the page holds the whole window
    dates = [d for d in (_published(s.get("publishedAt")) for s in snippets) if d is not None]
    if not dates:
        return relevant
    span_days = max((end - min(dates)).days, 1)
    return round(relevant * RATE_DAYS / span_days)


def _snippet(item: Any) -> dict:
    snippet = item.get("snippet") if isinstance(item, dict) else None
    return snippet if isinstance(snippet, dict) else {}


def _relevant(title: Any, terms: list[str]) -> bool:
    """True when the title holds every term as a whole word, also with a trailing "s" or "es"."""
    if not terms:
        return True
    if not isinstance(title, str):
        return False
    words = set(_WORD.findall(html.unescape(title).lower()))
    return all(any(term + end in words for end in PLURAL_ENDINGS) for term in terms)


def _published(value: Any) -> date | None:
    """The UTC date of an RFC 3339 publishedAt, or None when it does not parse."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value.strip())
        if when.tzinfo is not None:
            when = when.astimezone(timezone.utc)
    except (ValueError, OverflowError):  # OverflowError: an offset that moves it past year 1 or 9999
        return None
    return when.date()


def _describe(e: Exception) -> str:
    status = getattr(e, "status", None)
    if status == 403:  # quotaExceeded, or the key may not call the YouTube API
        return "YouTube search: HTTP 403, daily quota exceeded or API key not allowed"
    if status == 429:  # "Search Queries per day"; get_json has already waited and retried
        return "YouTube search: HTTP 429, daily search limit used up"
    if status == 400:  # keyInvalid comes back as 400, as do bad parameters
        return "YouTube search: HTTP 400, API key not valid or bad request"
    return f"YouTube: {e}"


def _mask(text: str, key: str) -> str:
    return text.replace(key, "***")
