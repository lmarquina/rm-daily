"""Orchestrator: generate (fetch → compose → render → record → publish) and ingest, with run records,
idempotency keys, locks and checkpoints."""
from __future__ import annotations

import json
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

from . import db, export, remarkable, store
from .compose import Context, compose
from .config import WorkspaceConfig
from .render.pdf import TEMPLATE_VERSION, render_doc, render_previews
from .sources.adapters import ADAPTERS, SourceResult, Window

LABEL = {"briefing": "Briefing", "morning": "Morning", "evening": "Evening", "todo": "To-do"}


def open_db(cfg: WorkspaceConfig):
    con = db.connect(cfg.state_dir / "rmdaily.sqlite")
    store.ensure_workspace(con, cfg)
    return con


def _start_run(con, cfg, kind, profile, trigger, as_of, key=None):
    rid = db.new_id("run")
    with db.tx(con):
        db.insert(con, "run", {"id": rid, "workspace_id": cfg.workspace_id, "kind": kind, "idempotency_key": key, "profile": profile,
                               "trigger": trigger, "as_of": as_of.isoformat(), "started_at": db.now_utc(), "status": "running", "log_json": []})
    return rid


def _finish(con, rid, status, log, error=None, usage=None, checkpoint=None):
    db.update(con, "run", "id", rid, {"status": status, "finished_at": db.now_utc(), "log_json": log, "error": error,
                                      "usage_json": usage or {}, "checkpoint": checkpoint})


def fetch_sources(con, cfg: WorkspaceConfig, run_id, types: list[str], local_date: date, as_of: datetime) -> dict:
    tz = cfg.tz()
    d0 = datetime.combine(local_date, datetime.min.time(), tz)
    wanted = sorted({s for t in types for s in cfg.artifacts[t].sources})
    out: dict[str, SourceResult] = {}
    for sid in wanted:
        b = cfg.source(sid)
        if b.provider in ("handwriting", "prior_artifacts"):
            continue  # internal: queried through store at compose time
        if b.provider == "google_calendar":
            win = Window(d0, d0 + timedelta(days=2), as_of)
        elif b.provider == "claude_code_sessions":
            win = Window(d0 if set(types) == {"evening"} else d0 - timedelta(days=1), d0 + timedelta(days=1), as_of)
        else:
            win = Window(as_of - timedelta(hours=b.lookback_hours), as_of, as_of)
        if not b.enabled:
            r = SourceResult(sid, b.provider, "skipped", win, "disabled in config")
        else:
            try:
                r = ADAPTERS[b.provider](b, cfg, win)
            except Exception as e:  # noqa: BLE001 — outage must degrade, not abort
                r = SourceResult(sid, b.provider, "error", win, f"{type(e).__name__}: {str(e)[:300]}")
        store.save_fetch(con, cfg, run_id, r)
        out[sid] = r
    return out


def _next_revision(con, cfg, t, d) -> tuple[int, dict | None]:
    row = con.execute("SELECT * FROM artifact WHERE workspace_id=? AND type=? AND local_date=? ORDER BY revision DESC LIMIT 1",
                      (cfg.workspace_id, t, d.isoformat())).fetchone()
    return ((row["revision"] + 1) if row else 1), (dict(row) if row else None)


def generate(cfg: WorkspaceConfig, profile: str, types: list[str], local_date: date, as_of: datetime | None = None,
             publish: bool = True, regenerate: bool = False, trigger: str = "manual", direction: str | None = None) -> dict:
    as_of = as_of or datetime.now(cfg.tz())
    con = open_db(cfg)
    report = {"artifacts": [], "sources": {}}
    with db.Lock(con, f"pipeline:{cfg.workspace_id}"):
        rid = _start_run(con, cfg, "generate", profile, trigger, as_of)
        log, usage = [], {}
        try:
            todo = []
            for t in types:
                rev, last = _next_revision(con, cfg, t, local_date)
                want_tpl = f"{TEMPLATE_VERSION}/{direction or cfg.layout.direction}"
                stale_render = bool(last and last["state"] == "rendered" and last.get("template_version") != want_tpl)
                if stale_render:
                    log.append(f"{t}: r{last['revision']} was rendered with {last.get('template_version')} (now {want_tpl}); new revision instead of publishing it")
                if last and not regenerate and not stale_render:
                    if last["state"] == "rendered" and publish:
                        todo.append(("publish_only", t, last))  # checkpoint resume: no regeneration, no new model cost
                    else:
                        log.append(f"{t}: exists r{last['revision']} ({last['state']}); skipped (use --regenerate for a new revision)")
                        report["artifacts"].append({"type": t, "skipped": True, "artifact_id": last["id"], "state": last["state"]})
                    continue
                todo.append(("new", t, rev))
            need = [t for mode, t, _ in todo if mode == "new"]
            if any(t in ("todo", "briefing") for t in need):
                _carry_todo(cfg, local_date, log)
            fetches = fetch_sources(con, cfg, rid, need, local_date, as_of) if need else {}
            for sid, r in fetches.items():
                report["sources"][sid] = {"status": r.status, "records": len(r.records), "detail": r.detail}
                if r.usage:
                    usage[f"source:{sid}"] = r.usage
            for mode, t, x in todo:
                if mode == "publish_only":
                    art = x
                else:
                    art = _create_artifact(con, cfg, profile, t, local_date, as_of, x, fetches, rid, direction or cfg.layout.direction, usage, log)
                if publish:
                    art = _publish(con, cfg, art, log)
                report["artifacts"].append({"type": t, "artifact_id": art["id"], "revision": art["revision"], "state": art["state"],
                                            "pdf": art["pdf_path"], "rm_doc_id": art.get("rm_doc_id"), "rm_path": _rm_path(art)})
            status = "ok" if all(a.get("state") in ("published", "rendered") or a.get("skipped") for a in report["artifacts"]) else "partial"
            if publish and any(a.get("state") == "rendered" for a in report["artifacts"]):
                status = "partial"
            _finish(con, rid, status, log, usage=usage)
        except Exception as e:  # noqa: BLE001
            _finish(con, rid, "failed", log, error=f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}", usage=usage)
            raise
        finally:
            export.export_all(con, cfg)
    report["run_id"] = rid
    report["log"] = log
    return report


def todo_archive_folder(cfg: WorkspaceConfig) -> str:
    return (cfg.todo.archive_folder or f"{cfg.remarkable_folder.split('/')[0]}/Archive").strip("/")


def archive_older(con, cfg: WorkspaceConfig, art: dict, log: list) -> None:
    """One of each document in view: after publishing a document, move every older published document of the same
    type into the archive folder. Moving keeps the document and its ink, and ingestion keeps polling it there, so late
    ink is still read. Failures only log; the next publish retries."""
    dest = todo_archive_folder(cfg)
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM artifact WHERE workspace_id=? AND type=? AND id<>? AND rm_doc_id IS NOT NULL AND state IN ('published','superseded') "
        "AND rm_folder<>? AND profile=?", (cfg.workspace_id, art["type"], art["id"], dest, art["profile"]))]
    for a in rows:
        try:
            remarkable.move(f"/{a['rm_folder']}/{a['rm_visible_name']}", dest)
            db.update(con, "artifact", "id", a["id"], {"rm_folder": dest})
            log.append(f"{art['type']}: moved older '{a['rm_visible_name']}' to /{dest}")
        except remarkable.RemarkableError as ex:
            log.append(f"{art['type']}: could not archive '{a['rm_visible_name']}' ({str(ex)[:120]}); will retry with the next one")


def archive_older_todo(con, cfg: WorkspaceConfig, keep_id: str, log: list) -> None:
    """Kept for scripts: archive every to-do sheet except `keep_id`."""
    art = dict(con.execute("SELECT * FROM artifact WHERE id=?", (keep_id,)).fetchone())
    archive_older(con, cfg, art, log)


def _carry_todo(cfg: WorkspaceConfig, local_date: date, log: list) -> None:
    """At the day's first generation, move open items planned for earlier days to today (idempotent per day)."""
    from . import todo

    if not cfg.todo.enabled:
        return
    path = todo.path_for(cfg.project_root)
    if not path.exists():
        log.append(f"todo: no to-do file at {path}")
        return
    for _ in range(3):  # a Claude session may be editing the file at the same moment
        t = todo.load(path)
        before = t.model_dump(mode="json")
        moved = t.carry_over(local_date, via="app")
        t.infer(local_date)  # store today's inferred priority (level + reason) so Claude sessions see it too
        if t.model_dump(mode="json") == before:
            return
        try:
            todo.save(path, t)
            log.append(f"todo: carried {len(moved)} open item(s) to {local_date}; inferred priorities refreshed")
            return
        except todo.RevConflict:
            continue
    log.append("todo: carry-over skipped, the file kept changing")


def _rm_path(art) -> str | None:
    return f"/{art['rm_folder']}/{art['rm_visible_name']}" if art.get("rm_folder") else None


def _create_artifact(con, cfg, profile, t, d, as_of, rev, fetches, run_id, direction, usage, log) -> dict:
    aid = db.new_id(f"art{t[0]}")
    ctx = Context(cfg=cfg, artifact_type=t, local_date=d, as_of=as_of, fetches=fetches, con=con)
    spec, notes = compose(ctx, aid, rev, profile)
    if notes.get("writer_usage"):
        usage[f"compose:{t}"] = notes["writer_usage"]
    if notes.get("writer_error"):
        log.append(f"{t}: writer failed, deterministic fallback used: {notes['writer_error'][:160]}")
    outdir = cfg.project_root / "generated" / d.isoformat()
    pdf = outdir / f"{d.isoformat()}-{t}-r{rev}.pdf"
    manifest = render_doc(spec, pdf, direction)
    previews = render_previews(pdf, outdir / "previews")
    snapshot = {sid: {"status": r.status, "detail": r.detail, "window": r.window.j(), "coverage": r.coverage,
                      "record_ids": [x.get("record_id") for x in r.records]} for sid, r in fetches.items()
                if sid in cfg.artifacts[t].sources}
    plan = {"flags": notes.get("flags"), "passage_id": notes.get("passage_id"), "letterhead_id": notes.get("letterhead_id"), "rested": notes.get("rested", []),
            "modules": [{"module": b.module, "prompt_id": b.prompt_id or None, "priority": b.priority, "reason": b.reason,
                         "refs": b.refs, "evidence": [e.model_dump() for e in b.evidence]} for b in spec.blocks],
            "dropped": manifest["dropped_modules"], "direction": direction, "missing_two_days": notes.get("missing_two_days", False)}
    with db.tx(con):
        db.insert(con, "artifact", {"id": aid, "workspace_id": cfg.workspace_id, "type": t, "local_date": d.isoformat(), "revision": rev,
                                     "run_id": run_id, "as_of": as_of.isoformat(), "template_version": manifest["template_version"],
                                     "schema_version": 1, "profile": profile, "plan_json": plan, "content_json": spec.model_dump(),
                                     "source_snapshot_json": snapshot, "pdf_path": str(pdf), "pdf_sha256": manifest["pdf_sha256"],
                                     "manifest_path": str(pdf.with_suffix(".manifest.json")), "state": "rendered",
                                     "rm_folder": cfg.rm_folder_for(d),
                                     "rm_visible_name": f"{d.isoformat()} {LABEL[t]}" + (f" r{rev}" if rev > 1 else ""),
                                     "created_at": db.now_utc()})
        for pg in manifest["pages"]:
            pid = db.new_id("pg")
            db.insert(con, "page", {"id": pid, "artifact_id": aid, "page_index": pg["page_index"], "page_key": pg["page_key"],
                                     "layout_json": {"blocks": [b["module"] for b in pg["blocks"]]}})
            for f in pg["fields"]:
                db.insert(con, "field", {"id": db.new_id("fd"), "page_id": pid, "artifact_id": aid, "prompt_id": f["prompt_id"],
                                          "label": f["label"], "input_type": f["input_type"], "bbox_json": f, "refs_json": f.get("refs")})
        for p in [pdf, *previews]:
            con.execute("INSERT OR IGNORE INTO retention (path, kind, created_at) VALUES (?,?,?)", (str(p), "generated", db.now_utc()))
    log.append(f"{t}: rendered r{rev} ({len(manifest['pages'])} pages, dropped {len(manifest['dropped_modules'])})")
    return dict(con.execute("SELECT * FROM artifact WHERE id=?", (aid,)).fetchone())


def _publish(con, cfg, art, log) -> dict:
    try:
        e = remarkable.upload(Path(art["pdf_path"]), art["rm_folder"], art["rm_visible_name"])
        db.update(con, "artifact", "id", art["id"], {"state": "published", "rm_doc_id": e.id, "published_at": db.now_utc()})
        log.append(f"{art['type']}: uploaded → /{art['rm_folder']}/{art['rm_visible_name']} id={e.id} (cloud accepted; device presence unconfirmed)")
        archive_older(con, cfg, dict(con.execute("SELECT * FROM artifact WHERE id=?", (art["id"],)).fetchone()), log)
    except remarkable.RemarkableError as ex:
        log.append(f"{art['type']}: publish failed, will retry without regenerating: {ex}")
    return dict(con.execute("SELECT * FROM artifact WHERE id=?", (art["id"],)).fetchone())
