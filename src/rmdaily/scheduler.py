"""launchd scheduler (one LaunchAgent per profile) + tick logic + health.

The agent wakes every N minutes (and once on load/wake). `tick` decides what is due:
  - generation of briefing+morning from (ready_at - lead) until the catch-up cutoff (12:00 local);
  - evening from (ready_at - lead) until 23:59 local;
  - ingestion polling when any recent document is published.
"Today" and ready times use the host's current timezone when follow_host_timezone is true (travel).
Missed runs while the Mac is asleep run on wake (if still before cutoff); while it is off, they do not run.
"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import traceback
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, llm, remarkable
from .config import REPO_ROOT, WorkspaceConfig, default_config_path, load_config, save_config

CUTOFF = {"briefing": time(12, 0), "morning": time(12, 0), "evening": time(23, 59), "todo": time(12, 0)}


def _active(cfg: WorkspaceConfig, t: str, a) -> bool:
    return a.enabled and (t != "todo" or cfg.todo.enabled)


def label(profile: str) -> str:
    return f"local.rm-daily.{profile}"


def plist_path(profile: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label(profile)}.plist"


def host_tz() -> str:
    try:
        return os.readlink("/etc/localtime").split("zoneinfo/")[-1]
    except OSError:
        return "America/Denver"


def effective_tz(cfg: WorkspaceConfig) -> ZoneInfo:
    return ZoneInfo(host_tz() if cfg.follow_host_timezone else cfg.timezone)


def due(cfg: WorkspaceConfig, con, now: datetime) -> list[str]:
    today = now.date()
    out = []
    for t, a in cfg.artifacts.items():
        if not _active(cfg, t, a):
            continue
        start = datetime.combine(today, a.ready_at, now.tzinfo) - timedelta(minutes=cfg.schedule.lead_minutes)
        end = datetime.combine(today, CUTOFF[t], now.tzinfo)
        if start <= now <= end:
            row = con.execute("SELECT state FROM artifact WHERE workspace_id=? AND type=? AND local_date=? ORDER BY revision DESC LIMIT 1",
                              (cfg.workspace_id, t, today.isoformat())).fetchone()
            if not row or row["state"] == "rendered":  # rendered = publish pending → retry publish only
                out.append(t)
    return out


def requests_dir(cfg: WorkspaceConfig) -> Path:
    """Drop a file here (e.g. from a Claude skill) to get a fresh to-do sheet now. launchd starts `tick` as soon as the
    folder is non-empty (QueueDirectories), so this must end empty: handled requests move to requests-done/."""
    return cfg.project_root / "todo" / "requests"


def process_requests(cfg: WorkspaceConfig, profile: str, now: datetime, rep: dict) -> None:
    from . import db
    from .ingest import ingest
    from .pipeline import generate

    qdir = requests_dir(cfg)
    reqs = sorted(p for p in qdir.glob("*") if p.is_file() and not p.name.startswith(".")) if qdir.exists() else []
    if not reqs:
        return
    done_dir = qdir.parent / "requests-done"
    done_dir.mkdir(parents=True, exist_ok=True)
    result: dict = {"requests": [p.name for p in reqs], "at": now.isoformat(timespec="seconds")}
    if cfg.schedule.paused or not cfg.todo.enabled:
        result["status"] = "ignored: pilot paused" if cfg.schedule.paused else "ignored: to-do sheet disabled"
    else:
        try:
            try:
                # explicit request: read synced ink now (skip the stability wait), merging it with chat edits
                ing = ingest(cfg, profile, force=True)
                result["ingest"] = {"changed_docs": len(ing.get("changed_docs", [])), "todo": ing.get("todo", []), "errors": ing.get("errors", [])}
            except db.LockBusy:
                pass
            r = generate(cfg, profile, ["todo"], now.date(), now, regenerate=True, trigger="request")
            a = r["artifacts"][0]
            result.update({"status": a.get("state"), "revision": a.get("revision"), "rm_path": a.get("rm_path"), "run_id": r["run_id"]})
            from . import todo as todo_mod
            from .compose import conflict_text

            tf = todo_mod.load(todo_mod.path_for(cfg.project_root))
            result["conflicts"] = [{"id": c.id, "text": conflict_text(tf, c)} for c in tf.open_conflicts()]
        except db.LockBusy as e:
            rep["requests"] = {"status": f"waiting: {e}"}  # leave the files; launchd re-runs shortly
            return
        except Exception as e:  # noqa: BLE001  never loop forever on a bad request
            result["status"] = f"failed: {type(e).__name__}: {e}"[:300]
    stamp = now.strftime("%Y%m%dT%H%M%S")
    for p in reqs:
        p.replace(done_dir / f"{stamp}-{p.name}")
    (done_dir / f"{stamp}-result.json").write_text(json.dumps(result, indent=1, default=str) + "\n")
    rep["requests"] = result


def tick(cfg: WorkspaceConfig, profile: str, now: datetime | None = None) -> dict:
    from .ingest import ingest
    from .pipeline import generate, open_db

    tz = effective_tz(cfg)
    now = now or datetime.now(tz)
    con = open_db(cfg)
    rep = {"at": now.isoformat(timespec="seconds"), "tz": str(tz), "profile": profile, "paused": cfg.schedule.paused}
    process_requests(cfg, profile, now, rep)  # on-demand to-do reprint (empties the watched folder even when paused)
    if cfg.schedule.paused:
        rep["action"] = "paused"
        return rep
    try:
        todo = due(cfg, con, now)
        if todo:
            # morning set together (shared context fetch); evening separately
            groups = [[t for t in todo if t != "evening"], [t for t in todo if t == "evening"]]
            rep["generated"] = []
            for g in groups:
                if g:
                    r = generate(cfg, profile, g, now.date(), now, trigger="launchd")
                    rep["generated"].append({"types": g, "run_id": r["run_id"], "artifacts": [(a["type"], a.get("state")) for a in r["artifacts"]],
                                             "sources": r["sources"]})
        recent = con.execute("SELECT COUNT(*) FROM artifact WHERE workspace_id=? AND state='published' AND local_date>=?",
                             (cfg.workspace_id, (now.date() - timedelta(days=7)).isoformat())).fetchone()[0]
        if recent:
            last = con.execute("SELECT MAX(started_at) FROM run WHERE workspace_id=? AND kind='ingest' AND status IN ('ok','partial')",
                               (cfg.workspace_id,)).fetchone()[0]
            if not last or datetime.fromisoformat(last) < datetime.now(ZoneInfo("UTC")) - timedelta(minutes=cfg.schedule.ingest_poll_minutes - 1):
                r = ingest(cfg, profile)
                rep["ingest"] = {k: r[k] for k in ("checked", "new_revisions", "errors")} | {"extracted": len(r["extracted"]), "waiting": len(r["waiting"])}
    except db.LockBusy as e:
        rep["action"] = f"skipped: {e}"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"
        rep["trace"] = traceback.format_exc()[-1200:]
    return rep


def next_runs(cfg: WorkspaceConfig, now: datetime | None = None) -> list[dict]:
    tz = effective_tz(cfg)
    now = now or datetime.now(tz)
    out = []
    for t, a in cfg.artifacts.items():
        if not _active(cfg, t, a):
            continue
        for k in range(0, 3):
            dd = now.date() + timedelta(days=k)
            s = datetime.combine(dd, a.ready_at, tz) - timedelta(minutes=cfg.schedule.lead_minutes)
            if s > now:
                out.append({"type": t, "generation_starts": s.isoformat(timespec="minutes"), "ready_target": datetime.combine(dd, a.ready_at, tz).isoformat(timespec="minutes"),
                            "where": f"this Mac via launchd ({label('prod')}) — only if awake; catch-up on wake until {CUTOFF[t]:%H:%M}"})
                break
    return sorted(out, key=lambda x: x["generation_starts"])


def health(cfg: WorkspaceConfig, profile: str) -> dict:
    from .pipeline import open_db

    con = open_db(cfg)
    a = llm.auth_status(cfg.model.claude_bin)
    warn = []
    if a.get("loginExpiresAt"):
        left = datetime.fromisoformat(a["loginExpiresAt"].replace("Z", "+00:00")) - datetime.now(ZoneInfo("UTC"))
        a["days_left"] = round(left.total_seconds() / 86400, 1)
        if left < timedelta(days=4):
            warn.append(f"Claude login expires in {a['days_left']} days — run `claude` then /login")
    rm_ok = remarkable.token_in_keychain()
    if not rm_ok:
        warn.append("reMarkable not paired")
    if cfg.schedule.paused:
        warn.append("pilot is paused")
    runs = [dict(r) for r in con.execute("SELECT id, kind, status, trigger, started_at, finished_at, substr(error,1,200) AS error FROM run WHERE workspace_id=? ORDER BY started_at DESC LIMIT 10", (cfg.workspace_id,))]
    last_ok = {k: (con.execute("SELECT MAX(finished_at) FROM run WHERE workspace_id=? AND kind=? AND status='ok'", (cfg.workspace_id, k)).fetchone()[0]) for k in ("generate", "ingest")}
    review = con.execute("SELECT COUNT(*) FROM observation o JOIN artifact a ON a.id=o.artifact_id WHERE a.workspace_id=? AND o.needs_review=1 AND o.superseded_by IS NULL", (cfg.workspace_id,)).fetchone()[0]
    return {"profile": profile, "workspace": cfg.workspace_id, "claude_auth": a, "remarkable_paired": rm_ok, "launchd": cmd_status(cfg, profile),
            "host_timezone": host_tz(), "next_runs": next_runs(cfg), "last_ok": last_ok, "needs_review": review, "warnings": warn, "recent_runs": runs}


# ---------------- launchd management ----------------

def _plist(cfg: WorkspaceConfig, profile: str) -> dict:
    logs = cfg.state_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    exe = REPO_ROOT / ".venv" / "bin" / "rm-daily"
    return {"Label": label(profile), "ProgramArguments": [str(exe), "--profile", profile, "--config", str(default_config_path(profile)), "tick"],
            "StartInterval": max(120, cfg.schedule.ingest_poll_minutes * 60), "RunAtLoad": True, "ProcessType": "Background",
            "LowPriorityIO": True, "WorkingDirectory": str(REPO_ROOT),
            "EnvironmentVariables": {"PATH": f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "HOME": str(Path.home())},
            "StandardOutPath": str(logs / "tick.out.log"), "StandardErrorPath": str(logs / "tick.err.log"),
            # run immediately when a reprint request lands (the job empties this folder each time)
            **({"QueueDirectories": [str(requests_dir(cfg))]} if cfg.todo.enabled else {})}


def cmd_install(cfg, profile):
    if cfg.todo.enabled:
        requests_dir(cfg).mkdir(parents=True, exist_ok=True)  # launchd needs the watched folder to exist
    others = [p.name for p in plist_path(profile).parent.glob("local.rm-daily.*.plist") if p != plist_path(profile)]
    p = plist_path(profile)
    uid = os.getuid()
    if p.exists():
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label(profile)}"], capture_output=True)
    p.write_bytes(plistlib.dumps(_plist(cfg, profile)))
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(p)], capture_output=True, text=True)
    return {"installed": str(p), "bootstrap_rc": r.returncode, "stderr": r.stderr.strip(), "other_rm_daily_agents": others}


def cmd_uninstall(cfg, profile):
    p = plist_path(profile)
    r = subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label(profile)}"], capture_output=True, text=True)
    existed = p.exists()
    if existed:
        p.unlink()
    return {"removed": existed, "bootout_rc": r.returncode}


def cmd_status(cfg, profile):
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label(profile)}"], capture_output=True, text=True)
    info = {"loaded": r.returncode == 0, "plist": str(plist_path(profile)), "plist_exists": plist_path(profile).exists()}
    for line in r.stdout.splitlines():
        line = line.strip()
        for k in ("state =", "runs =", "last exit code =", "run interval ="):
            if line.startswith(k):
                info[k.rstrip(" =")] = line.split("=", 1)[1].strip()
    return info


def _set_paused(profile, val):
    path = default_config_path(profile)
    cfg = load_config(path)
    cfg.schedule.paused = val
    save_config(cfg, path)
    return {"paused": val, "config": str(path)}


def cmd_pause(cfg, profile):
    return _set_paused(profile, True)


def cmd_resume(cfg, profile):
    return _set_paused(profile, False)
