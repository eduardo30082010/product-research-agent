"""SQLite run state: runs, stage checkpoints, picks, snapshots and errors.

Every write commits at once, so a run that stops (usage limit, crash) can
resume from what it already saved. Datetimes and dates are stored as ISO
strings; records are stored as pydantic JSON.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, ValidationError

from pra.models import Pick, Signals, StoredPick

T = TypeVar("T", bound=BaseModel)

RESUME_WINDOW = timedelta(days=3, hours=1)  # the hour: a Friday 05:30 run resumes at Monday's 05:30 start, whatever its lag
FINAL_STATUSES = ("done", "paused", "abandoned", "failed")
OPEN_STATUSES = ("paused", "running")

# Environment variables whose values must never be written to the database.
SECRET_ENV_VARS = (
    "CJ_API_KEY", "YOUTUBE_API_KEY", "ML_CLIENT_ID", "ML_CLIENT_SECRET",
    "ML_REFRESH_TOKEN", "ANTHROPIC_API_KEY",
)
SECRET_PARAM_PATTERN = re.compile(
    r"\b(key|api_key|apikey|token|access_token|refresh_token|client_secret|secret)=[^&\s#\"']+",
    re.IGNORECASE,
)
BEARER_PATTERN = re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
REDACTED = "[redacted]"
# Header style ("CJ-Access-Token: x") and JSON style ("access_token": "x") secrets.
SECRET_HEADER_PATTERN = re.compile(
    r"\b([\w-]*(?:token|key|secret)[\w-]*)(\"?\s*:\s*\"?)([^\s\",;}]+)",
    re.IGNORECASE,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('running', 'done', 'paused', 'abandoned', 'failed')),
    stage_done TEXT,
    fx REAL
);
CREATE TABLE IF NOT EXISTS stage_items (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    stage TEXT NOT NULL,
    item_id TEXT NOT NULL,
    json TEXT NOT NULL,
    UNIQUE (run_id, stage, item_id)
);
CREATE TABLE IF NOT EXISTS picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    saved_on TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    country TEXT NOT NULL,
    list_name TEXT NOT NULL,
    json TEXT NOT NULL,
    UNIQUE (run_id, candidate_id, country)
);
CREATE INDEX IF NOT EXISTS picks_saved_on ON picks (saved_on);
CREATE TABLE IF NOT EXISTS snapshots (
    pick_id INTEGER NOT NULL REFERENCES picks(id),
    age_weeks INTEGER NOT NULL,
    json TEXT NOT NULL,
    PRIMARY KEY (pick_id, age_weeks)
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    source TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Run:
    id: int
    started_at: datetime
    stage_done: str | None
    resumed: bool


def connect(path: Path) -> sqlite3.Connection:
    """Open the database, creating its folder and schema if needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    return conn


# --- runs ---

def _age(now: datetime, started: datetime) -> timedelta:
    """now - started, tolerating one naive and one aware datetime (naive means local time)."""
    if (now.tzinfo is None) != (started.tzinfo is None):
        now = now.astimezone().replace(tzinfo=None) if now.tzinfo else now
        started = started.astimezone().replace(tzinfo=None) if started.tzinfo else started
    return now - started


def start_or_resume_run(conn: sqlite3.Connection, now: datetime) -> Run:
    """Resume the latest paused or running run started at most 3 days before now.

    Any other paused or running run is marked abandoned. Without a run to
    resume, a new one starts with status 'running'.
    """
    with conn:
        rows = conn.execute(
            "SELECT id, started_at, stage_done FROM runs WHERE status IN (?, ?) ORDER BY id DESC",
            OPEN_STATUSES,
        ).fetchall()
        resume: Run | None = None
        for run_id, started_iso, stage_done in rows:
            started = datetime.fromisoformat(started_iso)
            if resume is None and _age(now, started) <= RESUME_WINDOW:
                resume = Run(id=run_id, started_at=started, stage_done=stage_done, resumed=True)
            else:
                conn.execute("UPDATE runs SET status = 'abandoned' WHERE id = ?", (run_id,))
        if resume is not None:
            conn.execute("UPDATE runs SET status = 'running' WHERE id = ?", (resume.id,))
            return resume
        cur = conn.execute(
            "INSERT INTO runs (started_at, status) VALUES (?, 'running')", (now.isoformat(),)
        )
        return Run(id=cur.lastrowid, started_at=now, stage_done=None, resumed=False)


def mark_stage(conn: sqlite3.Connection, run_id: int, stage: str) -> None:
    """Record that `stage` finished for this run."""
    with conn:
        conn.execute("UPDATE runs SET stage_done = ? WHERE id = ?", (stage, run_id))


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    status: Literal["done", "paused", "abandoned", "failed"],
) -> None:
    if status not in FINAL_STATUSES:
        raise ValueError(f"unknown run status: {status!r}")
    with conn:
        conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run_id))


def status_of(conn: sqlite3.Connection, run_id: int) -> str:
    row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(run_id)
    return row[0]


def save_fx(conn: sqlite3.Connection, run_id: int, rate: float) -> None:
    """Store the run's PTAX USD/BRL rate, so a resumed run reuses it."""
    with conn:
        conn.execute("UPDATE runs SET fx = ? WHERE id = ?", (rate, run_id))


def load_fx(conn: sqlite3.Connection, run_id: int) -> float | None:
    row = conn.execute("SELECT fx FROM runs WHERE id = ?", (run_id,)).fetchone()
    return None if row is None else row[0]


# --- stage items ---

def item_id_of(item: BaseModel) -> str:
    """The item's `id`, else `candidate.id:country`.

    Raises TypeError for an item with neither. Ids are never guessed from
    content: two work items with equal results (say, two failed researches)
    would get one id and merge. Save such results with explicit `ids` taken
    from the work item, e.g. `item_id_of(shortlist_item)`.
    """
    ident = getattr(item, "id", None)
    if ident is not None:
        return str(ident)
    candidate = getattr(item, "candidate", None)
    country = getattr(item, "country", None)
    candidate_id = getattr(candidate, "id", None)
    if candidate_id is not None and country is not None:
        return f"{candidate_id}:{country}"
    raise TypeError(
        f"{type(item).__name__} has no `id` and no `candidate` + `country`; "
        "pass explicit ids to save_items"
    )


def save_items(
    conn: sqlite3.Connection,
    run_id: int,
    stage: str,
    items: list[BaseModel],
    *,
    ids: list[str] | None = None,
) -> None:
    """Checkpoint items for a stage. Saving an item id again replaces it in place.

    `ids` names each item, in order; without it each id comes from
    `item_id_of`. A stage whose results carry no id (Research, Verdict,
    wrappers) passes the id of the work item each result belongs to, so
    `done_ids` on resume matches the work items still to do.
    """
    if ids is None:
        keys = [item_id_of(item) for item in items]
    else:
        keys = [str(ident) for ident in ids]
        if len(keys) != len(items):
            raise ValueError(f"{len(keys)} ids for {len(items)} items")
    if len(set(keys)) != len(keys):
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError(f"duplicate item ids in one save: {dupes}")
    rows = [(run_id, stage, key, item.model_dump_json()) for key, item in zip(keys, items)]
    with conn:
        conn.executemany(
            "INSERT INTO stage_items (run_id, stage, item_id, json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (run_id, stage, item_id) DO UPDATE SET json = excluded.json",
            rows,
        )


def load_items(conn: sqlite3.Connection, run_id: int, stage: str, model: type[T]) -> list[T]:
    """Items saved for a stage, in the order they were first saved."""
    rows = conn.execute(
        "SELECT json FROM stage_items WHERE run_id = ? AND stage = ? ORDER BY seq",
        (run_id, stage),
    ).fetchall()
    return [model.model_validate_json(text) for (text,) in rows]


def done_ids(conn: sqlite3.Connection, run_id: int, stage: str) -> set[str]:
    rows = conn.execute(
        "SELECT item_id FROM stage_items WHERE run_id = ? AND stage = ?", (run_id, stage)
    ).fetchall()
    return {item_id for (item_id,) in rows}


# The stage under which pipeline.py saves the items that passed the hard filters, and only those.
PASSED_STAGE = "signals"


def history_weeks(conn: sqlite3.Connection, run_id: int, item_id: str) -> int:
    """Earlier weeks in which this item passed the hard filters in a completed run: its own history.

    Counts the distinct weeks (Monday to Sunday) of runs with a lower id than `run_id` and status
    'done' whose PASSED_STAGE checkpoint holds `item_id` ("candidate.id:country", so each country has
    its own history). A week with several runs counts once, and the current run's week not at all.
    Unfinished, failed and later runs do not count.
    """
    (count,) = conn.execute(
        f"SELECT COUNT(DISTINCT {_WEEK.format('runs.started_at')}) FROM runs "
        "JOIN stage_items ON stage_items.run_id = runs.id "
        "WHERE runs.id < ? AND runs.status = 'done' AND stage_items.stage = ? AND stage_items.item_id = ? "
        f"AND {_WEEK.format('runs.started_at')} != "
        f"(SELECT {_WEEK.format('started_at')} FROM runs WHERE id = ?)",
        (run_id, PASSED_STAGE, item_id, run_id),
    ).fetchone()
    return count


# Week number of an ISO timestamp column: Julian day numbers start on a Monday, so weeks run
# Monday to Sunday and never split at a new year.
_WEEK = "CAST((julianday(date({0})) + 0.5) / 7 AS INTEGER)"


def researched_since(conn: sqlite3.Connection, run_id: int, since: date) -> set[str]:
    """Item ids ("candidate.id:country") researched by runs other than `run_id` started on or after `since`."""
    rows = conn.execute(
        "SELECT DISTINCT stage_items.item_id FROM stage_items JOIN runs ON runs.id = stage_items.run_id "
        "WHERE stage_items.stage = 'research' AND runs.id != ? AND date(runs.started_at) >= ?",
        (run_id, since.isoformat()),
    ).fetchall()
    return {item_id for (item_id,) in rows}


# --- picks and snapshots ---

def save_pick(conn: sqlite3.Connection, run_id: int, pick: Pick) -> int:
    """Store a pick dated by its run's start day. Returns the pick id.

    The same product and country saved again in one run updates the row.
    """
    row = conn.execute("SELECT started_at FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(run_id)
    saved_on = datetime.fromisoformat(row[0]).date().isoformat()
    with conn:
        (pick_id,) = conn.execute(
            "INSERT INTO picks (run_id, saved_on, candidate_id, country, list_name, json) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (run_id, candidate_id, country) DO UPDATE SET "
            "list_name = excluded.list_name, json = excluded.json "
            "RETURNING id",
            (run_id, saved_on, pick.candidate.id, pick.country, pick.list_name,
             pick.model_dump_json()),
        ).fetchone()
    return pick_id


def picks_aged(
    conn: sqlite3.Connection, days: int, today: date, tolerance: int = 3
) -> list[StoredPick]:
    """Picks saved `days` days before `today`, give or take `tolerance` days."""
    newest = (today - timedelta(days=days - tolerance)).isoformat()
    oldest = (today - timedelta(days=days + tolerance)).isoformat()
    rows = conn.execute(
        "SELECT id, saved_on, json FROM picks WHERE saved_on BETWEEN ? AND ? ORDER BY id",
        (oldest, newest),
    ).fetchall()
    return [
        StoredPick(id=pick_id, saved_on=date.fromisoformat(saved_on),
                   pick=Pick.model_validate_json(text))
        for pick_id, saved_on, text in rows
    ]


def pick_by_id(conn: sqlite3.Connection, pick_id: int) -> tuple[int, StoredPick] | None:
    """The saved pick with this id and the id of its run, or None."""
    row = conn.execute("SELECT run_id, saved_on, json FROM picks WHERE id = ?", (pick_id,)).fetchone()
    if row is None:
        return None
    run_id, saved_on, text = row
    return run_id, StoredPick(id=pick_id, saved_on=date.fromisoformat(saved_on), pick=Pick.model_validate_json(text))


def picks_since(conn: sqlite3.Connection, since: date) -> tuple[list[StoredPick], int]:
    """Picks saved on or after `since`, newest first, and how many rows could not be read
    (saved by an older version whose pick no longer matches the model)."""
    rows = conn.execute(
        "SELECT id, saved_on, json FROM picks WHERE saved_on >= ? ORDER BY saved_on DESC, id DESC",
        (since.isoformat(),),
    ).fetchall()
    picks, unreadable = [], 0
    for pick_id, saved_on, text in rows:
        try:
            picks.append(StoredPick(id=pick_id, saved_on=date.fromisoformat(saved_on),
                                    pick=Pick.model_validate_json(text)))
        except ValidationError:
            unreadable += 1
    return picks, unreadable


def save_snapshot(conn: sqlite3.Connection, pick_id: int, age_weeks: int, signals: Signals) -> None:
    """Store a pick's fresh signals at an age. One snapshot per pick and age; a new one replaces it."""
    with conn:
        conn.execute(
            "INSERT INTO snapshots (pick_id, age_weeks, json) VALUES (?, ?, ?) "
            "ON CONFLICT (pick_id, age_weeks) DO UPDATE SET json = excluded.json",
            (pick_id, age_weeks, signals.model_dump_json()),
        )


def load_snapshot(conn: sqlite3.Connection, pick_id: int, age_weeks: int) -> Signals | None:
    row = conn.execute(
        "SELECT json FROM snapshots WHERE pick_id = ? AND age_weeks = ?", (pick_id, age_weeks)
    ).fetchone()
    return None if row is None else Signals.model_validate_json(row[0])


# --- errors ---

def redact(message: str) -> str:
    """Remove secret values (from .env variables, URL parameters, bearer tokens) from text."""
    for name in SECRET_ENV_VARS:
        value = os.environ.get(name, "")
        if len(value) >= 4:
            message = message.replace(value, REDACTED)
    message = SECRET_PARAM_PATTERN.sub(lambda m: f"{m.group(1)}={REDACTED}", message)
    message = SECRET_HEADER_PATTERN.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", message)
    return BEARER_PATTERN.sub(lambda m: f"{m.group(1)} {REDACTED}", message)


def log_error(conn: sqlite3.Connection, run_id: int, source: str, message: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO errors (run_id, source, message) VALUES (?, ?, ?)",
            (run_id, source, redact(message)),
        )


def errors_for(conn: sqlite3.Connection, run_id: int) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT source, message FROM errors WHERE run_id = ? ORDER BY id", (run_id,)
    ).fetchall()
    return [(source, message) for source, message in rows]
