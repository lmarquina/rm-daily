---
name: reprint-todo
description: Sync the user's handwriting and print a fresh rm-daily to-do sheet on the reMarkable right now, reporting any paper-vs-chat conflicts. Use when the user asks to reprint, refresh, sync, regenerate or resend their to-do list or sheet, or says they changed the list and want a new one on the tablet. Also use to settle a conflict ("keep paper"/"keep what I said"). Requires access to the rm-daily project folder (the one containing todo/todo.json).
---

# Reprint the to-do sheet

The rm-daily app on the user's Mac watches the folder `todo/requests/` inside the project folder (the folder that
contains `todo/todo.json`, usually `~/rm-daily/Daily`). A file appearing there makes the app, within seconds:
read all newly synced ink from the tablet and merge it with edits made in chat, build a fresh to-do sheet from
`todo/todo.json`, and upload it as a new revision. The previous sheet and the ink on it stay on the tablet.

Merging: a sheet is a snapshot. When ink asks for a change (done, priority, a due date, a new item) and the same
field was also changed elsewhere since the sheet was printed, the app does NOT apply the ink; it records a conflict
in `todo.json` → `conflicts` (status `open`) and prints it at the top of the new sheet under "Needs your call".
Likely duplicates (a written-in item that matches one added in chat) are flagged the same way.

## Steps
1. If the user also asked for list changes, make them in `todo/todo.json` first (follow `todo/README.md`: re-read,
   add a history event with `via: "chat"`, bump `rev`, write the whole file). The reprint reads the file as saved.
2. Create `todo/requests/reprint-<UTC timestamp, e.g. 20261201T183000Z>.request` containing one line of JSON:
   `{"requested_at": "<ISO time>", "via": "<this surface, e.g. cowork>", "note": "<optional reason>"}`.
   Create the `requests` folder if it is missing. Do not create anything else in that folder.
3. Wait about 30 seconds, then look in `todo/requests-done/` for the newest `*-result.json`:
   - `"status": "published"`: tell the user the sheet's name from `rm_path` (e.g. "2026-12-01 To-do r2") and that the
     tablet usually shows it within a minute or two once it syncs. Then list `conflicts` (if any) in plain words and
     ask which to keep; summarise `ingest.todo` (what the handwriting changed) in one or two lines.
   - `"status": "rendered"`: generated but the upload will retry automatically within 10 minutes.
   - `"ignored: …"` or `"failed: …"`: say so plainly with the reason.
   - No result yet and the request file is still in `todo/requests/`: the Mac is probably asleep or busy; it will
     print as soon as it wakes. Do not create a second request.

## Settling a conflict from chat
Edit `todo/todo.json` (re-read, then): for conflict `cf-NNN` set `status: "resolved"`, `resolution: "paper"` or
`"current"`, `resolved_at`, `resolved_via: "chat"`. If keeping paper, also apply the paper value to the item the normal
way (status/due/priority change with a history event `via: "chat"`; for a `duplicate`, add `detail.text` as a new item).
Bump `rev`. Or tick the matching box on the next sheet ("paper" / "now").

## Notes
- This only works while the Mac running rm-daily is awake. It never edits or deletes earlier sheets.
- Never write into `todo/requests-done/`; it is the app's record.
