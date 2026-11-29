"""Test doubles for the Claude layer."""

from __future__ import annotations

from pra.llm import ClaudeLLM, UsageLimitError


class UsageLimitSignal:
    """Queue this in FakeRaw to make the call raise UsageLimitError."""


class FakeRaw:
    """Replays queued replies. An item is a str, (str, searches_used), or UsageLimitSignal."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.models: list[str] = []
        self.tools: list[list[str]] = []
        self.calls = 0

    async def __call__(self, prompt, *, model, tools, max_turns):
        self.calls += 1
        self.prompts.append(prompt)
        self.models.append(model)
        self.tools.append(list(tools))
        if not self.replies:
            raise AssertionError("FakeRaw has no reply left")
        item = self.replies.pop(0)
        if isinstance(item, UsageLimitSignal):
            raise UsageLimitError("fake usage limit")
        if isinstance(item, tuple):
            return item
        return item, 0


class FakeLLM(ClaudeLLM):
    """ClaudeLLM wired to FakeRaw, so parsing and retry logic are the real ones."""

    def __init__(self, replies):
        super().__init__(raw=FakeRaw(replies))
