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
    elif a.cmd == "dashboard":
        from .dashboard.app import serve

        serve(cfg, a.profile, a.port)


if __name__ == "__main__":
    sys.exit(main())
