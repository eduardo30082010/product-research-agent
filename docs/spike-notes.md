# Spike notes

## 2026-11-29: Claude plan access (Task 2)

- `claude-agent-sdk` 0.2.189 bundles Claude Code CLI 2.1.332 at `.venv/Lib/site-packages/claude_agent_sdk/_bundled/claude.exe`.
- First `pra spike` from inside the Claude desktop app: all four calls failed with
  `Not logged in · Please run /login`. The desktop app signs in through its own host
  connection; the bundled CLI has no stored plan sign-in (`~/.claude/.credentials.json`
  holds only MCP connector tokens).
- Needed: the owner signs in once with the bundled CLI (`/login`, Claude account, Pro plan),
  from a normal PowerShell window. Then rerun `uv run pra spike` from that window and from
  Task Scheduler.
- Usage-limit detection implemented (not yet observed live): `RateLimitEvent` with
  status `rejected`, `AssistantMessage.error == "rate_limit"`, or an error `ResultMessage`
  with HTTP 429 or "usage limit" text.

## 2026-11-29: after owner sign-in

- Owner signed in the bundled CLI with the Pro plan (`subscriptionType=pro`).
- `uv run pra spike` with Claude/Anthropic env vars removed: Haiku 5.5 ok (4.2 s), Sonnet 5.5 ok (3.2 s),
  Opus 5.5 ok (4.0 s), Sonnet web search ok, 1 search (10.3 s).
- Same spike started by a one-off Task Scheduler task (current user, interactive logon type): exit 0,
  all four ok. Task removed afterwards. Unattended runs work while the owner is logged on to Windows.
- Gotcha: a run started from inside the Claude desktop app inherits its `CLAUDE_*`/`ANTHROPIC_BASE_URL`
  variables. Scheduled and terminal runs do not. Test live runs from a normal terminal or the scheduler.
- Plan usage per spike: not measured (owner can compare `/usage` before and after). Measured in Task 15.
