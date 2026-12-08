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


def _fake_shot(calls, fail=False):
    async def fake(url, out, *, size, password=None):
        calls.append((url, str(out), size, password))
        if fail:
            raise cli.shots.ShotError(f"{url}: HTTP 429")
        return out
    return fake


def test_shot_prints_the_file(monkeypatch, capsys, tmp_path):
    calls = []
    monkeypatch.setattr(cli.shots, "screenshot", _fake_shot(calls))
    with pytest.raises(SystemExit) as done:
        cli.main(["shot", "https://a.example/", str(tmp_path / "a.png"), "--mobile"])
    assert done.value.code == 0
    assert calls == [("https://a.example/", str(tmp_path / "a.png"), cli.shots.MOBILE, None)]
    assert capsys.readouterr().out.strip() == str(tmp_path / "a.png")


def test_shot_reads_password_from_env(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(cli.shots, "screenshot", _fake_shot(calls))
    monkeypatch.setenv("BRAND_SPIKE_STOREFRONT_PASSWORD", "s3cret")
    with pytest.raises(SystemExit):
        cli.main(["shot", "https://a.example/", str(tmp_path / "a.png"),
                  "--password-env", "BRAND_SPIKE_STOREFRONT_PASSWORD"])
    assert calls[0][3] == "s3cret"


def test_shot_failure_is_one_line_and_exit_1(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli.shots, "screenshot", _fake_shot([], fail=True))
    with pytest.raises(SystemExit) as done:
        cli.main(["shot", "https://a.example/", str(tmp_path / "a.png")])
    assert done.value.code == 1
    assert capsys.readouterr().out.strip() == "No screenshot: https://a.example/: HTTP 429"
