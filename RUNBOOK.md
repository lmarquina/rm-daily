# Runbook

All commands run from `~/rm-daily`. Add `--profile test` for the isolated test workspace
(separate DB, `Daily-Test/` files, `/Daily-Test/…` tablet folder). Prod is `--profile prod` (default).

## First-time setup
```
cd ~/rm-daily && uv sync            # Python 3.12 venv, locked deps (uv.lock)
uv run pytest -q
```
rmapi binary (`bin/rmapi`, not in git): ddvk/rmapi v0.0.35 macOS arm64,
SHA-256 `fb55b6c782b83dc0ccbb236359d738727c4c600378feae920fcab505862f624a`:
```
mkdir -p bin && cd bin && curl -fsSLO https://github.com/ddvk/rmapi/releases/download/v0.0.35/rmapi-macos-arm64.zip \
 && echo "fb55b6c782b83dc0ccbb236359d738727c4c600378feae920fcab505862f624a  rmapi-macos-arm64.zip" | shasum -a 256 -c \
 && unzip -o rmapi-macos-arm64.zip && rm rmapi-macos-arm64.zip
```

## Pairing the reMarkable (one time)
1. Get a one-time code: https://my.remarkable.com/device/browser/connect
2. In your own Terminal:
   ```
   mkdir -p ~/Library/Application\ Support/rm-daily && RMAPI_CONFIG="$HOME/Library/Application Support/rm-daily/rmapi.conf" ~/rm-daily/bin/rmapi
   ```
   Enter the code; at the `[/]>` prompt type `exit`.
3. Move the token into Keychain (deletes the file): `uv run rm-daily rm import-token`
4. Check: `uv run rm-daily rm status`

## Daily operation
| Action | Command |
|---|---|
| Health, auth expiry, next runs | `uv run rm-daily status` |
| Generate now (+ publish) | `uv run rm-daily generate briefing morning` / `generate evening` |
| Preview only | `… generate briefing --no-publish` |
| New revision (never overwrites; old doc + ink kept) | `… generate morning --regenerate` |
| Pull handwriting now | `uv run rm-daily ingest --force` |
| Dashboard | `uv run rm-daily dashboard` → http://127.0.0.1:8765 |
| Export memory files | `uv run rm-daily export` |
| Simulated next day (test only) | `uv run rm-daily --profile test generate morning briefing --date 2026-11-30 --as-of 2026-11-30T06:40` |
| To-do: list (all / today) | `uv run rm-daily todo list` · `… todo list --today` · `… todo categories` |
| To-do: add | `uv run rm-daily todo add "text" --category work.client --who "Client name" [--star] [--due YYYY-MM-DD] [--day today]` |
| To-do: priority | `… todo prio td-012` · `… todo prio td-012 --off` |
| To-do: change | `… todo edit td-012 [--text …] [--category …] [--who …|--no-who] [--due …|--no-due]` |
| To-do: done / drop / reopen / move | `… todo done td-012` · `… todo drop td-012` · `… todo reopen td-012` · `… todo move td-012 tomorrow` |

**Reprint the to-do sheet now:** drop any file into `<project_root>/todo/requests/` (the `skills/reprint-todo` skill does this from Claude; Claude Code or Terminal can also run `uv run rm-daily generate todo --regenerate`). launchd starts `tick` within seconds (QueueDirectories), which reads new ink, prints a new revision, and moves the request plus a `*-result.json` to `todo/requests-done/`. Needs the scheduler re-installed once after this change (`uv run rm-daily schedule install`) so the job watches the folder. Upload the skill to Claude by zipping `skills/reprint-todo/` (Settings → Capabilities → Skills).

**To-do sheet layout:** every open item prints (no cap unless `todo.max_pages` is set). Page 1 is always conflicts, priorities and today. After it, `todo.layout` picks: `full` (roomy, by category), `compact` (two columns by category, short headings, index) or `by_date` (Overdue / This week / Next week / Later / No date, each item tagged with its place, index). Every section is a PDF bookmark for the tablet's table of contents.

**One to-do sheet in view:** whenever a to-do sheet is published, every older to-do sheet moves to `<top folder>/Archive` on the tablet (e.g. `Daily/Archive`; override with `todo.archive_folder`). Moving keeps the document and its ink, and ingestion keeps reading it there. Briefings and workbooks are not moved.

**Paper vs chat conflicts:** ink is merged three-way (printed value / ink / current value). If a field the ink changes was also changed elsewhere since printing, nothing is applied and a conflict is recorded in `todo.json` → `conflicts`; it prints under "Needs your call" at the top of the next sheet with paper / now boxes. Written-in items that match an existing item are flagged as possible duplicates. `uv run rm-daily todo conflicts` lists them; `… todo resolve cf-001 --keep paper|current` settles one.

To-do file (schema v2): items sit in **area → category → who**. Work: client (who = client, required), pipeline, internal, admin, other. Personal: development, relationships, family, health, home & errands, other. **Priority** has two parts: `priority` is yours (the page-2 "priority" box, `todo prio`, or Cowork) and sticks until done or cleared; `inferred` (must / should / could + reason) is recomputed each morning from due dates and carry-overs and never overrides yours. Page 1 = your priorities first, then must, then items planned for today, then should, up to 14. Edits are logged as `field: old → new`.

Morning to-do sheet: with `todo.enabled: true` and a `todo:` entry under `artifacts`, a to-do sheet is generated with the briefing (07:00, catch-up until 12:00). Page 1 is today's list (tick = done; a small "misread?" box on handwritten items drops them for re-entry); page 2 is everything else (tick "today" to pull an item in, or "done") and write-in lines. Ticks are applied to `todo.json` without a model call; unclear ticks wait in the dashboard review queue. Written-in lines become items via `todo_propose` (origin `tablet`, needs review; a date you write becomes the due date). Other handwriting on the sheet — a note beside an item, an arrow to a name, a follow-up under an item — goes through `todo_annotate`: notes are attached to the item and print under it next time, a written day becomes a due date, a follow-up becomes a new item that needs review. Changing either prompt's `version` reprocesses the last three days of sheets once on the next ingest. The briefing's Priorities are the top five of today's list.

The to-do list is `<project_root>/todo/todo.json`. The app and Claude sessions can both edit it; a save fails if the file changed since it was read (re-run the command). Test profile: seed `Daily-Test/todo/todo.json` from `tests/fixtures/todo.sample.json` (invented items).

## Scheduler (launchd)
- Install: `uv run rm-daily schedule install` → `~/Library/LaunchAgents/local.rm-daily.prod.plist`, runs `tick` every 10 min and on load/wake.
- One-shot install + evidence: `bash scripts/schedule-install-verify.sh` (resume, install, wait for the first tick, one `launchctl kickstart`, `status`, tick logs → `var/schedule-verify.txt`). Safe to re-run.
- Status: `uv run rm-daily schedule status` · Pause/resume: `uv run rm-daily schedule pause|resume` (edits `schedule.paused` in config).
- Uninstall: `uv run rm-daily schedule uninstall` (removes plist; data untouched).
- Logs: `~/Library/Application Support/rm-daily/<profile>/logs/tick.{out,err}.log`.
- Behaviour: runs only while the Mac is awake and logged in. Missed runs during sleep catch up on wake (morning/briefing until 12:00, evening until 23:59). Nothing runs while the Mac is off. "Today" follows the Mac's current timezone (`follow_host_timezone`).
- One agent per profile; don't install both prod and test long-term.

## Retry / recovery
- Failed upload: the next tick (or `generate` without `--regenerate`) re-publishes the already-rendered PDF. No new model call.
- Failed extraction: exponential backoff per page (2, 4, 8… min, max 4 h). `ingest --force` retries now.
- Lock stuck after a crash: locks expire after 30 min or when the holding PID is gone.
- `Claude login expired`: run `claude`, then `/login`. Check `credential_expires_at` in `status`.
- `reMarkable token missing or rejected`: re-pair (above).

## Cowork (primary consumer)
Claude Desktop → Cowork → Projects → **+** → *Use an existing folder* → `~/rm-daily/Daily`.
Project instruction:
> At the start of each session, read `memory/current-context.md` in this folder. Use `memory/open-loops.md` and `handwritten/<date>/` for detail. Treat `user_stated` items as Luis's own (transcribed) words and `model_interpretation` items as inferences.

Desktop must be open for Cowork to reach the folder.

## Claude Code (secondary consumer)
`cd ~/rm-daily/Daily && claude` — the exported `.claude/settings.json` SessionStart hook loads `memory/current-context.md` (≤9 KB) on startup/resume/clear/compact.

## Backup / export
- Human-readable: `~/rm-daily/Daily/` (safe to copy or mirror to Drive).
- Canonical DB: `sqlite3 "~/Library/Application Support/rm-daily/prod/rmdaily.sqlite" ".backup '/path/backup.sqlite'"`. Don't put the live DB in a sync folder.
- Retention: originals are kept. `retention` table records every file; automatic expiry is backlog.

## Stop everything
`uv run rm-daily schedule uninstall` (both profiles if installed), optionally delete the Keychain item `rm-daily.rmapi` (Keychain Access) and revoke the device at my.remarkable.com.
