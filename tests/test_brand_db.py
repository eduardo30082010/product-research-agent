from __future__ import annotations

from datetime import datetime

from brand import db
from brand.inputs import brief_from
from pra import db as pra_db
from test_brand_inputs import sample_pick


def _two_picks(conn):
    run = pra_db.start_or_resume_run(conn, datetime(2026, 12, 7, 5, 30))
    us = sample_pick()
    br = sample_pick().model_copy(update={"country": "BR"})
    return pra_db.save_pick(conn, run.id, us), pra_db.save_pick(conn, run.id, br)


def test_connect_adds_brand_tables_to_pra_db(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"brands", "brand_stages", "picks"} <= names


def test_load_pick_group_finds_the_other_country(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    us_id, br_id = _two_picks(conn)
    group = db.load_pick_group(conn, us_id)
    assert [(pid, p.country) for pid, p in group] == [(us_id, "US"), (br_id, "BR")]


def test_load_pick_group_unknown_id_is_empty(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    assert db.load_pick_group(conn, 999) == []


def test_list_picks_newest_first(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    us_id, br_id = _two_picks(conn)
    assert [p.id for p in db.list_picks(conn)] == [br_id, us_id]


def test_create_brand_twice_keeps_one_row(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    db.create_brand(conn, "b1-cable", [1])
    db.create_brand(conn, "b1-cable", [1])
    assert conn.execute("SELECT COUNT(*) FROM brands").fetchone()[0] == 1


def test_stage_round_trip(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    db.create_brand(conn, "b1-cable", [1])
    brief = brief_from([(1, sample_pick())], "b1-cable")
    db.save_stage(conn, "b1-cable", "gather", brief)
    assert db.load_stage(conn, "b1-cable", "gather", type(brief)) == brief
    changed = brief.model_copy(update={"product_name": "Other"})
    db.save_stage(conn, "b1-cable", "gather", changed)
    assert db.load_stage(conn, "b1-cable", "gather", type(brief)).product_name == "Other"
    assert db.load_stage(conn, "b1-cable", "inspiration", type(brief)) is None
    assert db.brands(conn) == [("b1-cable", "gather")]
