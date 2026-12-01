"""To-do core: file concurrency, idempotent replay, carry-over and today's list. All items are invented."""
from __future__ import annotations

import json
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from rmdaily import todo

SAMPLE = Path(__file__).parent / "fixtures" / "todo.sample.json"
MON = date(2026, 11, 30)


@pytest.fixture
def path(tmp_path) -> Path:
    p = tmp_path / "todo" / "todo.json"
    p.parent.mkdir()
    shutil.copy(SAMPLE, p)
    return p


def test_save_refuses_when_rev_changed_on_disk(path):
    a = todo.load(path)
    b = todo.load(path)
    a.add("Book the dentist", "personal.other", via="test", today=MON)
    todo.save(path, a)  # rev 1 -> 2
    b.done("td-001", via="test", today=MON)
    with pytest.raises(todo.RevConflict):
        todo.save(path, b)  # b still thinks rev 1
    fresh = todo.load(path)
    assert fresh.rev == 2 and fresh.item("td-001").status == "open"
    assert any(i.text == "Book the dentist" for i in fresh.items)


def test_save_round_trips_without_inventing_fields(path):
    raw = json.loads(path.read_text())
    t = todo.load(path)
    todo.save(path, t)
    out = json.loads(path.read_text())
    assert out["rev"] == raw["rev"] + 1
    for k in ("rev", "updated_at"):
        raw.pop(k), out.pop(k)
    assert out == raw  # unknown top-level keys kept, no null ref/detail added to history


def test_replaying_the_same_ref_changes_nothing(path):
    t = todo.load(path)
    ref = "pr_example:todo.new.work:0"
    a = t.add("Prepare the demo", "work.other", via="tablet", origin="tablet", ref=ref, planned_for=MON, needs_review=True, today=MON)
    t.done("td-001", via="tablet", ref="pr_example", today=MON)
    t.move("td-002", MON, via="tablet", ref="pr_example")
    snapshot = t.model_dump(mode="json")
    # same page revision ingested again
    b = t.add("Prepare the demo", "work.other", via="tablet", origin="tablet", ref=ref, planned_for=MON, needs_review=True, today=MON)
    t.done("td-001", via="tablet", ref="pr_example", today=MON)
    t.move("td-002", MON, via="tablet", ref="pr_example")
    assert b.id == a.id and t.model_dump(mode="json") == snapshot


def test_reopen_after_done_then_replay_of_done_does_not_close_again(path):
    t = todo.load(path)
    t.done("td-001", via="tablet", ref="pr_1", today=MON)
    t.reopen("td-001", via="tablet", ref="pr_2")
    t.done("td-001", via="tablet", ref="pr_1", today=MON)  # late replay of the older revision
    assert t.item("td-001").status == "open"


def test_carry_over_across_a_skipped_day(path):
    t = todo.load(path)
    t.move("td-001", MON, via="test")
    t.move("td-002", MON, via="test")
    t.done("td-002", via="test", today=MON)
    wed = MON + timedelta(days=2)  # Tuesday was skipped (Mac asleep all day)
    moved = t.carry_over(wed)
    assert [i.id for i in moved] == ["td-001"]
    it = t.item("td-001")
    assert it.planned_for == wed and it.carried == 1
    assert t.carry_over(wed) == [] and it.carried == 1  # second generation the same day is a no-op
    assert t.item("td-002").planned_for == MON  # done items stay where they were


def test_moving_later_counts_as_carried_moving_earlier_does_not(path):
    t = todo.load(path)
    t.move("td-001", MON, via="test")
    t.move("td-001", MON + timedelta(days=1), via="test")
    t.move("td-001", MON, via="test")
    assert t.item("td-001").carried == 1


def test_today_list_order_and_cap(path):
    t = todo.load(path)
    t.move("td-009", MON, via="test")  # personal, no due
    t.move("td-006", MON, via="test")  # personal, no due, but carried twice
    t.item("td-006").carried = 2
    t.move("td-002", MON, via="test")  # client alpha, no due
    # due today or earlier counts even when not planned: td-003 due 12-01 is not yet due on MON
    t.item("td-007").due = MON - timedelta(days=1)
    ids = [i.id for i in t.today_list(MON)]
    # must (overdue) → planned today (most carried first, then category) → should (due within 3 days: td-003 12-01, td-001 12-02)
    assert ids == ["td-007", "td-006", "td-002", "td-009", "td-003", "td-001"]
    assert "td-005" not in ids  # due 12-04: could
    assert [i.id for i in t.today_list(MON, max_today=2)] == ["td-007", "td-006"]
    assert "td-004" not in ids  # done
    t.set_priority("td-010", True, via="test")  # ★ beats everything and sticks
    assert t.today_list(MON)[0].id == "td-010"
    assert t.today_list(MON + timedelta(days=5))[0].id == "td-010"
    assert t.item("td-003").inferred.level == "must" and t.item("td-003").inferred.reason.startswith("overdue")


def test_add_rejects_unknown_category_and_empty_text(path):
    t = todo.load(path)
    with pytest.raises(ValueError):
        t.add("x", "work.nope", via="test")
    with pytest.raises(ValueError):
        t.add("   ", "work.other", via="test")


def test_cli_add_done_move_list(path, tmp_path, cfg, capsys):
    from rmdaily import cli

    cfg_path = tmp_path / "ws.yaml"
    import yaml

    data = cfg.model_dump(mode="json")
    data["project_root"] = str(path.parent.parent)
    cfg_path.write_text(yaml.safe_dump(data))
    base = ["--profile", "test", "--config", str(cfg_path), "todo"]
    cli.main(base + ["add", "Water the plants", "--category", "personal.home", "--day", "2026-11-30"])
    cli.main(base + ["move", "td-001", "2026-11-30"])
    cli.main(base + ["done", "td-001"])
    cli.main(base + ["list", "--today", "--date", "2026-11-30"])
    out = capsys.readouterr().out
    assert "td-011" in out and "Water the plants" in out
    t = todo.load(path)
    assert t.rev == 4 and t.item("td-001").status == "done"
    assert [e.via for e in t.item("td-011").history] == ["cli"]



def test_v1_file_upgrades_to_category_and_who():
    v1 = json.loads((Path(__file__).parent / "fixtures" / "todo.sample.v1.json").read_text())
    t = todo.TodoFile.model_validate(todo.upgrade(v1))
    assert t.schema_version == 2
    assert (t.item("td-001").category, t.item("td-001").who) == ("work.client", "Client Alpha")
    assert (t.item("td-009").category, t.item("td-009").who) == ("personal.health", None)  # gym → health
    assert t.label(t.item("td-003")) == "Work · Client · Client Beta"
    assert [e.event for e in t.item("td-004").history] == ["seeded", "done"]  # history kept


def test_who_rules_per_category(path):
    t = todo.load(path)
    with pytest.raises(ValueError):
        t.add("Send the SOW", "work.client", via="test")  # a client item must name the client
    a = t.add("Send the SOW", "work.client", who="Client Gamma", via="test", today=MON)
    b = t.add("Renew the passport", "personal.home", who="ignored", via="test", today=MON)
    c = t.add("Call about the demo", "work.pipeline", via="test", today=MON)  # who optional
    assert (a.who, b.who, c.who) == ("Client Gamma", None, None)


def test_edit_history_records_old_and_new_values(path):
    t = todo.load(path)
    t.edit("td-004", via="chat", category="work.pipeline", who="Prospect X", due=MON)
    detail = t.item("td-004").history[-1].detail
    assert detail == "category: work.other → work.pipeline; who: none → Prospect X; due: none → 2026-11-30"
    with pytest.raises(ValueError):
        t.edit("td-004", via="chat", category="work.client", clear_who=True)


def test_priority_flag_is_sticky_and_separate_from_inference(path):
    t = todo.load(path)
    t.set_priority("td-008", True, via="tablet", ref="pr_1")
    t.infer(MON)
    it = t.item("td-008")
    assert it.starred and it.inferred.level == "could"  # the app's estimate never overwrites Luis's flag
    t.set_priority("td-008", True, via="tablet", ref="pr_1")  # replay
    assert [e.event for e in it.history].count("prioritized") == 1
    t.set_priority("td-008", False, via="tablet", ref="pr_2")
    assert not it.starred and it.priority is None
