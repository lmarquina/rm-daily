"""Pluggable source adapters. Each returns a SourceResult with an explicit status:
ok (records found) · empty (checked, nothing in window) · unavailable (route not usable) · error · skipped.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ..config import SourceBinding, WorkspaceConfig
from .. import llm


@dataclass
class Window:
    start: datetime
    end: datetime
    as_of: datetime

    def j(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "as_of": self.as_of.isoformat()}


@dataclass
class SourceResult:
    source_id: str
    provider: str
    status: str
    window: Window
    detail: str = ""
    coverage: dict = field(default_factory=dict)
    records: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def _rec(item_id, kind, title="", excerpt="", **kw) -> dict:
    d = {"item_id": str(item_id), "kind": kind, "title": title, "excerpt": excerpt, **kw}
    d["content_hash"] = hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()
    return d


# ---------------- Claude Code local sessions (read-only) ----------------

def _scan_transcript(f: Path, t0: datetime, t1: datetime, sessions: dict, extra: dict | None = None) -> None:
    """Read one Claude Code-format transcript (read-only) and accumulate user prompts inside [t0, t1)."""
    with f.open(errors="replace") as fh:
        for line in fh:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = ev.get("timestamp")
            if not ts:
                continue
            try:
                t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except ValueError:
                continue
            if not (t0 <= t < t1) or ev.get("isSidechain") or ev.get("isMeta"):
                continue
            sid = ev.get("sessionId") or f.stem
            s = sessions.setdefault(sid, {"cwd": ev.get("cwd", ""), "first": t, "last": t, "prompts": [],
                                          "assistant_tail": "", "file": str(f), "project_dir": f.parent.name, **(extra or {})})
            s["first"], s["last"] = min(s["first"], t), max(s["last"], t)
            msg = ev.get("message") or {}
            if ev.get("type") == "user" and isinstance(msg.get("content"), str):
                txt = msg["content"].strip()
                if txt and not txt.startswith("<") and len(s["prompts"]) < 14:
                    s["prompts"].append(txt[:320])
            elif ev.get("type") == "assistant" and isinstance(msg.get("content"), list):
                for c in msg["content"]:
                    if isinstance(c, dict) and c.get("type") == "text" and c.get("text", "").strip():
                        s["assistant_tail"] = c["text"].strip()[:500]


def _recent(f: Path, t0: datetime) -> bool:
    try:
        return datetime.fromtimestamp(f.stat().st_mtime, t0.tzinfo) >= t0
    except OSError:
        return False


def claude_code_sessions(b: SourceBinding, cfg: WorkspaceConfig, win: Window) -> SourceResult:
    root = Path(os.path.expanduser(b.params.get("root", "~/.claude/projects")))
    excl = set(b.params.get("exclude_projects", []))
    res = SourceResult(b.id, b.provider, "empty", win)
    if not root.is_dir():
        res.status, res.detail = "unavailable", f"{root} not found"
        return res
    files_read, projects = 0, set()
    sessions: dict[str, dict] = {}
    t0, t1 = win.start, min(win.end, win.as_of)
    for f in root.glob("*/*.jsonl"):
        if f.parent.name in excl or not _recent(f, t0):
            continue
        files_read += 1
        _scan_transcript(f, t0, t1, sessions)
        projects.add(f.parent.name)
    for sid, s in sessions.items():
        if not s["prompts"]:
            continue
        res.records.append(_rec(sid, "llm_session", title=Path(s["cwd"]).name or s["project_dir"],
                                excerpt=" | ".join(s["prompts"])[:1800], occurred_at=s["first"].isoformat(),
                                ends_at=s["last"].isoformat(), source_uri=f"file://{s['file']}",
                                data={"tool": "Claude Code", "cwd": s["cwd"], "n_prompts": len(s["prompts"]), "assistant_tail": s["assistant_tail"]}))
    res.status = "ok" if res.records else "empty"
    res.coverage = {"provider": "Claude Code CLI (this Mac)", "root": str(root), "files_scanned": files_read,
                    "project_dirs": sorted(projects), "interval": win.j(),
                    "not_covered": ["claude.ai web/desktop chats", "Cowork cloud-only sessions", "other machines"]}
    return res


# ---------------- Claude Cowork local-mode sessions (EXPERIMENTAL: undocumented on-disk format) ----------------

def cowork_sessions(b: SourceBinding, cfg: WorkspaceConfig, win: Window) -> SourceResult:
    """Reads only: session title, timestamps, attached folder names, and the user prompts / last reply in
    the embedded transcript. Never reads or exports system prompts, account fields or tool settings."""
    root = Path(os.path.expanduser(b.params.get("root", "~/Library/Application Support/Claude/local-agent-mode-sessions")))
    res = SourceResult(b.id, b.provider, "empty", win)
    if not root.is_dir():
        res.status, res.detail = "unavailable", f"{root} not found (Cowork local mode not used on this Mac?)"
        return res
    t0, t1 = win.start, min(win.end, win.as_of)
    metas, scanned = 0, 0
    sessions: dict[str, dict] = {}
    for meta_f in root.glob("*/*/local_*.json"):
        try:
            m = json.loads(meta_f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        metas += 1
        last = m.get("lastActivityAt")
        if not last or datetime.fromtimestamp(last / 1000, t0.tzinfo) < t0:
            continue
        sdir = meta_f.with_suffix("")
        info = {"title": (m.get("title") or "")[:120], "folders": [Path(x).name for x in (m.get("userSelectedFolders") or [])],
                "cowork_session": m.get("sessionId") or sdir.name}
        for tf in sdir.glob(".claude/projects/*/*.jsonl"):  # top-level transcript only; subagents excluded
            scanned += 1
            per: dict[str, dict] = {}
            _scan_transcript(tf, t0, t1, per, info)
            for sid, s in per.items():
                sessions[info["cowork_session"] + ":" + sid] = s
    for key, s in sessions.items():
        if not s["prompts"]:
            continue
        res.records.append(_rec(key, "llm_session", title=s.get("title") or "Cowork session", excerpt=" | ".join(s["prompts"])[:1800],
                                occurred_at=s["first"].isoformat(), ends_at=s["last"].isoformat(),
                                source_uri=f"cowork-local:{s['cowork_session']}",
                                data={"tool": "Claude Cowork", "folders": s.get("folders", []), "n_prompts": len(s["prompts"]),
                                      "assistant_tail": s["assistant_tail"]}))
    res.status = "ok" if res.records else "empty"
    res.coverage = {"provider": "Claude Cowork local mode (this Mac) — experimental, undocumented format", "root": str(root),
                    "session_metadata_files": metas, "transcripts_scanned": scanned, "interval": win.j(),
                    "not_covered": ["Cowork sessions that ran only in the cloud", "claude.ai web/mobile chats", "other machines"]}
    return res


# ---------------- ChatGPT (user-provided data export) ----------------

def chatgpt_export(b: SourceBinding, cfg: WorkspaceConfig, win: Window) -> SourceResult:
    """ChatGPT has no history API for personal accounts and the Mac app stores conversations encrypted.
    Supported route: Settings → Data controls → Export data; drop the zip (or conversations.json) in the inbox folder."""
    import zipfile

    inbox = Path(os.path.expanduser(b.params.get("inbox", str(cfg.project_root / "inbox" / "chatgpt"))))
    inbox.mkdir(parents=True, exist_ok=True)
    res = SourceResult(b.id, b.provider, "unavailable", win)
    exports = sorted([p for p in inbox.iterdir() if p.suffix in (".zip", ".json")], key=lambda p: p.stat().st_mtime)
    if not exports:
        res.detail = f"no ChatGPT export in {inbox} — export from ChatGPT Settings → Data controls"
        return res
    latest = exports[-1]
    try:
        if latest.suffix == ".zip":
            with zipfile.ZipFile(latest) as z:
                name = next(n for n in z.namelist() if n.endswith("conversations.json"))
                convs = json.loads(z.read(name))
        else:
            convs = json.loads(latest.read_text())
    except (StopIteration, OSError, ValueError, zipfile.BadZipFile) as e:
        res.status, res.detail = "error", f"could not read {latest.name}: {e}"
        return res
    newest = max((c.get("update_time") or 0 for c in convs), default=0)
    newest_dt = datetime.fromtimestamp(newest, win.start.tzinfo) if newest else None
    t0, t1 = win.start.timestamp(), min(win.end, win.as_of).timestamp()
    for c in convs:
        prompts, first, last, tail = [], None, None, ""
        for node in (c.get("mapping") or {}).values():
            msg = (node or {}).get("message") or {}
            ts = msg.get("create_time")
            if not ts or not (t0 <= ts < t1):
                continue
            parts = ((msg.get("content") or {}).get("parts")) or []
            text = " ".join(p for p in parts if isinstance(p, str)).strip()
            role = (msg.get("author") or {}).get("role")
            if role == "user" and text:
                prompts.append((ts, text[:320]))
            elif role == "assistant" and text:
                tail = text[:500]
            first, last = min(first or ts, ts), max(last or ts, ts)
        if prompts:
            prompts.sort()
            res.records.append(_rec(c.get("id") or c.get("conversation_id"), "llm_session", title=(c.get("title") or "ChatGPT chat")[:120],
                                    excerpt=" | ".join(t for _, t in prompts[:14])[:1800],
                                    occurred_at=datetime.fromtimestamp(first, win.start.tzinfo).isoformat(),
                                    ends_at=datetime.fromtimestamp(last, win.start.tzinfo).isoformat(),
                                    source_uri=f"chatgpt-export:{latest.name}#{c.get('id')}",
                                    data={"tool": "ChatGPT", "n_prompts": len(prompts), "assistant_tail": tail}))
    covers_window = bool(newest_dt and newest_dt >= min(win.end, win.as_of) - timedelta(hours=6))
    res.coverage = {"provider": "ChatGPT data export (user-provided)", "file": latest.name, "conversations": len(convs),
                    "export_newest_activity": newest_dt.isoformat() if newest_dt else None, "interval": win.j()}
    if res.records:
        res.status = "ok"
        if not covers_window:
            res.detail = f"partial: export only runs to {newest_dt:%b %d %H:%M}"
    elif covers_window:
        res.status = "empty"
    else:
        res.status, res.detail = "unavailable", f"stale: newest export activity {newest_dt:%b %d} — export again to include this window" if newest_dt else "empty export"
    return res


# ---------------- claude.ai (user-provided data export) ----------------

def claude_export(b: SourceBinding, cfg: WorkspaceConfig, win: Window) -> SourceResult:
    """claude.ai Settings → Privacy → Export data; drop the zip (or conversations.json) in the inbox folder.
    Whether Cowork sessions are included in that export is not documented; coverage says what the file contained."""
    import zipfile

    inbox = Path(os.path.expanduser(b.params.get("inbox", str(cfg.project_root / "inbox" / "claude"))))
    inbox.mkdir(parents=True, exist_ok=True)
    res = SourceResult(b.id, b.provider, "unavailable", win)
    exports = sorted([p for p in inbox.iterdir() if p.suffix in (".zip", ".json")], key=lambda p: p.stat().st_mtime)
    if not exports:
        res.detail = f"no claude.ai export in {inbox} — claude.ai Settings → Privacy → Export data"
        return res
    latest = exports[-1]
    try:
        if latest.suffix == ".zip":
            with zipfile.ZipFile(latest) as z:
                convs = json.loads(z.read(next(n for n in z.namelist() if n.endswith("conversations.json"))))
        else:
            convs = json.loads(latest.read_text())
    except (StopIteration, OSError, ValueError, zipfile.BadZipFile) as e:
        res.status, res.detail = "error", f"could not read {latest.name}: {e}"
        return res

    def ts(x):
        try:
            return datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        except ValueError:
            return None

    newest = max((t for c in convs if (t := ts(c.get("updated_at")))), default=None)
    t0, t1 = win.start, min(win.end, win.as_of)
    for c in convs:
        prompts, tail, first, last = [], "", None, None
        for m in c.get("chat_messages") or []:
            t = ts(m.get("created_at"))
            if not t or not (t0 <= t < t1):
                continue
            text = (m.get("text") or "").strip()
            if m.get("sender") == "human" and text:
                prompts.append(text[:320])
            elif text:
                tail = text[:500]
            first, last = min(first or t, t), max(last or t, t)
        if prompts:
            res.records.append(_rec(c.get("uuid"), "llm_session", title=(c.get("name") or "Claude chat")[:120], excerpt=" | ".join(prompts[:14])[:1800],
                                    occurred_at=first.isoformat(), ends_at=last.isoformat(), source_uri=f"claude-export:{latest.name}#{c.get('uuid')}",
                                    data={"tool": "Claude (claude.ai)", "n_prompts": len(prompts), "assistant_tail": tail}))
    covers = bool(newest and newest >= t1 - timedelta(hours=6))
    res.coverage = {"provider": "claude.ai data export (user-provided)", "file": latest.name, "conversations": len(convs),
                    "export_newest_activity": newest.isoformat() if newest else None, "interval": win.j()}
    if res.records:
        res.status = "ok"
        if not covers:
            res.detail = f"partial: export only runs to {newest:%b %d %H:%M}"
    elif covers:
        res.status = "empty"
    else:
        res.detail = f"stale: newest export activity {newest:%b %d} — export again to include this window" if newest else "empty export"
    return res


# ---------------- connector discovery ----------------

def discover_connectors(cfg: WorkspaceConfig, cache: Path) -> dict:
    """One cheap headless call; returns {server_name: {status, tools[]}}. Cached for 6 hours."""
    if cache.exists() and (datetime.now().timestamp() - cache.stat().st_mtime) < 6 * 3600:
        return json.loads(cache.read_text())
    cmd = [os.path.expanduser(cfg.model.claude_bin), "-p", "Reply OK.", "--output-format", "stream-json", "--verbose",
           "--max-turns", "1", "--model", "haiku", "--tools", "", "--no-session-persistence", "--permission-prompts", "none"]
    wd = cfg.state_dir / "llm-work"
    wd.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(cmd, cwd=wd, capture_output=True, text=True, timeout=180, input="")
    out = {}
    for line in p.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            tools = ev.get("tools") or []
            for srv in ev.get("mcp_servers") or []:
                name = srv.get("name", "")
                key = "mcp__" + name.replace(".", "_").replace(" ", "_").replace(":", "_") + "__"
                out[name] = {"status": srv.get("status"), "tools": [t for t in tools if t.startswith(key)]}
            break
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, indent=1))
    return out


READ_VERBS = ("list", "get", "search", "find", "query", "read")


def _connector(cfg, cache, name_hint: str):
    conns = discover_connectors(cfg, cache)
    for name, d in conns.items():
        if name_hint.lower() in name.lower():
            return name, d
    return None, None


# ---------------- Gmail (claude.ai connector, read-only tools) ----------------

GMAIL_SCHEMA = {"type": "object", "required": ["threads", "checked"], "properties": {
    "checked": {"type": "boolean", "description": "true if the search tool was actually called successfully"},
    "query_used": {"type": "string"},
    "threads": {"type": "array", "items": {"type": "object", "required": ["thread_id", "subject", "from", "last_message_at", "summary", "action"],
        "properties": {"thread_id": {"type": "string"}, "subject": {"type": "string"}, "from": {"type": "string"},
                       "last_message_at": {"type": "string", "description": "ISO 8601 with offset"},
                       "summary": {"type": "string", "description": "one factual sentence"},
                       "action": {"type": "string", "enum": ["reply_needed", "decision_needed", "deadline", "fyi", "none"]},
                       "due": {"type": "string"}, "evidence_quote": {"type": "string", "description": "short verbatim excerpt"}}}}}}


def gmail(b: SourceBinding, cfg: WorkspaceConfig, win: Window) -> SourceResult:
    res = SourceResult(b.id, b.provider, "unavailable", win)
    name, d = _connector(cfg, cfg.state_dir / "connectors.json", "Gmail")
    if not d or d.get("status") != "connected" or not d.get("tools"):
        res.detail = f"Gmail connector status: {d.get('status') if d else 'not present'} — reconnect at claude.ai/customize/connectors"
        return res
    allowed = [t for t in llm.GMAIL_READ if t in d["tools"]]
    q = b.params.get("query", "in:inbox newer_than:2d")
    prompt = (f"Use the Gmail search tool with the query `{q}` (max {b.params.get('max_threads', 15)} threads). "
              f"Only consider messages between {win.start.isoformat()} and {win.as_of.isoformat()}. "
              "Read threads only as needed to judge whether Luis must reply, decide, or meet a deadline today. "
              "Report facts only from the emails; do not invent. Marketing, newsletters, receipts and notifications → action 'none' and omit them. "
              "You must not send, draft, label, or modify anything. If the tool fails, return checked=false and no threads.")
    try:
        r = llm.run_claude(prompt, GMAIL_SCHEMA, model="sonnet", claude_bin=cfg.model.claude_bin,
                           workdir=cfg.state_dir / "llm-work", tools=[], allowed=allowed, disallowed=llm.GMAIL_WRITE_DENY,
                           connectors=True, max_turns=14, timeout=cfg.model.timeout_seconds)
    except llm.LLMError as e:
        res.status, res.detail = "error", str(e)[:400]
        return res
    res.usage = {"model": r.model, "usage": r.usage, "cost_usd_estimate": r.cost_usd_estimate, "seconds": r.duration_s}
    if not r.data.get("checked"):
        res.status, res.detail = "error", "Gmail search tool not called successfully"
        return res
    for t in r.data.get("threads", []):
        if t.get("action") in ("none",):
            continue
        res.records.append(_rec(t["thread_id"], "email_thread", title=t["subject"], excerpt=t.get("summary", ""),
                                occurred_at=t.get("last_message_at"), source_uri=f"gmail:thread/{t['thread_id']}",
                                data={"from": t.get("from"), "action": t.get("action"), "due": t.get("due"), "quote": t.get("evidence_quote")}))
    res.status = "ok" if res.records else "empty"
    res.coverage = {"provider": "Gmail via claude.ai connector", "query": r.data.get("query_used") or q,
                    "interval": win.j(), "tools_allowed": allowed}
    return res


# ---------------- Google Calendar (claude.ai connector) ----------------

CAL_SCHEMA = {"type": "object", "required": ["checked", "events"], "properties": {
    "checked": {"type": "boolean"}, "calendars": {"type": "array", "items": {"type": "string"}},
    "events": {"type": "array", "items": {"type": "object", "required": ["event_id", "title", "start", "end"],
        "properties": {"event_id": {"type": "string"}, "title": {"type": "string"}, "start": {"type": "string"},
                       "end": {"type": "string"}, "all_day": {"type": "boolean"}, "location": {"type": "string"},
                       "timezone": {"type": "string"}, "attendee_count": {"type": "integer"},
                       "is_travel": {"type": "boolean", "description": "flight/train/drive/hotel per event text"},
                       "prep_note": {"type": "string", "description": "only if the event text states a prep need"},
                       "link": {"type": "string"}}}}}}


def google_calendar(b: SourceBinding, cfg: WorkspaceConfig, win: Window) -> SourceResult:
    res = SourceResult(b.id, b.provider, "unavailable", win)
    name, d = _connector(cfg, cfg.state_dir / "connectors.json", "Calendar")
    if not d or d.get("status") != "connected" or not d.get("tools"):
        res.detail = (f"Google Calendar connector status: {d.get('status') if d else 'not present'} "
                      "— reconnect at claude.ai/customize/connectors (headless runs cannot authorize it)")
        return res
    allowed = [t for t in d["tools"] if any(v in t.split("__")[-1].lower() for v in READ_VERBS)]
    prompt = (f"List all calendar events overlapping {win.start.isoformat()} → {win.end.isoformat()} on Luis's calendars. "
              f"Report times as ISO 8601 with offsets. Mark is_travel only if the event text indicates travel. "
              "Do not create, modify, or respond to events. Facts only from the calendar. If tools fail, checked=false.")
    try:
        r = llm.run_claude(prompt, CAL_SCHEMA, model="sonnet", claude_bin=cfg.model.claude_bin,
                           workdir=cfg.state_dir / "llm-work", tools=[], allowed=allowed, connectors=True,
                           max_turns=10, timeout=cfg.model.timeout_seconds)
    except llm.LLMError as e:
        res.status, res.detail = "error", str(e)[:400]
        return res
    res.usage = {"model": r.model, "usage": r.usage, "cost_usd_estimate": r.cost_usd_estimate, "seconds": r.duration_s}
    if not r.data.get("checked"):
        res.status, res.detail = "error", "calendar tool not called successfully"
        return res
    for e in r.data.get("events", []):
        res.records.append(_rec(e["event_id"], "calendar_event", title=e["title"], excerpt=e.get("prep_note", ""),
                                starts_at=e["start"], ends_at=e["end"], source_uri=e.get("link") or f"gcal:event/{e['event_id']}",
                                data={k: e.get(k) for k in ("all_day", "location", "timezone", "attendee_count", "is_travel")}))
    res.status = "ok" if res.records else "empty"
    res.coverage = {"provider": "Google Calendar via claude.ai connector", "calendars": r.data.get("calendars", []),
                    "interval": win.j(), "tools_allowed": allowed}
    return res


ADAPTERS = {"claude_code_sessions": claude_code_sessions, "cowork_sessions": cowork_sessions, "chatgpt_export": chatgpt_export, "claude_export": claude_export,
            "gmail": gmail, "google_calendar": google_calendar}
