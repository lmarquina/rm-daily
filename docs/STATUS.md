# Status

_Updated 2026-11-30._

## What runs

- A launchd agent runs `rm-daily tick` every 10 minutes while the Mac is awake. It generates the briefing and morning workbook (due 07:00, catch-up until 12:00) and the evening workbook (due 20:30, catch-up until 23:59), publishes them to the tablet, and polls for handwriting.
- Sources: Gmail through the claude.ai connector inside headless `claude -p`, local Claude Code sessions, previous handwriting and previous documents. ChatGPT and claude.ai history are read only from user-supplied exports. Google Calendar is supported but disabled.
- Exports: `memory/current-context.md`, `memory/open-loops.md`, `memory/observations.jsonl` and a readable `thread.md` in the project folder, plus a SessionStart hook so a Claude Code session in that folder starts with the current context.

## Verified on the real tablet

| Behaviour | Result |
|---|---|
| Pairing, upload to a dated folder, document appears on the device | pass |
| Ink read back aligned with the printed page (ratings, checkboxes, a freehand drawing) | pass |
| Edits: changed rating, erased tick and added text replace the earlier extraction | pass |
| Next day's documents quote the previous day's handwriting, with source ids | pass (test profile and production) |
| Fresh Claude Code session answers from the exported memory without file tools | pass |
| Scheduler install, restart and first scheduled runs | pass |

The test suite (`uv run pytest -q`) uses a fake cloud and a fake extractor. It covers idempotency, publish retry without regeneration, day boundaries and DST, source outages, blank vs erased vs unreadable, supersede on changed ink, inserted pages, correction precedence and next-day references.

## Known limits

- Handwriting: ratings and checkboxes were read reliably in the pilot. Quickly written free text sometimes was not; ambiguous answers go to a review queue and a correction always wins. The sample is small and is not an accuracy claim.
- `rmscene` reports that the device writes a newer `.rm` format than it fully supports. Strokes still render correctly; firmware updates may need a library update.
- Runs only while the Mac is awake. Missed runs catch up on wake within the catch-up window.
- The claude.ai sign-in used by `claude -p` expires periodically and must be renewed with `/login`. A setup token is not a substitute, because it does not load claude.ai connectors.
- Cowork reads the exported folder only while Claude Desktop is running.

## To-do loop (in progress)

- Done: the to-do file model (`todo.py`) with rev-checked saves, idempotent operations, carry-over and today's list, plus `rm-daily todo` commands.
- Built and tested against a fake cloud: the morning to-do sheet (today on page 1, everything else on page 2, write-in lines), deterministic tick ingestion, `todo_propose` for written-in items, briefing priorities from today's list. Real-tablet round trip pending.
- To-do file schema v2 (2026-12-01): area → category → who, a sticky user priority separate from an inferred must/should/could, edit history with old → new values.
- Next: 15:00 check-in sheet, and a to-do page in the evening workbook.
