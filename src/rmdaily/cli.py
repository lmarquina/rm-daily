"""rm-daily command line."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

from .config import ARTIFACT_TYPES, load_config


def _cfg(a):
    return load_config(Path(a.config) if a.config else None, a.profile)


def _date(s, cfg):
    return date.fromisoformat(s) if s else datetime.now(cfg.tz()).date()


def _asof(s, cfg):
    if not s:
        return None
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=cfg.tz())


def _todo_cmd(a, cfg):
    from datetime import timedelta

    from . import todo

    path = todo.path_for(cfg.project_root)
    today = _date(getattr(a, "date", None), cfg)

    def day(s):
        return {"today": today, "tomorrow": today + timedelta(days=1)}.get(s) or date.fromisoformat(s)

    if not path.exists():
        sys.exit(f"no to-do file at {path} (create it, or copy tests/fixtures/todo.sample.json to start)")
    t = todo.load(path)
    if a.todo_cmd == "list":
        items = t.today_list(today, cfg.todo.max_today) if a.today else [i for i in t.items if i.status == "open"]
        if not a.today:
            t.infer(today)
            order = t.category_order()
            items.sort(key=lambda i: (order.get(i.category, 99), (i.who or "").lower(), i.id))
        for i in items:
            why = "★" if i.starred else (i.inferred.reason if i.inferred and i.inferred.reason else "")
            extra = [why, f"planned {i.planned_for}" if i.planned_for and not a.today else "", "needs review" if i.needs_review else ""]
            print(f"{i.id}  [{t.label(i)}]  {i.text}" + "".join(f"  · {x}" for x in extra if x))
        print(f"-- {len(items)} item(s), rev {t.rev}")
        return
    if a.todo_cmd == "conflicts":
        from .compose import conflict_text

        cs = t.open_conflicts() if not a.all else t.conflicts
        for c in cs:
            print(f"{c.id}  [{c.status}{' → ' + c.resolution if c.resolution else ''}]  {conflict_text(t, c)}")
        print(f"-- {len(cs)} conflict(s), rev {t.rev}")
        return
    if a.todo_cmd == "categories":
        for ar in t.areas:
            for c in ar.categories:
                print(f"{c.id:26} {ar.label} · {c.label}  (who: {c.who})")
        return
    read_rev = t.rev
    if a.todo_cmd == "add":
        it = t.add(a.text, a.category, who=a.who, via="cli", origin="chat", planned_for=day(a.day) if a.day else None,
                   due=date.fromisoformat(a.due) if a.due else None, today=today)
        if a.star:
            t.set_priority(it.id, True, via="cli")
    elif a.todo_cmd == "move":
        it = t.move(a.id, day(a.day), via="cli")
    elif a.todo_cmd == "resolve":
        c = t.resolve_conflict(a.id, a.keep, via="cli", today=today)
        todo.save(path, t, read_rev=read_rev)
        print(f"{c.id} resolved: kept {c.resolution} (rev {t.rev})")
        return
    elif a.todo_cmd == "prio":
        it = t.set_priority(a.id, not a.off, via="cli")
    elif a.todo_cmd == "edit":
        it = t.edit(a.id, via="cli", text=a.text, category=a.category, who=a.who, clear_who=a.no_who,
                    due=date.fromisoformat(a.due) if a.due else None, clear_due=a.no_due)
    else:
        it = getattr(t, a.todo_cmd)(a.id, via="cli", **({"today": today} if a.todo_cmd in ("done", "drop") else {}))
    todo.save(path, t, read_rev=read_rev)
    print(f"{it.id} [{t.label(it)}] {it.status}{' ★' if it.starred else ''} due={it.due} planned={it.planned_for} (rev {t.rev})")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rm-daily")
    ap.add_argument("--profile", default="prod", help="prod | test (test isolates DB, files and tablet folder)")
    ap.add_argument("--config")
    sp = ap.add_subparsers(dest="cmd", required=True)

    g = sp.add_parser("generate", help="fetch context, compose, render and (optionally) publish")
    g.add_argument("types", nargs="*", default=["briefing", "morning"], choices=list(ARTIFACT_TYPES))
    g.add_argument("--date")
    g.add_argument("--as-of", help="explicit as-of time (ISO); used for simulated next-day runs")
    g.add_argument("--no-publish", action="store_true")
    g.add_argument("--regenerate", action="store_true", help="create a new revision (never overwrites the old one)")
    g.add_argument("--direction", choices=["ledger", "margin"])

    i = sp.add_parser("ingest", help="poll the tablet for ink on published documents and extract it")
    i.add_argument("--force", action="store_true", help="ignore the stability window")
    i.add_argument("--artifact")

    sp.add_parser("tick", help="scheduler entry: run whatever is due (generation, ingestion)")
    sp.add_parser("status", help="health: auth, pairing, last runs, next jobs")
    sp.add_parser("export", help="rewrite project memory files")
    sp.add_parser("selftest", help="check claude auth, a tiny headless call, and Keychain access from this environment")

    rm = sp.add_parser("rm", help="reMarkable account")
    rm.add_argument("action", choices=["import-token", "ls", "status"])
    rm.add_argument("path", nargs="?")

    s = sp.add_parser("schedule", help="launchd scheduler")
    s.add_argument("action", choices=["install", "uninstall", "status", "pause", "resume"])

    t = sp.add_parser("todo", help="the to-do list (<project_root>/todo/todo.json)")
    tsp = t.add_subparsers(dest="todo_cmd", required=True)
    tl = tsp.add_parser("list", help="open items (all, or today's list)")
    tl.add_argument("--today", action="store_true")
    tl.add_argument("--date", help="YYYY-MM-DD (default: today)")
    tsp.add_parser("categories", help="list category ids and whether they need a 'who'")
    tc = tsp.add_parser("conflicts", help="paper vs chat/voice disagreements waiting for your call")
    tc.add_argument("--all", action="store_true", help="include resolved ones")
    tr = tsp.add_parser("resolve", help="settle a conflict: keep what paper says, or keep the current value")
    tr.add_argument("id")
    tr.add_argument("--keep", required=True, choices=["paper", "current"])
    ta = tsp.add_parser("add", help="add an item")
    ta.add_argument("text")
    ta.add_argument("--category", required=True, help="category id, e.g. work.client or personal.home (see: todo categories)")
    ta.add_argument("--who", help="client / prospect / person (required for work.client)")
    ta.add_argument("--day", help="plan for YYYY-MM-DD, or 'today'")
    ta.add_argument("--due", help="YYYY-MM-DD")
    ta.add_argument("--star", action="store_true", help="mark as your priority (★)")
    tp = tsp.add_parser("prio", help="mark an item as your priority (★), or --off to clear it")
    tp.add_argument("id")
    tp.add_argument("--off", action="store_true")
    te = tsp.add_parser("edit", help="change text, category, who or due date")
    te.add_argument("id")
    te.add_argument("--text")
    te.add_argument("--category")
    te.add_argument("--who")
    te.add_argument("--no-who", action="store_true")
    te.add_argument("--due", help="YYYY-MM-DD")
    te.add_argument("--no-due", action="store_true")
    for name, hlp in (("done", "mark done"), ("drop", "drop (won't do)"), ("reopen", "reopen")):
        x = tsp.add_parser(name, help=hlp)
        x.add_argument("id")
    tm = tsp.add_parser("move", help="plan an item for a day")
    tm.add_argument("id")
    tm.add_argument("day", help="YYYY-MM-DD, 'today' or 'tomorrow'")
    d = sp.add_parser("dashboard", help="local admin dashboard")
    d.add_argument("--port", type=int, default=8765)

    a = ap.parse_args(argv)
    cfg = _cfg(a)

    if a.cmd == "generate":
        from .pipeline import generate

        r = generate(cfg, a.profile, a.types or ["briefing", "morning"], _date(a.date, cfg), _asof(a.as_of, cfg),
                     publish=not a.no_publish, regenerate=a.regenerate, direction=a.direction)
        print(json.dumps(r, indent=1, default=str))
    elif a.cmd == "ingest":
        from .ingest import ingest

        print(json.dumps(ingest(cfg, a.profile, force=a.force, only_artifact=a.artifact), indent=1, default=str))
    elif a.cmd == "tick":
        from .scheduler import tick

        print(json.dumps(tick(cfg, a.profile), indent=1, default=str))
    elif a.cmd == "status":
        from .scheduler import health

        print(json.dumps(health(cfg, a.profile), indent=1, default=str))
    elif a.cmd == "export":
        from . import export
        from .pipeline import open_db

        print(export.export_all(open_db(cfg), cfg))
    elif a.cmd == "selftest":
        import os

        from . import llm, remarkable

        out = {"env_path": os.environ.get("PATH"), "auth": llm.auth_status(cfg.model.claude_bin)}
        try:
            r = llm.run_claude("Return ok=true.", {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}},
                               model="haiku", claude_bin=cfg.model.claude_bin, workdir=cfg.state_dir / "llm-work", max_turns=2, timeout=180)
            out["claude_p"] = {"ok": r.data.get("ok"), "seconds": r.duration_s, "credential_expires_at": r.credential_expires_at}
        except Exception as e:  # noqa: BLE001
            out["claude_p"] = {"error": str(e)[:300]}
        try:
            out["keychain_readable"] = True
            out["rm_token_present"] = remarkable.token_in_keychain()
        except Exception as e:  # noqa: BLE001
            out["keychain_readable"] = f"error: {e}"
        print(json.dumps(out, indent=1, default=str))
    elif a.cmd == "rm":
        from . import remarkable

        if a.action == "import-token":
            p = Path(a.path or (Path.home() / "Library/Application Support/rm-daily/rmapi.conf"))
            remarkable.import_token_file(p)
            print("token moved to Keychain; file deleted")
        elif a.action == "ls":
            for e in remarkable.ls(a.path or "/"):
                print(f"{e.type[:4]}  {e.id}  {e.modified}  {e.name}")
        else:
            print(json.dumps(remarkable.status(), indent=1))
    elif a.cmd == "schedule":
        from . import scheduler

        print(json.dumps(getattr(scheduler, f"cmd_{a.action}")(cfg, a.profile), indent=1, default=str))
    elif a.cmd == "todo":
        _todo_cmd(a, cfg)
    elif a.cmd == "dashboard":
        from .dashboard.app import serve

        serve(cfg, a.profile, a.port)


if __name__ == "__main__":
    sys.exit(main())
