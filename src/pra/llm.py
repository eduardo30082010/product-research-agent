"""Claude layer: calls Claude through the Agent SDK, signed in with the Pro plan.

Every call returns validated JSON or None. Models never do arithmetic here;
callers pass numbers in and read structured facts out.

Failures: the plan's usage limit raises UsageLimitError (the run pauses and resumes later), and a
sign-in or billing problem raises a ConfigError (PlanAuthError for the sign-in), which retrying
cannot fix. Any other failed call (too many turns, an API error after the CLI's own retries, a
crashed CLI) gives no answer: ask_json returns None, as for an invalid reply, and notes one
redacted line in ClaudeLLM.errors for the run summary. ClaudeLLM.usage adds up calls and tokens
per model.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from pra.config import ConfigError, assert_plan_billing
from pra.db import redact

T = TypeVar("T", bound=BaseModel)

SEARCH_TOOL_NAMES = {"WebSearch", "web_search"}
USAGE_LIMIT_PATTERN = re.compile(r"usage limit|limit reached|rate.?limit", re.IGNORECASE)
# Claude Code's words for a missing, expired or refused sign-in.
SIGN_IN_PATTERN = re.compile(r"not logged in|please run /login|invalid api key|authentication", re.IGNORECASE)
SIGN_IN_ERRORS = frozenset({"authentication_failed", "billing_error"})  # AssistantMessage.error values
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens")
MAX_DETAIL = 300  # characters of an error kept in one summary line

SYSTEM_PROMPT = (
    "You are a careful product research assistant for a dropshipping store. "
    "State only facts you read in a source, and cite the source URL. "
    "Never invent numbers. When a value is unknown, use null."
)

SIGN_IN_STEPS = (
    "Sign the bundled Claude Code in again with your Claude Pro plan: open a normal PowerShell window in "
    "the project folder (not a terminal inside the Claude desktop app), run "
    r".\.venv\Lib\site-packages\claude_agent_sdk\_bundled\claude.exe, type /login, choose your Claude "
    "account with the Pro plan (never an API key or Anthropic Console), finish the sign-in in the browser, "
    "then type /exit. README.md setup step 3 and docs/spike-notes.md give the details."
)
_SECRET_NAME = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD)$", re.IGNORECASE)


class UsageLimitError(Exception):
    """The Claude plan's usage limit was reached. The run should pause and resume later."""


class PlanAuthError(ConfigError):
    """Claude Code is not signed in with the Pro plan, or its sign-in or billing was refused.

    Retrying cannot fix it: the owner signs the bundled Claude Code in again (SIGN_IN_STEPS).
    """

    def __init__(self, detail: str = ""):
        said = _one_line(detail, limit=160)
        head = "Claude Code could not use your Claude Pro plan sign-in"
        super().__init__(f"{head}{f' (it said: {said})' if said else ''}. {SIGN_IN_STEPS}")


class RawCall(Protocol):
    """One model call. A raw call may also set `last_usage` (the call's token usage dict, or None)
    and `last_searches` (web searches used so far, also when it raises) on itself."""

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


def _redact(text: str) -> str:
    """db.redact, plus the values of any environment variable named like a secret."""
    text = redact(text)
    for name, value in os.environ.items():
        if len(value) >= 6 and _SECRET_NAME.search(name):
            text = text.replace(value, "[redacted]")
    return text


def _one_line(text: str, *, limit: int = MAX_DETAIL) -> str:
    line = _redact(" ".join(str(text).split()))
    return line if len(line) <= limit else line[: limit - 3] + "..."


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


def _error_texts(error: BaseException) -> list[str]:
    """What an SDK exception says: its message, plus the result, errors and stderr it carries."""
    texts = [str(error)]
    for name in ("result", "stderr"):
        value = getattr(error, name, None)
        if isinstance(value, str):
            texts.append(value)
    errors = getattr(error, "errors", None)
    if isinstance(errors, list):
        texts += [e for e in errors if isinstance(e, str)]
    return texts


class SDKRaw:
    """Real call through claude_agent_sdk.query.

    Sets `last_usage` (the result's usage, or None) and `last_searches` on every call. Raises
    PlanAuthError for a sign-in or billing refusal and UsageLimitError for the plan's usage limit,
    whether the CLI reports them in a message or in the exception it ends with; any other SDK
    exception is raised as it is.
    """

    def __init__(self) -> None:
        self.last_usage: dict[str, Any] | None = None
        self.last_searches = 0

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

        self.last_usage = None
        self.last_searches = 0
        options = ClaudeAgentOptions(
            model=model,
            tools=list(tools),
            allowed_tools=list(tools),
            max_turns=max_turns,
            system_prompt=SYSTEM_PROMPT,
            setting_sources=[],
        )
        text_parts: list[str] = []
        result_text: str | None = None
        try:
            async for msg in query(prompt=prompt, options=options):
                if isinstance(msg, RateLimitEvent) and msg.rate_limit_info.status == "rejected":
                    raise UsageLimitError(f"plan limit: {msg.rate_limit_info.rate_limit_type}")
                if isinstance(msg, AssistantMessage):
                    if msg.error == "rate_limit":
                        raise UsageLimitError("plan limit reported on assistant message")
                    if msg.error in SIGN_IN_ERRORS:
                        raise PlanAuthError(msg.error)
                    for block in msg.content:
                        name = getattr(block, "name", None)
                        if name in SEARCH_TOOL_NAMES:
                            self.last_searches += 1
                        if hasattr(block, "text") and isinstance(block.text, str):
                            text_parts.append(block.text)
                if isinstance(msg, ResultMessage):
                    if isinstance(msg.usage, dict):
                        self.last_usage = msg.usage
                    if msg.is_error:
                        texts = [msg.result or "", *(msg.errors or [])]
                        said = next((t for t in texts if SIGN_IN_PATTERN.search(t)), None)
                        if said is not None:
                            raise PlanAuthError(said)
                        if msg.api_error_status == 429 or any(USAGE_LIMIT_PATTERN.search(t) for t in texts):
                            raise UsageLimitError(msg.result or "plan limit")
                    result_text = msg.result
        except (UsageLimitError, ConfigError):
            raise
        except Exception as e:  # what the SDK raises when the CLI fails or ends with an error result
            texts = _error_texts(e)
            said = next((t for t in texts if SIGN_IN_PATTERN.search(t)), None)
            if said is not None:
                raise PlanAuthError(said) from None
            if getattr(e, "api_error_status", None) == 429 or any(USAGE_LIMIT_PATTERN.search(t) for t in texts):
                raise UsageLimitError(_one_line(texts[0])) from None
            raise
        return (result_text if result_text is not None else "\n".join(text_parts)), self.last_searches


class ClaudeLLM:
    """ask_json over a raw call, with the one JSON repair retry, failure notes and usage totals.

    `errors`: one redacted line per failed call (not the usage limit or a ConfigError, which
    propagate). `usage`: per model, the number of calls and the input, output and cache-read
    input tokens the calls reported.
    """

    def __init__(self, raw: RawCall | None = None):
        self.raw = raw or SDKRaw()
        self.errors: list[str] = []
        self.usage: dict[str, dict[str, int]] = {}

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
        text, searches = await self._call(base, model=model, tools=tools, max_turns=max_turns)
        if text is None:
            return None, searches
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
        text, used = await self._call(repair, model=model, tools=[], max_turns=1)
        searches += used
        if text is None:
            return None, searches
        try:
            return parse_and_validate(text, schema), searches
        except ValueError:
            return None, searches

    async def _call(self, prompt: str, *, model: str, tools: list[str], max_turns: int) -> tuple[str | None, int]:
        """One raw call: (text, searches), or (None, searches it used) when it failed.

        The usage limit and configuration problems (a sign-in or billing refusal) propagate.
        """
        try:
            return await self.raw(prompt, model=model, tools=tools, max_turns=max_turns)
        except (UsageLimitError, ConfigError):
            raise
        except Exception as e:  # too many turns, an API error, a crashed CLI, anything else
            self.errors.append(f"{model} call failed, so it gave no answer: {_one_line(f'{type(e).__name__}: {e}')}")
            return None, _count_of(getattr(self.raw, "last_searches", 0))
        finally:
            self._add_usage(model)

    def _add_usage(self, model: str) -> None:
        totals = self.usage.setdefault(model, {"calls": 0, **dict.fromkeys(USAGE_FIELDS, 0)})
        totals["calls"] += 1
        reported = getattr(self.raw, "last_usage", None)
        if isinstance(reported, dict):
            for name in USAGE_FIELDS:
                totals[name] += _count_of(reported.get(name))


def _count_of(value: Any) -> int:
    """A token or search count; anything that is not a whole number of 0 or more counts as 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
