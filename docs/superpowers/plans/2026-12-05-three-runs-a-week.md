# Three Runs a Week Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The scheduled task runs the pipeline on Monday, Wednesday and Friday at 05:30 instead of every day, and the research skip becomes 6 days.

**Architecture:** Only the Task Scheduler trigger changes (weekly on three days, same 5-hourly repetition for 21 hours); the command line, day notes, run lock and exit codes stay. One constant in the pipeline changes. Wording that says "daily" is updated.

**Tech Stack:** Windows PowerShell 5.1 (ScheduledTasks module), Python 3.13, pytest.

**Spec:** docs/superpowers/specs/2026-12-05-three-runs-a-week-design.md

## Global Constraints

- Start time `'05:30'` local time, days Monday, Wednesday and Friday, `-WeeksInterval 1`.
- Repetition unchanged: every 5 hours for 21 hours, `StopAtDurationEnd` false.
- `RESEARCH_REPEAT_DAYS = 6`.
- Files keep their per-line endings (restore with the scratchpad `endings.py` after editing).
- Commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- Registering on a Tuesday: the first run shown is Wednesday 05:30, not Tuesday. Pinned by the dry-run test (first-run date is a Monday, Wednesday or Friday).
- Registering on a Monday after 05:30: the first run is Wednesday, never a time already past. Same test.
- The repetition must stay on the weekly trigger (PowerShell 5.1 drops it unless copied from a -Once trigger). Pinned by the dry-run test (`RepetitionInterval=PT5H`, `RepetitionDuration=PT21H`).
- A Friday run still paused after 01:30 resumes Monday, 3 days later: inside RESUME_WINDOW (3 days). No code change; noted in the README.
- A Monday item is researchable again the next Monday (6-day skip). Pinned by the existing `researched_since` test, which reads the constant.

---

### Task 1: Schedule, wording and skip window

**Files:**
- Modify: `scripts/register_task.ps1` (header text, `$firstRun` loop and trigger at lines 233-250, description, summary, settings line)
- Modify: `scripts/run_now.ps1` (the "daily task" texts)
- Modify: `src/pra/pipeline.py:155` (`RESEARCH_REPEAT_DAYS = 6`) and "daily" docstrings
- Modify: `src/pra/cli.py`, `src/pra/http.py`, `src/pra/db.py`, `src/pra/stages/report.py` ("daily" wording)
- Modify: `README.md`
- Test: `tests/test_scripts.py`

**Interfaces:** none new.

- [ ] **Step 1: Update the tests**

In `tests/test_scripts.py`: the trigger check `"daily": r"-Daily\s+-DaysInterval\s+1\b"` becomes
`"Mon/Wed/Fri": r"-Weekly\s+-WeeksInterval\s+1\s+-DaysOfWeek\s+Monday,\s*Wednesday,\s*Friday\b"`;
the dry-run check `"DaysInterval=1"` becomes `"DaysOfWeek=Monday,Wednesday,Friday"`, `"WeeksInterval=1"`;
the dry run's first-run date is a Monday, Wednesday or Friday and later than now; README strings follow
the new README text.

- [ ] **Step 2: Run them, expect FAIL**

Run: `uv run pytest tests/test_scripts.py -q`
Expected: the trigger and dry-run tests fail.

- [ ] **Step 3: Change the code**

register_task.ps1: `$firstRun` moves forward a day at a time until it is ahead of now and its `DayOfWeek`
is Monday, Wednesday or Friday; `New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek Monday, Wednesday, Friday -At $firstRun`;
settings line prints `DaysOfWeek={1} WeeksInterval={2}` from the trigger's bitmask (as the pre-2026-12-04
weekly version did). All other files: wording, and `RESEARCH_REPEAT_DAYS = 6`.

- [ ] **Step 4: Run the full suite, expect PASS**

Run: `uv run pytest -q`
Expected: all pass.

- [ ] **Step 5: Register the task and check it**

Run: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\register_task.ps1`, then
`Get-ScheduledTask ProductResearchAgent | Get-ScheduledTaskInfo`.
Expected: next run Monday 2026-12-07 05:30, State Ready.

- [ ] **Step 6: Commit**

```bash
git add scripts src tests README.md docs/superpowers
git commit -m "feat: run the research on Monday, Wednesday and Friday instead of every day"
```
