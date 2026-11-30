"""Persistence helpers and the unified context interface (external sources + handwriting memory)."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

from . import db
from .config import WorkspaceConfig
from .sources.adapters import SourceResult


def ensure_workspace(con: sqlite3.Connection, cfg: WorkspaceConfig) -> None:
    with db.tx(con):
        con.execute("INSERT OR IGNORE INTO workspace (id, display_name, local_root, rm_folder_template, created_at) VALUES (?,?,?,?,?)",
                    (cfg.workspace_id, cfg.display_name, str(cfg.project_root), cfg.remarkable_folder, db.now_utc()))
        con.execute("UPDATE workspace SET local_root=?, rm_folder_template=? WHERE id=?",
                    (str(cfg.project_root), cfg.remarkable_folder, cfg.workspace_id))
        for s in cfg.sources:
            con.execute("INSERT OR REPLACE INTO source_binding VALUES (?,?,?,?,?,?,?)",
                        (s.id, cfg.workspace_id, s.provider, s.route, s.account_label, int(s.enabled), json.dumps(s.params)))


def save_fetch(con, cfg: WorkspaceConfig, run_id: str | None, r: SourceResult) -> str:
    fid = db.new_id("sf")
    with db.tx(con):
        db.insert(con, "source_fetch", {"id": fid, "workspace_id": cfg.workspace_id, "run_id": run_id, "source_id": r.source_id,
                                         "provider": r.provider, "window_start": r.window.start.isoformat(),
                                         "window_end": r.window.end.isoformat(), "as_of": r.window.as_of.isoformat(),
                                         "status": r.status, "detail": r.detail, "coverage_json": r.coverage,
                                         "record_count": len(r.records), "fetched_at": db.now_utc()})
        for rec in r.records:
            rid = db.new_id("sr")
            con.execute(
                "INSERT OR IGNORE INTO source_record (id, workspace_id, fetch_id, provider, item_id, kind, title, starts_at, ends_at,"
                " occurred_at, source_uri, excerpt, data_json, content_hash, retrieved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, cfg.workspace_id, fid, r.provider, rec["item_id"], rec.get("kind"), rec.get("title"), rec.get("starts_at"),
                 rec.get("ends_at"), rec.get("occurred_at"), rec.get("source_uri"), rec.get("excerpt"),
                 json.dumps(rec.get("data") or {}, default=str), rec["content_hash"], db.now_utc()))
            row = con.execute("SELECT id FROM source_record WHERE workspace_id=? AND provider=? AND item_id=? AND content_hash=?",
                              (cfg.workspace_id, r.provider, rec["item_id"], rec["content_hash"])).fetchone()
            rec["record_id"] = row["id"]
    return fid


# ---------------- handwriting memory as a context source ----------------

def effective_observations(con, workspace_id: str, artifact_type: str | None = None, local_date: str | None = None,
                           since: str | None = None) -> list[dict]:
    """Current (non-superseded) observations with user corrections applied (corrections take precedence)."""
    q = ("SELECT o.*, a.type AS artifact_type, a.local_date, pr.rm_page_id, pr.ink_hash FROM observation o "
         "JOIN artifact a ON a.id=o.artifact_id JOIN page_revision pr ON pr.id=o.page_revision_id "
         "WHERE a.workspace_id=? AND o.superseded_by IS NULL")
    args: list = [workspace_id]
    if artifact_type:
        q += " AND a.type=?"
        args.append(artifact_type)
    if local_date:
        q += " AND a.local_date=?"
        args.append(local_date)
    if since:
        q += " AND a.local_date>=?"
        args.append(since)
    out = []
    for r in con.execute(q + " ORDER BY a.local_date, o.created_at", args):
        d = dict(r)
        c = con.execute("SELECT * FROM correction WHERE observation_id=? ORDER BY created_at DESC LIMIT 1", (r["id"],)).fetchone()
        if c:
            d["state"] = c["corrected_state"] or d["state"]
            d["transcription"] = c["corrected_text"] if c["corrected_text"] is not None else d["transcription"]
            if c["corrected_value_json"]:
                d["value_json"] = c["corrected_value_json"]
            d["corrected"] = True
            d["needs_review"] = 0
        out.append(d)
    return out


def answer(con, workspace_id: str, prompt_id: str, local_date: str) -> dict | None:
    """Latest effective answer to a prompt on a date (None = no captured page; state may be blank/unreadable)."""
    a_type = prompt_id.split(".")[0]
    obs = [o for o in effective_observations(con, workspace_id, a_type, local_date) if o["prompt_id"] == prompt_id]
    return obs[-1] if obs else None


def memory(con, workspace_id: str, since: str, kinds: tuple[str, ...] | None = None) -> list[dict]:
    q = "SELECT * FROM memory_item WHERE workspace_id=? AND superseded_by IS NULL AND local_date>=?"
    args: list = [workspace_id, since]
    if kinds:
        q += f" AND kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    return [dict(r) for r in con.execute(q + " ORDER BY local_date, created_at", args)]


def prompt_history(con, workspace_id: str, prompt_id: str, before: str, n: int = 3) -> list[str]:
    """States of the last n appearances of a prompt (answered/blank/...), newest first; 'not_captured' if no ink pulled."""
    rows = con.execute("SELECT a.id, a.local_date FROM field f JOIN artifact a ON a.id=f.artifact_id WHERE a.workspace_id=? "
                       "AND f.prompt_id=? AND a.local_date<? AND a.state IN ('published','superseded') ORDER BY a.local_date DESC LIMIT ?",
                       (workspace_id, prompt_id, before, n)).fetchall()
    out = []
    for r in rows:
        o = con.execute("SELECT state FROM observation WHERE artifact_id=? AND prompt_id=? AND superseded_by IS NULL "
                        "ORDER BY created_at DESC LIMIT 1", (r["id"], prompt_id)).fetchone()
        out.append(o["state"] if o else "not_captured")
    return out


def passages_used(con, workspace_id: str, since: str) -> set[str]:
    used = set()
    for r in con.execute("SELECT plan_json FROM artifact WHERE workspace_id=? AND local_date>=? AND plan_json IS NOT NULL",
                         (workspace_id, since)):
        p = json.loads(r["plan_json"])
        if p.get("passage_id"):
            used.add(p["passage_id"])
    return used


def day_str(d: date, delta: int = 0) -> str:
    return (d + timedelta(days=delta)).isoformat()
