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
        return {"items": [{"text": ln, "category_id": "work.client" if "kickoff" in ln else "nope",
                           "who": "Client Beta" if "kickoff" in ln else None} for ln in lines]}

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
    assert {"todo.td-002.done", "todo.td-009.done"} <= p1 and not any(".priority" in x for x in p1)
    assert "todo.td-008.priority" in p2 and "todo.td-008.done" in p2 and "todo.td-004.priority" not in p2  # td-004 is done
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


def test_star_from_page_two_is_sticky_and_erasing_clears_it(tcfg, cloud, extractor):
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-008.priority": {"state": "checked", "value": True},
                          "todo.td-007.done": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    t = load(tcfg)
    assert t.item("td-008").starred and t.item("td-008").status == "open"
    assert t.item("td-007").status == "done"
    later = D + timedelta(days=4)
    assert t.today_list(later)[0].id == "td-008"  # still first days later
    rm2 = cloud.write(doc["id"], 1, F.write_text("y", 60, 320))["rm"]
    extractor.expect(rm2, {"todo.td-008.priority": {"state": "blank"}, "todo.td-007.done": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    assert not load(tcfg).item("td-008").starred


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
    assert [(i.text, i.category, i.who, i.needs_review, i.planned_for) for i in new] == [
        ("Send the kickoff deck", "work.client", "Client Beta", True, D), ("Book a room", "work.other", None, True, D)]  # unknown → Other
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
    t.add("Buy stamps", "personal.home", via="tablet", origin="tablet", needs_review=True, planned_for=D, today=D)
    todo.save(todo.path_for(tcfg.project_root), t)
    a, doc = publish_sheet(tcfg, cloud)
    assert "todo.td-011.misread" in manifest_fields(a["pdf"], 0)
    rm = cloud.write(doc["id"], 0, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-011.misread": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    it = load(tcfg).item("td-011")
    assert it.status == "dropped" and it.needs_review


def test_long_list_stays_within_three_pages(tcfg, cloud):
    tcfg.todo.max_pages = 3  # optional cap; off by default
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    for k in range(80):
        t.add(f"Backlog chore number {k}", "personal.home", via="test", today=D)
    todo.save(p, t)
    a, _ = publish_sheet(tcfg, cloud)
    man = json.loads(Path(a["pdf"]).with_suffix(".manifest.json").read_text())
    assert len(man["pages"]) <= 3
    ids = {f["prompt_id"] for pg in man["pages"] for f in pg["fields"]}
    assert {"todo.td-002.done", "todo.new.work", "todo.new.personal"} <= ids  # today and write-ins are never cut
    spec = json.loads(open_db(tcfg).execute("SELECT content_json FROM artifact WHERE id=?", (a["artifact_id"],)).fetchone()[0])
    more = [b["text"] for b in spec["blocks"] if b["module"] == "todo.more"]
    shown = sum(1 for x in ids if x.endswith(".priority"))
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
    assert pri == ["todo.td-002.done", "todo.td-009.done", "todo.td-003.done", "todo.td-001.done"]  # today's list, in order; nothing invented
    doc = next(x for x in cloud.docs.values() if x["id"] == b["rm_doc_id"])
    rm = cloud.write(doc["id"], 0, F.write_text("x", 60, 300))["rm"]
    extractor.expect(rm, {"todo.td-009.done": {"state": "checked", "value": True}})
    ingest(tcfg, "test", force=True)
    assert load(tcfg).item("td-009").status == "done"


def test_thread_shows_sheet_marks_and_additions_only(tcfg, cloud, extractor, proposer):
    from rmdaily.export import thread_markdown

    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 500))["rm"]
    extractor.expect(rm, {"todo.td-008.priority": {"state": "checked", "value": True},
                          "todo.new.personal": {"state": "answered", "transcription": "Water the plants"}})
    ingest(tcfg, "test", force=True)
    md = thread_markdown(open_db(tcfg), tcfg, at(D, 9))
    sheet = md.split("**To-do sheet**", 1)[1].split("\n\n", 1)[0]
    assert "Plan the weekend visit — marked priority" in sheet
    assert "**Added (personal):** Water the plants" in sheet
    assert "Call an old friend" not in sheet  # unmarked rows are not listed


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
    assert [(i.text, i.category, i.who, i.needs_review, i.latest_note()) for i in new] == [
        ("Book the room", "work.client", "Client Alpha", True, "follow-up of td-002")]  # placed with its parent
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


def test_rerun_never_overwrites_an_item_luis_edited(tcfg, cloud, extractor, monkeypatch):
    monkeypatch.setattr(todo_ingest, "_llm_propose", lambda cfg, area, lines, today=None: {"items": [{"text": "Quarterly deck draft", "category_id": "work.other"}]})
    a, doc = publish_sheet(tcfg, cloud)
    rm = cloud.write(doc["id"], 1, F.write_text("x", 60, 500))["rm"]
    extractor.expect(rm, {"todo.new.work": {"state": "answered", "transcription": "Quarterly deck draft"}})
    ingest(tcfg, "test", force=True)
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    new = next(i for i in t.items if i.origin == "tablet")
    t.edit(new.id, via="chat", text="Quarterly deck", category="work.pipeline", who="Prospect X")
    todo.save(p, t)
    monkeypatch.setattr(todo_ingest, "_llm_propose", lambda cfg, area, lines, today=None: {"items": [{"text": "Quarterly deck", "category_id": "work.other", "due": "2026-12-04"}]})
    monkeypatch.setattr(todo_ingest, "PROMPT_VERSION", "todo_propose-test9")
    ingest(tcfg, "test", force=True)
    it = load(tcfg).item(new.id)
    assert (it.text, it.category, it.who, it.due) == ("Quarterly deck", "work.pipeline", "Prospect X", None)


def test_priority_items_lead_page_one(tcfg, cloud):
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    t.set_priority("td-010", True, via="test")  # Personal · Other: would otherwise sort last
    todo.save(p, t)
    a, _ = publish_sheet(tcfg, cloud)
    man = json.loads(Path(a["pdf"]).with_suffix(".manifest.json").read_text())
    first = next(f["prompt_id"] for f in man["pages"][0]["fields"] if f["prompt_id"].startswith("todo.td-"))
    assert first == "todo.td-010.done"
    spec = json.loads(open_db(tcfg).execute("SELECT content_json FROM artifact WHERE id=?", (a["artifact_id"],)).fetchone()[0])
    assert next(b["title"] for b in spec["blocks"] if b["kind"] == "todo").startswith("Priority · Personal · Other")


def test_reprint_request_prints_now_and_empties_the_folder(tcfg, cloud, extractor):
    from rmdaily.scheduler import requests_dir, tick

    tcfg.schedule.paused = False
    q = requests_dir(tcfg)
    q.mkdir(parents=True, exist_ok=True)
    (q / "reprint-1.request").write_text('{"via": "cowork"}')
    rep = tick(tcfg, "test", at(D, 14, 5))  # mid-afternoon: nothing scheduled, the request alone triggers it
    assert rep["requests"]["status"] == "published" and rep["requests"]["revision"] == 1
    assert list(q.iterdir()) == []  # launchd QueueDirectories needs it empty again
    done = sorted(p.name for p in (q.parent / "requests-done").iterdir())
    assert any(n.endswith("reprint-1.request") for n in done) and any(n.endswith("result.json") for n in done)
    (q / "reprint-2.request").write_text("")
    rep = tick(tcfg, "test", at(D, 14, 20))
    assert rep["requests"]["revision"] == 2  # a new revision; the earlier sheet and its ink stay on the tablet
    assert len([d for d in cloud.docs.values() if "To-do" in d["name"]]) == 2


def test_reprint_request_while_paused_is_cleared_not_looped(tcfg, cloud):
    from rmdaily.scheduler import requests_dir, tick

    tcfg.schedule.paused = True
    q = requests_dir(tcfg)
    q.mkdir(parents=True, exist_ok=True)
    (q / "r.request").write_text("")
    rep = tick(tcfg, "test", at(D, 14, 5))
    assert rep["requests"]["status"].startswith("ignored") and list(q.iterdir()) == [] and not cloud.docs


def test_launchd_job_watches_the_request_folder(tcfg):
    from rmdaily.scheduler import _plist, requests_dir

    assert _plist(tcfg, "test")["QueueDirectories"] == [str(requests_dir(tcfg))]
    tcfg.todo.enabled = False
    assert "QueueDirectories" not in _plist(tcfg, "test")


# ---------- paper vs chat/voice: three-way merge ----------

def chat(tcfg, fn):
    """Simulate a chat/voice edit made after the sheet was printed."""
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    fn(t)
    todo.save(p, t)


def tick_on_paper(tcfg, cloud, extractor, doc, page, fields):
    rm = cloud.write(doc["id"], page, F.write_text(str(len(cloud.docs)) + str(fields)[:8], 60, 300 + 7 * page))["rm"]
    extractor.expect(rm, fields)
    return ingest(tcfg, "test", force=True)


def test_paper_done_vs_chat_drop_is_a_conflict_and_nothing_changes(tcfg, cloud, extractor):
    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.drop("td-002", via="chat"))
    tick_on_paper(tcfg, cloud, extractor, doc, 0, {"todo.td-002.done": {"state": "checked", "value": True}})
    t = load(tcfg)
    assert t.item("td-002").status == "dropped"  # current value kept
    [c] = t.open_conflicts()
    assert (c.item_id, c.field, c.base, c.paper, c.current, c.current_via) == ("td-002", "status", "open", "done", "dropped", "chat")
    ingest(tcfg, "test", force=True)
    assert len(load(tcfg).conflicts) == 1  # re-reading the same ink does not add another


def test_paper_and_chat_agree_is_not_a_conflict(tcfg, cloud, extractor):
    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.done("td-002", via="chat"))
    tick_on_paper(tcfg, cloud, extractor, doc, 0, {"todo.td-002.done": {"state": "checked", "value": True}})
    t = load(tcfg)
    assert t.item("td-002").status == "done" and not t.conflicts


def test_chat_edit_before_printing_never_conflicts(tcfg, cloud, extractor):
    chat(tcfg, lambda t: t.drop("td-009", via="chat"))
    chat(tcfg, lambda t: t.reopen("td-009", via="chat"))  # changed and changed back, all before printing
    a, doc = publish_sheet(tcfg, cloud)
    tick_on_paper(tcfg, cloud, extractor, doc, 0, {"todo.td-009.done": {"state": "checked", "value": True}})
    t = load(tcfg)
    assert t.item("td-009").status == "done" and not t.conflicts


def test_paper_due_vs_chat_due_is_a_conflict(tcfg, cloud, extractor, annotator):
    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.edit("td-003", via="chat", due=date(2026, 12, 8)))  # voice: "make it due next Tuesday"
    tick_on_paper(tcfg, cloud, extractor, doc, 1, {"__extra_ink__": [{"where": "right of td-003", "transcription": "-> Friday", "is_drawing": False}]})
    t = load(tcfg)
    assert t.item("td-003").due == date(2026, 12, 8)
    [c] = t.open_conflicts()
    assert (c.field, c.base, c.paper, c.current) == ("due", "2026-12-01", "2026-12-04", "2026-12-08")
    assert t.item("td-003").latest_note() == "Friday"  # the note itself is kept; notes never conflict


def test_note_plus_category_change_do_not_conflict(tcfg, cloud, extractor, annotator):
    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.edit("td-001", via="chat", category="work.pipeline", who="Prospect X"))
    tick_on_paper(tcfg, cloud, extractor, doc, 1, {"__extra_ink__": [{"where": "right of td-001", "transcription": "-> asked Jo", "is_drawing": False}]})
    t = load(tcfg)
    assert t.item("td-001").latest_note() == "asked Jo" and t.item("td-001").category == "work.pipeline" and not t.conflicts


def test_write_in_matching_a_chat_item_is_a_duplicate_question(tcfg, cloud, extractor, proposer):
    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.add("Buy coffee beans", "personal.home", via="chat"))
    tick_on_paper(tcfg, cloud, extractor, doc, 1, {"todo.new.personal": {"state": "answered", "transcription": "buy coffee beans"}})
    t = load(tcfg)
    assert [i.text for i in t.items if "coffee" in i.text.lower()] == ["Buy coffee beans"]  # no twin
    [c] = t.open_conflicts()
    assert c.field == "duplicate" and c.paper == "buy coffee beans" and c.current_via == "chat"


def test_conflicts_print_first_and_a_paper_tick_resolves_them(tcfg, cloud, extractor, proposer):
    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.drop("td-002", via="chat"))
    chat(tcfg, lambda t: t.add("Buy coffee beans", "personal.home", via="chat"))
    tick_on_paper(tcfg, cloud, extractor, doc, 0, {"todo.td-002.done": {"state": "checked", "value": True}})
    tick_on_paper(tcfg, cloud, extractor, doc, 1, {"todo.new.personal": {"state": "answered", "transcription": "buy coffee beans"}})
    a2 = generate(tcfg, "test", ["todo"], D, at(D, 15), regenerate=True)["artifacts"][0]
    man = json.loads(Path(a2["pdf"]).with_suffix(".manifest.json").read_text())
    ids = [f["prompt_id"] for f in man["pages"][0]["fields"]]
    assert ids[:4] == ["todo.cf-001.paper", "todo.cf-001.current", "todo.cf-002.paper", "todo.cf-002.current"]  # top of page 1
    doc2 = next(x for x in cloud.docs.values() if x["id"] == a2["rm_doc_id"])
    tick_on_paper(tcfg, cloud, extractor, doc2, 0, {"todo.cf-001.paper": {"state": "checked", "value": True},
                                                    "todo.cf-002.paper": {"state": "checked", "value": True}})
    t = load(tcfg)
    assert not t.open_conflicts()
    assert t.item("td-002").status == "done"  # paper kept
    assert len([i for i in t.items if "coffee" in i.text.lower()]) == 2  # 'add it anyway'


def test_cli_lists_and_resolves_conflicts(tcfg, cloud, extractor, tmp_path, capsys):
    import yaml

    from rmdaily import cli

    a, doc = publish_sheet(tcfg, cloud)
    chat(tcfg, lambda t: t.drop("td-002", via="chat"))
    tick_on_paper(tcfg, cloud, extractor, doc, 0, {"todo.td-002.done": {"state": "checked", "value": True}})
    cfg_path = tmp_path / "ws.yaml"
    cfg_path.write_text(yaml.safe_dump(tcfg.model_dump(mode="json")))
    base = ["--profile", "test", "--config", str(cfg_path), "todo"]
    cli.main(base + ["conflicts"])
    assert "cf-001" in capsys.readouterr().out
    cli.main(base + ["resolve", "cf-001", "--keep", "current"])
    t = load(tcfg)
    assert t.item("td-002").status == "dropped" and t.conflicts[0].resolution == "current"


def test_same_line_read_twice_from_one_sheet_is_not_a_conflict(tcfg, cloud, extractor, proposer, annotator, monkeypatch):
    """Real case: a write-in spilled past the printed lines, so the reader saw it as a write-in AND as a margin note."""
    def ann(cfg, t, notes, today, item_ids):
        return {"actions": [{"kind": "new_item", "text": "Send the invoice", "category_id": "work.pipeline", "evidence": "4. Snd th invce"}]}

    monkeypatch.setattr(todo_ingest, "_llm_annotate", ann)
    a, doc = publish_sheet(tcfg, cloud)
    tick_on_paper(tcfg, cloud, extractor, doc, 1, {"todo.new.work": {"state": "answered", "transcription": "Send the invoice"},
                                                   "__extra_ink__": [{"where": "margin", "transcription": "4. Snd th invce", "is_drawing": False}]})
    t = load(tcfg)
    assert [i.text for i in t.items if i.origin == "tablet"] == ["Send the invoice"] and not t.conflicts


def test_only_one_todo_sheet_stays_in_view_and_archived_ink_is_still_read(tcfg, cloud, extractor):
    a1, doc1 = publish_sheet(tcfg, cloud)
    a2 = generate(tcfg, "test", ["todo"], D, at(D, 12), regenerate=True)["artifacts"][0]
    nxt = D + timedelta(days=1)
    a3 = generate(tcfg, "test", ["todo"], nxt, at(nxt, 6, 40))["artifacts"][0]
    live = [d["name"] for d in cloud.docs.values() if "To-do" in d["name"] and not d["folder"].endswith("Archive")]
    assert live == [f"{nxt.isoformat()} To-do"]  # one to-do list in view
    assert {n for n, _ in cloud.moves} == {f"{D.isoformat()} To-do", f"{D.isoformat()} To-do r2"}
    # a tick written on the first (now archived) sheet is still read and applied
    tick_on_paper(tcfg, cloud, extractor, doc1, 0, {"todo.td-002.done": {"state": "checked", "value": True}})
    assert load(tcfg).item("td-002").status == "done"


def test_one_of_each_document_type_stays_in_view(tcfg, cloud):
    generate(tcfg, "test", ["briefing", "morning"], D, at(D, 6, 40))
    publish_sheet(tcfg, cloud)
    generate(tcfg, "test", ["todo"], D, at(D, 12), regenerate=True)
    assert not any("Briefing" in n or "Morning" in n for n, _ in cloud.moves)  # a new to-do never moves other types
    nxt = D + timedelta(days=1)
    generate(tcfg, "test", ["briefing", "morning"], nxt, at(nxt, 6, 40))
    generate(tcfg, "test", ["briefing"], nxt, at(nxt, 9), regenerate=True)
    live = sorted(d["name"] for d in cloud.docs.values() if not d["folder"].endswith("Archive"))
    assert live == sorted([f"{nxt.isoformat()} Briefing r2", f"{nxt.isoformat()} Morning", f"{D.isoformat()} To-do r2"])



@pytest.mark.parametrize("layout", ["full", "compact", "by_date"])
def test_every_open_item_prints_by_default_in_every_layout(tcfg, cloud, layout):
    tcfg.todo.layout = layout
    p = todo.path_for(tcfg.project_root)
    t = todo.load(p)
    for k in range(60):
        t.add(f"Chore number {k}", "personal.home", via="test", today=D, due=D + timedelta(days=k % 20) if k % 3 else None)
    todo.save(p, t)
    a, _ = publish_sheet(tcfg, cloud)
    man = json.loads(Path(a["pdf"]).with_suffix(".manifest.json").read_text())
    printed = {f["prompt_id"].split(".")[1] for pg in man["pages"] for f in pg["fields"] if f["prompt_id"].startswith("todo.td-")}
    assert printed == {i.id for i in load(tcfg).items if i.status == "open"}  # nothing hidden
    spec = json.loads(open_db(tcfg).execute("SELECT content_json FROM artifact WHERE id=?", (a["artifact_id"],)).fetchone()[0])
    assert not any(b["module"] == "todo.more" for b in spec["blocks"])
    if layout != "full":
        idx = next(b for b in spec["blocks"] if b["module"] == "todo.index")
        assert idx["items"] and all(it["meta"].startswith("p") and "?" not in it["meta"] for it in idx["items"])
    import pypdfium2 as pdfium

    assert len(list(pdfium.PdfDocument(a["pdf"]).get_toc())) > 0  # bookmarks for the tablet's table of contents
