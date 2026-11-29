"""Command line: `pra spike` checks the plan setup, `pra run` runs the weekly pipeline."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from pydantic import BaseModel

from pra.config import ConfigError, load_settings
from pra.llm import ClaudeLLM, UsageLimitError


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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pra")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("spike", help="check models and web search on the Claude plan")
    sub.add_parser("run", help="run the weekly research pipeline")
    args = parser.parse_args(argv)
    try:
        if args.command == "spike":
            sys.exit(asyncio.run(_spike()))
        if args.command == "run":
            from pra.pipeline import main_run

            sys.exit(main_run())
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        sys.exit(1)
