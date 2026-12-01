"""Morning to-do sheet: rendering, tablet ticks applied to todo.json, write-ins via todo_propose, replay and review.
Fake cloud + fake extractor + fake proposer; all to-do text is invented."""
from __future__ import annotations

import json
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import rmfixture as F
from conftest import manifest_fields

from rmdaily import todo, todo_ingest
from rmdaily.ingest import apply_correction, ingest
from rmdaily.pipeline import generate, open_db

D = date(2026, 11, 30)
SAMPLE = Path(__file__).parent / "fixtures" / "todo.sample.json"


def at(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ZoneInfo("America/Denver"))


@pytest.fixture
def tcfg(cfg):
    cfg.todo.enabled = True
    p = todo.path_for(cfg.project_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(SAMPLE, p)
    t = todo.load(p)
    t.move("td-002", D, via="test")
    t.move("td-009", D, via="test")
    todo.save(p, t)
    return cfg


@pytest.fixture
def proposer(monkeypatch):
    calls = []

    def fake(cfg, area, lines, today=None):
        calls.append((area.id, list(lines)))
        if getattr(fake, "fail", False):
            raise RuntimeError("model unavailable")
        return {"items": [{"text": ln, "section_id": "work.client.beta" if "kickoff" in ln else "nope"} for ln in lines]}

    monkeypatch.setattr(todo_ingest, "_llm_propose", fake)
    fake.calls = calls
    return fake


def load(cfg):
    return todo.load(todo.path_for(cfg.project_root))


def publish_sheet(cfg, cloud, d=D):
    r = generate(cfg, "test", ["todo"], d, at(d, 6, 40))
    a = r["artifacts"][0]
    doc = next(x for x in cloud.docs.values() if x["id"] == a["rm_doc_id"])
    return a, doc


def test_sheet_today_on_page_one_rest_on_page_two(tcfg, cloud):
    a, _ = publish_sheet(tcfg, cloud)
    man = json.loads(Path(a["pdf"]).with_suffix(".manifest.json").read_text())
    p1 = {f["prompt_id"] for f in man["pages"][0]["fields"]}
    p2 = {f["prompt_id"] for f in man["pages"][1]["fields"]}
    assert {"todo.td-002.done", "todo.td-009.done"} <= p1 and not any(".today" in x for x in p1)
    assert "todo.td-001.today" in p2 and "todo.td-001.done" in p2 and "todo.td-004.today" not in p2  # td-004 is done
    assert {"todo.new.work", "todo.new.personal"} <= p2


def test_tick_done_then_erase_reopens_and_replay_is_noop(tcfg, cloud, extractor):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 0, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-002.done": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    assert load(tcfg).item("td-002").status == "done"
    rev = load(tcfg).rev
    ingest(tcfg, "test", force=True)  # same ink again: nothing new
    assert load(tcfg).rev == rev
    rm2 = cloud.write(doc["id"], 0, F.write_text("y", 60, 320))["rm"]
    extractor.expect(rm2, {"todo.td-002.done": {"state": "blank"}})
    ingest(tcfg, "test", force=True)
    it = load(tcfg).item("td-002")
    assert it.status == "open" and [e.event for e in it.history][-2:] == ["done", "reopened"]


def test_pull_into_today_and_done_from_page_two(tcfg, cloud, extractor):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-001.today": {"state": "checked", "value": True},
                          "todo.td-007.done": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    t = load(tcfg)
    assert t.item("td-001").planned_for == D and t.item("td-001").status == "open"
    assert t.item("td-007").status == "done"


def test_unclear_tick_waits_for_review_then_correction_applies(tcfg, cloud, extractor):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 0, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-009.done": {"state": "checked", "value": True, "legibility": "partial"}})
    ingest(tcfg, "test", force=True)
    assert load(tcfg).item("td-009").status == "open"  # not applied: a status change needs a clear tick
    con = open_db(tcfg)
    oid = con.execute("SELECT id FROM observation WHERE prompt_id='todo.td-009.done' AND superseded_by IS NULL").fetchone()[0]
    apply_correction(tcfg, oid, "checked", "", value=True)
    assert load(tcfg).item("td-009").status == "done"


def test_write_ins_become_proposed_items_once(tcfg, cloud, extractor, proposer):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 500))["rm"]
    extractor.expect(rm, {"todo.new.work": {"state": "answered", "transcription": "1 Send the kickoff deck\n2 Book a room"}})
    ingest(tcfg, "test", force=True)
    t = load(tcfg)
    new = [i for i in t.items if i.origin == "tablet"]
    assert [(i.text, i.section, i.needs_review, i.planned_for) for i in new] == [
        ("Send the kickoff deck", "work.client.beta", True, D), ("Book a room", "work.other", True, D)]  # unknown section -> other
    # the same lines in a later revision of the page (more ink elsewhere) are not added again
    rm2 = cloud.write(doc["id"], 1, F.write_text("x", 60, 500) + F.write_text("z", 60, 700))["rm"]
    extractor.expect(rm2, {"todo.new.work": {"state": "answered", "transcription": "1 Send the kickoff deck\n2 Book a room"}})
    ingest(tcfg, "test", force=True)
    assert len([i for i in load(tcfg).items if i.origin == "tablet"]) == 2


def test_failed_proposal_does_not_block_ticks_and_retries(tcfg, cloud, extractor, proposer):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 500))["rm"]
    extractor.expect(rm, {"todo.new.personal": {"state": "answered", "transcription": "Water the plants"},
                          "todo.td-007.done": {"state": "checked", "value": True}})
    proposer.fail = True
    r = ingest(tcfg, "test", force=True)
    assert load(tcfg).item("td-007").status == "done"  # ticks applied regardless
    assert any("todo_propose" in e for e in r["errors"])
    proposer.fail = False
    ingest(tcfg, "test", force=True)  # force skips the backoff wait
    assert [i.text for i in load(tcfg).items if i.origin == "tablet"] == ["Water the plants"]
    n = len(proposer.calls)
    ingest(tcfg, "test", force=True)
    assert len(proposer.calls) == n  # cached: no second model call


def test_misread_box_drops_and_flags(tcfg, cloud, extractor, proposer):
    t = load(tcfg)
    t.add("Buy stamps", "personal.other", via="tablet", origin="tablet", needs_review=True, planned_for=D, today=D)
    todo.save(todo.path_for(tcfg.project_root), t)
    a, doc = publish_sheet(tcfg, cloud)
    assert "todo.td-011.misread" in manifest_fields(a["pdf"], 0)
    rm = cloud.write(doc["id"], 0, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-011.misread": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    it = load(tcfg).item("td-011")
    assert it.status == "dropped" and it.needs_review


def test_long_list_stays_within_three_pages(tcfg, cloud):
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    for k in range(80):
        t.add(f"Backlog chore number {k}", "personal.other", via="test", today=D)
    todo.save(p, t)
    a, _ = publish_sheet(tcfg, cloud)
    man = json.loads(Path(a["pdf"]).with_suffix(".manifest.json").read_text())
    assert len(man["pages"]) <= 3
    ids = {f["prompt_id"] for pg in man["pages"] for f in pg["fields"]}
    assert {"todo.td-002.done", "todo.new.work", "todo.new.personal"} <= ids  # today and write-ins are never cut
    spec = json.loads(open_db(tcfg).execute("SELECT content_json FROM artifact WHERE id=?", (a["artifact_id"],)).fetchone()[0])
    more = [b["text"] for b in spec["blocks"] if b["module"] == "todo.more"]
    shown = sum(1 for x in ids if x.endswith(".today"))
    t = load(tcfg)
    backlog = len([i for i in t.items if i.status == "open"]) - len(t.today_list(D))
    assert more and more[0].startswith(f"{backlog - shown} more not shown")


def test_carry_over_on_first_generation_of_the_day(tcfg, cloud):
    nxt = D + timedelta(days=2)
    generate(tcfg, "test", ["todo"], nxt, at(nxt, 6, 40))
    t = load(tcfg)
    assert t.item("td-002").planned_for == nxt and t.item("td-002").carried == 1
    generate(tcfg, "test", ["todo"], nxt, at(nxt, 6, 50), regenerate=True)
    assert load(tcfg).item("td-002").carried == 1


def test_scheduler_includes_todo_only_when_enabled(tcfg, cloud):
    from rmdaily.scheduler import due

    con = open_db(tcfg)
    assert "todo" in due(tcfg, con, at(D, 6, 41))
    tcfg.todo.enabled = False
    assert "todo" not in due(tcfg, con, at(D, 6, 41))


def test_briefing_priorities_come_from_today_list_and_ticks_apply(tcfg, cloud, extractor):
    r = generate(tcfg, "test", ["briefing"], D, at(D, 6, 40))
    b = r["artifacts"][0]
    fl = manifest_fields(b["pdf"])
    pri = [k for k in fl if k.startswith("todo.")]
    assert pri == ["todo.td-002.done", "todo.td-009.done"]  # today's list, in order; nothing invented
    doc = next(x for x in cloud.docs.values() if x["id"] == b["rm_doc_id"])
    rm = cloud.write(doc["id"], 0, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-009.done": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    assert load(tcfg).item("td-009").status == "done"


def test_thread_shows_sheet_marks_and_additions_only(tcfg, cloud, extractor, proposer):
    from rmdaily.export import thread_markdown

    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 500))["rm"]
    extractor.expect(rm, {"todo.td-001.today": {"state": "checked", "value": True},
                          "todo.new.personal": {"state": "answered", "transcription": "Water the plants"}})
    ingest(tcfg, "test", force=True)
    md = thread_markdown(open_db(tcfg), tcfg, at(D, 9))
    sheet = md.split("**To-do sheet**", 1)[1].split("\n\n", 1)[0]
    assert "Draft the workshop agenda — pulled into today" in sheet
    assert "**Added (personal):** Water the plants" in sheet
    assert "Send the kickoff notes" not in sheet  # unmarked rows are not listed


@pytest.fixture
def annotator(monkeypatch):
    calls = []

    def fake(cfg, t, notes, today, item_ids):
        calls.append([n["text"] for n in notes])
        acts = []
        for n in notes:
            if "asked" in n["text"]:
                acts.append({"kind": "note", "item_id": "td-001", "text": "asked Jo", "evidence": n["text"]})
            elif "Friday" in n["text"]:
                acts.append({"kind": "set_due", "item_id": "td-003", "due": "2026-12-04", "text": "Friday", "evidence": n["text"]})
            elif "book" in n["text"]:
                acts.append({"kind": "new_item", "item_id": "td-002", "text": "Book the room", "section_id": None, "evidence": n["text"]})
        return {"actions": acts}

    monkeypatch.setattr(todo_ingest, "_llm_annotate", fake)
    fake.calls = calls
    return fake


NOTES = [{"where": "right of td-001", "transcription": "-> asked Jo", "is_drawing": False},
         {"where": "right of td-003", "transcription": "-> Friday", "is_drawing": False},
         {"where": "under td-002", "transcription": "↳ book the room", "is_drawing": False},
         {"where": "stray", "transcription": ".", "is_drawing": False},
         {"where": "margin", "transcription": "", "is_drawing": True}]


def test_annotations_become_notes_due_dates_and_follow_ups(tcfg, cloud, extractor, annotator):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"__extra_ink__": NOTES})
    ingest(tcfg, "test", force=True)
    assert annotator.calls == [["-> asked Jo", "-> Friday", "↳ book the room"]]  # dot and drawing never reach the model
    t = load(tcfg)
    assert t.item("td-001").latest_note() == "asked Jo"
    assert t.item("td-003").due == date(2026, 12, 4) and t.item("td-003").latest_note() == "Friday"
    new = [i for i in t.items if i.origin == "tablet"]
    assert [(i.text, i.section, i.needs_review, i.latest_note()) for i in new] == [("Book the room", "work.client.alpha", True, "follow-up of td-002")]
    rev = t.rev
    ingest(tcfg, "test", force=True)
    assert load(tcfg).rev == rev and len(annotator.calls) == 1  # cached, nothing re-applied


def test_new_prompt_version_backfills_without_duplicates(tcfg, cloud, extractor, annotator, monkeypatch):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"__extra_ink__": NOTES})
    ingest(tcfg, "test", force=True)
    monkeypatch.setattr(todo_ingest, "ANNOTATE_VERSION", "todo_annotate-test2")
    ingest(tcfg, "test", force=True)  # no new ink: back-fill queues the page again under the new version
    assert len(annotator.calls) == 2
    assert len([i for i in load(tcfg).items if i.origin == "tablet"]) == 1


def test_write_in_due_date_and_rerun_refines_instead_of_duplicating(tcfg, cloud, extractor, monkeypatch):
    seen = []

    def v1(cfg, area, lines, today=None):
        seen.append("v1")
        return {"items": [{"text": "Quarterly deck: due Friday", "section_id": "work.other"}]}

    def v2(cfg, area, lines, today=None):
        seen.append("v2")
        return {"items": [{"text": "Quarterly deck", "section_id": "work.other", "due": "2026-12-04"}]}

    monkeypatch.setattr(todo_ingest, "_llm_propose", v1)
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 500))["rm"]
    extractor.expect(rm, {"todo.new.work": {"state": "answered", "transcription": "Quarterly deck: due Friday"}})
    ingest(tcfg, "test", force=True)
    monkeypatch.setattr(todo_ingest, "_llm_propose", v2)
    monkeypatch.setattr(todo_ingest, "PROMPT_VERSION", "todo_propose-test2")
    ingest(tcfg, "test", force=True)
    new = [i for i in load(tcfg).items if i.origin == "tablet"]
    assert seen == ["v1", "v2"] and [(i.text, i.due) for i in new] == [("Quarterly deck", date(2026, 12, 4))]


def test_note_prints_under_the_item_on_the_next_sheet(tcfg, cloud):
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    t.note("td-002", "asked Jo", via="test")
    todo.save(p, t)
    a, _ = publish_sheet(tcfg, cloud)
    spec = json.loads(open_db(tcfg).execute("SELECT content_json FROM artifact WHERE id=?", (a["artifact_id"],)).fetchone()[0])
    it = next(i for b in spec["blocks"] if b["kind"] == "todo" for i in b["items"] if i["todo_id"] == "td-002")
    assert it["note"] == "asked Jo"
