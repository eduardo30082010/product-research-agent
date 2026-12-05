# Three runs a week (Monday, Wednesday, Friday)

Approved by the owner on 2026-12-05. A small change: this is the short design.

## Intent

Save Claude plan usage. About 47 of the 52 Haiku calls of a run (2026-12-05) go to collecting,
normalising and matching products, a fixed cost per run. The candidate pool changes over weeks,
not days, so daily runs mostly repeat that work on the same products. Three runs a week cut the
usage by about 55-60% and, with the research skip, still cover the pool about as well.

## Goals

- The task starts on Monday, Wednesday and Friday at 05:30 local time (Brasilia), 30 minutes after
  YouTube's quota day starts.
- Retries stay as they are: the start repeats every 5 hours for 21 hours (10:30, 15:30, 20:30,
  01:30), inside one run day (05:00 to 05:00), up to 5 starts. Day notes stay as they are.
- A run still paused after its run day goes on at the next scheduled start. Friday to Monday is
  3 days, the edge of the resume window (RESUME_WINDOW).
- Each run writes its own report, as now.
- The research skip goes from 7 to 6 days (RESEARCH_REPEAT_DAYS), so a product researched on a
  Monday can be researched again the next Monday instead of the Wednesday after it.

## Non-goals

- No combined Friday report: it saves no usage (the report needs one Sonnet call) and needs new
  code to merge three runs.
- No change to the day notes, the run lock, the exit codes or run_now.ps1's behaviour.

## Approaches

- Mon/Wed/Fri runs, a report each (picked: the least code, the full usage saving).
- Mon/Wed research only, Friday report of the week (dropped: same usage, more code).
- Keep daily runs (dropped: about 7/3 the usage for little gain).

## The how

- scripts/register_task.ps1: a weekly trigger (-Weekly -WeeksInterval 1 -DaysOfWeek
  Monday,Wednesday,Friday), the first run the next of those days at 05:30 still ahead, the same
  repetition. Summary, settings line and texts say Monday, Wednesday and Friday. The pattern is
  the one the weekly (Sunday) version of this script used before 2026-12-04.
- scripts/run_now.ps1, README.md and code wording: "daily" becomes a word that fits 3 runs a week.
- src/pra/pipeline.py: RESEARCH_REPEAT_DAYS = 6.
- tests/test_scripts.py: the trigger and dry-run checks for the new schedule.
- Register the task again after the change.
