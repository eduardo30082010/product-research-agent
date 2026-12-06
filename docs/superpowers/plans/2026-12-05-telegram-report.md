# Telegram Report Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When `pra run` ends with 0, 78 or 1, n8n sends the owner a Telegram message (the report attached for 0).

**Architecture:** `pra run` posts once, at its very end, to an n8n webhook on this PC; a new module `src/pra/notify.py` builds and sends that request and never lets a failure touch the run. An n8n workflow (Webhook with Header Auth, then Telegram) sends the message.

**Tech Stack:** Python 3.13, httpx (already a dependency), pytest; n8n in Docker (`127.0.0.1:5678`), n8n MCP tools, Workflow SDK.

**Spec:** docs/superpowers/specs/2026-12-05-telegram-report-design.md

## Global Constraints

- No Claude call for the notification.
- A notification error never changes the exit code, the run's status or its report; it prints one line.
- Env names: `PRA_N8N_WEBHOOK_URL`, `PRA_N8N_SECRET`; header `X-PRA-Secret`; webhook path `pra-run`.
- Both env values unset or blank: send nothing, print nothing.
- Exit codes that notify: 0, 78, 1. Never 75.
- No secret printed, logged or committed. The bot token is entered by the owner in the n8n UI only.
- Telegram text at most 4096 characters.
- Files keep their per-line endings (scratchpad `endings.py`). Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- n8n off or Docker stopped (connection refused): the run's exit code is unchanged and one line says the message was not sent. Test in Task 1.
- n8n slow (timeout): same as above, within about 10 seconds. Test in Task 1.
- A run resumed on a later day: the report attached is the one this run just wrote (newest `report.html` under `reports\`), not an older one. Test in Task 1.
- A report with picks and one with none: the summary counts both correctly and stays under 4096 characters. Test in Task 1.
- The secret appears in the request header only, never in printed output or the error line. Test in Task 1.

---

### Task 1: notify.py and the hook in `pra run`

**Files:**
- Create: `src/pra/notify.py`, `tests/test_notify.py`
- Modify: `src/pra/pipeline.py` (`_say` at line 370, `main_run` at line 1327), `.env.example`, `README.md`

**Interfaces:**
- Produces: `summary(md_text: str) -> str`; `notify(code: int, result: str, reports_dir: Path, *, url: str | None, secret: str | None, transport: httpx.BaseTransport | None = None) -> None`.
- Request (consumed by Task 2): `POST <url>`, header `X-PRA-Secret: <secret>`, multipart form fields `exit_code` (text), `result` (the run's last printed line), `summary` (text; empty unless 0), and for 0 a file field `report` (`report.html`, `text/html`).

- [ ] **Step 1: Write the failing tests** in `tests/test_notify.py` (httpx.MockTransport records requests):
  - `test_done_sends_summary_and_report`: code 0, a `reports/2026-12-05/report.html` and `report.md`; one POST to the url, header `X-PRA-Secret` equals the secret, fields `exit_code == "0"`, `summary` non-empty, file `report` with the html bytes.
  - `test_needs_you_sends_the_result_line` for 78 and 1: `result` field equals the line passed, no file.
  - `test_paused_sends_nothing` (75) and `test_unset_sends_nothing` (url or secret None or blank): no request, nothing printed.
  - `test_refused_or_timeout_prints_one_line` (transport raises `httpx.ConnectError`, then `httpx.ReadTimeout`): no exception, exactly one printed line containing "not sent", and the secret not in it.
  - `test_newest_report_is_attached`: two report folders; the one with the newest `report.html` mtime is sent.
  - `test_summary_counts_picks`: report.md text with `## United States (USD)`, `### Proven and rising` with two `#### 1.`/`#### 2.` picks and an empty `### Emerging (higher risk)`; summary names the date, says 2 picks for that list with their names, 0 for the other, includes the "### Selection funnel" lines, and `len(summary) <= 4096` for a long report.
  - In `tests/test_pipeline.py`: `test_main_run_notifies_once_with_its_exit_code` (monkeypatch `notify.notify` and the run so `main_run` returns 78 early): called once with code 78 and the printed line.

- [ ] **Step 2: Run them, expect FAIL**

Run: `uv run pytest tests/test_notify.py -q`
Expected: FAIL (`pra.notify` missing).

- [ ] **Step 3: Implement**
  - `notify.py`: `summary` parses report.md headings (`#` date line, `##` country, `###` list, `####` pick) and the "### Selection funnel" bullets, cut to 4096. `notify` returns at once for 75 or unset values; picks the newest `reports/*/report.html` for 0; posts with `httpx.Client(timeout=10, transport=transport)`; catches `Exception` and prints `pra run: Telegram report not sent (<ExceptionType>)` (no message text that could echo the url or secret).
  - `pipeline.py`: `_say` keeps the last line it printed (module variable); the current body of `main_run` moves to `_main_run()`, and `main_run()` returns its code after calling `notify.notify(code, last_line, REPORTS_DIR, url=_env("PRA_N8N_WEBHOOK_URL"), secret=_env("PRA_N8N_SECRET"))`.
  - `.env.example`: both names, commented "Optional: Telegram report through n8n (see README)". `check-keys` only lists names from `.env.example` and requires `RUN_NEEDS`, so nothing else changes; confirm with its test.
  - `README.md`: section "Telegram report (optional)": create the bot with @BotFather, add the Telegram credential and a Header Auth credential (name `X-PRA-Secret`) in n8n, generate the secret with `powershell -c "[guid]::NewGuid().ToString('N')"`, put both values in `.env`, publish the workflow.

- [ ] **Step 4: Run the full suite, expect PASS**

Run: `uv run pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/pra/notify.py src/pra/pipeline.py tests/test_notify.py tests/test_pipeline.py .env.example README.md docs/superpowers
git commit -m "feat: send the run's result to an n8n webhook for a Telegram report"
```

### Task 2: the n8n workflow and an end-to-end check

**Files:** none in the repo (the workflow lives in n8n).

**Interfaces:**
- Consumes: the request from Task 1.
- Produces: n8n workflow "PRA run report", webhook path `pra-run`.

- [ ] **Step 1: Owner setup (stop and ask the owner):** bot from @BotFather; Telegram credential in the n8n UI; a message to the bot; Header Auth credential `X-PRA-Secret` with the generated secret; the same values in `.env`. Find the chat ID with a Telegram Trigger test or getUpdates, as the SDK reference allows.

- [ ] **Step 2: Build the workflow** with the n8n MCP tools, after `get_workflow_sdk_reference` and `get_workflow_best_practices`: Webhook (POST, path `pra-run`, Header Auth credential, binary data in, respond when done) then Switch on `exit_code`: `0` sends Telegram text "PRA report <date>" plus `summary`, then Telegram sendDocument with the `report` binary; `78`/`1` sends Telegram text with `result`. Validate it.

- [ ] **Step 3: Test it:** `test_workflow` with pinned data for 0 and 78, then publish (after the owner says yes), then one real POST from Python: `uv run python -c "from pra import notify ..."` with the latest report.
Expected: two Telegram messages arrive (report with the file, alert).

- [ ] **Step 4: Ledger the workflow id and URL.** Nothing to commit.
