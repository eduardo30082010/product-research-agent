"""Own history (spec section 6): earlier weeks with a completed run in which a product passed the filters.

The history counts weeks, so each test builds runs in a real database and saves their
checkpoints the way pipeline._stages does: every screened item under "filter", and the items that
passed the filters, through pipeline._signals, under "signals".
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from pra import db, pipeline, scoring
from pra.config import Settings
from pra.models import Candidate, Economics, Evidence, Freight, Signals, SupplierOffer
from pra.scoring import assign_list, demand_score
from pra.stages import Ctx
from pra.stages.normalize import candidate_id

START = datetime(2026, 8, 30, 2, 0)  # a Sunday at 02:00; weekly run n starts n weeks later
TODAY = date(2026, 11, 29)
CM = "competitor_median"


def screened(name: str, country: str = "US", reason: str | None = None) -> pipeline.Screened:
    """One candidate in one country after the filter stage; reason None means it passed."""
    slug = "-".join(name.lower().split())
    return pipeline.Screened(
        candidate=Candidate(
            id=candidate_id(name), name=name, category="home", keywords=[name.lower()],
            sources=[Evidence(url=f"https://cjdropshipping.com/product/{slug}.html", retrieved=TODAY,
                              provider="cj")],
        ),
        country=country,
        offer=SupplierOffer(cj_pid="P-" + slug, cj_vid="V-" + slug, title=name, cost_usd=8.0, weight_kg=0.3,
                            stock_by_country={"CN": 1500}, image_url=None,
                            url=f"https://cjdropshipping.com/product/{slug}.html"),
        freight=Freight(country=country, cost_usd=6.0, days_max=9, ships_from="CN"),
        economics=Economics(country=country, currency="USD" if country == "US" else "BRL", price=40.0,
                            price_source=CM, product_cost=8.0, shipping=6.0, import_tax=2.4, icms=0.0,
                            payment_fees=1.6, returns=2.0, landed_cost=20.0, contribution=20.0, margin=0.5,
                            break_even_roas=2.0),
        reason=reason,
    )


def make_ctx(conn, run_id: int) -> Ctx:
    """No YouTube key and no competitor stores: _signals reads only the database."""
    return Ctx(settings=Settings(), conn=conn, run_id=run_id, llm=None, http=None, cj=None, ml=None,
               today=TODAY, fx=5.0, youtube_key=None, stores={"us": [], "br": []})


async def weekly_run(conn, week: int, status: str | None, passed: list, rejected: list = ()) -> int:
    """A run started `week` weeks after START, closed with `status` (None: left running)."""
    run = db.start_or_resume_run(conn, START + timedelta(weeks=week))
    assert not run.resumed
    db.save_items(conn, run.id, "filter", [*passed, *rejected])
    scored = await pipeline._signals(make_ctx(conn, run.id), list(passed), pipeline._Lookups())
    db.save_items(conn, run.id, "signals", scored)
    if status is not None:
        db.finish_run(conn, run.id, status)
    return run.id


def sig(quarters=None, weeks=None, providers=("cj", "youtube"), first_seen=None) -> Signals:
    return Signals(youtube_quarters=quarters, history_weeks=weeks, providers=set(providers), first_seen=first_seen)


# --- db.history_weeks ---


async def test_history_weeks_counts_earlier_completed_runs(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    posture, cable = screened("Posture Corrector"), screened("Cable Organizer")
    weeks = [
        ("done", [posture, cable], []),
        ("done", [posture], []),
        ("done", [cable], [screened("Posture Corrector", reason="margin")]),  # failed the filters
        ("done", [posture], []),
        ("done", [posture, cable], []),
        ("failed", [posture, cable], []),  # a run that did not complete does not count
    ]
    for week, (status, passed, rejected) in enumerate(weeks):
        await weekly_run(conn, week, status, passed, rejected)
    current = await weekly_run(conn, 6, None, [posture, cable])  # its own checkpoint does not count
    await weekly_run(conn, 7, "done", [posture, cable])  # a later run does not count

    assert db.item_id_of(posture) == f"{posture.candidate.id}:US"
    assert db.history_weeks(conn, current, db.item_id_of(posture)) == 4
    assert db.history_weeks(conn, current, db.item_id_of(cable)) == 3
    assert db.history_weeks(conn, current, f"{posture.candidate.id}:BR") == 0  # one history per country
    assert db.history_weeks(conn, current, "unknown:US") == 0


# --- scoring ---


def test_history_adds_one_demand_point_from_four_weeks():
    assert demand_score(sig([5, 4, 3, 3], weeks=4)) == pytest.approx(10.0)  # 9 + 1
    assert demand_score(sig([5, 4, 3, 3], weeks=3)) == pytest.approx(9.0)
    assert demand_score(sig([5, 4, 3, 3], weeks=None)) == pytest.approx(9.0)
    assert demand_score(sig([10, 3, 3, 3], weeks=12)) == pytest.approx(10.0)  # clamped at 10
    assert demand_score(sig(None, weeks=4)) == pytest.approx(1.0)  # without a YouTube lookup
    assert scoring.HISTORY_MIN_WEEKS == 4


def test_history_never_lists_a_product_by_itself():
    many = ("cj", "youtube", "history")
    assert assign_list(sig(None, weeks=52, providers=("cj", "history", "web")), TODAY, price_source=CM) is None
    assert assign_list(sig([5, 4, 3, 2], weeks=52, providers=many), TODAY, price_source=CM) is None
    young = TODAY - timedelta(days=10)
    assert assign_list(sig([2, 0, 0, 0], weeks=52, providers=many, first_seen=young), TODAY, price_source=CM) is None


# --- pipeline._signals ---


async def test_signals_sets_history_and_adds_the_history_source(tmp_path):
    conn = db.connect(tmp_path / "pra.db")
    posture, cable, door = screened("Posture Corrector"), screened("Cable Organizer"), screened("Door Stopper")
    posture_br = screened("Posture Corrector", "BR")
    for week in range(4):
        await weekly_run(conn, week, "done", [posture] + ([cable] if week < 3 else []))
    run = db.start_or_resume_run(conn, START + timedelta(weeks=4))

    scored = await pipeline._signals(make_ctx(conn, run.id), [posture, cable, door, posture_br],
                                     pipeline._Lookups())

    got = {db.item_id_of(it): it for it in scored}
    p, c, d, pbr = (got[db.item_id_of(x)] for x in (posture, cable, door, posture_br))
    assert (p.signals.history_weeks, p.signals.providers) == (4, {"cj", "history"})
    assert (c.signals.history_weeks, c.signals.providers) == (3, {"cj"})
    assert (d.signals.history_weeks, d.signals.providers) == (0, {"cj"})
    assert (pbr.signals.history_weeks, pbr.signals.providers) == (0, {"cj"})  # passed only in the US
    # The demand point reaches the pre-score: weight 30 of 70, scaled to 0-100.
    assert p.prescore == pytest.approx(d.prescore + 30 / 70 * 10)


async def test_history_counts_weeks_not_daily_runs(tmp_path):
    # Runs are daily: several runs in one week count as one week, and the current week not at all.
    conn = db.connect(tmp_path / "pra.db")
    posture = screened("Posture Corrector")

    async def run_on(days: int, status: str | None) -> int:
        run = db.start_or_resume_run(conn, START + timedelta(days=days))
        scored = await pipeline._signals(make_ctx(conn, run.id), [posture], pipeline._Lookups())
        db.save_items(conn, run.id, "signals", scored)
        if status is not None:
            db.finish_run(conn, run.id, status)
        return run.id

    for days in (1, 2, 3):  # Monday to Wednesday of one week
        await run_on(days, "done")
    await run_on(8, "done")  # Monday of the next week: the current run's week
    current = await run_on(9, None)
    assert db.history_weeks(conn, current, db.item_id_of(posture)) == 1
