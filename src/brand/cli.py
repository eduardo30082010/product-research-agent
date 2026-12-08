"""`uv run brand <command>`: the brand agent's commands."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from brand import db, shots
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


def _shot(url: str, out: str, mobile: bool, password_env: str | None) -> int:
    password = None
    if password_env:  # the name of the variable, never the password itself on the command line
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
        password = os.environ.get(password_env) or None
    try:
        path = asyncio.run(shots.screenshot(url, Path(out), size=shots.MOBILE if mobile else shots.DESKTOP,
                                            password=password))
    except shots.ShotError as e:
        print(f"No screenshot: {e}")
        return 1
    print(path)
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="brand")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("picks", help="list the latest picks with their ids")
    shot = sub.add_parser("shot", help="save a screenshot of a page")
    shot.add_argument("url")
    shot.add_argument("out", help="the PNG file to write")
    shot.add_argument("--mobile", action="store_true", help="a 390 x 844 phone screen instead of 1440 x 900")
    shot.add_argument("--password-env", metavar="NAME",
                      help="the .env variable holding a Shopify storefront password")
    args = parser.parse_args(argv)
    if args.command == "picks":
        sys.exit(_picks())
    if args.command == "shot":
        sys.exit(_shot(args.url, args.out, args.mobile, args.password_env))
