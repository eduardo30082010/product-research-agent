"""Claude layer: calls Claude through the Agent SDK, signed in with the Pro plan.

Every call returns validated JSON or None. Models never do arithmetic here;
callers pass numbers in and read structured facts out.
"""

from __future__ import annotations

import json
import re
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from pra.config import assert_plan_billing

T = TypeVar("T", bound=BaseModel)

SEARCH_TOOL_NAMES = {"WebSearch", "web_search"}
USAGE_LIMIT_PATTERN = re.compile(r"usage limit|limit reached|rate.?limit", re.IGNORECASE)

SYSTEM_PROMPT = (
    "You are a careful product research assistant for a dropshipping store. "
    "State only facts you read in a source, and cite the source URL. "
    "Never invent numbers. When a value is unknown, use null."
)


class UsageLimitError(Exception):
    """The Claude plan's usage limit was reached. The run should pause and resume later."""


class RawCall(Protocol):
    async def __call__(
        self, prompt: str, *, model: str, tools: list[str], max_turns: int
    ) -> tuple[str, int]:
        """Return (final text, web searches used). Raise UsageLimitError on a plan limit."""


class LLM(Protocol):
    async def ask_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        tools: list[str] | None = None,
        max_turns: int = 1,
    ) -> tuple[T | None, int]: ...


def _extract_json(text: str) -> str:
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        raise ValueError("no JSON object found in reply")
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    if end < start:
        raise ValueError("unterminated JSON in reply")
    return text[start : end + 1]


def parse_and_validate(raw: str, schema: type[T]) -> T:
    """Pull the JSON out of a model reply and validate it. Raises ValueError on failure."""
    try:
        return schema.model_validate(json.loads(_extract_json(raw)))
    except (json.JSONDecodeError, ValidationError) as e:
        raise ValueError(str(e)) from e


def _schema_instruction(schema: type[BaseModel]) -> str:
    return (
        "\n\nReply with JSON only, matching this JSON schema exactly:\n"
        + json.dumps(schema.model_json_schema())
    )


class SDKRaw:
    """Real call through claude_agent_sdk.query."""

    async def __call__(
        self, prompt: str, *, model: str, tools: list[str], max_turns: int
    ) -> tuple[str, int]:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            RateLimitEvent,
            ResultMessage,
            query,
        )

        options = ClaudeAgentOptions(
            model=model,
            tools=list(tools),
            allowed_tools=list(tools),
            max_turns=max_turns,
            system_prompt=SYSTEM_PROMPT,
            setting_sources=[],
        )
        searches = 0
        text_parts: list[str] = []
        result_text: str | None = None
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, RateLimitEvent) and msg.rate_limit_info.status == "rejected":
                raise UsageLimitError(f"plan limit: {msg.rate_limit_info.rate_limit_type}")
            if isinstance(msg, AssistantMessage):
                if msg.error == "rate_limit":
                    raise UsageLimitError("plan limit reported on assistant message")
                for block in msg.content:
                    name = getattr(block, "name", None)
                    if name in SEARCH_TOOL_NAMES:
                        searches += 1
                    if hasattr(block, "text") and isinstance(block.text, str):
                        text_parts.append(block.text)
            if isinstance(msg, ResultMessage):
                if msg.is_error and (
                    msg.api_error_status == 429
                    or USAGE_LIMIT_PATTERN.search(msg.result or "")
                    or any(USAGE_LIMIT_PATTERN.search(e) for e in (msg.errors or []))
                ):
                    raise UsageLimitError(msg.result or "plan limit")
                result_text = msg.result
        return (result_text if result_text is not None else "\n".join(text_parts)), searches


class ClaudeLLM:
    def __init__(self, raw: RawCall | None = None):
        self.raw = raw or SDKRaw()

    async def ask_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        tools: list[str] | None = None,
        max_turns: int = 1,
    ) -> tuple[T | None, int]:
        assert_plan_billing()
        tools = tools or []
        base = prompt + _schema_instruction(schema)
        text, searches = await self.raw(base, model=model, tools=tools, max_turns=max_turns)
        try:
            return parse_and_validate(text, schema), searches
        except ValueError as e:
            error = e
        # One repair call with no tools and one turn: it reformats the reply already
        # paid for, instead of repeating the research and its web searches.
        repair = (
            "Your previous reply failed validation: "
            f"{error}\n\nPrevious reply:\n<<<\n{text}\n>>>\n\n"
            "Rewrite it as JSON only. Keep only facts that are in the previous reply; "
            "use null for anything missing."
            + _schema_instruction(schema)
        )
        text, used = await self.raw(repair, model=model, tools=[], max_turns=1)
        searches += used
        try:
            return parse_and_validate(text, schema), searches
        except ValueError:
            return None, searches
