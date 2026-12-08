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


def _build(pick_id: int | None, pick_file: str | None) -> int:
    from brand.build import build

    conn = db.connect(DB_PATH)
    try:
        return asyncio.run(build(conn, pick_id=pick_id, pick_file=Path(pick_file) if pick_file else None))
    finally:
        conn.close()


def _status() -> int:
    conn = db.connect(DB_PATH)
    try:
        rows = db.brands(conn)
    finally:
        conn.close()
    if not rows:
        print('No brands yet. Start one with "uv run brand build <pick id>".')
    for slug, stage in rows:
        print(f"{slug}  last stage: {stage or 'none'}")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="brand")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("picks", help="list the latest picks with their ids")
    build = sub.add_parser("build", help="build a brand around a pick (see brand picks)")
    which = build.add_mutually_exclusive_group(required=True)
    which.add_argument("pick_id", nargs="?", type=int, help="the pick's id from brand picks")
    which.add_argument("--pick-file", metavar="PATH", help="a pick saved as JSON, instead of a pick id")
    sub.add_parser("status", help="list brands and the stage each one reached")
    shot = sub.add_parser("shot", help="save a screenshot of a page")
    shot.add_argument("url")
    shot.add_argument("out", help="the PNG file to write")
    shot.add_argument("--mobile", action="store_true", help="a 390 x 844 phone screen instead of 1440 x 900")
    shot.add_argument("--password-env", metavar="NAME",
                      help="the .env variable holding a Shopify storefront password")
    args = parser.parse_args(argv)
    if args.command == "picks":
        sys.exit(_picks())
    if args.command == "build":
        sys.exit(_build(args.pick_id, args.pick_file))
    if args.command == "status":
        sys.exit(_status())
    if args.command == "shot":
        sys.exit(_shot(args.url, args.out, args.mobile, args.password_env))
