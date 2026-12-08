"""`uv run brand <command>`: the brand agent's commands."""

from __future__ import annotations

import argparse
import sys

from brand import db
from brand.inputs import competitor_pages
from pra.config import ROOT

DB_PATH = ROOT / "data" / "pra.db"


def _picks() -> int:
    conn = db.connect(DB_PATH)
    try:
        stored = db.list_picks(conn)
    finally:
        conn.close()
    if not stored:
        print("No picks yet. Picks appear after a research run that selects products.")
    for s in stored:
        p = s.pick
        print(f"#{s.id}  {s.saved_on}  {p.country}  {p.list_name}  {p.candidate.name}  "
              f"({len(competitor_pages(p))} competitor pages)")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="brand")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("picks", help="list the latest picks with their ids")
    args = parser.parse_args(argv)
    if args.command == "picks":
        sys.exit(_picks())
