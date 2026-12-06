# Report to Telegram when a run ends

Short design (a small change), 2026-12-05.

## Intent

The owner wants the report sent to them when a run finishes, instead of opening `reports\` by hand.
Channel: Telegram (the owner's choice: the safest of Telegram, Gmail app password and Gmail OAuth,
because a leaked bot token reaches only that bot). Delivery: n8n, which runs in Docker on the same PC
(`127.0.0.1:5678`, data on the `n8n_data` volume).

## Goals

- When `pra run` ends with exit code 0, the owner gets a Telegram message: a short summary (date,
  products picked per country and list, selection funnel, error count) and `report.html` attached.
- When it ends with 78 (setup or sign-in problem) or 1 (closed after 3 errors), the owner gets an
  alert with the run's one-line result, which says what to do.
- Exit code 75 (paused, retried by itself) sends nothing; neither does a start the run lock skipped.
- Works however the run started: the scheduled task, `scripts\run_now.ps1`, or `uv run pra run`.

## Non-goals and anti-goals

- No Claude call for the message: it uses no plan usage (cost rule in CLAUDE.md).
- A failed notification must never change the run's exit code, its status or its report. n8n off,
  Docker stopped or Telegram down: the run ends as before and the log gets one line.
- No secret in the repo or in chat: the bot token lives only in an n8n credential, the webhook
  secret only in `.env` and an n8n credential.
- n8n does not start runs (Task Scheduler stays the scheduler).

## Approaches

- A, picked: `pra run` posts to an n8n webhook when it ends; n8n sends to Telegram. One request per
  run, knows failures too, one place in the code. Owner picked it as the most economical: n8n works
  about 3 times a week.
- B, dropped: n8n polls a `reports` folder shared into the container. Thousands of empty checks a
  week, no failure alerts, the container must be recreated.
- C, dropped: the scheduled task's command calls `curl` after the run. Knows only the exit code and
  must be added in two scripts.

## The how

- Python: a new module `src/pra/notify.py`. `main_run` calls it once with the exit code, the run's
  one-line result and, for 0, the report folder. It sends one multipart POST (fields plus
  `report.html`) with a timeout of about 10 seconds, catches every error and prints one line.
- `.env`: `PRA_N8N_WEBHOOK_URL` (`http://localhost:5678/webhook/pra-run`) and `PRA_N8N_SECRET`
  (a random value the owner generates). Both empty or unset: no notification, no error. `.env.example`
  lists both as optional; `check-keys` must not call them missing.
- The secret goes in a header (`X-PRA-Secret`); the n8n Webhook node checks it with a Header Auth
  credential, so no other program or web page on the PC can make the bot send messages.
- n8n workflow "PRA run report": Webhook (POST `pra-run`, Header Auth, binary file in) then a switch
  on the exit code: 0 sends the summary as a Telegram message and `report.html` as a Telegram
  document; 78 or 1 sends the alert. Then it answers the webhook.
- Owner setup, once: create the bot with @BotFather, add the Telegram credential in the n8n UI (the
  token never passes through chat), send the bot a message, find the chat ID, and publish the
  workflow (a webhook's production address works only while the workflow is published).
- Tests: notify builds the right request for 0, 78 and 1; sends nothing for 75 or when unset;
  a refused connection or timeout leaves the exit code unchanged; the secret is never printed.
- README: a short "Telegram report" section with the owner's setup steps.

## Left to the builder

- How the summary is built from what the run already has (report data or report.md), within
  Telegram's 4096-character limit.
- The n8n node versions and field names (from the n8n SDK reference).
