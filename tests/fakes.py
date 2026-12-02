"""Test doubles for the Claude layer."""

from __future__ import annotations

from pra.llm import ClaudeLLM, UsageLimitError


class UsageLimitSignal:
    """Queue this in FakeRaw to make the call raise UsageLimitError."""


class Raise:
    """Queue this in FakeRaw to make the call raise `error` after it used `searches` web searches."""

    def __init__(self, error: BaseException, searches: int = 0):
        self.error = error
        self.searches = searches


class Reply:
    """Queue this in FakeRaw for a reply that came with web tool results (pra.llm.ToolResult)."""

    def __init__(self, text: str, searches: int = 0, results=()):
        self.text = text
        self.searches = searches
        self.results = list(results)


class FakeRaw:
    """Replays queued replies. An item is a str, (str, searches_used), (str, searches_used, usage),
    Reply, UsageLimitSignal, an exception instance (raised), or Raise.

    Like the real raw call, it sets `last_usage` (the usage dict of a 3-tuple item, else None),
    `last_searches` (the searches a Raise item used, else 0) and `last_tool_results` (the results
    of a Reply item, else none) on every call.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.models: list[str] = []
        self.tools: list[list[str]] = []
        self.calls = 0
        self.last_usage: dict | None = None
        self.last_searches = 0
        self.last_tool_results: list = []

    async def __call__(self, prompt, *, model, tools, max_turns):
        self.calls += 1
        self.prompts.append(prompt)
        self.models.append(model)
        self.tools.append(list(tools))
        self.last_usage = None
        self.last_searches = 0
        self.last_tool_results = []
        if not self.replies:
            raise AssertionError("FakeRaw has no reply left")
        item = self.replies.pop(0)
        if isinstance(item, UsageLimitSignal):
            raise UsageLimitError("fake usage limit")
        if isinstance(item, Raise):
            self.last_searches = item.searches
            raise item.error
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, Reply):
            self.last_tool_results = item.results
            return item.text, item.searches
        if isinstance(item, tuple):
            if len(item) == 3:
                text, searches, self.last_usage = item
                return text, searches
            return item
        return item, 0


class FakeLLM(ClaudeLLM):
    """ClaudeLLM wired to FakeRaw, so parsing and retry logic are the real ones."""

    def __init__(self, replies):
        super().__init__(raw=FakeRaw(replies))
