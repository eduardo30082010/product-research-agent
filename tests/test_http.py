import httpx
import logging

import pytest
import respx

from pra import http
from pra.http import SourceError, get_json, make_client, post_json

URL = "https://api.example.com/items"


@pytest.fixture
def clock(monkeypatch):
    """Fake time: sleeping advances the clock instantly and is recorded."""

    class Clock:
        now = 1000.0
        slept: list[float] = []

        def __call__(self):
            return self.now

        async def sleep(self, seconds):
            self.slept.append(seconds)
            self.now += seconds

    c = Clock()
    c.slept = []
    monkeypatch.setattr(http, "clock", c)
    monkeypatch.setattr(http, "sleep", c.sleep)
    return c


async def test_returns_json(clock):
    with respx.mock:
        respx.get(URL).respond(json={"ok": True})
        async with make_client() as c:
            assert await get_json(c, URL) == {"ok": True}


async def test_retry_then_source_error(clock):
    """Review Focus 3: a rate-limiting source gives SourceError after 4 attempts."""
    with respx.mock:
        route = respx.get(URL).respond(429)
        async with make_client() as c:
            with pytest.raises(SourceError) as err:
                await get_json(c, URL)
    assert route.call_count == 4
    assert clock.slept == [2, 4, 8]
    assert err.value.status == 429
    assert "4 attempts" in str(err.value)


async def test_source_down_gives_source_error(clock):
    """Review Focus 3: a source that is down gives SourceError after 4 attempts."""
    with respx.mock:
        route = respx.get(URL).mock(side_effect=httpx.ConnectError("refused"))
        async with make_client() as c:
            with pytest.raises(SourceError) as err:
                await get_json(c, URL)
    assert route.call_count == 4
    assert err.value.status is None


async def test_server_error_then_success(clock):
    with respx.mock:
        route = respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json=[1])])
        async with make_client() as c:
            assert await get_json(c, URL) == [1]
    assert route.call_count == 2


async def test_client_error_is_not_retried(clock):
    with respx.mock:
        route = respx.get(URL).respond(404, text="<html>not found</html>")
        async with make_client() as c:
            with pytest.raises(SourceError) as err:
                await get_json(c, URL)
    assert route.call_count == 1 and err.value.status == 404


async def test_retry_after_header_is_respected(clock):
    with respx.mock:
        respx.get(URL).mock(side_effect=[
            httpx.Response(429, headers={"Retry-After": "10"}),
            httpx.Response(200, json={}),
        ])
        async with make_client() as c:
            await get_json(c, URL)
    assert clock.slept == [10]


async def test_not_json_is_source_error(clock):
    with respx.mock:
        respx.get(URL).respond(200, text="<html>shop</html>")
        async with make_client() as c:
            with pytest.raises(SourceError):
                await get_json(c, URL)


async def test_one_request_per_second_per_host(clock):
    seen: list[tuple[str, float]] = []

    def record(request):
        seen.append((request.url.host, clock.now))
        return httpx.Response(200, json={})

    with respx.mock:
        respx.get(url__regex=r"https://(a|b)\.example\.com/.*").mock(side_effect=record)
        async with make_client() as c:
            await get_json(c, "https://a.example.com/1")
            await get_json(c, "https://b.example.com/1")
            await get_json(c, "https://a.example.com/2")
            await get_json(c, "https://a.example.com/3")
    a_times = [t for host, t in seen if host == "a.example.com"]
    assert a_times[1] - a_times[0] >= 1.0 and a_times[2] - a_times[1] >= 1.0
    assert seen[1] == ("b.example.com", seen[0][1])  # other host did not wait


async def test_error_message_hides_query_string(clock):
    with respx.mock:
        respx.get(url__startswith=URL).respond(500)
        async with make_client() as c:
            with pytest.raises(SourceError) as err:
                await get_json(c, URL + "?key=SECRET123", params={"token": "SECRET456"})
    assert "SECRET" not in str(err.value)
    assert "api.example.com/items" in str(err.value)


async def test_post_json_sends_body(clock):
    with respx.mock:
        route = respx.post(URL).respond(json={"done": 1})
        async with make_client() as c:
            assert await post_json(c, URL, json={"a": 1}) == {"done": 1}
    assert route.calls.last.request.content == b'{"a":1}'


def test_httpx_logger_does_not_log_request_urls():
    """Importing pra.http pins the httpx loggers to WARNING explicitly.

    Checked in a fresh interpreter so the test neither reloads pra.http (which
    would create a second SourceError class) nor changes this process's root logger.
    """
    import subprocess
    import sys

    code = (
        "import logging; logging.getLogger().setLevel(logging.INFO); import pra.http; "
        "print(logging.getLogger('httpx').level, logging.getLogger('httpcore').level)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    # httpx logs full request URLs (YouTube key=...) at INFO; it must stay quiet.
    assert out.stdout.split() == [str(logging.WARNING)] * 2
