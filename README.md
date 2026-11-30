# rm-daily

A daily loop for a reMarkable Paper Pro. It writes a practical briefing plus morning and evening
reflection workbooks from real context, sends them to the tablet, reads back the handwriting, and
uses it in the next day's documents. Project memory is exported as plain files for Claude (Cowork / Claude Code).

- **Status:** `docs/STATUS.md` (what works, what is verified, known limits).
- **Operate:** `RUNBOOK.md`. **Design:** `ARCHITECTURE.md`, `DECISIONS.md`. **Research:** `docs/research/`.
- **Stack:** Python 3.12 (uv), SQLite, ReportLab, PyMuPDF + rmscene, ddvk/rmapi, headless `claude -p` on the claude.ai subscription, launchd.

## Quick start

```
uv sync && uv run pytest -q
cp config/workspace.example.yaml config/workspace.yaml   # then edit paths, timezone, sources
uv run rm-daily --profile test generate briefing morning --no-publish
uv run rm-daily --profile test dashboard
```

`config/workspace.yaml` is the live production config and is not tracked; the example ships with
`schedule.paused: true`. `config/workspace.test.yaml` is tracked because the tests read it.
The `rmapi` binary and tablet pairing are covered in `RUNBOOK.md`.

A to-do list lives in `<project_root>/todo/todo.json` (`rm-daily todo --help`); tablet sheets for it are in progress.

Editable sources: `templates/prompts.yaml` (prompt catalog with stable ids), `templates/passages.json`
(verified public-domain Stoic passages), `src/rmdaily/render/pdf.py` (layouts), `config/*.yaml` (validated by `config.py`).
Generation prompts: `compose.py` (`plan_briefing`) and `ingest.py` (`_llm_extract`).
