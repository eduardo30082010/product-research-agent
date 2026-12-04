import claude_agent_sdk
import pytest
from claude_agent_sdk import (
    AssistantMessage,
    CLIConnectionError,
    ProcessError,
    ResultError,
    ResultMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from pydantic import BaseModel

from fakes import FakeRaw, Raise, Reply, UsageLimitSignal
from pra import llm as llm_mod
from pra.config import ConfigError
from pra.llm import ClaudeLLM, ToolResult, UsageLimitError, parse_and_validate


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


# --- failed calls (review I2) ----------------------------------------------------------------

SECRET = "cj-secret-value-for-llm-tests"


def max_turns_error() -> ResultError:
    data = {"type": "result", "subtype": "error_max_turns", "is_error": True, "terminal_reason": "max_turns",
            "errors": ["Reached maximum number of turns (8)"]}
    return ResultError("Claude Code returned an error result: Reached maximum number of turns (8)", data=data,
                       exit_code=1)


def api_error() -> ResultError:
    data = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 529,
            "result": "API Error: 529 Overloaded after 10 retries", "terminal_reason": "api_error"}
    return ResultError("Claude Code returned an error result: API Error: 529 Overloaded", data=data, exit_code=1)


FAILURES = {
    "max turns": max_turns_error,
    "api error": api_error,
    "cli gone": lambda: CLIConnectionError("Failed to start Claude Code: connection closed"),
    "process": lambda: ProcessError("Command failed", exit_code=3, stderr=f"crash near token {SECRET}\nline two"),
    "anything else": lambda: RuntimeError("unexpected SDK bug"),
}


@pytest.mark.parametrize("make_error", FAILURES.values(), ids=FAILURES.keys())
async def test_a_failed_call_gives_no_answer_and_one_error_line(monkeypatch, make_error):
    monkeypatch.setenv("CJ_API_KEY", SECRET)
    error = make_error()
    llm = ClaudeLLM(raw=FakeRaw([Raise(error, searches=2)]))
    obj, searches = await llm.ask_json("p", M, model="claude-sonnet-5-5", tools=["WebSearch"], max_turns=8)
    assert obj is None
    assert searches == 2  # the searches the failed call had already used still count
    assert llm.raw.calls == 1  # nothing to repair: no second call
    [line] = llm.errors
    assert "claude-sonnet-5-5" in line and type(error).__name__ in line
    assert "\n" not in line and SECRET not in line


async def test_a_failed_repair_call_keeps_the_searches_of_the_first_call():
    llm = ClaudeLLM(raw=FakeRaw([("not json", 3), CLIConnectionError("connection closed")]))
    obj, searches = await llm.ask_json("p", M, model="claude-sonnet-5-5", tools=["WebSearch"], max_turns=8)
    assert (obj, searches) == (None, 3)
    assert llm.raw.calls == 2 and len(llm.errors) == 1


async def test_errors_add_up_across_calls():
    llm = ClaudeLLM(raw=FakeRaw([RuntimeError("one"), '{"x": 1}', RuntimeError("two")]))
    assert (await llm.ask_json("p", M, model="claude-haiku-5-5"))[0] is None
    assert (await llm.ask_json("p", M, model="claude-haiku-5-5"))[0].x == 1
    assert (await llm.ask_json("p", M, model="claude-haiku-5-5"))[0] is None
    assert len(llm.errors) == 2 and "one" in llm.errors[0] and "two" in llm.errors[1]


@pytest.mark.parametrize("make_error", [
    lambda: llm_mod.PlanAuthError("Not logged in · Please run /login"),
    lambda: ConfigError("ANTHROPIC_BASE_URL is set"),
], ids=["sign-in", "config"])
async def test_sign_in_and_config_problems_propagate(make_error):
    error = make_error()
    llm = ClaudeLLM(raw=FakeRaw([error, '{"x": 1}']))
    with pytest.raises(type(error)):
        await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert llm.raw.calls == 1 and llm.errors == []


def test_plan_auth_error_says_how_to_sign_in_again():
    error = llm_mod.PlanAuthError("Not logged in · Please run /login")
    assert isinstance(error, ConfigError)
    text = str(error)
    assert "Not logged in" in text
    assert r".venv\Lib\site-packages\claude_agent_sdk\_bundled\claude.exe" in text
    assert "/login" in text and "Pro plan" in text and "PowerShell" in text
    assert "docs/spike-notes.md" in text


# --- the SDK call: errors it classifies, usage it keeps (review I2, M10) ----------------------


def fake_query(*messages, error: BaseException | None = None):
    """A stand-in for claude_agent_sdk.query that yields `messages`, then raises `error`."""
    seen = {}

    async def query(*, prompt, options):
        seen["options"] = options
        for message in messages:
            yield message
        if error is not None:
            raise error

    return query, seen


def result(text='{"x": 1}', *, is_error=False, errors=None, usage=None, status=None, subtype="success"):
    return ResultMessage(subtype=subtype, duration_ms=10, duration_api_ms=8, is_error=is_error, num_turns=1,
                         session_id="s", result=text, errors=errors, usage=usage, api_error_status=status)


def assistant(*blocks, error=None):
    return AssistantMessage(content=list(blocks), model="claude-sonnet-5-5", error=error)


async def call_sdk(monkeypatch, *messages, error=None):
    query, _ = fake_query(*messages, error=error)
    monkeypatch.setattr(claude_agent_sdk, "query", query)
    raw = llm_mod.SDKRaw()
    out = await raw("p", model="claude-sonnet-5-5", tools=["WebSearch"], max_turns=8)
    return raw, out


@pytest.mark.parametrize("code", ["authentication_failed", "billing_error"])
async def test_sdk_assistant_sign_in_error_is_a_plan_auth_error(monkeypatch, code):
    with pytest.raises(llm_mod.PlanAuthError, match=code):
        await call_sdk(monkeypatch, assistant(TextBlock("Please run /login"), error=code))


@pytest.mark.parametrize("result_kwargs", [
    {"text": "Not logged in · Please run /login", "is_error": True},
    {"text": None, "is_error": True, "errors": ["Invalid API key · Please run /login"]},
    {"text": 'API Error: 401 {"type":"error","error":{"type":"authentication_error"}}', "is_error": True},
], ids=["not logged in", "invalid api key", "authentication"])
async def test_sdk_error_result_about_sign_in_is_a_plan_auth_error(monkeypatch, result_kwargs):
    with pytest.raises(llm_mod.PlanAuthError):
        await call_sdk(monkeypatch, result(**result_kwargs))


async def test_sdk_exception_about_sign_in_is_a_plan_auth_error(monkeypatch):
    crash = ProcessError("Command failed", exit_code=1, stderr="Not logged in · Please run /login")
    with pytest.raises(llm_mod.PlanAuthError, match="Not logged in"):
        await call_sdk(monkeypatch, error=crash)


async def test_sdk_other_exception_is_raised_as_it_is(monkeypatch):
    crash = max_turns_error()
    with pytest.raises(ResultError) as raised:
        await call_sdk(monkeypatch, assistant(ToolUseBlock("t1", "WebSearch", {"query": "q"})), error=crash)
    assert raised.value is crash


async def test_sdk_usage_limit_in_an_exception_still_pauses(monkeypatch):
    crash = ProcessError("Command failed", exit_code=1, stderr="Claude AI usage limit reached|1764460800")
    with pytest.raises(UsageLimitError):
        await call_sdk(monkeypatch, error=crash)


def sdk_llm(monkeypatch, *calls):
    """A ClaudeLLM over the real SDKRaw; each call replays the next (messages, error) pair."""
    queue = [fake_query(*messages, error=error)[0] for messages, error in calls]

    def query(*, prompt, options):
        return queue.pop(0)(prompt=prompt, options=options)

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    return ClaudeLLM()


NOT_STARTED = ((), ProcessError("Command failed", exit_code=3221225794))  # Windows 0xC0000142
RAN_THEN_FAILED = ((assistant(TextBlock("thinking")),), max_turns_error())


async def test_three_calls_in_a_row_where_claude_never_ran_stop_the_run(monkeypatch):
    llm = sdk_llm(monkeypatch, NOT_STARTED, NOT_STARTED, NOT_STARTED)
    for _ in range(2):
        assert (await llm.ask_json("p", M, model="claude-haiku-5-5"))[0] is None
    with pytest.raises(llm_mod.ClaudeNotRunningError, match="3221225794"):
        await llm.ask_json("p", M, model="claude-haiku-5-5")


async def test_a_call_that_ran_resets_the_count(monkeypatch):
    ok = ((result(),), None)
    llm = sdk_llm(monkeypatch, NOT_STARTED, NOT_STARTED, ok, NOT_STARTED, NOT_STARTED,
                  RAN_THEN_FAILED, RAN_THEN_FAILED, RAN_THEN_FAILED)
    for _ in range(8):
        await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert len(llm.errors) == 7  # every failure is noted, none stopped the run


async def test_sdk_success_mentioning_authentication_is_not_an_error(monkeypatch):
    raw, (text, searches) = await call_sdk(monkeypatch, result('{"x": 1, "note": "authentication app"}'))
    assert text == '{"x": 1, "note": "authentication app"}' and searches == 0


async def test_sdk_keeps_the_last_usage_and_searches(monkeypatch):
    usage = {"input_tokens": 120, "output_tokens": 40, "cache_read_input_tokens": 3000,
             "cache_creation_input_tokens": 500, "service_tier": "standard"}
    raw, (text, searches) = await call_sdk(
        monkeypatch, assistant(ToolUseBlock("t1", "WebSearch", {"query": "q"})), result(usage=usage)
    )
    assert searches == 1 and raw.last_searches == 1
    assert raw.last_usage == usage
    # The next call starts clean, so a call that fails before its result reports no usage.
    query, _ = fake_query(error=RuntimeError("gone"))
    monkeypatch.setattr(claude_agent_sdk, "query", query)
    with pytest.raises(RuntimeError):
        await raw("p", model="claude-sonnet-5-5", tools=[], max_turns=1)
    assert raw.last_usage is None and raw.last_searches == 0


async def test_sdk_searches_before_a_failure_are_kept(monkeypatch):
    query, _ = fake_query(assistant(ToolUseBlock("t1", "WebSearch", {"query": "a"})),
                          assistant(ToolUseBlock("t2", "WebSearch", {"query": "b"})), error=max_turns_error())
    monkeypatch.setattr(claude_agent_sdk, "query", query)
    llm = ClaudeLLM()
    obj, searches = await llm.ask_json("p", M, model="claude-sonnet-5-5", tools=["WebSearch"], max_turns=8)
    assert (obj, searches) == (None, 2)
    assert "ResultError" in llm.errors[0]


async def test_sdk_closes_the_query_when_the_usage_limit_stops_it(monkeypatch):
    # Live run 3: an open query made asyncio print "aclose(): asynchronous generator is already running".
    closed = []

    async def query(*, prompt, options):
        try:
            yield assistant(TextBlock("limit"), error="rate_limit")
            yield result()
        finally:
            closed.append(True)

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    with pytest.raises(UsageLimitError):
        await llm_mod.SDKRaw()("p", model="claude-sonnet-5-5", tools=[], max_turns=1)
    assert closed == [True]


# --- what the web tools returned (evidence for competitor prices) -----------------------------

SHOP = "https://shop.example.com/p/1"
SEARCH = ToolUseBlock("t1", "WebSearch", {"query": "posture corrector price", "allowed_domains": ["example.com"]})
FETCH = ToolUseBlock("t2", "WebFetch", {"url": SHOP, "prompt": "What is the price?"})
LINKS = f'Web search results for query: "posture corrector price"\n\nLinks: [{{"title":"Shop","url":"{SHOP}"}}]'


def returned(tool_use_id, content, *, is_error=None, detail=None):
    return UserMessage(content=[ToolResultBlock(tool_use_id, content, is_error)], tool_use_result=detail)


async def test_sdk_collects_what_the_web_tools_returned(monkeypatch):
    raw, _ = await call_sdk(
        monkeypatch,
        assistant(SEARCH), returned("t1", LINKS),
        assistant(FETCH), returned("t2", [{"type": "text", "text": "The price is $24.99"}], detail={"code": 200}),
        result(),
    )
    assert raw.last_tool_results == [
        ToolResult(text=LINKS, url=None, asked="posture corrector price"),
        ToolResult(text="The price is $24.99", url=SHOP, asked="What is the price?"),
    ]


async def test_sdk_keeps_each_hit_of_a_search_apart(monkeypatch):
    other = "https://other.example.com/p"
    hits = [{"type": "search_result", "source": SHOP, "title": "Shop", "content": [{"type": "text", "text": "$24.99"}]},
            {"type": "search_result", "source": other, "title": "Other", "content": [{"type": "text", "text": "$31.00"}]}]
    raw, _ = await call_sdk(monkeypatch, assistant(SEARCH), returned("t1", hits), result())
    assert [(r.url, "$24.99" in r.text, "$31.00" in r.text) for r in raw.last_tool_results] == [
        (SHOP, True, False), (other, False, True)]


async def test_sdk_collects_server_side_web_results(monkeypatch):
    page = {"type": "web_fetch_result", "url": SHOP, "content": {"type": "document", "title": "Shop", "source": {
        "type": "text", "media_type": "text/plain", "data": "Only $24.99"}}}
    pdf = {"type": "web_fetch_result", "url": SHOP, "content": {"type": "document", "source": {
        "type": "base64", "media_type": "application/pdf", "data": "24.99"}}}
    raw, _ = await call_sdk(
        monkeypatch,
        assistant(ServerToolUseBlock("s1", "web_fetch", {"url": SHOP}), ServerToolResultBlock("s1", page),
                  ServerToolUseBlock("s2", "web_fetch", {"url": SHOP}), ServerToolResultBlock("s2", pdf)),
        result(),
    )
    [fetched] = raw.last_tool_results
    assert fetched.url == SHOP and "Only $24.99" in fetched.text


@pytest.mark.parametrize("messages", [
    [assistant(FETCH), returned("t2", f"Failed to open {SHOP}: $24.99", is_error=True)],
    # The CLI reports a refused page, a redirect or an HTTP error as a normal result with its code.
    [assistant(FETCH), returned("t2", "Not fetched: $24.99", detail={"code": 0, "codeText": "Not Fetched"})],
    [assistant(FETCH), returned("t2", f"REDIRECT DETECTED: {SHOP} $24.99", detail={"code": 301})],
    [assistant(FETCH), returned("t2", "Forbidden $24.99", detail={"code": 403})],
    [assistant(ServerToolUseBlock("s1", "web_fetch", {"url": SHOP}), ServerToolResultBlock(
        "s1", {"type": "web_fetch_tool_result_error", "error_code": "url_not_accessible"}))],
], ids=["error", "not fetched", "redirect", "http error", "server side"])
async def test_sdk_notes_a_page_that_did_not_open_without_its_text(monkeypatch, messages):
    raw, _ = await call_sdk(monkeypatch, *messages, result())
    assert raw.last_tool_results == [ToolResult(text="", url=SHOP, refused=True)]


@pytest.mark.parametrize("messages", [
    [returned("t2", "$24.99")],  # an answer to no web tool call of this stream
    [assistant(ToolUseBlock("t2", "Bash", {"command": "echo"})), returned("t2", f"{SHOP} $24.99")],
    [assistant(ServerToolUseBlock("t2", "advisor", {}), ServerToolResultBlock("t2", {"type": "advisor_result",
                                                                                     "text": f"{SHOP} $24.99"}))],
    [assistant(TextBlock(f"{SHOP} costs $24.99"))],  # the model's own words
    [UserMessage(content=f"{SHOP} costs $24.99")],
    [assistant(SEARCH), returned("t1", [{"type": "web_search_tool_result_error", "text": "$24.99"}])],
    [assistant(SEARCH), returned("t1", f"{SHOP} $24.99", is_error=True)],
    [assistant(FETCH), returned("t2", None)],
], ids=["unknown call", "other tool", "advisor", "model text", "user text", "search error", "failed search", "empty"])
async def test_sdk_collects_nothing_else(monkeypatch, messages):
    raw, _ = await call_sdk(monkeypatch, *messages, result())
    assert raw.last_tool_results == []


async def test_sdk_tool_results_start_clean_on_every_call(monkeypatch):
    raw, _ = await call_sdk(monkeypatch, assistant(SEARCH), returned("t1", LINKS), result())
    assert len(raw.last_tool_results) == 1
    # A tool call of the last call does not make an answer in this one a web result.
    query, _ = fake_query(returned("t1", LINKS), result())
    monkeypatch.setattr(claude_agent_sdk, "query", query)
    await raw("p", model="claude-sonnet-5-5", tools=[], max_turns=1)
    assert raw.last_tool_results == []


FOUND = ToolResult(text="$24.99", url=SHOP, asked="price?")


async def test_ask_json_gives_the_tool_results_of_its_own_call():
    llm = ClaudeLLM(raw=FakeRaw([Reply('{"x": 1}', results=[FOUND]), '{"x": 2}']))
    assert llm.last_tool_results == []
    await llm.ask_json("p", M, model="claude-sonnet-5-5", tools=["WebFetch"], max_turns=8)
    assert llm.last_tool_results == [FOUND]
    await llm.ask_json("p", M, model="claude-sonnet-5-5")
    assert llm.last_tool_results == []


async def test_the_repair_call_does_not_wipe_the_tool_results():
    llm = ClaudeLLM(raw=FakeRaw([Reply("not json", results=[FOUND]), '{"x": 3}']))
    obj, _ = await llm.ask_json("p", M, model="claude-sonnet-5-5", tools=["WebFetch"], max_turns=8)
    assert obj.x == 3 and llm.raw.calls == 2
    assert llm.raw.last_tool_results == []  # the repair call used no tool
    assert llm.last_tool_results == [FOUND]


async def test_a_call_that_stops_the_run_leaves_no_old_tool_results():
    llm = ClaudeLLM(raw=FakeRaw([Reply('{"x": 1}', results=[FOUND]), UsageLimitSignal()]))
    await llm.ask_json("p", M, model="claude-sonnet-5-5")
    with pytest.raises(UsageLimitError):
        await llm.ask_json("p", M, model="claude-sonnet-5-5")
    assert llm.last_tool_results == []


async def test_a_raw_call_without_tool_results_gives_none():
    async def bare(prompt, *, model, tools, max_turns):
        return '{"x": 1}', 0

    llm = ClaudeLLM(raw=bare)
    await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert llm.last_tool_results == []


# --- usage per model (review M10) ----------------------------------------------------------


def tokens(inp, out, cached=0, written=0):
    return {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": written}


async def test_usage_adds_up_per_model():
    llm = ClaudeLLM(raw=FakeRaw([
        ('{"x": 1}', 0, tokens(100, 10, 1000, 400)),
        ("not json", 1, tokens(200, 20, 2000)),  # the repair call below counts as a call too
        ('{"x": 2}', 0, tokens(50, 5)),
        ('{"x": 3}', 0, tokens(7, 3, 30, 5)),
    ]))
    await llm.ask_json("p", M, model="claude-haiku-5-5")
    await llm.ask_json("p", M, model="claude-sonnet-5-5")
    await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert llm.usage == {
        "claude-haiku-5-5": {"calls": 2, **tokens(107, 13, 1030, 405)},
        "claude-sonnet-5-5": {"calls": 2, **tokens(250, 25, 2000)},
    }


async def test_usage_counts_failed_calls_and_ignores_odd_values():
    llm = ClaudeLLM(raw=FakeRaw([
        Raise(RuntimeError("gone")),
        ('{"x": 1}', 0, {"input_tokens": None, "output_tokens": "9", "cache_read_input_tokens": True}),
    ]))
    await llm.ask_json("p", M, model="claude-opus-5-5")
    await llm.ask_json("p", M, model="claude-opus-5-5")
    assert llm.usage == {
        "claude-opus-5-5": {"calls": 2, **tokens(0, 0)},
    }


async def test_usage_adds_to_totals_saved_before_cache_writes_were_counted():
    llm = ClaudeLLM(raw=FakeRaw([('{"x": 1}', 0, tokens(1, 2, 3, 4))]))
    llm.usage["claude-haiku-5-5"] = {"calls": 5, "input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 30}
    obj, _ = await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert obj == M(x=1)
    assert llm.usage["claude-haiku-5-5"] == {"calls": 6, **tokens(11, 22, 33, 4)}


async def test_usage_of_a_raw_call_without_usage_is_counted_as_calls_only():
    async def bare(prompt, *, model, tools, max_turns):
        return '{"x": 1}', 0

    llm = ClaudeLLM(raw=bare)
    await llm.ask_json("p", M, model="claude-haiku-5-5")
    assert llm.usage["claude-haiku-5-5"]["calls"] == 1
