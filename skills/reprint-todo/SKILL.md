---
name: reprint-todo
description: Print a fresh rm-daily to-do sheet on the reMarkable right now. Use when the user asks to reprint, refresh, regenerate or resend their to-do list or to-do sheet, or says they changed the list and want a new one on the tablet. Requires access to the rm-daily project folder (the one containing todo/todo.json).
---

# Reprint the to-do sheet

The rm-daily app on the user's Mac watches the folder `todo/requests/` inside the project folder (the folder that
contains `todo/todo.json`, usually `~/rm-daily/Daily`). A file appearing there makes the app, within seconds:
read any new ink from the tablet, build a fresh to-do sheet from `todo/todo.json`, and upload it as a new revision.
The previous sheet and the ink on it stay on the tablet.

## Steps
1. If the user also asked for list changes, make them in `todo/todo.json` first (follow `todo/README.md`: re-read,
   add a history event with `via: "chat"`, bump `rev`, write the whole file). The reprint reads the file as saved.
2. Create `todo/requests/reprint-<UTC timestamp, e.g. 20261201T183000Z>.request` containing one line of JSON:
   `{"requested_at": "<ISO time>", "via": "<this surface, e.g. cowork>", "note": "<optional reason>"}`.
   Create the `requests` folder if it is missing. Do not create anything else in that folder.
3. Wait about 30 seconds, then look in `todo/requests-done/` for the newest `*-result.json`:
   - `"status": "published"`: tell the user the sheet's name from `rm_path` (e.g. "2026-12-01 To-do r2") and that the
     tablet usually shows it within a minute or two once it syncs.
   - `"status": "rendered"`: generated but the upload will retry automatically within 10 minutes.
   - `"ignored: …"` or `"failed: …"`: say so plainly with the reason.
   - No result yet and the request file is still in `todo/requests/`: the Mac is probably asleep or busy; it will
     print as soon as it wakes. Do not create a second request.

## Notes
- This only works while the Mac running rm-daily is awake. It never edits or deletes earlier sheets.
- Never write into `todo/requests-done/`; it is the app's record.
