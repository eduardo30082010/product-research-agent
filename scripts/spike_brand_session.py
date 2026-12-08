"""Brand agent spike A (spec section 13, items 1 and 8): can an Agent SDK session, signed in with the
Pro plan, load a design skill, write an SVG and check it with `uv run brand shot`, unattended?

Throwaway. Usage: uv run python scripts/spike_brand_session.py --variant P|U
  P: the skill copied into the session folder's .claude/skills, setting_sources=["project"]
  U: the skill from ~/.claude/skills, setting_sources=["user"] (loads the user's hooks too)
Writes brands/_spike/spike_a_<variant>.json and prints a summary.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import time
from pathlib import Path

from pra.config import ROOT, assert_plan_billing

SPIKE = ROOT / "brands" / "_spike"
SKILL = "logo-design"


async def run(variant: str) -> dict:
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage, SystemMessage, UserMessage,
                                  query)

    work = SPIKE / f"session_{variant}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    if variant == "P":
        shutil.copytree(Path.home() / ".claude" / "skills" / SKILL, work / ".claude" / "skills" / SKILL)
    logo, shot = work / "logo.svg", work / "shot.png"
    prompt = (
        f"Use the {SKILL} skill. Design a wordmark SVG logo for a fictional home-organisation brand called "
        f"Nook & Fold. Save it as {logo.as_posix()}. Then run `uv run brand shot {logo.as_uri()} "
        f"{shot.as_posix()}` and look at {shot.as_posix()} with the Read tool. Fix anything the skill's "
        "16 px test would fail, then stop. Do not use any image generation service."
    )
    options = ClaudeAgentOptions(
        model="claude-sonnet-5-5",
        max_turns=25,
        cwd=str(work),
        setting_sources=["project"] if variant == "P" else ["user"],
        skills=[SKILL],
        allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "Bash"],
        permission_mode="acceptEdits",
        include_hook_events=True,
    )
    tools: list[str] = []
    skills_used: list[str] = []
    other: list[str] = []
    usage: dict | None = None
    result = ""
    started = time.monotonic()
    async for msg in query(prompt=prompt, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                name = getattr(block, "name", None)
                if name:
                    tools.append(name)
                    if name == "Skill":
                        skills_used.append(str(getattr(block, "input", {}).get("skill")))
        elif isinstance(msg, ResultMessage):
            usage, result = msg.usage, (msg.result or "")[:500]
        elif isinstance(msg, SystemMessage):
            other.append(f"system:{msg.subtype}")
        elif not isinstance(msg, UserMessage):
            other.append(type(msg).__name__)
    svg = logo.read_text(encoding="utf-8") if logo.exists() else ""
    return {
        "variant": variant,
        "seconds": round(time.monotonic() - started),
        "tools": tools,
        "skills_used": skills_used,
        "logo_is_svg": svg.lstrip().startswith(("<svg", "<?xml")) and "</svg>" in svg,
        "shot_exists": shot.exists(),
        "usage": usage,
        "other_messages": sorted(set(other)),
        "result": result,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=["P", "U"], required=True)
    variant = parser.parse_args().variant
    assert_plan_billing()
    report = asyncio.run(run(variant))
    SPIKE.mkdir(parents=True, exist_ok=True)
    (SPIKE / f"spike_a_{variant}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "result"}, indent=2))


if __name__ == "__main__":
    main()
