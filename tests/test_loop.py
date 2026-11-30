"""Risk-focused tests of the daily loop using the fake cloud + fake extractor (fixtures, not integration)."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import rmfixture as F
from conftest import manifest_fields
from pydantic import ValidationError

from rmdaily import db, store
from rmdaily.config import WorkspaceConfig
from rmdaily.ingest import apply_correction, ingest
from rmdaily.pipeline import generate, open_db
from rmdaily.sources.adapters import SourceResult, Window, claude_code_sessions

D = date(2026, 11, 30)
TZ = ZoneInfo("America/Denver")


def at(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)


def obs(con, ws, pid, d=D):
    return store.answer(con, ws, pid, d.isoformat())


# ---------- config ----------

def test_config_rejects_db_in_sync_folder(cfg):
    data = cfg.model_dump(mode="json")
    data["state_dir"] = str(Path.home() / "Library/CloudStorage/GoogleDrive-x/state")
    with pytest.raises(ValidationError):
        WorkspaceConfig.model_validate(data)
    data = cfg.model_dump(mode="json")
    data["artifacts"]["briefing"]["sources"].append("nope")
    with pytest.raises(ValidationError):
        WorkspaceConfig.model_validate(data)


# ---------- timezone / day boundaries ----------

def test_cc_sessions_window_local_day_and_dst(cfg, tmp_path):
    root = tmp_path / "projects" / "-proj"
    root.mkdir(parents=True)
    lines = []
    for ts, txt in [("2026-03-08T06:59:00Z", "before local midnight"),  # 23:59 MST Mar 7
                    ("2026-03-08T07:01:00Z", "after local midnight"),  # 00:01 MST Mar 8 (DST day)
                    ("2026-03-09T05:59:00Z", "last minute of Mar 8 MDT"),  # 23:59 MDT
                    ("2026-03-09T06:01:00Z", "next day")]:
        lines.append(json.dumps({"timestamp": ts, "sessionId": "s1", "type": "user", "cwd": "/x/proj", "message": {"content": txt}}))
    (root / "s1.jsonl").write_text("\n".join(lines))
    b = cfg.source("cc_sessions").model_copy(update={"params": {"root": str(tmp_path / "projects")}, "enabled": True})
    d0 = datetime(2026, 3, 8, tzinfo=TZ)
    win = Window(d0, d0 + timedelta(days=1), d0 + timedelta(days=2))
    assert (win.end - win.start) == timedelta(days=1)  # wall clock; 23h of real time
    r = claude_code_sessions(b, cfg, win)
    ex = r.records[0]["excerpt"]
    assert "after local midnight" in ex and "last minute of Mar 8 MDT" in ex
    assert "before local midnight" not in ex and "next day" not in ex
    # as_of cutoff excludes later events even inside the window
    r2 = claude_code_sessions(b, cfg, Window(d0, d0 + timedelta(days=1), datetime(2026, 3, 8, 12, tzinfo=TZ)))
    assert "last minute" not in r2.records[0]["excerpt"]


def test_missing_source_dir_is_unavailable_not_empty(cfg, tmp_path):
    b = cfg.source("cc_sessions").model_copy(update={"params": {"root": str(tmp_path / "nope")}})
    r = claude_code_sessions(b, cfg, Window(at(D, 0), at(D + timedelta(days=1), 0), at(D, 7)))
    assert r.status == "unavailable"


# ---------- generation: idempotency, retries, no overwrite ----------

def test_generate_idempotent_and_revisions_never_overwrite(cfg, cloud):
    r1 = generate(cfg, "test", ["morning"], D, at(D, 6, 40))
    a1 = r1["artifacts"][0]
    assert a1["state"] == "published" and cloud.uploads == 1
    r2 = generate(cfg, "test", ["morning"], D, at(D, 6, 45))
    assert r2["artifacts"][0]["skipped"] and cloud.uploads == 1
    r3 = generate(cfg, "test", ["morning"], D, at(D, 6, 50), regenerate=True)
    a3 = r3["artifacts"][0]
    assert a3["revision"] == 2 and a3["rm_path"].endswith("Morning r2")
    assert Path(a1["pdf"]).exists() and Path(a3["pdf"]).exists() and a1["pdf"] != a3["pdf"]
    assert len(cloud.docs) == 2  # original (and its ink) untouched


def test_failed_publish_retries_without_regenerating(cfg, cloud):
    cloud.fail_upload = True
    r1 = generate(cfg, "test", ["evening"], D, at(D, 20, 10))
    assert r1["artifacts"][0]["state"] == "rendered"
    sha = open_db(cfg).execute("SELECT pdf_sha256 FROM artifact").fetchone()[0]
    cloud.fail_upload = False
    r2 = generate(cfg, "test", ["evening"], D, at(D, 20, 20))
    con = open_db(cfg)
    assert r2["artifacts"][0]["state"] == "published"
    assert con.execute("SELECT COUNT(*) FROM artifact").fetchone()[0] == 1
    assert con.execute("SELECT pdf_sha256 FROM artifact").fetchone()[0] == sha



def test_stale_layout_render_is_not_published(cfg, cloud):
    """A render left over from an older layout/template must not be published by the resume path."""
    cloud.fail_upload = True
    generate(cfg, "test", ["evening"], D, at(D, 20, 10))
    con = open_db(cfg)
    con.execute("UPDATE artifact SET template_version='layout-0/old'")
    con.commit()
    cloud.fail_upload = False
    r = generate(cfg, "test", ["evening"], D, at(D, 20, 20))
    a = r["artifacts"][0]
    assert a["state"] == "published" and a["revision"] == 2
    assert cloud.uploads == 1  # only the fresh revision reached the tablet

def test_source_outage_degrades_gracefully(cfg, cloud, monkeypatch):
    from rmdaily import pipeline
    from rmdaily.sources import adapters

    cfg.source("gmail").enabled = True

    def boom(*a, **k):
        raise TimeoutError("connector outage")

    monkeypatch.setitem(adapters.ADAPTERS, "gmail", boom)
    monkeypatch.setattr(pipeline, "ADAPTERS", adapters.ADAPTERS)
    r = generate(cfg, "test", ["briefing"], D, at(D, 6, 40))
    assert r["sources"]["gmail"]["status"] == "error"
    assert r["artifacts"][0]["state"] == "published"
    spec = json.loads(open_db(cfg).execute("SELECT content_json FROM artifact").fetchone()[0])
    cov = next(b for b in spec["blocks"] if b["module"] == "coverage")["text"]
    assert "Gmail error" in cov and "Calendar skipped" in cov


def test_lock_prevents_concurrent_runs(cfg):
    con = open_db(cfg)
    with db.Lock(con, "pipeline:x"):
        con2 = sqlite3.connect(cfg.state_dir / "rmdaily.sqlite", isolation_level=None)
        con2.row_factory = sqlite3.Row
        with pytest.raises(db.LockBusy):
            with db.Lock(con2, "pipeline:x"):
                pass


# ---------- ingestion ----------

def _publish_evening(cfg, cloud, d=D):
    r = generate(cfg, "test", ["evening"], d, at(d, 20, 10))
    a = r["artifacts"][0]
    return a, next(iter(x for x in cloud.docs.values() if x["name"] == a["rm_path"].rsplit("/", 1)[1]))


def test_blank_vs_not_captured_vs_answered(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud)
    con = open_db(cfg)
    ingest(cfg, "test", force=True)
    assert obs(con, cfg.workspace_id, "evening.went_well") is None  # no ink file → not captured
    fl = manifest_fields(a["pdf"])
    b = fl["evening.went_well"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("good talk", b[0] + 4, b[3] - 6))["rm"]
    extractor.expect(rm, {"evening.went_well": {"state": "answered", "transcription": "good talk"}})
    ingest(cfg, "test", force=True)
    assert obs(con, cfg.workspace_id, "evening.went_well")["transcription"] == "good talk"
    assert obs(con, cfg.workspace_id, "evening.do_differently")["state"] == "blank"


def test_unchanged_ink_not_reextracted_and_stability_window(cfg, cloud, extractor):
    cfg.schedule.stability_window_seconds = 3600
    a, doc = _publish_evening(cfg, cloud)
    b = manifest_fields(a["pdf"])["evening.went_well"]["bbox_pt"]
    cloud.write(doc["id"], 0, F.write_text("x", b[0] + 4, b[3] - 6))
    r = ingest(cfg, "test")
    assert r["new_revisions"] == 1 and not r["extracted"] and r["waiting"]
    r = ingest(cfg, "test", force=True)
    assert len(r["extracted"]) == 1 and extractor.calls == 1
    r = ingest(cfg, "test", force=True)  # same ink hash
    assert r["new_revisions"] == 0 and extractor.calls == 1


def test_changed_ink_supersedes_and_erasure(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud)
    fl = manifest_fields(a["pdf"])
    lb = fl["evening.open_loops"]["bbox_pt"]
    l1 = F.write_text("call Ana", lb[0] + 14, lb[1] + 24) + F.write_text("book hotel", lb[0] + 14, lb[1] + 51)
    rm1 = cloud.write(doc["id"], 0, l1)["rm"]
    extractor.expect(rm1, {"evening.open_loops": {"state": "answered", "transcription": "1 call Ana\n2 book hotel"}})
    ingest(cfg, "test", force=True)
    con = open_db(cfg)
    loops = {m["text"] for m in store.memory(con, cfg.workspace_id, D.isoformat(), ("open_loop",))}
    assert loops == {"call Ana", "book hotel"}
    # erase the second line
    rm2 = cloud.write(doc["id"], 0, l1 + F.eraser_over((lb[0], lb[1] + 35, lb[2], lb[1] + 56)))["rm"]
    extractor.expect(rm2, {"evening.open_loops": {"state": "answered", "transcription": "1 call Ana"}})
    ingest(cfg, "test", force=True)
    loops = {m["text"] for m in store.memory(con, cfg.workspace_id, D.isoformat(), ("open_loop",))}
    assert loops == {"call Ana"}, "erased line must not linger as a duplicate/contradictory open loop"
    hist = con.execute("SELECT COUNT(*) FROM observation WHERE prompt_id='evening.open_loops'").fetchone()[0]
    assert hist == 2  # history retained
    # erase everything → erased (not blank), no model call
    calls = extractor.calls
    cloud.write(doc["id"], 0, [])
    ingest(cfg, "test", force=True)
    assert obs(con, cfg.workspace_id, "evening.open_loops")["state"] == "erased"
    assert extractor.calls == calls
    assert store.memory(con, cfg.workspace_id, D.isoformat(), ("open_loop",)) == []


def test_checkbox_change_updates_task_status(cfg, cloud, extractor):
    con = open_db(cfg)
    # seed a carry-over so the briefing has a checklist
    a, doc = _publish_evening(cfg, cloud, D - timedelta(days=1))
    lb = manifest_fields(a["pdf"])["evening.open_loops"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("send invoice", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm, {"evening.open_loops": {"state": "answered", "transcription": "send invoice"}})
    ingest(cfg, "test", force=True)
    r = generate(cfg, "test", ["briefing"], D, at(D, 6, 40))
    b = r["artifacts"][0]
    fl = manifest_fields(b["pdf"])
    assert "task.1" in fl and fl["task.1"]["label"] == "send invoice"
    bdoc = next(x for x in cloud.docs.values() if x["name"].endswith("Briefing"))
    rm_u = cloud.write(bdoc["id"], 0, F.write_text("note", 60, 600))["rm"]
    extractor.expect(rm_u, {"task.1": {"state": "unchecked"}})
    ingest(cfg, "test", force=True)
    t = [m for m in store.memory(con, cfg.workspace_id, D.isoformat(), ("task",))]
    assert t and t[0]["status"] == "open"
    rm_c = cloud.write(bdoc["id"], 0, F.write_text("note", 60, 600) + F.checkmark(fl["task.1"]["bbox_pt"]))["rm"]
    extractor.expect(rm_c, {"task.1": {"state": "checked", "value": True}})
    ingest(cfg, "test", force=True)
    t = [m for m in store.memory(con, cfg.workspace_id, D.isoformat(), ("task",))]
    assert len(t) == 1 and t[0]["status"] == "done"
    # erasing the tick reopens the task; it must not disappear from open loops
    rm_e = cloud.write(bdoc["id"], 0, F.write_text("note", 60, 600) + F.write_text("x", 60, 640))["rm"]
    extractor.expect(rm_e, {"task.1": {"state": "blank"}})
    ingest(cfg, "test", force=True)
    st = [o["state"] for o in store.effective_observations(con, cfg.workspace_id, "briefing", D.isoformat()) if o["prompt_id"] == "task.1"]
    assert st == ["erased"]
    t = [m for m in store.memory(con, cfg.workspace_id, D.isoformat(), ("task",))]
    assert len(t) == 1 and t[0]["status"] == "open"



def test_printed_task_keeps_composer_origin(cfg, cloud, extractor):
    """A printed task's text is Luis's only when it was carried from his handwriting; a model-proposed task stays model_interpretation."""
    con = open_db(cfg)
    a, doc = _publish_evening(cfg, cloud, D - timedelta(days=1))
    lb = manifest_fields(a["pdf"])["evening.open_loops"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("water the plants", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm, {"evening.open_loops": {"state": "answered", "transcription": "water the plants"}})
    ingest(cfg, "test", force=True)
    b = generate(cfg, "test", ["briefing"], D, at(D, 6, 40))["artifacts"][0]
    row = con.execute("SELECT id, content_json FROM artifact WHERE id=?", (b["artifact_id"],)).fetchone()
    spec = json.loads(row["content_json"])
    pri = next(x for x in spec["blocks"] if x["module"] == "priorities")
    assert pri["items"][0]["origin"] == "user_stated"
    # simulate a model-proposed priority on the same printed line
    pri["items"][0]["origin"] = "model_interpretation"
    con.execute("UPDATE artifact SET content_json=? WHERE id=?", (json.dumps(spec), row["id"]))
    con.commit()
    bdoc = next(x for x in cloud.docs.values() if x["name"].endswith("Briefing"))
    rm_u = cloud.write(bdoc["id"], 0, F.write_text("note", 60, 600))["rm"]
    extractor.expect(rm_u, {"task.1": {"state": "unchecked"}})
    ingest(cfg, "test", force=True)
    t = store.memory(con, cfg.workspace_id, D.isoformat(), ("task",))
    assert len(t) == 1 and t[0]["origin"] == "model_interpretation"


def test_reextraction_retires_inferences_it_no_longer_makes(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud)
    lb = manifest_fields(a["pdf"])["evening.went_well"]["bbox_pt"]
    rm1 = cloud.write(doc["id"], 0, F.write_text("long walk", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm1, {"evening.went_well": {"state": "answered", "transcription": "long walk"},
                           "__interpretation__": [{"kind": "open_loop", "text": "invented doubt A", "evidence_prompt_ids": ["evening.went_well"]},
                                                  {"kind": "concern", "text": "invented doubt B", "evidence_prompt_ids": ["evening.went_well"]}]})
    ingest(cfg, "test", force=True)
    con = open_db(cfg)
    texts = lambda: {m["text"] for m in store.memory(con, cfg.workspace_id, D.isoformat()) if m["origin"] == "model_interpretation"}  # noqa: E731
    assert texts() == {"invented doubt A", "invented doubt B"}
    rm2 = cloud.write(doc["id"], 0, F.write_text("long walk home", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm2, {"evening.went_well": {"state": "answered", "transcription": "long walk home"},
                           "__interpretation__": [{"kind": "note", "text": "invented note C", "evidence_prompt_ids": ["evening.went_well"]}]})
    ingest(cfg, "test", force=True)
    assert texts() == {"invented note C"}

def test_inserted_and_reordered_pages_keep_identity(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud)
    b = manifest_fields(a["pdf"])["evening.went_well"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("walk", b[0] + 4, b[3] - 6))["rm"]
    extractor.expect(rm, {"evening.went_well": {"state": "answered", "transcription": "walk"}})
    ingest(cfg, "test", force=True)
    # insert a blank page before page 1 and reorder: identity is by page id, not position
    cloud.insert_blank_page(doc["id"], "a", F.write_text("freeform idea", 60, 100))
    r = ingest(cfg, "test", force=True)
    con = open_db(cfg)
    assert r["new_revisions"] == 1  # only the inserted page; original page unchanged despite new position
    pr = con.execute("SELECT page_key FROM page_revision ORDER BY first_seen_at").fetchall()
    assert any(":inserted:" in x[0] for x in pr)
    assert obs(con, cfg.workspace_id, "evening.went_well")["transcription"] == "walk"


def test_user_correction_takes_precedence(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud)
    b = manifest_fields(a["pdf"])["evening.went_well"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("gud tak", b[0] + 4, b[3] - 6))["rm"]
    extractor.expect(rm, {"evening.went_well": {"state": "answered", "transcription": "gud tak", "legibility": "partial"}})
    ingest(cfg, "test", force=True)
    con = open_db(cfg)
    o = obs(con, cfg.workspace_id, "evening.went_well")
    assert o["needs_review"] == 1
    apply_correction(cfg, o["id"], "answered", "good talk")
    assert obs(con, cfg.workspace_id, "evening.went_well")["transcription"] == "good talk"
    # forced re-extraction of the SAME revision must not undo the correction
    con.execute("UPDATE page_revision SET state='stable'")
    ingest(cfg, "test", force=True)
    o2 = obs(con, cfg.workspace_id, "evening.went_well")
    assert o2["transcription"] == "good talk" and o2.get("corrected")


# ---------- feedback loop ----------

def test_next_generation_quotes_prior_handwriting(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud, D)
    lb = manifest_fields(a["pdf"])["evening.open_loops"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("finish the garden plan", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm, {"evening.open_loops": {"state": "answered", "transcription": "1 finish the garden plan"}})
    ingest(cfg, "test", force=True)
    nxt = D + timedelta(days=1)
    r = generate(cfg, "test", ["morning", "briefing"], nxt, at(nxt, 6, 40))
    con = open_db(cfg)
    specs = {row["type"]: json.loads(row["content_json"]) for row in con.execute("SELECT type, content_json FROM artifact WHERE local_date=?", (nxt.isoformat(),))}
    m = next(b for b in specs["morning"]["blocks"] if b["prompt_id"] == "morning.intention_primary")
    assert m["reference"] == "finish the garden plan" and m["refs"]
    pr = next(b for b in specs["briefing"]["blocks"] if b["module"] == "priorities")
    assert pr["items"][0]["text"] == "finish the garden plan"
    assert pr["items"][0]["evidence"][0]["kind"] == "observation"
    # evening of the next day references that morning's own intention when captured, and does not invent one when not
    r = generate(cfg, "test", ["evening"], nxt, at(nxt, 20, 10))
    e = json.loads(con.execute("SELECT content_json FROM artifact WHERE local_date=? AND type='evening'", (nxt.isoformat(),)).fetchone()[0])
    ir = next(b for b in e["blocks"] if b["prompt_id"] == "evening.intention_review")
    assert ir["title"] == "Today's main intention, looking back" and not ir["reference"]



def test_unreviewed_morning_intention_carries_to_next_morning(cfg, cloud, extractor):
    """Real pilot case: only morning answers written (no evening). Next morning must show the open intention, using the user's correction."""
    from rmdaily.ingest import apply_correction

    r = generate(cfg, "test", ["morning"], D, at(D, 6, 40))
    a = r["artifacts"][0]
    lb = manifest_fields(a["pdf"])["morning.intention_primary"]["bbox_pt"]
    doc = cloud.docs[a["rm_doc_id"]]
    rm = cloud.write(doc["id"], 0, F.write_text("qx3 lerd", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm, {"morning.intention_primary": {"state": "answered", "transcription": "qx3 [?]", "legibility": "poor"}})
    ingest(cfg, "test", force=True)
    con = open_db(cfg)
    oid = con.execute("SELECT id FROM observation WHERE prompt_id='morning.intention_primary' AND superseded_by IS NULL").fetchone()[0]
    con.execute("INSERT INTO memory_item (id, workspace_id, kind, local_date, text, status, origin, semantic_key, source_refs_json, created_at) "
                "SELECT 'mi_doubt', workspace_id, 'open_loop', local_date, 'intention line unreadable; confirm with him', 'open', 'model_interpretation', 'k', "
                "json_object('prompt_id','morning.intention_primary','artifact_id',id), '2026-01-01' FROM artifact WHERE type='morning'")
    con.commit()
    apply_correction(cfg, oid, "answered", "call the landlord")
    assert open_db(cfg).execute("SELECT superseded_by FROM memory_item WHERE id='mi_doubt'").fetchone()[0] is not None
    nxt = D + timedelta(days=1)
    generate(cfg, "test", ["morning"], nxt, at(nxt, 6, 40))
    spec = json.loads(open_db(cfg).execute("SELECT content_json FROM artifact WHERE local_date=? AND type='morning'", (nxt.isoformat(),)).fetchone()[0])
    m = next(b for b in spec["blocks"] if b["prompt_id"] == "morning.intention_primary")
    assert m["reference"] == "call the landlord" and m["refs"] == [oid]
    assert "not yet reviewed" in m["reference_label"]

# ---------- scheduler decisions ----------

def test_tick_due_windows_catchup_and_no_duplicates(cfg, cloud, extractor):
    from rmdaily.scheduler import due, tick

    cfg.schedule.paused = False
    con = open_db(cfg)
    assert due(cfg, con, at(D, 6, 30)) == []  # before 07:00 - 20 min lead
    assert set(due(cfg, con, at(D, 6, 41))) == {"briefing", "morning"}
    assert set(due(cfg, con, at(D, 10, 30))) == {"briefing", "morning"}  # woke late: catch up
    assert due(cfg, con, at(D, 12, 30)) == []  # past cutoff: skip rather than deliver a stale morning
    rep = tick(cfg, "test", now=at(D, 6, 45))
    assert rep["generated"][0]["types"] == ["briefing", "morning"]
    assert due(cfg, con, at(D, 7, 5)) == []  # already generated: no duplicate on the next tick
    assert due(cfg, con, at(D, 20, 15)) == ["evening"]


def test_tick_paused_does_nothing(cfg, cloud):
    from rmdaily.scheduler import tick

    cfg.schedule.paused = True
    assert tick(cfg, "test", now=at(D, 6, 45))["action"] == "paused"
    assert cloud.uploads == 0


# ---------- AI-history sources ----------

def test_chatgpt_export_stale_vs_empty_vs_ok(cfg, tmp_path):
    from rmdaily.sources.adapters import chatgpt_export

    inbox = tmp_path / "inbox"
    b = cfg.source("chatgpt").model_copy(update={"params": {"inbox": str(inbox)}})
    win = Window(at(D, 0), at(D + timedelta(days=1), 0), at(D, 23))
    assert chatgpt_export(b, cfg, win).status == "unavailable"  # nothing dropped
    def conv(cid, ts, text):
        return {"id": cid, "title": "t", "update_time": ts, "mapping": {"n": {"message": {"create_time": ts, "author": {"role": "user"}, "content": {"parts": [text]}}}}}
    old = at(D - timedelta(days=5), 10).timestamp()
    (inbox / "conversations.json").write_text(json.dumps([conv("a", old, "old chat")]))
    r = chatgpt_export(b, cfg, win)
    assert r.status == "unavailable" and "stale" in r.detail  # export predates window: not "no activity"
    (inbox / "conversations.json").write_text(json.dumps([conv("a", old, "old"), conv("b", at(D, 23).timestamp() + 600, "late")]))
    assert chatgpt_export(b, cfg, win).status == "empty"  # export covers the window, nothing inside it
    (inbox / "conversations.json").write_text(json.dumps([conv("c", at(D, 9).timestamp(), "plan the offsite")]))
    r = chatgpt_export(b, cfg, win)
    assert r.status == "ok" and "plan the offsite" in r.records[0]["excerpt"]


def test_cowork_reads_prompts_not_system_prompt(cfg, tmp_path):
    from rmdaily.sources.adapters import cowork_sessions

    sdir = tmp_path / "lams" / "acct" / "org"
    sdir.mkdir(parents=True)
    ts = at(D, 9)
    (sdir / "local_abc.json").write_text(json.dumps({"sessionId": "local_abc", "title": "Offsite plan", "lastActivityAt": int(ts.timestamp() * 1000),
                                                       "userSelectedFolders": ["/Users/x/Documents/Offsite"], "systemPrompt": "SECRET SYSTEM", "emailAddress": "x@y"}))
    tdir = sdir / "local_abc" / ".claude" / "projects" / "-p"
    tdir.mkdir(parents=True)
    (tdir / "s1.jsonl").write_text(json.dumps({"timestamp": ts.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z"), "sessionId": "s1",
                                               "type": "user", "message": {"content": "draft the agenda"}}))
    b = cfg.source("cowork").model_copy(update={"params": {"root": str(tmp_path / "lams")}})
    r = cowork_sessions(b, cfg, Window(at(D, 0), at(D + timedelta(days=1), 0), at(D, 23)))
    assert r.status == "ok" and r.records[0]["title"] == "Offsite plan"
    blob = json.dumps(r.records) + json.dumps(r.coverage)
    assert "draft the agenda" in blob and "SECRET" not in blob and "x@y" not in blob


# ---------- readable thread ----------

def test_thread_shows_own_words_ratings_ticks_and_corrections(cfg, cloud, extractor):
    a, doc = _publish_evening(cfg, cloud, D - timedelta(days=1))
    fl = manifest_fields(a["pdf"])
    wb, lb = fl["evening.went_well"]["bbox_pt"], fl["evening.open_loops"]["bbox_pt"]
    rm = cloud.write(doc["id"], 0, F.write_text("gud tak", wb[0] + 4, wb[3] - 6) + F.write_text("send invoice", lb[0] + 14, lb[1] + 24))["rm"]
    extractor.expect(rm, {"evening.went_well": {"state": "answered", "transcription": "gud tak", "legibility": "partial"},
                          "evening.mood_rating": {"state": "answered", "transcription": "(2 filled in)", "value": 2},
                          "evening.open_loops": {"state": "answered", "transcription": "send invoice\ncall Ana"}})
    ingest(cfg, "test", force=True)
    thread = cfg.project_root / "thread.md"
    txt = thread.read_text()
    assert "### Night" in txt and "**Evening workbook** · on the tablet" in txt
    assert "gud tak _(unconfirmed reading)_" in txt
    assert "2/5" in txt and "(2 filled in)" not in txt, "a rating reads as its value, not as the description of the ink"
    assert "  - send invoice" in txt and "  - call Ana" in txt
    con = open_db(cfg)
    apply_correction(cfg, obs(con, cfg.workspace_id, "evening.went_well", D - timedelta(days=1))["id"], "answered", "good talk")
    txt = thread.read_text()
    assert "good talk _(corrected by you)_" in txt and "gud tak" not in txt
    # next morning: printed tasks are listed with their box, newest day first, and nothing is invented for blank fields
    b = generate(cfg, "test", ["briefing"], D, at(D, 6, 40))["artifacts"][0]
    bf = manifest_fields(b["pdf"])
    bdoc = next(x for x in cloud.docs.values() if x["name"].endswith("Briefing"))
    rm_c = cloud.write(bdoc["id"], 0, F.checkmark(bf["task.1"]["bbox_pt"]))["rm"]
    extractor.expect(rm_c, {"task.1": {"state": "checked", "value": True}})
    ingest(cfg, "test", force=True)
    txt = thread.read_text()
    assert txt.index("## Monday 30 November 2026") < txt.index("## Sunday 29 November 2026")
    assert "### Morning" in txt and f"- [x] {bf['task.1']['label']}" in txt
    assert "model_interpretation" not in txt


def test_thread_failure_never_breaks_export(cfg, cloud, extractor, monkeypatch):
    from rmdaily import export as export_mod

    def boom(*a, **k):
        raise RuntimeError("thread bug")

    monkeypatch.setattr(export_mod, "thread_markdown", boom)
    a, doc = _publish_evening(cfg, cloud)
    r = ingest(cfg, "test", force=True)
    assert r["errors"] == []
    st = json.loads((cfg.project_root / "status.json").read_text())
    assert "thread bug" in st["thread_error"]
    assert (cfg.project_root / "memory" / "current-context.md").exists()
