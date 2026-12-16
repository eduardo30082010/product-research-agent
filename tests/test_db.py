import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel

from pra import db as db_module
from pra.db import (
    done_ids,
    errors_for,
    finish_run,
    item_id_of,
    load_fx,
    load_items,
    load_snapshot,
    log_error,
    mark_stage,
    pick_by_id,
    picks_aged,
    picks_since,
    save_fx,
    save_items,
    save_pick,
    save_snapshot,
    start_or_resume_run,
    status_of,
)
from pra.models import (
    AdTest,
    Candidate,
    Economics,
    Evidence,
    Freight,
    Pick,
    Research,
    ScoreBreakdown,
    ShortlistItem,
    Signals,
    SupplierOffer,
    Verdict,
)

T0 = datetime(2026, 11, 29, 2, 0)

_opened: list[sqlite3.Connection] = []


def connect(path):
    """db.connect, closed again after each test (open files block tmp cleanup on Windows)."""
    conn = db_module.connect(path)
    _opened.append(conn)
    return conn


@pytest.fixture(autouse=True)
def _close_connections():
    yield
    while _opened:
        _opened.pop().close()


def cand(cid: str, name: str = "Thing") -> Candidate:
    return Candidate(
        id=cid,
        name=name,
        category="home",
        keywords=["thing"],
        sources=[Evidence(url="https://example.com/a", retrieved=date(2026, 11, 29), provider="cj")],
    )


def pick(cid: str = "abc123", country: str = "US") -> Pick:
    currency = "USD" if country == "US" else "BRL"
    return Pick(
        candidate=cand(cid),
        country=country,
        list_name="proven",
        offer=SupplierOffer(
            cj_pid="p1", cj_vid="v1", cost_usd=5.0, weight_kg=None,
            stock_by_country={"US": 300}, image_url=None, url="https://cj.example/p1",
        ),
        freight=Freight(country=country, cost_usd=None, days_max=None, ships_from="CN"),
        economics=Economics(
            country=country, currency=currency, price=40.0, price_source="competitor_median",
            product_cost=5.0, shipping=4.0, import_tax=1.5, icms=0.0, payment_fees=1.6,
            returns=2.0, landed_cost=14.1, contribution=25.9, margin=0.6475, break_even_roas=1.54,
        ),
        signals=Signals(youtube_quarters=[5, 3, 2, 1], store_count=4, providers={"cj", "youtube"}),
        research=Research(),
        score=ScoreBreakdown(demand=7, economics=8, competition=6, total=70.0),
        confidence="medium",
        ad_test=AdTest(budget=50, currency=currency, pass_rule="rule"),
    )


# --- run state ---

def test_resume_within_3_days(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    mark_stage(c, r.id, "collect"); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, T0 + timedelta(days=2))
    assert r2.id == r.id and r2.resumed and r2.stage_done == "collect"


def test_abandon_after_3_days(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, T0 + timedelta(days=3, hours=1, minutes=1))
    assert r2.id != r.id and status_of(c, r.id) == "abandoned"


def test_resume_at_exactly_3_days(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, T0 + timedelta(days=3))
    assert r2.id == r.id and r2.resumed

def test_a_friday_run_resumes_at_the_monday_start(tmp_path):
    # Review finding: a Friday 05:30 run is resumed at Monday's 05:30 start, 3 days later; the
    # Monday start may come a few seconds later in the day than the Friday one did.
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, T0 + timedelta(days=3, seconds=30))
    assert r2.id == r.id and r2.resumed


def test_new_run_is_fresh_and_running(tmp_path):
    c = connect(tmp_path / "a.db")
    r = start_or_resume_run(c, T0)
    assert not r.resumed and r.stage_done is None and r.started_at == T0
    assert status_of(c, r.id) == "running"


def test_crashed_running_run_resumes(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    mark_stage(c, r.id, "normalize")
    r2 = start_or_resume_run(c, T0 + timedelta(hours=5))
    assert r2.id == r.id and r2.resumed and r2.stage_done == "normalize"
    assert r2.started_at == T0
    assert status_of(c, r.id) == "running"


@pytest.mark.parametrize("status", ["done", "failed", "abandoned"])
def test_finished_run_not_resumed(tmp_path, status):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0); finish_run(c, r.id, status)
    r2 = start_or_resume_run(c, T0 + timedelta(hours=1))
    assert r2.id != r.id and not r2.resumed and r2.stage_done is None
    assert status_of(c, r.id) == status


def test_finish_run_rejects_unknown_status(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    with pytest.raises(ValueError):
        finish_run(c, r.id, "finished")


def test_status_of_unknown_run(tmp_path):
    c = connect(tmp_path / "a.db")
    with pytest.raises(KeyError):
        status_of(c, 999)


def test_state_survives_reconnect(tmp_path):
    """Writes are committed at once, so a run killed after a save resumes with it."""
    db = tmp_path / "data" / "pra.db"  # parent folder does not exist yet
    c = connect(db); r = start_or_resume_run(c, T0)
    save_items(c, r.id, "normalize", [cand("aaa")]); mark_stage(c, r.id, "normalize")
    other = sqlite3.connect(db)  # a second connection sees committed rows only
    try:
        assert other.execute("SELECT stage_done FROM runs WHERE id = ?", (r.id,)).fetchone() == ("normalize",)
        assert other.execute("SELECT COUNT(*) FROM stage_items").fetchone() == (1,)
    finally:
        other.close()
    c.close()
    c2 = connect(db)
    r2 = start_or_resume_run(c2, T0 + timedelta(hours=5))
    assert r2.id == r.id and done_ids(c2, r.id, "normalize") == {"aaa"}


def test_mixed_timezone_awareness_does_not_crash(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0); finish_run(c, r.id, "paused")
    r2 = start_or_resume_run(c, datetime.now(timezone.utc).replace(year=2030))
    assert r2.id != r.id and status_of(c, r.id) == "abandoned"


# --- stage items ---

def test_items_roundtrip_and_done_ids(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    items = [cand("aaa", "Mat"), cand("bbb", "Band")]
    save_items(c, r.id, "normalize", items)
    assert load_items(c, r.id, "normalize", Candidate) == items
    assert done_ids(c, r.id, "normalize") == {"aaa", "bbb"}


def test_items_scoped_by_run_and_stage(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    save_items(c, r.id, "normalize", [cand("aaa")])
    assert load_items(c, r.id, "filter", Candidate) == []
    assert done_ids(c, r.id + 1, "normalize") == set()


def test_resave_replaces_and_keeps_order(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    save_items(c, r.id, "normalize", [cand("aaa", "Old"), cand("bbb")])
    save_items(c, r.id, "normalize", [cand("aaa", "New")])
    loaded = load_items(c, r.id, "normalize", Candidate)
    assert [x.id for x in loaded] == ["aaa", "bbb"] and loaded[0].name == "New"


def shortlist_item(cid: str = "abc123", country: str = "US") -> ShortlistItem:
    p = pick(cid, country)
    return ShortlistItem(
        candidate=p.candidate, country=p.country, offer=p.offer, freight=p.freight,
        economics=p.economics, signals=p.signals, prescore=70.0,
    )


def test_item_id_rules():
    assert item_id_of(cand("aaa")) == "aaa"
    assert item_id_of(pick("abc123", "BR")) == "abc123:BR"
    assert item_id_of(shortlist_item("abc123", "US")) == "abc123:US"


@pytest.mark.parametrize(
    "item",
    [Research(), Verdict(candidate_id="aaa", keep=True, reason="ok"), Signals(store_count=3)],
)
def test_item_without_id_has_no_guessed_id(item):
    """Ids are never guessed from content: equal content would merge distinct work items."""
    with pytest.raises(TypeError):
        item_id_of(item)


def test_save_items_without_id_needs_explicit_ids(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    with pytest.raises(TypeError):
        save_items(c, r.id, "research", [Research(risk_flags=["research failed"])])
    assert done_ids(c, r.id, "research") == set()


def test_equal_items_with_explicit_ids_kept_apart(tmp_path):
    """Two failed researches have equal content; each must stay its own row."""
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    failed = [Research(risk_flags=["research failed"]), Research(risk_flags=["research failed"])]
    save_items(c, r.id, "research", failed, ids=["a:US", "b:BR"])
    assert load_items(c, r.id, "research", Research) == failed
    assert done_ids(c, r.id, "research") == {"a:US", "b:BR"}


def test_resumed_stage_finds_done_work_items(tmp_path):
    """Review Focus 2: ids come from the work item, so a resume can skip what is done."""
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    shortlist = [shortlist_item("aaa", "US"), shortlist_item("aaa", "BR"), shortlist_item("bbb", "US")]
    save_items(c, r.id, "research", [Research(), Research()],
               ids=[item_id_of(s) for s in shortlist[:2]])
    done = done_ids(c, r.id, "research")
    assert [s for s in shortlist if item_id_of(s) not in done] == [shortlist[2]]


def test_explicit_ids_must_match_items(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    with pytest.raises(ValueError):
        save_items(c, r.id, "research", [Research(), Research()], ids=["a:US"])
    with pytest.raises(ValueError):
        save_items(c, r.id, "research", [Research(), Research()], ids=["a:US", "a:US"])
    assert done_ids(c, r.id, "research") == set()


def test_duplicate_derived_ids_in_one_save_rejected(tmp_path):
    """Two items with one id in a single save would silently merge; refuse instead."""
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    with pytest.raises(ValueError):
        save_items(c, r.id, "shortlist", [pick("abc", "US"), pick("abc", "US")])
    assert done_ids(c, r.id, "shortlist") == set()


def test_same_candidate_two_countries_kept_apart(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    save_items(c, r.id, "shortlist", [pick("abc", "US"), pick("abc", "BR")])
    assert done_ids(c, r.id, "shortlist") == {"abc:US", "abc:BR"}
    assert [p.country for p in load_items(c, r.id, "shortlist", Pick)] == ["US", "BR"]


class Wrapped(BaseModel):
    signals: Signals


def test_nested_sets_roundtrip(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    w = Wrapped(signals=Signals(providers={"cj", "youtube"}, first_seen=date(2026, 9, 1)))
    save_items(c, r.id, "signals", [w], ids=["abc:US"])
    assert load_items(c, r.id, "signals", Wrapped) == [w]


# --- picks and snapshots ---

def test_save_pick_returns_id_and_uses_run_date(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    pid = save_pick(c, r.id, pick())
    assert isinstance(pid, int)
    [sp] = picks_aged(c, 0, T0.date())
    assert sp.id == pid and sp.saved_on == T0.date() and sp.pick == pick()


def test_save_pick_twice_in_one_run_keeps_one_row(tmp_path):
    """A resumed run that repeats the track stage must not store a pick twice."""
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    first = save_pick(c, r.id, pick("abc", "US"))
    again = save_pick(c, r.id, pick("abc", "US"))
    other = save_pick(c, r.id, pick("abc", "BR"))
    assert first == again and other != first
    assert len(picks_aged(c, 0, T0.date())) == 2


def test_picks_aged_tolerance(tmp_path):
    c = connect(tmp_path / "a.db")
    today = date(2026, 12, 27)
    ids = {}
    for back in (24, 25, 27, 28, 31, 32, 33):
        r = start_or_resume_run(c, datetime.combine(today - timedelta(days=back), T0.time()))
        ids[back] = save_pick(c, r.id, pick(f"c{back}"))
        finish_run(c, r.id, "done")
    got = {sp.id for sp in picks_aged(c, 28, today)}
    assert got == {ids[25], ids[27], ids[28], ids[31]}
    assert {sp.id for sp in picks_aged(c, 28, today, tolerance=0)} == {ids[28]}


def test_pick_by_id(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    pid = save_pick(c, r.id, pick())
    run_id, sp = pick_by_id(c, pid)
    assert run_id == r.id and sp.id == pid and sp.saved_on == T0.date() and sp.pick == pick()
    assert pick_by_id(c, pid + 1) is None


def test_picks_since(tmp_path):
    c = connect(tmp_path / "a.db")
    today = date(2026, 12, 27)
    ids = {}
    for back in (20, 3, 1):
        r = start_or_resume_run(c, datetime.combine(today - timedelta(days=back), T0.time()))
        ids[back] = save_pick(c, r.id, pick(f"c{back}"))
        finish_run(c, r.id, "done")
    assert [sp.id for sp in picks_since(c, today - timedelta(days=14))[0]] == [ids[1], ids[3]]


def test_snapshot_roundtrip_and_overwrite(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    pid = save_pick(c, r.id, pick())
    assert load_snapshot(c, pid, 4) is None
    save_snapshot(c, pid, 4, Signals(store_count=3))
    save_snapshot(c, pid, 4, Signals(store_count=9, providers={"stores"}))
    assert load_snapshot(c, pid, 4) == Signals(store_count=9, providers={"stores"})
    assert c.execute("SELECT COUNT(*) FROM snapshots").fetchone() == (1,)


# --- errors and fx ---

def test_errors_logged_in_order(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    log_error(c, r.id, "mercadolivre", "HTTP 503 after 3 retries")
    log_error(c, r.id, "youtube", "quota exceeded")
    assert errors_for(c, r.id) == [
        ("mercadolivre", "HTTP 503 after 3 retries"),
        ("youtube", "quota exceeded"),
    ]
    assert errors_for(c, r.id + 1) == []


def test_error_messages_never_store_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("CJ_API_KEY", "cj-secret-value-123")
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    log_error(c, r.id, "cj", "401 for token cj-secret-value-123")
    log_error(c, r.id, "youtube", "GET https://www.googleapis.com/youtube/v3/search?q=mat&key=AIzaXYZ&part=id failed")
    stored = " ".join(m for _, m in errors_for(c, r.id))
    assert "cj-secret-value-123" not in stored and "AIzaXYZ" not in stored
    assert "q=mat" in stored and "part=id" in stored


def test_fx_stored_with_run(tmp_path):
    c = connect(tmp_path / "a.db"); r = start_or_resume_run(c, T0)
    assert load_fx(c, r.id) is None
    save_fx(c, r.id, 5.41)
    assert load_fx(c, r.id) == 5.41


def test_redact_header_and_json_tokens():
    from pra.db import redact

    out = redact('CJ-Access-Token: abcdef123456 failed; {"access_token": "APP_USR-123456"}')
    assert "abcdef123456" not in out
    assert "APP_USR-123456" not in out
