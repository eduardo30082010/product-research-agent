"""Command line: `pra spike` checks the plan setup, `pra run` runs the pipeline,
`pra deep [pick_id]` lists the recent picks or researches one closer, `pra ml-auth` connects
Mercado Livre once, and `pra check-keys` shows which keys are set."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel

from pra import ml_auth
from pra.config import ROOT, ConfigError, assert_plan_billing, load_settings
from pra.llm import ClaudeLLM, UsageLimitError
from pra.sources.mercadolivre import DEFAULT_TOKEN_PATH

ENV_PATH = ROOT / ".env"
ENV_EXAMPLE_PATH = ROOT / ".env.example"
TOKEN_PATH = DEFAULT_TOKEN_PATH
RUN_NEEDS = ("CJ_API_KEY", "YOUTUBE_API_KEY")  # Mercado Livre is optional; without YouTube nothing can be listed
STANDARD_KEYS = ("CJ_API_KEY", "YOUTUBE_API_KEY", "ML_CLIENT_ID", "ML_CLIENT_SECRET", "ML_REDIRECT_URI",
                 "ML_REFRESH_TOKEN", "EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "PRA_N8N_WEBHOOK_URL", "PRA_N8N_SECRET")


class Ok(BaseModel):
    ok: bool


class SearchProbe(BaseModel):
    title: str | None
    url: str | None


async def _spike() -> int:
    settings = load_settings()
    llm = ClaudeLLM()
    failures = 0
    for model in (settings.models.extract, settings.models.research, settings.models.critic):
        t0 = time.monotonic()
        try:
            obj, _ = await llm.ask_json('Return {"ok": true}.', Ok, model=model)
            status = "ok" if obj and obj.ok else "bad reply"
        except UsageLimitError as e:
            status = f"usage limit: {e}"
        except Exception as e:  # spike reports every failure instead of stopping
            status = f"error: {type(e).__name__}: {e}"
        failures += status != "ok"
        print(f"{model:22} {status:12} {time.monotonic() - t0:6.1f}s")
    t0 = time.monotonic()
    try:
        obj, searches = await llm.ask_json(
            "Use one web search to find any page about phone stands. "
            "Return its title and URL.",
            SearchProbe,
            model=settings.models.research,
            tools=["WebSearch"],
            max_turns=4,
        )
        status = f"ok, url={obj.url}" if obj and obj.url else "bad reply"
    except Exception as e:
        searches, status = 0, f"error: {type(e).__name__}: {e}"
    failures += not status.startswith("ok")
    print(f"web search             {status}  searches={searches}  {time.monotonic() - t0:.1f}s")
    return 1 if failures else 0


def check_keys(env_path: Path | None = None, example_path: Path | None = None,
               token_path: Path | None = None) -> int:
    """`pra check-keys`: say which keys named in .env.example are set, never their values.

    Loads .env the way `pra run` does (python-dotenv, override=False). Blank counts as missing.
    Returns 1 if a key the run needs is missing, else 0.
    """
    env_path = env_path or ENV_PATH
    example_path = example_path or ENV_EXAMPLE_PATH
    token_path = token_path or TOKEN_PATH
    shown = ml_auth.shown_path
    print(f"Checking {shown(env_path)} (values are never shown):")
    if not env_path.is_file():
        print(f"{shown(env_path)} does not exist yet. Copy .env.example to .env and fill it in.")
    problem = ml_auth.load_env(env_path)
    if problem:
        print(f"WARNING: {problem}")
    names: list[str] = []
    if example_path.is_file():
        try:
            names = [name for name in dotenv_values(example_path) if name]
        except (UnicodeDecodeError, OSError):
            names = []
    if not names:
        print(f"{shown(example_path)} is missing or unreadable; checking the standard names.")
        names = list(STANDARD_KEYS)
    for name in dict.fromkeys([*names, *RUN_NEEDS]):
        print(f"{name}: {'set' if _is_set(name) else 'missing'}")
    if token_path.is_file():
        print(f"{shown(token_path)}: found (Mercado Livre sign-in from 'uv run pra ml-auth'; "
              "ML_REFRESH_TOKEN can stay empty)")
    else:
        print(f"{shown(token_path)}: not found (optional; run 'uv run pra ml-auth' to connect Mercado Livre)")
    try:
        assert_plan_billing()
    except ConfigError as e:  # the message names each variable found, never its value
        print(f"WARNING: {e} Until then, 'pra run' refuses to start, so that Claude calls stay on your Pro plan.")
    missing = [name for name in RUN_NEEDS if not _is_set(name)]
    if missing:
        print(f"Missing keys the run needs: {', '.join(missing)}. Add them to .env, then run "
              "'uv run pra check-keys' again.")
        return 1
    print("The keys the run needs are set. Mercado Livre is optional: without it, Brazil gets no Mercado Livre "
          "trends.")
    return 0


def _is_set(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pra")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("spike", help="check models and web search on the Claude plan")
    sub.add_parser("run", help="run the research pipeline")
    deep = sub.add_parser("deep", help="list the recent picks, or research one pick's sellers and prices")
    deep.add_argument("pick_id", nargs="?", type=int, help="the number shown as (pick N) in the report")
    auth = sub.add_parser("ml-auth", help="connect Mercado Livre once, through your browser")
    auth.add_argument("--no-pkce", action="store_true", help=ml_auth.NO_PKCE_HELP)
    sub.add_parser("check-keys", help="show which keys in .env are set, without their values")
    args = parser.parse_args(argv)
    try:
        if args.command == "spike":
            sys.exit(asyncio.run(_spike()))
        if args.command == "run":
            from pra.pipeline import main_run

            sys.exit(main_run())
        if args.command == "deep":
            from pra.deep import main_deep

            sys.exit(main_deep(args.pick_id))
        if args.command == "ml-auth":
            sys.exit(ml_auth.main(["--no-pkce"] if args.no_pkce else []))
        if args.command == "check-keys":
            sys.exit(check_keys())
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        sys.exit(1)
