from __future__ import annotations

import json
from datetime import datetime

import pytest
import respx

from brand import build, cli, db
from pra import db as pra_db
from pra import http
from test_brand_inputs import FIXTURE, sample_pick

PAGE = '<html><script type="application/ld+json">{"@type":"Product","aggregateRating":{"reviewCount":7}}</script></html>'


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(http, "sleep", no_sleep)


@pytest.fixture
def brands_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "BRANDS_DIR", tmp_path / "brands")
    return tmp_path / "brands"


def _mock_web():
    pages = respx.get(url__regex=r"https://(www\.)?(deskhaven|tidyworks|cableco)\.com/.*").respond(
        200, html=PAGE, headers={"content-type": "text/html"})
    respx.get(url__startswith="https://rdap.org/").respond(404)
    return pages


async def _shooter(url, out, *, size):
    out.write_bytes(b"png")
    return out


@respx.mock
async def test_build_from_pick_file_saves_brief_and_inspiration(tmp_path, brands_dir, capsys):
    _mock_web()
    conn = db.connect(tmp_path / "pra.db")
    async with http.make_client() as client:
        code = await build.build(conn, pick_file=FIXTURE, client=client, shooter=_shooter)
    assert code == 0
    slug = "b0-under-desk-cable"
    assert (brands_dir / slug / "brief.json").is_file()
    signals = json.loads((brands_dir / slug / "inspiration" / "signals.json").read_text(encoding="utf-8"))
    assert {s["site"] for s in signals["stores"]} == {"deskhaven.com", "tidyworks.com", "cableco.com"}
    assert db.brands(conn) == [(slug, "inspiration")]
    assert capsys.readouterr().out.strip().endswith(
        "Gather and inspiration done. The next stages (directions, kit, site) come in phase 2.")


@respx.mock
async def test_build_twice_does_not_refetch(tmp_path, brands_dir):
    pages = _mock_web()
    conn = db.connect(tmp_path / "pra.db")
    async with http.make_client() as client:
        await build.build(conn, pick_file=FIXTURE, client=client, shooter=_shooter)
        calls = respx.calls.call_count
        assert pages.call_count > 0
        assert await build.build(conn, pick_file=FIXTURE, client=client, shooter=_shooter) == 0
    assert respx.calls.call_count == calls
    assert conn.execute("SELECT COUNT(*) FROM brands").fetchone()[0] == 1


async def test_build_unknown_pick(tmp_path, brands_dir, capsys):
    conn = db.connect(tmp_path / "pra.db")
    assert await build.build(conn, pick_id=999) == 1
    assert capsys.readouterr().out.strip() == 'pick 999 not found. Run "uv run brand picks" to see the picks.'


async def test_build_pick_without_competitor_pages(tmp_path, brands_dir, capsys):
    conn = db.connect(tmp_path / "pra.db")
    pick = sample_pick()
    pick.candidate.sources = [e for e in pick.candidate.sources if e.provider not in ("shopify", "mercadolivre")]
    pick.research.competitor_prices = []
    run = pra_db.start_or_resume_run(conn, datetime(2026, 12, 7, 5, 30))
    pick_id = pra_db.save_pick(conn, run.id, pick)
    assert await build.build(conn, pick_id=pick_id) == 1
    assert capsys.readouterr().out.strip() == f"pick {pick_id} has no competitor pages to learn from"
    assert db.brands(conn) == []


def test_status_lists_brands(tmp_path, monkeypatch, capsys):
    path = tmp_path / "pra.db"
    conn = db.connect(path)
    db.create_brand(conn, "b1-cable", [1])
    db.save_stage(conn, "b1-cable", "inspiration", sample_pick())
    conn.close()
    monkeypatch.setattr(cli, "DB_PATH", path)
    with pytest.raises(SystemExit) as done:
        cli.main(["status"])
    assert done.value.code == 0
    assert capsys.readouterr().out.strip() == "b1-cable  last stage: inspiration"


@respx.mock
async def test_build_other_country_pick_joins_the_same_brand(tmp_path, brands_dir):
    _mock_web()
    conn = db.connect(tmp_path / "pra.db")
    run = pra_db.start_or_resume_run(conn, datetime(2026, 12, 7, 5, 30))
    us_id = pra_db.save_pick(conn, run.id, sample_pick())
    br_id = pra_db.save_pick(conn, run.id, sample_pick().model_copy(update={"country": "BR"}))
    async with http.make_client() as client:
        assert await build.build(conn, pick_id=br_id, client=client, shooter=_shooter) == 0
        assert await build.build(conn, pick_id=us_id, client=client, shooter=_shooter) == 0
    assert [slug for slug, _ in db.brands(conn)] == [f"b{us_id}-under-desk-cable"]
