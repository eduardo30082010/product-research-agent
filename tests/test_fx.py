import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from pra import http
from pra.http import SourceError, make_client
from pra.sources.fx import PTAX_URL, ptax_usd_brl

FIX = Path(__file__).parent / "fixtures"
RATE = json.loads((FIX / "ptax_2026-11-27.json").read_text(encoding="utf-8"))  # real BCB reply
EMPTY = json.loads((FIX / "ptax_empty.json").read_text(encoding="utf-8"))  # real BCB reply for Saturday


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(http, "sleep", fake_sleep)


def ptax_mock(published: dict[str, dict]):
    """Answer each PTAX request by its @dataCotacao parameter; unknown days are empty."""
    asked: list[str] = []

    def answer(request):
        day = request.url.params["@dataCotacao"].strip("'")
        asked.append(day)
        if request.url.params.get("$format") != "json":
            return httpx.Response(400)
        return httpx.Response(200, json=published.get(day, EMPTY))

    route = respx.get(url__startswith=PTAX_URL).mock(side_effect=answer)
    return route, asked


async def test_ptax_walks_back_from_sunday():
    """Review Focus 5: 2026-11-29 is a Sunday; Saturday is empty too; Friday has the rate."""
    with respx.mock:
        _, asked = ptax_mock({"11-27-2026": RATE})
        async with make_client() as c:
            assert await ptax_usd_brl(c, date(2026, 11, 29)) == (5.543, date(2026, 11, 27))
    assert asked == ["11-29-2026", "11-28-2026", "11-27-2026"]


async def test_ptax_weekday_uses_same_day():
    with respx.mock:
        _, asked = ptax_mock({"11-27-2026": RATE})
        async with make_client() as c:
            assert await ptax_usd_brl(c, date(2026, 11, 27)) == (5.543, date(2026, 11, 27))
    assert asked == ["11-27-2026"]


async def test_ptax_gives_up_after_5_days_back():
    with respx.mock:
        _, asked = ptax_mock({"11-23-2026": RATE})  # 6 days back: too old
        async with make_client() as c:
            with pytest.raises(SourceError):
                await ptax_usd_brl(c, date(2026, 11, 29))
    assert len(asked) == 6 and asked[-1] == "11-24-2026"


async def test_ptax_source_down_does_not_walk_back():
    with respx.mock:
        route = respx.get(url__startswith=PTAX_URL).respond(500)
        async with make_client() as c:
            with pytest.raises(SourceError):
                await ptax_usd_brl(c, date(2026, 11, 27))
    assert route.call_count == 4  # retries of the same day, no stale fallback
