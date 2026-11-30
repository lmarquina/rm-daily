"""Apply to-do ticks from the tablet to the to-do file, and turn handwritten write-in lines into proposed items.

Tick fields (todo.<id>.done|today|misread) are deterministic: no model call. Each operation carries the page
revision id (or correction id) as its ref, so re-ingesting the same revision is a no-op. A status-changing tick
that was not read clearly stays in review and changes nothing until it is corrected.

Write-in lines (todo.new.work|personal) go through the todo_propose reasoning step. Calls are queued in the
todo_proposal table keyed by (page revision, prompt id, prompt version): a rerun is a cache hit, a failed call
retries with the same backoff page extraction uses, and the tick operations never wait for it.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from . import db, llm, store, todo
from .config import REPO_ROOT, WorkspaceConfig

REASONING = yaml.safe_load((REPO_ROOT / "templates" / "prompts.yaml").read_text())["reasoning"]
PROPOSE = REASONING["todo_propose"]
PROMPT_VERSION = PROPOSE["version"]
WRITE_IN_AREA = {"todo.new.work": "work", "todo.new.personal": "personal"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _mutate(cfg: WorkspaceConfig, fn) -> list[str]:
    """Load, apply fn(todo_file) -> log lines, save; re-read and retry if another writer got there first."""
    path = todo.path_for(cfg.project_root)
    if not path.exists():
        return [f"todo: no to-do file at {path}"]
    for _ in range(3):
        t = todo.load(path)
        before = t.model_dump(mode="json")
        out = fn(t)
        if t.model_dump(mode="json") == before:
            return out
        try:
            todo.save(path, t)
            return out
        except todo.RevConflict:
            continue
    raise todo.RevConflict("to-do file kept changing during ingestion")


def _lines(text: str) -> list[str]:
    out = []
    for ln in (text or "").splitlines():
        ln = ln.strip().lstrip("0123456789.)-• ").strip()
        if ln and not (ln.startswith("~~") and ln.endswith("~~")) and ln.replace("[?]", "").strip():
            out.append(ln)
    return out


def on_page(con, cfg: WorkspaceConfig, art: dict, page_revision_id: str, *, only_prompt: str | None = None, ref: str | None = None) -> list[str]:
    """Apply the to-do fields of one extracted page revision. `ref` overrides the op ref (used for corrections)."""
    obs = [o for o in store.effective_observations(con, cfg.workspace_id, art["type"], art["local_date"])
           if o["page_revision_id"] == page_revision_id and o["prompt_id"].startswith("todo.")
           and (only_prompt is None or o["prompt_id"] == only_prompt)]
    if not obs:
        return []
    day = date.fromisoformat(art["local_date"])
    op_ref = ref or page_revision_id
    log: list[str] = []

    def apply(t: todo.TodoFile) -> list[str]:
        out = []
        for o in obs:
            parts = o["prompt_id"].split(".")
            if len(parts) != 3 or parts[1] == "new":
                continue
            item_id, box, st = parts[1], parts[2], o["state"]
            if o.get("needs_review") and not o.get("corrected") and st in ("checked", "erased"):
                out.append(f"todo: {item_id}.{box} needs review; not applied")
                continue
            try:
                t.item(item_id)
            except KeyError:
                out.append(f"todo: {item_id} no longer in the list; {box} ignored")
                continue
            if box == "done" and st == "checked":
                t.done(item_id, via="tablet", ref=op_ref, today=day)
                out.append(f"todo: {item_id} done")
            elif box == "done" and st == "erased":
                t.reopen(item_id, via="tablet", ref=op_ref)
                out.append(f"todo: {item_id} reopened (tick erased)")
            elif box == "today" and st == "checked":
                t.move(item_id, day, via="tablet", ref=op_ref)
                out.append(f"todo: {item_id} planned for {day}")
            elif box == "misread" and st == "checked":
                it = t.drop(item_id, via="tablet", ref=op_ref, today=day)
                it.needs_review = True  # shows up in the dashboard as a misread item to re-enter
                out.append(f"todo: {item_id} dropped as misread")
        return out

    log += _mutate(cfg, apply)
    if ref is None:
        log += queue_write_ins(con, art, page_revision_id, [o for o in obs if o["prompt_id"] in WRITE_IN_AREA])
    return log


def queue_write_ins(con, art: dict, page_revision_id: str, obs: list[dict]) -> list[str]:
    out = []
    for o in obs:
        lines = _lines(o.get("transcription") or "")
        if o["state"] != "answered" or not lines:
            continue
        con.execute("INSERT OR IGNORE INTO todo_proposal (page_revision_id, prompt_id, prompt_version, artifact_id, area_id, lines_json, planned_for,"
                    " status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (page_revision_id, o["prompt_id"], PROMPT_VERSION, art["id"], WRITE_IN_AREA[o["prompt_id"]], json.dumps(lines),
                     art["local_date"], "pending", db.now_utc()))
        out.append(f"todo: {len(lines)} write-in line(s) queued from {o['prompt_id']}")
    return out


def _llm_propose(cfg: WorkspaceConfig, area: todo.Area, lines: list[str]) -> dict:
    secs = "\n".join(f"- {s.id}: {s.label} ({s.kind})" for s in area.sections)
    prompt = PROPOSE["prompt"].format(area_label=area.label, sections=secs, lines="\n".join(f"- {ln}" for ln in lines))
    r = llm.run_claude(prompt, PROPOSE["schema"], model=cfg.model.compose_model, claude_bin=cfg.model.claude_bin,
                       workdir=cfg.state_dir / "llm-work", tools=[], max_turns=2, timeout=cfg.model.timeout_seconds)
    return r.data


def _valid_items(data: dict, area: todo.Area) -> list[dict]:
    ids = {s.id for s in area.sections}
    other = next((s.id for s in area.sections if s.kind == "other"), area.sections[-1].id if area.sections else None)
    out = []
    for it in (data or {}).get("items", []):
        text = (it.get("text") or "").strip()
        if text:
            out.append({"text": text[:200], "section_id": it.get("section_id") if it.get("section_id") in ids else other})
    return out


def process_proposals(con, cfg: WorkspaceConfig, report: dict, *, force: bool = False) -> None:
    """Run due todo_propose calls and add their items (origin tablet, needs_review, planned for the sheet's day)."""
    if not cfg.todo.enabled:
        return
    path = todo.path_for(cfg.project_root)
    if not path.exists():
        return
    rows = [dict(r) for r in con.execute("SELECT * FROM todo_proposal WHERE status IN ('pending','failed')")]
    for row in rows:
        if row["status"] == "failed" and row["next_attempt_at"] and datetime.fromisoformat(row["next_attempt_at"]) > _now() and not force:
            continue
        area = next((a for a in todo.load(path).areas if a.id == row["area_id"]), None)
        if area is None:
            continue
        lines = json.loads(row["lines_json"])
        try:
            items = _valid_items(_llm_propose(cfg, area, lines), area)
        except Exception as e:  # noqa: BLE001  the ticks already applied; this step retries on its own
            n = (row["attempts"] or 0) + 1
            nxt = _now() + timedelta(minutes=min(240, 2 ** n))
            con.execute("UPDATE todo_proposal SET status='failed', attempts=?, error=?, next_attempt_at=? WHERE page_revision_id=? AND prompt_id=? AND prompt_version=?",
                        (n, str(e)[:500], nxt.isoformat(), row["page_revision_id"], row["prompt_id"], row["prompt_version"]))
            report.setdefault("errors", []).append(f"todo_propose {row['prompt_id']}: {type(e).__name__} (retry after {nxt:%H:%M}Z)")
            continue
        day = date.fromisoformat(row["planned_for"])

        def add(t: todo.TodoFile, items=items, row=row, day=day) -> list[str]:
            added = []
            for it in items:
                # ref by line content, so the same line in a later revision of the page is not added twice
                h = hashlib.sha1(it["text"].lower().encode()).hexdigest()[:10]
                x = t.add(it["text"], it["section_id"], via="tablet", origin="tablet", needs_review=True, planned_for=day, today=day,
                          ref=f"{row['artifact_id']}:{row['prompt_id']}:{h}")
                added.append(x.id)
            return [f"todo: proposed {', '.join(added) or 'nothing'} from {row['prompt_id']}"]

        report.setdefault("todo", []).extend(_mutate(cfg, add))
        con.execute("UPDATE todo_proposal SET status='done', output_json=?, done_at=?, error=NULL WHERE page_revision_id=? AND prompt_id=? AND prompt_version=?",
                    (json.dumps({"items": items}), db.now_utc(), row["page_revision_id"], row["prompt_id"], row["prompt_version"]))
