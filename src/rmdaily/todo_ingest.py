"""Apply to-do ticks from the tablet to the to-do file, and turn handwritten write-in lines into proposed items.

Tick fields (todo.<id>.done|today|misread) are deterministic: no model call. Each operation carries the page
revision id (or correction id) as its ref, so re-ingesting the same revision is a no-op. A status-changing tick
that was not read clearly stays in review and changes nothing until it is corrected.

Write-in lines (todo.new.work|personal) go through the todo_propose reasoning step. Calls are queued in the
todo_proposal table keyed by (page revision, prompt id, prompt version): a rerun is a cache hit, a failed call
retries with the same backoff page extraction uses, and the tick operations never wait for it.

Other handwriting on a to-do page (a margin note beside an item, an arrow to a name, a follow-up under an item) goes
through the todo_annotate step, queued the same way under prompt id "annotations": notes are attached to items,
dates become due dates, and follow-ups become new items that need review. Pages already extracted are back-filled
on the next ingest whenever a prompt version is new, so improving a prompt reprocesses recent sheets once.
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
ANNOTATE = REASONING["todo_annotate"]
PROMPT_VERSION = PROPOSE["version"]
ANNOTATE_VERSION = ANNOTATE["version"]
WRITE_IN_AREA = {"todo.new.work": "work", "todo.new.personal": "personal"}
ANNOTATIONS = "annotations"  # todo_proposal.prompt_id for the todo_annotate step
WEEKDAY = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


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

    since, bases = sheet_state(art)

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
            if item_id.startswith("cf-"):  # a 'Needs your call' box on the sheet
                if st == "checked" and box in ("paper", "current") and any(c.id == item_id and c.status == "open" for c in t.conflicts):
                    t.resolve_conflict(item_id, box, via="tablet", ref=f"{op_ref}:resolve", today=day)
                    out.append(f"todo: {item_id} resolved, kept {box}")
                continue
            try:
                t.item(item_id)
            except KeyError:
                out.append(f"todo: {item_id} no longer in the list; {box} ignored")
                continue
            if box == "done" and st == "checked":
                out.append(merge(t, item_id, "status", "done", lambda: t.done(item_id, via="tablet", ref=op_ref, today=day), since, bases, op_ref, art))
            elif box == "done" and st == "erased":
                out.append(merge(t, item_id, "status", "open", lambda: t.reopen(item_id, via="tablet", ref=op_ref), since, bases, op_ref, art))
            elif box == "priority" and st in ("checked", "erased"):
                on = st == "checked"
                out.append(merge(t, item_id, "priority", "on" if on else "off",
                                 lambda: t.set_priority(item_id, on, via="tablet", ref=op_ref), since, bases, op_ref, art))
            elif box == "today" and st == "checked":  # sheets printed before the priority box existed
                t.move(item_id, day, via="tablet", ref=op_ref)
                out.append(f"todo: {item_id} planned for {day}")
            elif box == "misread" and st == "checked":
                def drop_misread():
                    t.drop(item_id, via="tablet", ref=op_ref, today=day).needs_review = True  # shows in review to re-enter
                out.append(merge(t, item_id, "status", "dropped", drop_misread, since, bases, op_ref, art))
        return [x for x in out if x]

    log += _mutate(cfg, apply)
    if ref is None:
        log += queue_write_ins(con, art, page_revision_id, [o for o in obs if o["prompt_id"] in WRITE_IN_AREA])
        log += queue_annotations(con, art, page_revision_id)
    return log


def sheet_state(art: dict) -> tuple[datetime | None, dict]:
    """When the sheet reached the tablet, and what it printed for each to-do item (the merge base for its ink)."""
    since = None
    stamp = art.get("published_at") or art.get("created_at")
    if stamp:
        try:
            since = datetime.fromisoformat(stamp)
            since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        except ValueError:
            since = None
    bases: dict = {}
    try:
        for b in json.loads(art.get("content_json") or "{}").get("blocks", []):
            for it in b.get("items") or []:
                tid = it.get("todo_id") or (it.get("meta", "").split(".")[1] if it.get("meta", "").startswith("todo.") else "")
                if tid and it.get("base"):
                    bases[tid] = it["base"]
    except (ValueError, IndexError):
        pass
    return since, bases


def merge(t: todo.TodoFile, item_id: str, field: str, paper: str, apply, since, bases: dict, ref: str, art: dict) -> str:
    """Three-way merge for one field. base = printed value, paper = what the ink asks, current = the file now.
    Apply when nobody else changed the field since printing; do nothing when paper already agrees; otherwise flag a
    conflict and keep the current value until Luis decides."""
    it = t.item(item_id)
    cur = it.value(field)
    if cur == paper:
        return ""
    base = (bases.get(item_id) or {}).get(field)
    other = it.changed_elsewhere_since(field, since)
    if other is not None and (base is None or cur != base):
        c = t.flag_conflict(field=field, item_id=item_id, base=base, paper=paper, current=cur, current_via=other.via,
                            paper_ref=ref, sheet=art["id"])
        return f"todo: {item_id} {field} conflict {c.id} (paper: {paper}, now: {cur} via {other.via})"
    apply()
    return f"todo: {item_id} {field} → {paper}"


def _dup_of(t: todo.TodoFile, text: str, exclude: set[str]) -> todo.Item | None:
    """An open item that says the same thing (normalised text equal, or one contains the other with 3+ words)."""
    from difflib import SequenceMatcher

    n = _norm(text)
    for it in t.items:
        if it.status != "open" or it.id in exclude:
            continue
        m = _norm(it.text)
        if not n or not m:
            continue
        short, long_ = sorted((n, m), key=len)
        if n == m or (len(short.split()) >= 3 and short in long_) or SequenceMatcher(None, n, m).ratio() >= 0.88:
            return it
    return None


def _page_notes(con, page_revision_id: str) -> list[dict]:
    """Handwriting outside the boxes and write-in lines, from the latest extraction of this page revision."""
    r = con.execute("SELECT extra_ink_json FROM page_interpretation WHERE page_revision_id=? ORDER BY created_at DESC LIMIT 1",
                    (page_revision_id,)).fetchone()
    try:
        ink = json.loads(r["extra_ink_json"]) if r and isinstance(r["extra_ink_json"], str) else ((r and r["extra_ink_json"]) or [])
    except ValueError:
        ink = []
    out = []
    for x in ink or []:
        text = (x.get("transcription") or "").strip()
        if x.get("is_drawing") or len(text.strip(".,;:-_~ ")) < 2:
            continue  # drawings are kept as images elsewhere; dots and stray marks are not notes
        out.append({"where": (x.get("where") or "")[:240], "text": text[:300]})
    return out


def queue_annotations(con, art: dict, page_revision_id: str) -> list[str]:
    notes = _page_notes(con, page_revision_id)
    if not notes:
        return []
    cur = con.execute("INSERT OR IGNORE INTO todo_proposal (page_revision_id, prompt_id, prompt_version, artifact_id, area_id, lines_json, planned_for,"
                      " status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (page_revision_id, ANNOTATIONS, ANNOTATE_VERSION, art["id"], "all", json.dumps(notes), art["local_date"], "pending", db.now_utc()))
    return [f"todo: {len(notes)} annotation(s) queued"] if cur.rowcount else []


def backfill(con, cfg: WorkspaceConfig, days: int = 3) -> list[str]:
    """Queue write-ins and annotations for recently extracted to-do pages that have no row for the current prompt versions."""
    since = (datetime.now(cfg.tz()).date() - timedelta(days=days)).isoformat()
    out = []
    for pr in con.execute(
            "SELECT pr.id, pr.artifact_id FROM page_revision pr JOIN artifact a ON a.id=pr.artifact_id "
            "WHERE a.workspace_id=? AND a.type='todo' AND a.local_date>=? AND pr.state='extracted'", (cfg.workspace_id, since)).fetchall():
        art = dict(con.execute("SELECT * FROM artifact WHERE id=?", (pr["artifact_id"],)).fetchone())
        obs = [o for o in store.effective_observations(con, cfg.workspace_id, "todo", art["local_date"])
               if o["page_revision_id"] == pr["id"] and o["prompt_id"] in WRITE_IN_AREA]
        out += queue_write_ins(con, art, pr["id"], obs) + queue_annotations(con, art, pr["id"])
    return out


def queue_write_ins(con, art: dict, page_revision_id: str, obs: list[dict]) -> list[str]:
    out = []
    for o in obs:
        lines = _lines(o.get("transcription") or "")
        if o["state"] != "answered" or not lines:
            continue
        cur = con.execute("INSERT OR IGNORE INTO todo_proposal (page_revision_id, prompt_id, prompt_version, artifact_id, area_id, lines_json, planned_for,"
                          " status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                          (page_revision_id, o["prompt_id"], PROMPT_VERSION, art["id"], WRITE_IN_AREA[o["prompt_id"]], json.dumps(lines),
                           art["local_date"], "pending", db.now_utc()))
        if cur.rowcount:
            out.append(f"todo: {len(lines)} write-in line(s) queued from {o['prompt_id']}")
    return out


def _cat_lines(cats) -> str:
    need = {"required": "who required", "optional": "who optional", "none": "no who"}
    return "\n".join(f"- {c.id}: {c.label} ({need[c.who]})" for c in cats)


def _llm_propose(cfg: WorkspaceConfig, area: todo.Area, lines: list[str], today: date) -> dict:
    prompt = PROPOSE["prompt"].format(area_label=area.label, categories=_cat_lines(area.categories),
                                      lines="\n".join(f"- {ln}" for ln in lines), today=today.isoformat(), weekday=WEEKDAY[today.weekday()])
    r = llm.run_claude(prompt, PROPOSE["schema"], model=cfg.model.compose_model, claude_bin=cfg.model.claude_bin,
                       workdir=cfg.state_dir / "llm-work", tools=[], max_turns=2, timeout=cfg.model.timeout_seconds)
    return r.data


def _llm_annotate(cfg: WorkspaceConfig, t: todo.TodoFile, notes: list[dict], today: date, item_ids: list[str]) -> dict:
    items = [t.item(i) for i in item_ids if any(x.id == i for x in t.items)]
    prompt = ANNOTATE["prompt"].format(
        today=today.isoformat(), weekday=WEEKDAY[today.weekday()],
        categories=_cat_lines(c for a in t.areas for c in a.categories),
        items="\n".join(f"- {i.id} | {i.category} | {i.who or ''} | {i.text} | {i.status} | {i.due or ''}" for i in items),
        notes="\n".join(f"- [{n['where']}] {n['text']}" for n in notes))
    r = llm.run_claude(prompt, ANNOTATE["schema"], model=cfg.model.compose_model, claude_bin=cfg.model.claude_bin,
                       workdir=cfg.state_dir / "llm-work", tools=[], max_turns=2, timeout=cfg.model.timeout_seconds)
    return r.data


def _due(v) -> date | None:
    try:
        return date.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def _place(t: todo.TodoFile, category: str | None, who: str | None, area: str, fallback: tuple[str, str | None] | None = None):
    """A valid (category, who) for a proposed item: the model's choice if it fits the rules, else the related item's
    place, else the area's Other."""
    cats = t.categories()
    who = (who or "").strip() or None
    c = cats.get(category or "")
    if c is not None and c.id.startswith(area + ".") and not (c.who == "required" and not who):
        return c.id, (None if c.who == "none" else who)
    if fallback is not None:
        return fallback
    return t.other_category(area), who


def _apply_annotations(t: todo.TodoFile, actions: list[dict], row: dict, day: date, art: dict | None = None) -> list[str]:
    out = []
    since, bases = sheet_state(art) if art else (None, {})
    for k, a in enumerate(actions or []):
        kind, iid = a.get("kind"), a.get("item_id")
        ref = f"{row['page_revision_id']}:ann:{k}"
        known = iid in {x.id for x in t.items}
        ev = (a.get("evidence") or "").strip()
        if kind == "note" and known and (a.get("text") or ev):
            t.note(iid, a.get("text") or ev, via="tablet", ref=ref)
            out.append(f"todo: {iid} note '{(a.get('text') or ev)[:60]}'")
        elif kind == "set_due" and known and _due(a.get("due")):
            new_due = _due(a.get("due"))
            out.append(merge(t, iid, "due", new_due.isoformat(), lambda iid=iid, ref=ref, new_due=new_due: t.edit(iid, via="tablet", ref=ref, due=new_due),
                             since, bases, row["page_revision_id"], art or {"id": row["artifact_id"]}) or f"todo: {iid} due already {a['due']}")
            t.note(iid, a.get("text") or ev, via="tablet", ref=ref)
        elif kind == "new_item" and (a.get("text") or "").strip():
            parent = t.item(iid) if known else None
            area = parent.area if parent else ((a.get("category_id") or "work.").split(".")[0] or "work")
            cat, who = _place(t, a.get("category_id"), a.get("who"), area, (parent.category, parent.who) if parent else None)
            h = hashlib.sha1(a["text"].strip().lower().encode()).hexdigest()[:10]
            aref = f"{row['artifact_id']}:annotation:{h}"
            if not any(i.applied("added", aref) for i in t.items):
                dup = _dup_of(t, a["text"], {iid} if parent else set())
                if dup is not None and _from_sheet(dup, row["artifact_id"]):
                    out.append(f"todo: '{a['text'][:40]}' is {dup.id}, already read from this sheet")
                    continue
                if dup is not None:
                    c = t.flag_conflict(field="duplicate", item_id=dup.id, paper=a["text"].strip(), current=dup.text,
                                        current_via=_added_via(dup), paper_ref=row["page_revision_id"], sheet=row["artifact_id"],
                                        detail={"text": a["text"].strip(), "category": cat, "who": who, "due": a.get("due") if _due(a.get("due")) else None,
                                                "ref": aref})
                    out.append(f"todo: possible duplicate {c.id} (like {dup.id}) from a note")
                    continue
            x = t.add(a["text"], cat, who=who, via="tablet", origin="tablet", needs_review=True, due=_due(a.get("due")), today=day,
                      ref=aref)
            if parent:
                t.note(x.id, f"follow-up of {iid}", via="tablet", ref=f"{ref}:parent")
            out.append(f"todo: proposed {x.id} from a note" + (f" (follow-up of {iid})" if parent else ""))
    return out


def _valid_items(data: dict, area: todo.Area, t: todo.TodoFile) -> list[dict]:
    out = []
    for it in (data or {}).get("items", []):
        text = (it.get("text") or "").strip()
        if text:
            cat, who = _place(t, it.get("category_id") or it.get("section_id"), it.get("who"), area.id)
            out.append({"text": text[:200], "category_id": cat, "who": who, "due": it.get("due") if _due(it.get("due")) else None})
    return out


def _norm(text: str) -> str:
    return " ".join("".join(ch for ch in text.lower() if ch.isalnum() or ch.isspace()).split())


def _earlier_items(t: todo.TodoFile, row: dict) -> list[todo.Item]:
    """Items an earlier prompt version already created from this sheet's same write-in field."""
    pre = f"{row['artifact_id']}:{row['prompt_id']}:"
    return [i for i in t.items if any(e.event == "added" and (e.ref or "").startswith(pre) for e in i.history)]


def _from_sheet(it: todo.Item, artifact_id: str) -> bool:
    """Was this item created from handwriting on this same sheet? Then a match is the same writing read twice."""
    return any(e.event == "added" and (e.ref or "").startswith(f"{artifact_id}:") for e in it.history)


def _added_via(it: todo.Item) -> str:
    return next((e.via for e in it.history if e.event in ("added", "seeded")), "")


def _add_proposed(t: todo.TodoFile, items: list[dict], row: dict, day: date) -> list[str]:
    added, updated, flagged = [], [], []
    earlier = _earlier_items(t, row)
    for it in items:
        n = _norm(it["text"])
        same = next((e for e in earlier if n and (_norm(e.text).startswith(n) or n.startswith(_norm(e.text)))), None)
        if same is not None:  # re-run under a newer prompt version: refine the item it made, don't add a twin
            if not same.touched_by_user():  # Luis's own edits always win over a re-read
                t.edit(same.id, via="tablet", ref=f"{row['page_revision_id']}:{row['prompt_version']}:edit", text=it["text"],
                       due=_due(it.get("due")))
                updated.append(same.id)
            continue
        # ref by content, so the same line in a later revision of the page is not added twice
        h = hashlib.sha1(it["text"].lower().encode()).hexdigest()[:10]
        ref = f"{row['artifact_id']}:{row['prompt_id']}:{h}"
        if not any(i.applied("added", ref) for i in t.items):
            dup = _dup_of(t, it["text"], {e.id for e in earlier})
            if dup is not None and _from_sheet(dup, row["artifact_id"]):
                continue  # the same line, read twice from this sheet (e.g. a write-in that spilled into the margin)
            if dup is not None:  # probably already added by chat/voice: ask instead of adding a twin
                c = t.flag_conflict(field="duplicate", item_id=dup.id, paper=it["text"], current=dup.text, current_via=_added_via(dup),
                                    paper_ref=row["page_revision_id"], sheet=row["artifact_id"],
                                    detail={"text": it["text"], "category": it["category_id"], "who": it.get("who"), "due": it.get("due"),
                                            "planned_for": day.isoformat(), "ref": ref})
                flagged.append(f"{c.id} (like {dup.id})")
                continue
        x = t.add(it["text"], it["category_id"], who=it.get("who"), via="tablet", origin="tablet", needs_review=True, planned_for=day,
                  today=day, due=_due(it.get("due")), ref=ref)
        added.append(x.id)
    out = [f"todo: proposed {', '.join(added)} from {row['prompt_id']}"] if added else []
    out += [f"todo: possible duplicate {', '.join(flagged)} from {row['prompt_id']}"] if flagged else []
    return out + ([f"todo: refined {', '.join(updated)} from {row['prompt_id']}"] if updated else [])


def process_proposals(con, cfg: WorkspaceConfig, report: dict, *, force: bool = False) -> None:
    """Run due reasoning calls for to-do pages: todo_propose for write-ins, todo_annotate for notes."""
    if not cfg.todo.enabled:
        return
    path = todo.path_for(cfg.project_root)
    if not path.exists():
        return
    queued = backfill(con, cfg)
    if queued:
        report.setdefault("todo", []).extend(queued)
    rows = [dict(r) for r in con.execute("SELECT * FROM todo_proposal WHERE status IN ('pending','failed') ORDER BY created_at")]
    for row in rows:
        if row["status"] == "failed" and row["next_attempt_at"] and datetime.fromisoformat(row["next_attempt_at"]) > _now() and not force:
            continue
        day = date.fromisoformat(row["planned_for"])
        lines = json.loads(row["lines_json"])
        t0 = todo.load(path)
        step = "todo_annotate" if row["prompt_id"] == ANNOTATIONS else "todo_propose"
        try:
            if row["prompt_id"] == ANNOTATIONS:
                ids = [r[0].split(".")[1] for r in con.execute(
                    "SELECT DISTINCT prompt_id FROM field WHERE artifact_id=? AND prompt_id LIKE 'todo.td-%'", (row["artifact_id"],))]
                actions = _llm_annotate(cfg, t0, lines, day, ids).get("actions", [])
                output = {"actions": actions}
                art_row = con.execute("SELECT * FROM artifact WHERE id=?", (row["artifact_id"],)).fetchone()

                def fn(t, actions=actions, row=row, day=day, art=dict(art_row) if art_row else None):
                    return _apply_annotations(t, actions, row, day, art)
            else:
                area = next((a for a in t0.areas if a.id == row["area_id"]), None)
                if area is None:
                    continue
                items = _valid_items(_llm_propose(cfg, area, lines, day), area, t0)
                output = {"items": items}

                def fn(t, items=items, row=row, day=day):
                    return _add_proposed(t, items, row, day)
        except Exception as e:  # noqa: BLE001  the ticks already applied; this step retries on its own
            n = (row["attempts"] or 0) + 1
            nxt = _now() + timedelta(minutes=min(240, 2 ** n))
            con.execute("UPDATE todo_proposal SET status='failed', attempts=?, error=?, next_attempt_at=? WHERE page_revision_id=? AND prompt_id=? AND prompt_version=?",
                        (n, str(e)[:500], nxt.isoformat(), row["page_revision_id"], row["prompt_id"], row["prompt_version"]))
            report.setdefault("errors", []).append(f"{step} {row['prompt_id']}: {type(e).__name__} (retry after {nxt:%H:%M}Z)")
            continue
        report.setdefault("todo", []).extend(_mutate(cfg, fn))
        con.execute("UPDATE todo_proposal SET status='done', output_json=?, done_at=?, error=NULL WHERE page_revision_id=? AND prompt_id=? AND prompt_version=?",
                    (json.dumps(output), db.now_utc(), row["page_revision_id"], row["prompt_id"], row["prompt_version"]))
