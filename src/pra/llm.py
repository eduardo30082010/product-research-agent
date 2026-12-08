"""Claude layer: calls Claude through the Agent SDK, signed in with the Pro plan.

Every call returns validated JSON or None. Models never do arithmetic here;
callers pass numbers in and read structured facts out.

Failures: the plan's usage limit raises UsageLimitError (the run pauses and resumes later), and a
sign-in or billing problem raises a ConfigError (PlanAuthError for the sign-in), which retrying
cannot fix. Any other failed call (too many turns, an API error after the CLI's own retries, a
crashed CLI) gives no answer: ask_json returns None, as for an invalid reply, and notes one
redacted line in ClaudeLLM.errors for the run summary. MAX_NOT_RAN calls in a row where Claude
Code never started raise ClaudeNotRunningError, so the run stops and resumes later instead of
finishing with no answers. ClaudeLLM.usage adds up calls and tokens
per model. ClaudeLLM.last_tool_results holds what the web tools returned during the last ask_json
call, so code opens only pages the model's own search returned (pricecheck.py). It is never saved or logged.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from pra.config import ConfigError, assert_plan_billing
from pra.db import redact

T = TypeVar("T", bound=BaseModel)

SEARCH_TOOL_NAMES = {"WebSearch", "web_search"}
WEB_TOOL_NAMES = SEARCH_TOOL_NAMES | {"WebFetch", "web_fetch"}
USAGE_LIMIT_PATTERN = re.compile(r"usage limit|limit reached|rate.?limit", re.IGNORECASE)
# Claude Code's words for a missing, expired or refused sign-in.
SIGN_IN_PATTERN = re.compile(r"not logged in|please run /login|invalid api key|authentication", re.IGNORECASE)
SIGN_IN_ERRORS = frozenset({"authentication_failed", "billing_error"})  # AssistantMessage.error values
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
MAX_DETAIL = 300  # characters of an error kept in one summary line
MAX_NOT_RAN = 3  # calls in a row where Claude Code never started before the run stops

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


class ClaudeNotRunningError(Exception):
    """MAX_NOT_RAN calls in a row ended before Claude Code said anything: it is not starting.

    Not caught by the stages, so the pipeline treats it as a crash: the run stops (exit code 75)
    and the next start resumes it, instead of finishing with every model answer missing.
    """


class PlanAuthError(ConfigError):
    """Claude Code is not signed in with the Pro plan, or its sign-in or billing was refused.

    Retrying cannot fix it: the owner signs the bundled Claude Code in again (SIGN_IN_STEPS).
    """

    def __init__(self, detail: str = ""):
        said = _one_line(detail, limit=160)
        head = "Claude Code could not use your Claude Pro plan sign-in"
        super().__init__(f"{head}{f' (it said: {said})' if said else ''}. {SIGN_IN_STEPS}")


@dataclass(frozen=True)
class ToolResult:
    """What one web tool call returned, or one hit of a search that returns its hits separately."""

    text: str
    url: str | None = None  # the one page the text came from; None for plain search text about several pages
    asked: str = ""  # the model's own words in the tool call (search query or fetch prompt)
    refused: bool = False  # the page at `url` did not open; `text` is then empty


class RawCall(Protocol):
    """One model call. A raw call may also set `last_usage` (the call's token usage dict, or None),
    `last_searches` (web searches used so far, also when it raises) and `last_tool_results` (a
    ToolResult list: what the web tools returned) on itself."""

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


_TEXT_KEYS = ("title", "text", "snippet", "data", "content", "source")  # where tool results hold readable text


def _strings(value: Any) -> list[str]:
    """The readable text in a tool result's content: not encoded files, and nothing of an error block."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    if isinstance(value, dict):
        kind = str(value.get("type"))
        if kind != "base64" and not kind.endswith("_error"):
            return [text for key in _TEXT_KEYS for text in _strings(value.get(key))]
    return []


def _is_error(block: Any) -> bool:
    parts = block.content if isinstance(block.content, list) else [block.content]
    return bool(getattr(block, "is_error", None)) or any(
        isinstance(part, dict) and str(part.get("type")).endswith("_error") for part in parts)


def _tool_results(msg: Any, asked: dict[str, dict[str, Any]]) -> list[ToolResult]:
    """What the web tools returned in one message. `asked` holds this call's web tool inputs by id.

    A page that did not open is noted without its text: an error, or a refusal, a redirect or an HTTP error,
    which the CLI reports as a normal result with that code. Left out: failed searches, and answers to
    anything that is not a web tool call of this stream.
    """
    from claude_agent_sdk import ServerToolResultBlock, ToolResultBlock

    detail = getattr(msg, "tool_use_result", None)
    code = detail.get("code") if isinstance(detail, dict) else None
    failed = isinstance(code, int) and not 200 <= code < 300
    found: list[ToolResult] = []
    for block in msg.content if isinstance(msg.content, list) else []:
        if not isinstance(block, (ToolResultBlock, ServerToolResultBlock)):
            continue
        use = asked.get(block.tool_use_id)
        if use is None:
            continue
        if failed or _is_error(block):
            if isinstance(use.get("url"), str):
                found.append(ToolResult(text="", url=use["url"], refused=True))
            continue
        words = " ".join(value for key, value in use.items() if key != "url" and isinstance(value, str))
        loose: list[str] = []  # text that names no page of its own
        for part in block.content if isinstance(block.content, list) else [block.content]:
            page = (part.get("source") or part.get("url")) if isinstance(part, dict) else None
            text = "\n".join(_strings(part))
            if not isinstance(page, str):
                loose.append(text)
            elif text:
                found.append(ToolResult(text=text, url=page, asked=words))
        if text := "\n".join(loose).strip():
            page = use.get("url")
            found.append(ToolResult(text=text, url=page if isinstance(page, str) else None, asked=words))
    return found


class SDKRaw:
    """Real call through claude_agent_sdk.query.

    Sets `last_usage` (the result's usage, or None), `last_searches` and `last_tool_results` (what
    the web tools returned) on every call. Raises PlanAuthError for a sign-in or billing refusal and
    UsageLimitError for the plan's usage limit, whether the CLI reports them in a message or in the
    exception it ends with; any other SDK exception is raised as it is.
    """

    def __init__(self) -> None:
        self.last_usage: dict[str, Any] | None = None
        self.last_searches = 0
        self.last_tool_results: list[ToolResult] = []

    async def __call__(
        self, prompt: str, *, model: str, tools: list[str], max_turns: int
    ) -> tuple[str, int]:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            RateLimitEvent,
            ResultMessage,
            UserMessage,
            query,
        )

        self.last_usage = None
        self.last_searches = 0
        self.last_tool_results = []
        self.last_ran = False  # True once Claude Code sends any message
        asked: dict[str, dict[str, Any]] = {}  # this call's web tool inputs by tool use id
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
            # A raise inside the loop does not close the query, and an open one logs an asyncio error
            # when the program ends.
            async with contextlib.aclosing(query(prompt=prompt, options=options)) as messages:
                async for msg in messages:
                    self.last_ran = True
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
                            if name in WEB_TOOL_NAMES:
                                asked[block.id] = block.input if isinstance(block.input, dict) else {}
                            if hasattr(block, "text") and isinstance(block.text, str):
                                text_parts.append(block.text)
                    if isinstance(msg, (AssistantMessage, UserMessage)):
                        self.last_tool_results += _tool_results(msg, asked)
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
    propagate). `usage`: per model, the number of calls and the input, output, cache-read and
    cache-write tokens the calls reported. `last_tool_results`: what the web tools returned during the
    last ask_json call (empty when no tool was used, or when the raw call does not say).
    """

    def __init__(self, raw: RawCall | None = None):
        self.raw = raw or SDKRaw()
        self.errors: list[str] = []
        self.usage: dict[str, dict[str, int]] = {}
        self.last_tool_results: list[ToolResult] = []
        self.not_ran = 0  # calls in a row where Claude Code never started

    async def ask_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        tools: list[str] | None = None,
        max_turns: int = 1,
    ) -> tuple[T | None, int]:
        self.last_tool_results = []
        assert_plan_billing()
        tools = tools or []
        base = prompt + _schema_instruction(schema)
        text, searches = await self._call(base, model=model, tools=tools, max_turns=max_turns)
        # Kept before the repair call below: it uses no tools, so it leaves the raw call's list empty.
        self.last_tool_results = list(getattr(self.raw, "last_tool_results", None) or [])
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
            out = await self.raw(prompt, model=model, tools=tools, max_turns=max_turns)
            self.not_ran = 0
            return out
        except (UsageLimitError, ConfigError, ClaudeNotRunningError):
            raise
        except Exception as e:  # too many turns, an API error, a crashed CLI, anything else
            # A raw call that does not say (test fakes) counts as one that ran.
            self.not_ran = 0 if getattr(self.raw, "last_ran", True) else self.not_ran + 1
            if self.not_ran >= MAX_NOT_RAN:
                raise ClaudeNotRunningError(
                    f"{self.not_ran} Claude calls in a row failed before Claude Code started: "
                    f"{_one_line(f'{type(e).__name__}: {e}')}"
                ) from None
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
                # A run saved before a field was counted resumes without it.
                totals[name] = totals.get(name, 0) + _count_of(reported.get(name))


def _count_of(value: Any) -> int:
    """A token or search count; anything that is not a whole number of 0 or more counts as 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
