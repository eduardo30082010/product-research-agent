"""`brand build`: the build stages, each saved before the next starts, so a build resumes.

Phase 1 has two stages: gather (the brief) and inspiration (ranked competitor stores, screenshots).
Phase 2 adds directions, kit, image prompts, site, upload and check.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brand import db
from brand.inputs import brief_from, slug_for
from brand.inspiration import collect
from brand.models import Brief, Inspiration
from brand.shots import screenshot
from pra.config import ROOT
from pra.http import make_client
from pra.models import Pick

BRANDS_DIR = ROOT / "brands"
STAGES = ("gather", "inspiration")
PHASE_NOTE = "Gather and inspiration done. The next stages (directions, kit, site) come in phase 2."


def _group(conn: sqlite3.Connection, pick_id: int | None, pick_file: Path | None) -> list[tuple[int, Pick]]:
    if pick_file is not None:  # a pick saved as JSON gets id 0
        return [(0, Pick.model_validate_json(Path(pick_file).read_text(encoding="utf-8")))]
    return db.load_pick_group(conn, pick_id)


async def build(conn: sqlite3.Connection, *, pick_id: int | None = None, pick_file: Path | None = None,
                client=None, shooter=screenshot) -> int:
    """Run the stages not yet saved for the pick's brand. 0 when done, 1 when the pick cannot be used."""
    group = _group(conn, pick_id, pick_file)
    if not group:
        print(f'pick {pick_id} not found. Run "uv run brand picks" to see the picks.')
        return 1
    # The lowest id of the group, so either country's pick finds the same brand.
    slug = slug_for(min(pid for pid, _ in group), group[0][1].candidate.name)
    folder = BRANDS_DIR / slug
    brief = db.load_stage(conn, slug, "gather", Brief)
    if brief is None:
        brief = brief_from(group, slug)
        if not brief.competitor_pages:
            print(f"pick {group[0][0]} has no competitor pages to learn from")
            return 1
        db.create_brand(conn, slug, brief.pick_ids)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "brief.json").write_text(brief.model_dump_json(indent=2), encoding="utf-8")
        db.save_stage(conn, slug, "gather", brief)
        print(f"Brand {slug}: brief saved in {folder / 'brief.json'}")
    if db.load_stage(conn, slug, "inspiration", Inspiration) is None:
        own = client is None
        client = client or make_client()
        try:
            found = await collect(client, brief, folder / "inspiration", shooter=shooter)
        finally:
            if own:
                await client.aclose()
        db.save_stage(conn, slug, "inspiration", found)
        loaded = sum(s.loaded for s in found.stores)
        print(f"Brand {slug}: {loaded} of {len(found.stores)} inspiration stores read, "
              f"screenshots in {folder / 'inspiration'}")
        if found.note:
            print(found.note)
    print(PHASE_NOTE)
    return 0
