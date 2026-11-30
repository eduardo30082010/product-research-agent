import pytest
from pydantic import BaseModel

from fakes import FakeRaw, UsageLimitSignal
from pra.config import ConfigError
from pra.llm import ClaudeLLM, UsageLimitError, parse_and_validate


class M(BaseModel):
    x: int


def test_parses_json_in_code_fence():
    assert parse_and_validate('```json\n{"x": 1}\n```', M).x == 1


def test_parses_json_with_surrounding_text():
    assert parse_and_validate('Here you go: {"x": 2} done', M).x == 2


def test_invalid_raises_value_error():
    with pytest.raises(ValueError):
        parse_and_validate("no json here", M)


async def test_retries_once_then_none():
    llm = ClaudeLLM(raw=FakeRaw(["not json", '{"x": "no"}']))
    obj, _ = await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert obj is None
    assert llm.raw.calls == 2
    assert "validation" in llm.raw.prompts[1].lower()


async def test_retry_succeeds_and_counts_searches():
    llm = ClaudeLLM(raw=FakeRaw([("bad", 2), ('{"x": 3}', 1)]))
    obj, searches = await llm.ask_json("p", M, model="claude-sonnet-5-5", tools=["WebSearch"])
    assert obj.x == 3 and searches == 3
    assert llm.raw.tools[0] == ["WebSearch"]


async def test_usage_limit_raises():
    llm = ClaudeLLM(raw=FakeRaw([UsageLimitSignal()]))
    with pytest.raises(UsageLimitError):
        await llm.ask_json("p", M, model="claude-haiku-5-5")


async def test_refuses_with_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    llm = ClaudeLLM(raw=FakeRaw(['{"x": 1}']))
    with pytest.raises(ConfigError):
        await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert llm.raw.calls == 0


async def test_retry_repairs_json_without_tools():
    """A bad reply from a tool-using call is repaired by a cheap call with no tools,
    so web searches and plan usage are not spent twice."""
    llm = ClaudeLLM(raw=FakeRaw([("Findings: x is three", 5), ('{"x": 3}', 0)]))
    obj, searches = await llm.ask_json(
        "research", M, model="claude-sonnet-5-5", tools=["WebSearch", "WebFetch"], max_turns=8
    )
    assert obj.x == 3 and searches == 5
    assert llm.raw.tools[1] == []
    assert "Findings: x is three" in llm.raw.prompts[1]
