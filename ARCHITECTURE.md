# Architecture

```
 sources/adapters.py ──► store.py (SQLite, canonical) ◄── ingest.py ◄── remarkable.py (rmapi v0.0.35)
   gcal / gmail (claude -p + claude.ai connectors)           │              ▲         │
   Claude Code sessions (read-only jsonl)                    ▼              │         ▼
   handwriting memory ──── same Context interface ──► compose.py ──► render/pdf.py ──► publish
                                                             (rules + Sonnet text)   (ReportLab + manifest)
 render/ink.py (rmscene + PyMuPDF) ──► annotated PNG/PDF ──► llm.py (Opus via claude -p) ──► observations/memory
 export.py ──► Daily/ (CLAUDE.md, memory/*.md|jsonl, generated/, handwritten/, .claude hook)
 scheduler.py (launchd tick) · pipeline.py (runs, idempotency, locks, checkpoints) · dashboard/app.py · cli.py
```

## Core concepts (generic, not daily-specific)
- **Workspace** (`workspace_id`, local project root, tablet folder template, source bindings). Single-user today; the id is on every row.
- **Artifact instance** = (type, local_date, revision) with plan, evidence, source snapshot, PDF, manifest, tablet doc id. Never overwritten.
- **Page/field manifest**: stable page keys, prompt ids, normalized bboxes, options. Device pages are tracked by `cPages` id (survives insert/reorder); `redir` maps to the source PDF page; pages with no `redir` are "inserted" and routed as freeform.
- **Page revision** = (doc, device page id, ink hash). The unit of change detection, stability window, extraction, retry.
- **Observation** per field per revision with explicit state; superseded, never edited. **Correction** overrides the same revision.
- **Memory item** with a semantic key (`date:prompt[:line]`) and `origin` user_stated | model_interpretation; superseded or `removed` when ink changes.
- **Context interface**: composers read external sources and handwriting memory through the same store functions.

- **To-do file** (`<project_root>/todo/todo.json`, `todo.py`): the one place to-do items live. It is a file rather than a table so Claude sessions can edit it too; writers check `rev` before saving, and operations carry a `ref` so replaying a tablet page is a no-op.

## Runtimes
| Runtime | Where it runs | Role |
|---|---|---|
| reMarkable Paper Pro + reMarkable cloud | tablet, vendor cloud | displays PDFs, captures ink; reached only through `rmapi` |
| rm-daily Python app | this Mac, launchd `tick` every 10 min | decides when to run, owns all state (SQLite + exported files) |
| Claude via CLI | `claude -p` subprocesses started by the app | reasoning steps below; claude.ai connectors (Gmail) load here |
| Claude cloud surfaces | Cowork / Claude Code sessions | read the exported folder; may edit `todo/todo.json` |

Concurrency for the to-do file has two layers: `rev` prevents lost writes (a stale writer re-reads), and a three-way merge prevents silent overrides — each sheet stores the printed state of every item (`base`), and ink is applied only if the field was not changed by another channel since printing; otherwise it becomes a `conflict` for Luis to settle (paper, sheet box, chat or CLI).

To-do ticks are not a reasoning step: `todo_ingest.on_page` maps `todo.<id>.done|today|misread` fields to list operations deterministically.

## Reasoning steps
Each is a function the app calls through `llm.run_claude` with a JSON schema; nothing is stored until the output validates.

| Step | Code | Input | Output |
|---|---|---|---|
| Gmail fetch | `sources/adapters.py` | inbox query via the claude.ai Gmail connector (read-only tools) | actionable threads with ids |
| Briefing text | `compose.plan_briefing` | cited evidence pool (sources, carried handwriting) | at-a-glance, priorities, AI work, open decisions, each with evidence ids and origin |
| Page extraction | `ingest._llm_extract` | annotated + pristine page images, field manifest, prior answers | field states/values, drawings, interpretation |
| `todo_propose` | `todo_ingest._llm_propose` (prompt + schema in `templates/prompts.yaml`) | transcribed write-in lines + the area's section list | `[{text, section_id}]`; cached per (page revision, prompt id, prompt version) in `todo_proposal` |
| `todo_annotate` | `todo_ingest._llm_annotate` (prompt + schema in `templates/prompts.yaml`) | handwritten notes on a to-do page (where + text) + the sheet's items | actions: note / set_due / new_item / ignore; same `todo_proposal` cache under prompt id `annotations`; back-filled when the prompt version changes |
| `day_summary` (planned, M5) | — | effective observations + to-do events for a date | `{summary, carried, wins}` |

## How the daily pilot uses it
Three artifact types share one pipeline. The daily specifics are the prompt catalog (`templates/prompts.yaml`), the planners in `compose.py`, and the memory mapping in `ingest.derive_memory`.

## What changes for multi-project use (deferred)
1. Register project roots: a `project` table (root, tablet folder/notebook id, consumer binding). Today it's one row per config file.
2. Freeform notebooks: same poll/revision/extract path with an empty field manifest; route output to `<project>/handwritten/`. The `inserted page` route already exercises this.
3. Send a project document to the tablet: `remarkable.upload` + an artifact of type `document` with `source_uri`; annotations are linked as evidence, never replacing the source.
4. Claude consumers: folder memory first (works when conversations end). Optional per-session bindings and a queued-updates file. Starting a new model turn in a live thread is a separate feature needing supported APIs and concurrency control. Synced files are not a continued conversation.
5. Read-only MCP server (`get_current_context`, `get_day`, `search_observations`) for Desktop chat, if folder access isn't enough.

## Backlog (prioritized)
1. Verify ink alignment against a tablet-exported annotated PDF; calibrate if off (risk #2 in research).
2. Google Calendar re-auth, then calendar-driven adaptation (travel/heavy days) gets real data.
3. Image retention policy (metadata exists in `retention`; no automatic deletion yet).
4. Read-only MCP server for Claude Desktop chat.
5. Additional LLM histories via user exports (claude.ai Settings → Export data; ChatGPT export) as a `file_drop` source.
6. Weather/travel source; interests module.
7. Improved diagram reconstruction (Mermaid as labeled interpretation exists in schema).
8. Template packs and landscape layout.
9. Multi-project registry (above), then optional cloud hosting.
10. Model backend (noted 2026-11-30, future elegance, not urgent). Every reasoning step runs through headless `claude -p` on the claude.ai subscription sign-in (`src/rmdaily/llm.py`; no API key by decision). Weak points: the sign-in expires and stops all reasoning until `/login`; anyone reusing the project needs Claude Code installed and signed in on a paid plan. Improvement: make the backend pluggable, with an API-key option beside the CLI one (no sign-in expiry, billed per token, no claude.ai connectors, so Gmail would need its own integration), and keep the prompts and schemas in skill files so both backends and interactive Claude sessions share them.
11. Multi-user tenancy, billing, enterprise admin: out of scope.
