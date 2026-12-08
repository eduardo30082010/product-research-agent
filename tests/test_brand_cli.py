from __future__ import annotations

from datetime import datetime

import pytest

from brand import cli, db
from pra import db as pra_db
from test_brand_inputs import sample_pick


def test_picks_none_yet(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "DB_PATH", tmp_path / "pra.db")
    with pytest.raises(SystemExit) as done:
        cli.main(["picks"])
    assert done.value.code == 0
    assert capsys.readouterr().out.strip() == "No picks yet. Picks appear after a research run that selects products."


def test_picks_lists_each_pick(tmp_path, monkeypatch, capsys):
    path = tmp_path / "pra.db"
    conn = db.connect(path)
    run = pra_db.start_or_resume_run(conn, datetime(2026, 12, 7, 5, 30))
    pick_id = pra_db.save_pick(conn, run.id, sample_pick())
    conn.close()
    monkeypatch.setattr(cli, "DB_PATH", path)
    with pytest.raises(SystemExit):
        cli.main(["picks"])
    out = capsys.readouterr().out.strip()
    assert out == f"#{pick_id}  2026-12-07  US  proven  Under-Desk Cable Management Tray  (4 competitor pages)"
