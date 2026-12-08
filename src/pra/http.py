"""Shared HTTP client: at most 1 request per second per host, 3 retries on 429, 5xx or a dead connection.

Every failure ends as `SourceError`, so a stage can record it and carry on without that source.
Error messages hold only host and path, never the query string, which can carry API keys.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from typing import Any

import httpx

# httpx logs every request URL at INFO, and some URLs carry API keys (YouTube key=...).
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

MIN_INTERVAL = 1.0  # seconds between two requests to the same host
BACKOFF = (2, 4, 8)  # seconds to wait before retry 1, 2 and 3
MAX_RETRY_AFTER = 60.0  # cap on a server's Retry-After wish
USER_AGENT = "pra/0.1 (product research, light use)"

# Module-level so tests can patch them: `monkeypatch.setattr(pra.http, "sleep", fake)`.
sleep = asyncio.sleep
clock = time.monotonic


class SourceError(Exception):
    """A data source failed or answered with something unusable.

    `status` is the HTTP status when there was a response (None when the host was unreachable).
    `source` is the host, or a provider name set by a source module.
    """

    def __init__(self, message: str, *, status: int | None = None, source: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.source = source


class _HostGate:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.next_ok = float("-inf")


# Per client, per host. Weak keys: a closed and dropped client takes its gates with it.
_gates: weakref.WeakKeyDictionary[httpx.AsyncClient, dict[str, _HostGate]] = weakref.WeakKeyDictionary()


def make_client(**kwargs: Any) -> httpx.AsyncClient:
    """An httpx client with a 30 s timeout, redirects followed and a generic User-Agent."""
    headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
    kwargs.setdefault("timeout", 30.0)
    kwargs.setdefault("follow_redirects", True)
    return httpx.AsyncClient(headers=headers, **kwargs)


async def get_json(client: httpx.AsyncClient, url: str, **kwargs: Any) -> Any:
    """GET and parse JSON. kwargs go to httpx (params, headers, ...)."""
    return await _request(client, "GET", url, **kwargs)


async def post_json(client: httpx.AsyncClient, url: str, **kwargs: Any) -> Any:
    """POST and parse JSON. kwargs go to httpx (json, data, headers, ...)."""
    return await _request(client, "POST", url, **kwargs)


async def _wait_turn(client: httpx.AsyncClient, host: str) -> None:
    gate = _gates.setdefault(client, {}).setdefault(host, _HostGate())
    async with gate.lock:
        wait = gate.next_ok - clock()
        if wait > 0:
            await sleep(wait)
        gate.next_ok = clock() + MIN_INTERVAL


def _retry_delay(attempt: int, response: httpx.Response | None) -> float:
    delay = float(BACKOFF[attempt])
    if response is not None:
        retry_after = response.headers.get("Retry-After", "").strip()
        if retry_after.isdigit():
            delay = max(delay, min(float(retry_after), MAX_RETRY_AFTER))
    return delay


async def _request(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> Any:
    full = httpx.URL(url)
    if not full.host:
        full = client.base_url.join(url)
    host = full.host
    where = f"{host}{full.path}"  # no query string: it may hold keys

    attempts = len(BACKOFF) + 1
    problem = ""
    status: int | None = None
    for attempt in range(attempts):
        await _wait_turn(client, host)
        response: httpx.Response | None = None
        try:
            response = await client.request(method, url, **kwargs)
        except httpx.TransportError as e:  # unreachable, timed out, connection dropped
            status, problem = None, type(e).__name__
        except httpx.HTTPError as e:
            raise SourceError(f"{where}: {type(e).__name__}", source=host) from None
        else:
            status = response.status_code
            if status == 429 or status >= 500:
                problem = f"HTTP {status}"
            elif status >= 400:
                raise SourceError(f"{where}: HTTP {status}", status=status, source=host)
            else:
                try:
                    return response.json()
                except ValueError:
                    raise SourceError(f"{where}: response is not JSON", status=status, source=host) from None
        if attempt < attempts - 1:
            await sleep(_retry_delay(attempt, response))
    raise SourceError(f"{where}: {problem} after {attempts} attempts", status=status, source=host)

PAGE_TIMEOUT = 15.0  # seconds for one shop page


async def get_page(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
    """One GET of a web page, without retries: a shop that refuses is skipped, not asked again.

    Returns (the address after redirects, the page's text). Raises SourceError when the page does not
    open: no connection, an HTTP error, or an answer that is not a web page.
    """
    full = httpx.URL(url)
    where = f"{full.host}{full.path}"
    await _wait_turn(client, full.host)
    try:
        response = await client.get(url, timeout=PAGE_TIMEOUT)
    except httpx.HTTPError as e:
        raise SourceError(f"{where}: {type(e).__name__}", source=full.host) from None
    status = response.status_code
    if status >= 400 or "html" not in response.headers.get("content-type", "").lower():
        raise SourceError(f"{where}: HTTP {status}", status=status, source=full.host)
    return str(response.url), response.text
