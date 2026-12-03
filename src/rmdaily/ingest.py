"""Ingestion: poll published documents → page-level ink hashes → stability window → annotated render →
model extraction (separate transcription / field values / diagrams / interpretation) → supersede → memory.

States kept distinct: answered · blank · erased · checked · unchecked · unreadable · unknown, and
"not_captured" (no ink file for that page in the cloud — not an observation at all).
"""
from __future__ import annotations

import json
import shutil
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, export, llm, remarkable, store
from .config import WorkspaceConfig
from .render.ink import render_annotated, scene_stats

FIELD_STATES = ["answered", "blank", "erased", "unchecked", "checked", "unreadable", "unknown"]

EXTRACT_SCHEMA = {"type": "object", "required": ["fields", "extra_ink", "full_transcription", "interpretation"], "properties": {
    "fields": {"type": "array", "items": {"type": "object", "required": ["prompt_id", "state", "transcription", "legibility"], "properties": {
        "prompt_id": {"type": "string"},
        "state": {"type": "string", "enum": FIELD_STATES},
        "transcription": {"type": "string", "description": "verbatim handwriting in this field; [?] for illegible words; keep line breaks; crossed-out text as ~~text~~"},
        "value": {"description": "rating 1-5 (int), choice option string, checkbox true/false, split2 {left,right}, ifthen {if,then}; null otherwise"},
        "uncertain_spans": {"type": "array", "items": {"type": "string"}},
        "legibility": {"type": "string", "enum": ["clear", "partial", "poor", "none"]},
        "crossed_out": {"type": "array", "items": {"type": "string"}},
        "diagram": {"type": ["object", "null"], "properties": {
            "description": {"type": "string"}, "nodes": {"type": "array", "items": {"type": "string"}},
            "edges": {"type": "array", "items": {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "label": {"type": "string"}}}},
            "groups": {"type": "array", "items": {"type": "string"}}, "spatial_meaning": {"type": "string"},
            "mermaid_interpretation": {"type": "string"}}}}}},
    "extra_ink": {"type": "array", "description": "ink outside any field (margins, arrows, notes) and drawings spanning several fields", "items": {"type": "object", "properties": {
        "where": {"type": "string"}, "transcription": {"type": "string"}, "is_drawing": {"type": "boolean"}}}},
    "full_transcription": {"type": "string"},
    "interpretation": {"type": "array", "description": "model synthesis — clearly inference, each tied to prompt ids", "items": {"type": "object",
        "required": ["kind", "text", "evidence_prompt_ids"], "properties": {
            "kind": {"type": "string", "enum": ["decision", "concern", "open_loop", "learning", "note"]},
            "text": {"type": "string"}, "evidence_prompt_ids": {"type": "array", "items": {"type": "string"}}}}}}}


def _now():
    return datetime.now(timezone.utc)


def ingest(cfg: WorkspaceConfig, profile: str, force: bool = False, only_artifact: str | None = None, lookback_days: int = 7) -> dict:
    from .pipeline import open_db

    con = open_db(cfg)
    report = {"checked": 0, "changed_docs": [], "new_revisions": 0, "extracted": [], "errors": [], "waiting": []}
    with db.Lock(con, f"pipeline:{cfg.workspace_id}"):
        rid = db.new_id("run")
        db.insert(con, "run", {"id": rid, "workspace_id": cfg.workspace_id, "kind": "ingest", "profile": profile, "trigger": "manual",
                               "as_of": _now().isoformat(), "started_at": db.now_utc(), "status": "running"})
        try:
            _poll(con, cfg, report, force, only_artifact, lookback_days)
            _extract_due(con, cfg, report, force)
            from . import todo_ingest

            todo_ingest.process_proposals(con, cfg, report, force=force)
            status = "partial" if report["errors"] else "ok"
            db.update(con, "run", "id", rid, {"status": status, "finished_at": db.now_utc(), "log_json": report})
        except Exception as e:  # noqa: BLE001
            db.update(con, "run", "id", rid, {"status": "failed", "finished_at": db.now_utc(), "error": f"{e}\n{traceback.format_exc()[-1500:]}", "log_json": report})
            raise
        finally:
            export.export_all(con, cfg)
    report["run_id"] = rid
    return report


def _poll(con, cfg, report, force, only_artifact, lookback_days):
    since = (datetime.now(cfg.tz()).date() - timedelta(days=lookback_days)).isoformat()
    q = "SELECT * FROM artifact WHERE workspace_id=? AND state IN ('published','superseded') AND rm_doc_id IS NOT NULL AND local_date>=?"
    args = [cfg.workspace_id, since]
    if only_artifact:
        q += " AND id=?"
        args.append(only_artifact)
    arts = [dict(r) for r in con.execute(q, args)]
    listings: dict[str, dict] = {}  # one cloud call per folder (not one per document)
    now_local = datetime.now(cfg.tz()).replace(tzinfo=None)
    for a in arts:
        folder = "/" + a["rm_folder"].strip("/")
        if folder not in listings:
            listings[folder] = remarkable.ls_times(folder)
        stamp = listings[folder].get(a["rm_visible_name"])
        report["checked"] += 1
        if stamp is None:
            report["errors"].append(f"{a['rm_visible_name']}: not found in {folder} (moved/renamed/deleted on tablet?)")
            continue
        cur = con.execute("SELECT value FROM cursor WHERE workspace_id=? AND name=?", (cfg.workspace_id, f"doc:{a['rm_doc_id']}")).fetchone()
        if cur and cur["value"] == stamp and not force:
            continue
        try:  # minute resolution: a document touched in the last few minutes is re-checked next time
            recent = now_local - datetime.strptime(stamp, "%Y-%m-%d %H:%M") < timedelta(minutes=3)
        except ValueError:
            recent = False
        e = remarkable.Entry(a["rm_doc_id"], a["rm_visible_name"], "DocumentType", "", stamp, {})
        archive = remarkable.download(f"{folder}/{a['rm_visible_name']}", cfg.state_dir / "raw" / a["rm_doc_id"])
        doc = remarkable.parse_archive(archive)
        con.execute("INSERT OR IGNORE INTO retention (path, kind, created_at) VALUES (?,?,?)", (str(archive), "raw_archive", db.now_utc()))
        manifest = json.loads(Path(a["manifest_path"]).read_text())
        new = 0
        for pg in doc.pages:
            if pg.deleted:
                continue
            prev = con.execute("SELECT * FROM page_revision WHERE rm_doc_id=? AND rm_page_id=? ORDER BY first_seen_at DESC LIMIT 1",
                               (a["rm_doc_id"], pg.rm_page_id)).fetchone()
            if pg.rm_bytes is None and not prev:
                continue  # no ink ever on this page: not captured, nothing to extract
            if prev and prev["ink_hash"] == pg.ink_hash:
                if prev["page_index"] != pg.order:  # reorder only: keep identity, update position
                    db.update(con, "page_revision", "id", prev["id"], {"page_index": pg.order})
                continue
            raw_dir = cfg.state_dir / "raw" / a["rm_doc_id"] / "pages"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / f"{pg.rm_page_id}.{pg.ink_hash[:12]}.rm"
            if pg.rm_bytes:
                raw_path.write_bytes(pg.rm_bytes)
            stats = scene_stats(pg.rm_bytes)
            pk = manifest["pages"][pg.pdf_page]["page_key"] if pg.pdf_page is not None and pg.pdf_page < len(manifest["pages"]) else f"{a['id']}:inserted:{pg.rm_page_id[:8]}"
            con.execute("INSERT OR IGNORE INTO page_revision (id, artifact_id, rm_doc_id, rm_page_id, page_index, ink_hash, doc_hash, first_seen_at,"
                        " raw_path, ink_stroke_count, state, cloud_modified_at, page_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (db.new_id("pr"), a["id"], a["rm_doc_id"], pg.rm_page_id, pg.order, pg.ink_hash, doc.doc_hash, db.now_utc(),
                         str(raw_path) if pg.rm_bytes else None, stats["strokes"], "seen", e.modified, pk))
            new += 1
        con.execute("INSERT OR REPLACE INTO cursor VALUES (?,?,?,?)",
                    (cfg.workspace_id, f"doc:{a['rm_doc_id']}", "" if recent else e.modified, db.now_utc()))
        db.insert(con, "change_event", {"id": db.new_id("ce"), "workspace_id": cfg.workspace_id, "rm_doc_id": a["rm_doc_id"], "kind": "doc_modified",
                                         "detail_json": {"modified": e.modified, "archive": str(archive), "new_page_revisions": new,
                                                         "pages": [{"id": p.rm_page_id, "order": p.order, "pdf_page": p.pdf_page, "deleted": p.deleted, "ink": p.ink_hash[:12]} for p in doc.pages]},
                                         "observed_at": db.now_utc()})
        # keep the archive's PDF bytes for rendering
        (cfg.state_dir / "raw" / a["rm_doc_id"] / "source.pdf").write_bytes(doc.pdf_bytes or Path(a["pdf_path"]).read_bytes())
        report["changed_docs"].append({"name": a["rm_visible_name"], "modified": e.modified, "new_page_revisions": new})
        report["new_revisions"] += new


def _extract_due(con, cfg, report, force):
    win = timedelta(seconds=cfg.schedule.stability_window_seconds)
    rows = [dict(r) for r in con.execute("SELECT * FROM page_revision WHERE state IN ('seen','stable','failed') ORDER BY first_seen_at")]
    for pr in rows:
        newer = con.execute("SELECT 1 FROM page_revision WHERE rm_doc_id=? AND rm_page_id=? AND first_seen_at>? LIMIT 1",
                            (pr["rm_doc_id"], pr["rm_page_id"], pr["first_seen_at"])).fetchone()
        if newer:  # a later revision of this page exists; this one is history
            db.update(con, "page_revision", "id", pr["id"], {"state": "superseded"})
            continue
        if pr["state"] == "failed" and pr["next_attempt_at"] and datetime.fromisoformat(pr["next_attempt_at"]) > _now() and not force:
            continue
        age = _now() - datetime.fromisoformat(pr["first_seen_at"])
        if not force and age < win:
            report["waiting"].append({"page": pr["page_key"], "seconds_left": int((win - age).total_seconds())})
            continue
        try:
            out = extract_page(con, cfg, pr)
            report["extracted"].append(out)
        except Exception as e:  # noqa: BLE001
            n = (pr["attempts"] or 0) + 1
            nxt = _now() + timedelta(minutes=min(240, 2 ** n))
            db.update(con, "page_revision", "id", pr["id"], {"state": "failed", "attempts": n, "last_error": str(e)[:500], "next_attempt_at": nxt.isoformat()})
            report["errors"].append(f"{pr['page_key']}: {type(e).__name__}: {str(e)[:200]} (retry after {nxt:%H:%M}Z)")


def _page_manifest(con, pr):
    art = dict(con.execute("SELECT * FROM artifact WHERE id=?", (pr["artifact_id"],)).fetchone())
    man = json.loads(Path(art["manifest_path"]).read_text())
    page = next((p for p in man["pages"] if p["page_key"] == pr["page_key"]), None)
    return art, man, page


def extract_page(con, cfg, pr: dict) -> dict:
    art, man, page = _page_manifest(con, pr)
    d = art["local_date"]
    outdir = cfg.project_root / "handwritten" / d
    stem = f"{d}-{art['type']}-r{art['revision']}-{pr['page_key'].split(':', 1)[1].replace(':', '-')}-{pr['ink_hash'][:8]}"
    src_pdf = cfg.state_dir / "raw" / pr["rm_doc_id"] / "source.pdf"
    pdf_bytes = src_pdf.read_bytes() if src_pdf.exists() else Path(art["pdf_path"]).read_bytes()
    rm_bytes = Path(pr["raw_path"]).read_bytes() if pr["raw_path"] else None
    pdf_page = page["page_index"] if page else None
    png, apdf = outdir / f"{stem}.png", outdir / f"{stem}.pdf"
    stats = render_annotated(pdf_bytes, pdf_page, rm_bytes, tuple(man["page_size_pt"]), out_png=png, out_pdf=apdf)
    fields = page["fields"] if page else []
    prior = _current_obs_for_page(con, art["id"], [f["prompt_id"] for f in fields])
    if pr["ink_stroke_count"] == 0 or not rm_bytes:
        # all ink removed: answered → erased, else blank. No model call.
        data = {"fields": [{"prompt_id": f["prompt_id"], "state": "erased" if prior.get(f["prompt_id"], {}).get("state") in ("answered", "checked") else ("unchecked" if f["input_type"] == "check" else "blank"),
                            "transcription": "", "legibility": "none"} for f in fields], "extra_ink": [], "full_transcription": "", "interpretation": []}
        extractor, usage = "rule:no_ink", {}
    else:
        pristine = Path(art["pdf_path"]).parent / "previews" / f"{Path(art['pdf_path']).stem}.p{(pdf_page or 0) + 1}.png"
        data, extractor, usage = _llm_extract(cfg, art, page, png, pristine if (page and pristine.exists()) else None, prior)
    todo_log = _save_extraction(con, cfg, art, pr, fields, data, extractor, prior)
    ex_path = outdir / f"{stem}.extraction.json"
    export.atomic_write(ex_path, json.dumps({"artifact_id": art["id"], "artifact_type": art["type"], "local_date": d, "page_key": pr["page_key"],
                                             "rm_doc_id": pr["rm_doc_id"], "rm_page_id": pr["rm_page_id"], "ink_hash": pr["ink_hash"],
                                             "page_revision_id": pr["id"], "cloud_modified_at": pr["cloud_modified_at"],
                                             "annotated_png": png.name, "annotated_pdf": apdf.name, "extractor": extractor, "usage": usage,
                                             "strokes": stats["strokes_drawn"], "extraction": data}, indent=1, ensure_ascii=False, default=str))
    db.update(con, "page_revision", "id", pr["id"], {"state": "extracted", "image_path": str(png), "extracted_at": db.now_utc(),
                                                       "extraction_path": str(ex_path), "stable_at": pr.get("stable_at") or db.now_utc()})
    for p in (png, apdf, ex_path):
        con.execute("INSERT OR IGNORE INTO retention (path, kind, created_at) VALUES (?,?,?)", (str(p), "handwritten", db.now_utc()))
    out = {"page": pr["page_key"], "png": str(png), "extractor": extractor, "fields": {f["prompt_id"]: f["state"] for f in data["fields"]}}
    if todo_log:
        out["todo"] = todo_log
    return out


def _current_obs_for_page(con, artifact_id, prompt_ids) -> dict:
    out = {}
    for pid in prompt_ids:
        r = con.execute("SELECT * FROM observation WHERE artifact_id=? AND prompt_id=? AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1",
                        (artifact_id, pid)).fetchone()
        if r:
            out[pid] = dict(r)
    return out


def _llm_extract(cfg, art, page, png: Path, pristine: Path | None, prior: dict):
    fields = page["fields"] if page else []
    fdesc = [{"prompt_id": f["prompt_id"], "label": f["label"], "input_type": f["input_type"],
              "bbox_norm_x0y0x1y1_from_top_left": f["bbox_norm"],
              "options": [{"value": o["value"], "bbox_norm": [round(o["bbox"][0] / 509, 4), round(o["bbox"][1] / 679, 4), round(o["bbox"][2] / 509, 4), round(o["bbox"][3] / 679, 4)]} for o in (f.get("options") or [])] or None,
              "quoted_reference_printed_above": f.get("reference")} for f in fields]
    prompt = (
        "You are transcribing Luis's handwriting from a reMarkable page. Image 1 (ANNOTATED) is the printed page with his ink. "
        + ("Image 2 (PRISTINE) is the same page before he wrote on it — anything not in image 2 is his ink. " if pristine else "This page has no printed form (blank inserted page). ")
        + f"Read the files with the Read tool: ANNOTATED={png}" + (f" PRISTINE={pristine}" if pristine else "") + ".\n\n"
        "For EVERY field below, report what HE wrote inside its box (coordinates are fractions of page width/height from the top-left). "
        "Rules: transcribe verbatim; do not correct spelling or complete thoughts; mark illegible words as [?] and list them in uncertain_spans; "
        "crossed-out words go in crossed_out and as ~~text~~; a rating is the circled/marked number (value int) — if two are marked, state=unreadable; "
        "a checkbox is checked if it is ticked, crossed or filled in/scribbled over (value true/false, state checked/unchecked); "
        "on this tablet erasing removes ink completely, so a scribbled or filled box is a deliberate mark, not an erase; "
        "choice: value = the marked option; split2: value {left,right} text; ifthen: value {if,then}. "
        "state=blank when the field has no ink; unreadable when ink exists but cannot be read; never guess content. "
        "If a field contains a drawing/diagram, fill diagram (nodes, arrows/edges, groups, spatial meaning) and optionally a Mermaid "
        "reconstruction labeled as interpretation. legibility is your qualitative judgment, not a probability. "
        "One drawing that spans several fields is NOT an answer to those fields: describe it once in extra_ink (is_drawing=true; "
        "transcription = shapes, labels, arrows/connections and spatial layout), and give each field it merely crosses "
        "state=unknown with an empty transcription. Use unreadable only for handwriting you cannot read. "
        "extra_ink: any ink outside fields, plus drawings that span fields. interpretation: at most 4 short inferences (decisions, concerns, open loops, learnings), "
        "each tied to prompt ids; never present them as his words. Do not use the printed text as his answer.\n\n"
        f"Document: {art['type']} for {art['local_date']}.\nFIELDS:\n{json.dumps(fdesc, ensure_ascii=False)}\n"
        + (f"Previously extracted (older ink revision, for reference only; report the CURRENT image): {json.dumps({k: {'state': v['state'], 'text': v['transcription']} for k, v in prior.items()}, ensure_ascii=False)}" if prior else ""))
    r = llm.run_claude(prompt, EXTRACT_SCHEMA, model=cfg.model.extract_model, claude_bin=cfg.model.claude_bin, workdir=cfg.state_dir / "llm-work",
                       tools=["Read"], allowed=["Read"], add_dirs=[png.parent] + ([pristine.parent] if pristine else []),
                       max_turns=6, timeout=cfg.model.timeout_seconds)
    got = {f["prompt_id"] for f in r.data.get("fields", [])}
    for f in fields:  # every field must have a state; missing → unknown (not blank)
        if f["prompt_id"] not in got:
            r.data["fields"].append({"prompt_id": f["prompt_id"], "state": "unknown", "transcription": "", "legibility": "none"})
    r.data["fields"] = [f for f in r.data["fields"] if f["prompt_id"] in {x["prompt_id"] for x in fields}]
    usage = {"model": r.model, "usage": r.usage, "cost_usd_estimate": r.cost_usd_estimate, "seconds": r.duration_s,
             "credential_expires_at": r.credential_expires_at}
    return r.data, f"claude_cli:{cfg.model.extract_model}", usage


CONSEQUENTIAL = {"check"}  # task status changes route to review when not clearly legible


def _save_extraction(con, cfg, art, pr, fields, data, extractor, prior):
    ftype = {f["prompt_id"]: f for f in fields}
    with db.tx(con):
        db.insert(con, "page_interpretation", {"id": db.new_id("pi"), "page_revision_id": pr["id"], "full_transcription": data.get("full_transcription"),
                                                "extra_ink_json": data.get("extra_ink"), "synthesis": None,
                                                "evidence_json": data.get("interpretation"), "created_at": db.now_utc()})
        new_ids = {}
        for f in data["fields"]:
            pid = f["prompt_id"]
            leg = f.get("legibility", "clear")
            st = f["state"]
            if st == "blank" and prior.get(pid, {}).get("state") in ("answered", "checked"):
                st = "erased"
                f["state"] = st  # memory derivation must see the effective state, not the raw "blank"
            needs = st in ("unreadable", "unknown") or leg in ("partial", "poor") or bool(f.get("uncertain_spans")) \
                or (ftype.get(pid, {}).get("input_type") in CONSEQUENTIAL and leg != "clear" and st != "unchecked")
            if st == "unknown" and not (f.get("transcription") or "").strip() and any(x.get("is_drawing") for x in data.get("extra_ink") or []):
                needs = False  # field only crossed by a page drawing; the drawing itself is kept in extra_ink + image
            reason = ", ".join(x for x in [st if st in ("unreadable", "unknown") else "", f"legibility {leg}" if leg in ("partial", "poor") else "",
                                           "uncertain words" if f.get("uncertain_spans") else ""] if x) or None
            oid = db.new_id("ob")
            db.insert(con, "observation", {"id": oid, "artifact_id": art["id"], "page_revision_id": pr["id"], "prompt_id": pid, "state": st,
                                            "transcription": f.get("transcription") or "", "value_json": json.dumps(f.get("value")) if f.get("value") is not None else None,
                                            "diagram_json": f.get("diagram"), "uncertain_spans_json": {"uncertain": f.get("uncertain_spans") or [], "crossed_out": f.get("crossed_out") or [], "legibility": leg},
                                            "needs_review": int(needs), "review_reason": reason, "created_at": db.now_utc(), "extractor": extractor})
            old = prior.get(pid)
            if old:
                con.execute("UPDATE observation SET superseded_by=? WHERE id=?", (oid, old["id"]))
                if old["page_revision_id"] == pr["id"]:  # same revision re-extracted: user corrections carry forward
                    for c in con.execute("SELECT * FROM correction WHERE observation_id=?", (old["id"],)).fetchall():
                        c = dict(c)
                        c.update({"id": db.new_id("co"), "observation_id": oid})
                        db.insert(con, "correction", c)
                        con.execute("UPDATE observation SET needs_review=0 WHERE id=?", (oid,))
            new_ids[pid] = oid
        derive_memory(con, cfg, art, new_ids, data, page_key=pr["page_key"])
        if any(pid.startswith("todo.") for pid in new_ids):
            from . import todo_ingest

            return todo_ingest.on_page(con, cfg, art, pr["id"])
    return []


def _lines(t: str) -> list[str]:
    out = []
    for ln in (t or "").splitlines():
        ln = ln.strip().lstrip("0123456789.)-• ").strip()
        if ln and not (ln.startswith("~~") and ln.endswith("~~")):
            out.append(ln)
    return out


def _printed_origin(art: dict, pid: str) -> str:
    """Whose words a printed task is. The tick is Luis's; the text is his only if the composer carried it from his handwriting."""
    try:
        blocks = json.loads(art.get("content_json") or "{}").get("blocks", [])
    except ValueError:
        return "model_interpretation"
    for b in blocks:
        for it in b.get("items") or []:
            if it.get("meta") == pid:
                if it.get("origin"):
                    return it["origin"]
                ev = it.get("evidence") or []  # documents rendered before origin was recorded
                return "user_stated" if ev and all(e.get("kind") == "observation" for e in ev) else "model_interpretation"
    return "model_interpretation"


def derive_memory(con, cfg, art, obs_ids: dict, data: dict, page_key: str | None = None):
    """Map field observations to memory items with stable semantic keys; supersede older items with the same key.

    With page_key (a fresh extraction of that page), model inferences are keyed per page, and earlier inferences for
    the same page that this extraction no longer makes are retired. Without it (a user correction), inferences are left alone."""
    ws, d = cfg.workspace_id, art["local_date"]
    by = {f["prompt_id"]: f for f in data["fields"]}
    items: list[tuple[str, str, str, str | None, str, str]] = []  # (key, kind, text, status, origin, prompt_id)

    def add(key, kind, text, status, pid, origin="user_stated"):
        items.append((key, kind, text, status, origin, pid))

    for pid, f in by.items():
        st, txt, val = f["state"], (f.get("transcription") or "").strip(), f.get("value")
        printed_task = pid.startswith("task.") or pid == "briefing.top_task_done"
        if st not in ("answered", "checked", "unchecked") and not (printed_task and st == "erased"):
            continue  # an erased tick on a printed task reopens it (below); other erasures retire the item
        if pid == "morning.intention_primary" and txt:
            add(f"{d}:intention", "intention", txt, "open", pid)
        elif pid == "evening.open_loops":
            for k, ln in enumerate(_lines(txt)):
                add(f"{d}:open_loop:{k}", "open_loop", ln, "open", pid)
        elif pid == "evening.tomorrow_first" and txt:
            add(f"{d}:task:first", "task", txt, "open", pid)
        elif pid == "morning.control_sort" and (txt or val):
            v = val if isinstance(val, dict) else {}
            if v.get("left") or v.get("right"):
                add(f"{d}:concern", "concern", f"Mine to act on: {v.get('left', '')} | Not mine: {v.get('right', '')}".strip(), "open", pid)
            elif txt:
                add(f"{d}:concern", "concern", txt, "open", pid)
        elif printed_task:
            fld = con.execute("SELECT label FROM field WHERE artifact_id=? AND prompt_id=?", (art["id"], pid)).fetchone()
            add(f"{d}:{pid}", "task", fld["label"] if fld else pid, "done" if st == "checked" else "open", pid, origin=_printed_origin(art, pid))
        elif pid in ("morning.energy_rating", "morning.sleep_rating", "evening.mood_rating") and val is not None:
            add(f"{d}:{pid}", "checkin", f"{pid.split('.')[1].replace('_', ' ')}: {val}/5", None, pid)
        elif pid == "evening.went_well" and txt:
            add(f"{d}:{pid}", "reflection", txt, None, pid)
        elif pid in ("evening.do_differently",) and txt:
            add(f"{d}:{pid}", "learning", txt, None, pid)
        elif txt:
            add(f"{d}:{pid}", "note", txt, None, pid)
    # intention review updates the morning intention's status
    ir = by.get("evening.intention_review")
    if ir and ir["state"] == "answered" and ir.get("value") in ("done", "partly", "not today"):
        cur = con.execute("SELECT * FROM memory_item WHERE workspace_id=? AND semantic_key=? AND superseded_by IS NULL", (ws, f"{d}:intention")).fetchone()
        if cur:
            nid = db.new_id("mi")
            db.insert(con, "memory_item", {**dict(cur), "id": nid, "status": ir["value"], "created_at": db.now_utc(),
                                            "source_refs_json": {"status_from": obs_ids.get("evening.intention_review")}})
            con.execute("UPDATE memory_item SET superseded_by=? WHERE id=?", (nid, cur["id"]))
    interp_prefix = f"{d}:{art['type']}:{page_key}:interp:" if page_key else f"{d}:{art['type']}:interp:"
    for k, it in enumerate(data.get("interpretation") or []):
        add(f"{interp_prefix}{k}", it["kind"] if it["kind"] != "note" else "note", it["text"], "open" if it["kind"] in ("open_loop", "concern") else None,
            (it.get("evidence_prompt_ids") or [""])[0], origin="model_interpretation")
    keys_now = {i[0] for i in items}
    page_pids = set(obs_ids)
    # supersede: same key → replaced; keys from these fields that vanished (erased lines) → closed as removed
    for r in con.execute("SELECT * FROM memory_item WHERE workspace_id=? AND local_date=? AND superseded_by IS NULL", (ws, d)).fetchall():
        src = json.loads(r["source_refs_json"] or "{}")
        vanished = (src.get("prompt_id") in page_pids and r["semantic_key"] not in keys_now and r["kind"] != "intention"
                    and r["origin"] == "user_stated" and src.get("artifact_id") == art["id"])
        if page_key and r["origin"] == "model_interpretation" and r["semantic_key"] not in keys_now and src.get("artifact_id") == art["id"]:
            # this page was re-read: inferences from its earlier reading that were not repeated are stale.
            # Legacy keys (before per-page keys) are retired on the artifact's next extraction; they are regenerable.
            key = r["semantic_key"]
            vanished = vanished or key.startswith(interp_prefix) or key.startswith(f"{d}:{art['type']}:interp:")
        if r["semantic_key"] in keys_now or vanished:
            con.execute("UPDATE memory_item SET superseded_by=? WHERE id=?", ("pending", r["id"]))
    for key, kind, text, status, origin, pid in items:
        nid = db.new_id("mi")
        db.insert(con, "memory_item", {"id": nid, "workspace_id": ws, "kind": kind, "local_date": d, "text": text, "status": status, "origin": origin,
                                        "semantic_key": key, "observation_id": obs_ids.get(pid), "source_refs_json": {"prompt_id": pid, "artifact_id": art["id"]},
                                        "created_at": db.now_utc()})
        con.execute("UPDATE memory_item SET superseded_by=? WHERE superseded_by='pending' AND semantic_key=? AND workspace_id=?", (nid, key, ws))
    con.execute("UPDATE memory_item SET superseded_by='removed', status='removed' WHERE superseded_by='pending' AND workspace_id=?", (ws,))


def apply_correction(cfg, observation_id: str, state: str | None, text: str | None, value=None, note: str = "") -> str:
    """User correction: retained, takes precedence over re-extraction of the same page revision; re-derives memory."""
    from .pipeline import open_db

    con = open_db(cfg)
    o = dict(con.execute("SELECT * FROM observation WHERE id=?", (observation_id,)).fetchone())
    cid = db.new_id("co")
    with db.tx(con):
        db.insert(con, "correction", {"id": cid, "observation_id": observation_id, "page_revision_id": o["page_revision_id"], "prompt_id": o["prompt_id"],
                                       "corrected_state": state, "corrected_text": text, "corrected_value_json": json.dumps(value) if value is not None else None,
                                       "note": note, "created_at": db.now_utc()})
        con.execute("UPDATE observation SET needs_review=0 WHERE id=?", (observation_id,))
        art = dict(con.execute("SELECT * FROM artifact WHERE id=?", (o["artifact_id"],)).fetchone())
        eff = [x for x in store.effective_observations(con, cfg.workspace_id, art["type"], art["local_date"]) if x["page_revision_id"] == o["page_revision_id"]]
        data = {"fields": [{"prompt_id": x["prompt_id"], "state": x["state"], "transcription": x["transcription"],
                            "value": json.loads(x["value_json"]) if x.get("value_json") else None} for x in eff], "interpretation": []}
        derive_memory(con, cfg, art, {x["prompt_id"]: x["id"] for x in eff}, data)
        if o["prompt_id"].startswith("todo."):
            from . import todo_ingest

            todo_ingest.on_page(con, cfg, art, o["page_revision_id"], only_prompt=o["prompt_id"], ref=cid)
        # the user's correction settles the model's own doubts/inferences about this same answer
        for r in con.execute("SELECT id, source_refs_json FROM memory_item WHERE workspace_id=? AND origin='model_interpretation' AND superseded_by IS NULL",
                             (cfg.workspace_id,)).fetchall():
            src = json.loads(r["source_refs_json"] or "{}")
            if src.get("prompt_id") == o["prompt_id"] and src.get("artifact_id") == art["id"]:
                con.execute("UPDATE memory_item SET superseded_by=? WHERE id=?", (cid, r["id"]))
    export.export_all(con, cfg)
    return cid
