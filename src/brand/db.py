"""The brand agent's tables, in pra's database: brands and the saved output of each build stage."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from pra import db as pra_db
from pra.models import Pick, StoredPick

T = TypeVar("T", bound=BaseModel)

BRAND_SCHEMA = """
CREATE TABLE IF NOT EXISTS brands (
    slug TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    pick_ids TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS brand_stages (
    slug TEXT NOT NULL REFERENCES brands(slug),
    stage TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    json TEXT NOT NULL,
    PRIMARY KEY (slug, stage)
);
"""


def connect(path: Path) -> sqlite3.Connection:
    conn = pra_db.connect(path)
    conn.executescript(BRAND_SCHEMA)
    conn.commit()
    return conn


def list_picks(conn: sqlite3.Connection, limit: int = 20) -> list[StoredPick]:
    rows = conn.execute("SELECT id, saved_on, json FROM picks ORDER BY id DESC LIMIT ?", (limit,))
    return [StoredPick(id=i, saved_on=s, pick=Pick.model_validate_json(j)) for i, s, j in rows]


def load_pick_group(conn: sqlite3.Connection, pick_id: int) -> list[tuple[int, Pick]]:
    """The pick, then any pick of the same run and product in the other country. Empty if unknown."""
    row = conn.execute("SELECT run_id, candidate_id FROM picks WHERE id = ?", (pick_id,)).fetchone()
    if row is None:
        return []
    rows = conn.execute(
        "SELECT id, json FROM picks WHERE run_id = ? AND candidate_id = ? ORDER BY id != ?, id",
        (*row, pick_id)).fetchall()
    return [(i, Pick.model_validate_json(j)) for i, j in rows]


def create_brand(conn: sqlite3.Connection, slug: str, pick_ids: list[int]) -> None:
    with conn:
        conn.execute("INSERT OR IGNORE INTO brands (slug, created_at, pick_ids) VALUES (?, ?, ?)",
                     (slug, datetime.now().isoformat(timespec="seconds"), json.dumps(pick_ids)))


def save_stage(conn: sqlite3.Connection, slug: str, stage: str, value: BaseModel) -> None:
    with conn:
        conn.execute(
            "INSERT INTO brand_stages (slug, stage, saved_at, json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (slug, stage) DO UPDATE SET saved_at = excluded.saved_at, json = excluded.json",
            (slug, stage, datetime.now().isoformat(timespec="seconds"), value.model_dump_json()))


def load_stage(conn: sqlite3.Connection, slug: str, stage: str, model: type[T]) -> T | None:
    row = conn.execute("SELECT json FROM brand_stages WHERE slug = ? AND stage = ?", (slug, stage)).fetchone()
    return model.model_validate_json(row[0]) if row else None


def brands(conn: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """Each brand with the stage saved last (None before the first)."""
    return conn.execute(
        "SELECT b.slug, (SELECT stage FROM brand_stages s WHERE s.slug = b.slug "
        "ORDER BY saved_at DESC, rowid DESC LIMIT 1) FROM brands b ORDER BY b.created_at, b.slug").fetchall()
