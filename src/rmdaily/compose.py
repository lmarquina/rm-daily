"""Composer: context → plan (deterministic, explainable) → DocSpec (with LLM-written briefing text).

Rules from docs/research/content-practices.md §3. User-stated facts (handwriting) are quoted verbatim and
kept separate from model interpretation. Missing sources degrade the document; nothing is invented.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from . import llm, store
from .config import REPO_ROOT, WorkspaceConfig
from .models import Block, DocSpec, Evidence, Item

PROMPTS = yaml.safe_load((REPO_ROOT / "templates" / "prompts.yaml").read_text())
PASSAGES = json.loads((REPO_ROOT / "templates" / "passages.json").read_text())
GALLERY_FILE = REPO_ROOT / "assets" / "letterhead" / "gallery.json"
HIGH_STAKES = re.compile(r"workshop|pitch|present|interview|board|steering|keynote|deadline|review with|exec|offsite|demo", re.I)


@dataclass
class Context:
    cfg: WorkspaceConfig
    artifact_type: str
    local_date: date
    as_of: datetime
    fetches: dict = field(default_factory=dict)  # source_id -> SourceResult
    con: object = None

    def recs(self, sid):
        r = self.fetches.get(sid)
        return r.records if r and r.status == "ok" else []

    def status(self, sid):
        r = self.fetches.get(sid)
        return r.status if r else "skipped"


def _local(ts: str | None, tz):
    if not ts:
        return None
    try:
        if len(ts) == 10:
            return datetime.fromisoformat(ts).replace(tzinfo=tz)
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz)
    except ValueError:
        return None


def day_events(ctx: Context, d: date) -> list[dict]:
    tz = ctx.cfg.tz()
    out = []
    for r in ctx.recs("gcal"):
        s, e = _local(r.get("starts_at"), tz), _local(r.get("ends_at"), tz)
        if s and (s.date() == d or (e and s.date() < d < e.date()) or (e and s.date() < d and e.date() == d and e.time() > datetime.min.time())):
            out.append({**r, "_start": s, "_end": e})
    return sorted(out, key=lambda r: r["_start"])


def day_flags(ctx: Context) -> dict:
    d = ctx.local_date
    cal_ok = ctx.status("gcal") in ("ok", "empty")
    ev = day_events(ctx, d)
    timed = [e for e in ev if not (e.get("data") or {}).get("all_day")]
    f = {"calendar_known": cal_ok, "weekend": d.weekday() >= 5, "n_meetings": len(timed) if cal_ok else None,
         "travel": cal_ok and any((e.get("data") or {}).get("is_travel") for e in ev),
         "travel_tomorrow": cal_ok and any((e.get("data") or {}).get("is_travel") for e in day_events(ctx, d + timedelta(days=1))),
         "heavy": cal_ok and len(timed) >= 6, "quiet": cal_ok and len(timed) == 0,
         "high_stakes": cal_ok and any(HIGH_STAKES.search(e.get("title") or "") for e in timed)}
    return f


# ---------------- prior handwriting helpers ----------------

def _ans(ctx: Context, pid: str, d: date):
    return store.answer(ctx.con, ctx.cfg.workspace_id, pid, d.isoformat())


def _text(o) -> str:
    if not o or o["state"] not in ("answered", "checked"):
        return ""
    t = (o.get("transcription") or "").strip()
    return t


def _ev(o, note="") -> Evidence:
    return Evidence(kind="observation", ref=o["id"], note=note or o["prompt_id"])


WEEKDAY = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _rested(ctx: Context, pid: str) -> bool:
    hist = store.prompt_history(ctx.con, ctx.cfg.workspace_id, pid, ctx.local_date.isoformat(), 2)
    return len(hist) == 2 and all(h == "blank" for h in hist)


def _prompt_block(p: dict, module: str, priority: int, reason: str, ctx: Context, **kw) -> Block:
    title = p["text"]
    if ctx.local_date.weekday() >= 5 and p.get("weekend_text"):
        title = p["weekend_text"]
    b = Block(kind="prompt", module=module, prompt_id=p["id"], title=kw.pop("title", title), input_type=kw.pop("input_type", p["type"]),
              options=p.get("options", []), labels=p.get("labels", []), priority=priority, reason=reason, **kw)
    return b


def _pick_passage(ctx: Context, themes: list[str]) -> dict | None:
    used = store.passages_used(ctx.con, ctx.cfg.workspace_id, (ctx.local_date - timedelta(days=14)).isoformat())
    cands = [p for p in PASSAGES if p["id"] not in used]
    for th in themes:
        hit = [p for p in cands if any(th in t for t in p.get("themes", []))]
        if hit:
            return hit[ctx.local_date.toordinal() % len(hit)]
    return cands[ctx.local_date.toordinal() % len(cands)] if cands else None


def pick_letterhead(ctx: "Context", flags: dict) -> dict | None:
    """Rotate the CC0 gallery: theme by artifact type, no repeat within 21 days, deterministic per date."""
    if not ctx.cfg.layout.letterhead or not GALLERY_FILE.exists():
        return None
    gallery = json.loads(GALLERY_FILE.read_text())
    since = (ctx.local_date - timedelta(days=21)).isoformat()
    used = set()
    for r in ctx.con.execute("SELECT plan_json FROM artifact WHERE workspace_id=? AND local_date>=? AND plan_json IS NOT NULL", (ctx.cfg.workspace_id, since)):
        used.add(json.loads(r["plan_json"]).get("letterhead_id"))
    theme = ctx.artifact_type
    cands = [g for g in gallery if theme in g["themes"] and g["id"] not in used] or [g for g in gallery if theme in g["themes"]] or gallery
    if ctx.artifact_type != "briefing" and flags.get("travel"):
        cands = [g for g in cands if g["format"] == "band"] or cands  # bands keep travel-day workbooks to one page
    return cands[(ctx.local_date.toordinal() * 7 + len(ctx.artifact_type)) % len(cands)]


def _passage_block(p: dict) -> Block:
    text = p["text"]
    if len(text) > 330:  # contiguous sub-span from the start; ellipsis outside the quotation
        cut = text[:330]
        cut = cut[: max(cut.rfind(". "), cut.rfind("; ")) + 1] or cut
        text = cut.strip() + " …"
    attr = f"{p['author']}, {p['work'].split(' (')[0]} {p['locator']} · trans. {p['translator']} ({p['edition_year']})"
    return Block(kind="passage", module="passage", passage_id=p["id"], text=text, attribution=attr, priority=3,
                 reason="rotating public-domain passage matched to day themes; not repeated within 14 days")


# ---------------- planners ----------------

def plan_morning(ctx: Context, flags: dict) -> tuple[list[Block], dict]:
    d, prev = ctx.local_date, ctx.local_date - timedelta(days=1)
    P = {p["id"]: p for p in PROMPTS["morning"]["core"] + PROMPTS["morning"]["pool"]}
    blocks: list[Block] = []
    notes: dict = {"flags": flags}
    blocks.append(_prompt_block(P["morning.energy_rating"], "checkin", 1, "core: fastest check-in first", ctx))
    # intention, referencing last evening's own words
    ref, ref_label, refs, ev = "", "", [], []
    tf = _ans(ctx, "evening.tomorrow_first", prev)
    ol = _ans(ctx, "evening.open_loops", prev)
    if _text(tf):
        ref, ref_label, refs, ev = _text(tf), f"You wrote, {WEEKDAY[prev.weekday()]} evening — first thing tomorrow", [tf["id"]], [_ev(tf)]
    elif _text(ol):
        first = [ln for ln in _text(ol).splitlines() if ln.strip()][:1]
        if first:
            ref, ref_label, refs, ev = first[0].lstrip("0123456789.) ").strip(), f"From your {WEEKDAY[prev.weekday()]} evening open loops", [ol["id"]], [_ev(ol)]
    if not ref:
        # an intention written yesterday morning but never reviewed that evening stays open: show it, don't drop it
        pmi, pir = _ans(ctx, "morning.intention_primary", prev), _ans(ctx, "evening.intention_review", prev)
        if _text(pmi) and not (pir and pir["state"] == "answered"):
            ref = _text(pmi)[:140]
            ref_label = f"Your intention {WEEKDAY[prev.weekday()]} morning, not yet reviewed — carry it, close it, or let it go"
            refs, ev = [pmi["id"]], [_ev(pmi, "unreviewed intention from yesterday morning")]
    blocks.append(_prompt_block(P["morning.intention_primary"], "intention", 1,
                                "core: implementation intention" + ("; references prior handwriting" if ref else ""), ctx,
                                reference=ref, reference_label=ref_label, refs=refs, evidence=ev))
    blocks.append(_prompt_block(P["morning.ifthen_obstacle"], "obstacle", 1, "core: if-then plan (Gollwitzer & Sheeran 2006)", ctx))
    blocks.append(_prompt_block(P["morning.control_sort"], "control", 1, "core: dichotomy of control (Enchiridion 1)", ctx))
    # variable pool
    prev_energy = _ans(ctx, "morning.energy_rating", prev)
    low_prev = bool(prev_energy and prev_energy["state"] == "answered" and _rating(prev_energy) and _rating(prev_energy) <= 2)
    worry = _text(_ans(ctx, "morning.control_sort", prev)) or _text(_ans(ctx, "evening.unsaid", prev))
    missing_two = all(not store.effective_observations(ctx.con, ctx.cfg.workspace_id, None, (d - timedelta(days=k)).isoformat()) for k in (1, 2))
    order = []
    if flags.get("travel"):
        order += [("morning.sleep_rating", "travel day"), ("morning.travel_anchor", "travel day")]
    if low_prev:
        order.append(("morning.sleep_rating", f"yesterday's energy rating was {_rating(prev_energy)}"))
    if flags.get("high_stakes") and not flags["weekend"]:
        order += [("morning.difficult_moment", "high-stakes event on calendar"), ("morning.premortem", "high-stakes event on calendar")]
    if flags.get("heavy") and not flags.get("travel"):
        order.append(("morning.time_guard", f"{flags['n_meetings']} meetings"))
    if worry:
        order.append(("morning.let_go", "a worry was written yesterday"))
    if flags["weekend"]:
        order += [("morning.person_to_help", "weekend"), ("morning.body", "weekend")]
    if flags.get("quiet"):
        order += [("morning.free_note", "no meetings today"), ("morning.body", "quiet day")]
    order += [("morning.virtue_focus", "weekly rotation"), ("morning.person_to_help", "default rotation")]
    limit = 0 if missing_two and store.effective_observations(ctx.con, ctx.cfg.workspace_id) else (1 if (flags.get("heavy") or flags.get("travel")) else 2)
    picked, seen = [], set()
    for pid, why in order:
        if len(picked) >= limit or pid in seen:
            continue
        seen.add(pid)
        if _rested(ctx, pid):
            notes.setdefault("rested", []).append(pid)
            continue
        kw = {}
        if pid == "morning.let_go" and worry:
            kw = {"reference": worry.splitlines()[0][:140], "reference_label": "You wrote yesterday"}
        picked.append(_prompt_block(P[pid], "variable", 2, why, ctx, **kw))
    if missing_two:
        notes["missing_two_days"] = True
    # ratings first, open boxes last (rule 9)
    rank = {"rating5": 0, "check": 1, "choice": 1, "line": 2, "ifthen": 3, "lines3": 3, "split2": 4, "box_s": 5, "box_m": 6, "sketch": 7}
    blocks = sorted(blocks + picked, key=lambda b: (rank.get(b.input_type, 5), b.priority))
    themes = ["travel"] if flags.get("travel") else (["obstacle"] if flags.get("high_stakes") else ["morning", "control"])
    p = _pick_passage(ctx, themes)
    if p:
        blocks.append(_passage_block(p))
        notes["passage_id"] = p["id"]
    return blocks, notes


def _rating(o):
    try:
        v = json.loads(o["value_json"]) if o.get("value_json") else None
        return int(v) if v is not None else None
    except (ValueError, TypeError):
        return None


def plan_evening(ctx: Context, flags: dict) -> tuple[list[Block], dict]:
    d = ctx.local_date
    P = {p["id"]: p for p in PROMPTS["evening"]["core"] + PROMPTS["evening"]["pool"]}
    notes: dict = {"flags": flags}
    blocks: list[Block] = []
    intent = _ans(ctx, "morning.intention_primary", d)
    if _text(intent):
        blocks.append(_prompt_block(P["evening.intention_review"], "intention_review", 1, "core: compare against this morning's written intention", ctx,
                                    reference=_text(intent), reference_label="This morning you wrote", refs=[intent["id"]], evidence=[_ev(intent)]))
    else:
        why = "morning page not captured yet" if intent is None else f"morning intention state: {intent['state']}"
        blocks.append(_prompt_block(P["evening.intention_review"], "intention_review", 1, f"core; {why} — no intention inferred", ctx,
                                    title=P["evening.intention_review"]["missing_text"], input_type="line"))
    for pid in ("evening.went_well", "evening.do_differently", "evening.open_loops"):
        blocks.append(_prompt_block(P[pid], pid.split(".")[1], 1, "core", ctx))
    order = []
    ifthen = _ans(ctx, "morning.ifthen_obstacle", d)
    if _text(ifthen):
        order.append(("evening.ifthen_followup", "this morning's if-then plan was written", {"reference": _text(ifthen)[:160], "reference_label": "Your plan this morning", "refs": [ifthen["id"]], "evidence": [_ev(ifthen)]}))
    if flags.get("travel_tomorrow"):
        order.append(("evening.travel_reset", "travel on tomorrow's calendar", {}))
    if flags.get("high_stakes") or flags.get("travel"):
        order.append(("evening.impression_test", "high-stakes or travel day", {}))
    if flags.get("heavy"):
        order.append(("evening.time_audit", f"{flags['n_meetings']} meetings", {}))
    if flags["weekend"]:
        order.append(("evening.three_good_things", "weekend", {}))
    order += [("evening.mood_rating", "pairs with morning energy", {}), ("evening.gratitude_person", "rotation", {})]
    picked, limit = [], (1 if flags.get("heavy") or flags.get("travel") else 2)
    for pid, why, kw in order:
        if len(picked) >= limit:
            break
        if _rested(ctx, pid):
            notes.setdefault("rested", []).append(pid)
            continue
        picked.append(_prompt_block(P[pid], "variable", 2, why, ctx, **kw))
    rank = {"rating5": 0, "check": 1, "choice": 1, "line": 2, "ifthen": 3, "lines3": 3, "split2": 4, "box_s": 5, "box_m": 6, "sketch": 7}
    blocks = sorted(blocks + picked, key=lambda b: (0 if b.prompt_id == "evening.intention_review" else 1, rank.get(b.input_type, 5)))
    # facts about the completed day (latest calendar), not interpretation
    ev = day_events(ctx, d)
    if ev:
        items = [Item(text=e["title"], meta=e["_start"].strftime("%H:%M"), evidence=[Evidence(kind="source_record", ref=e.get("record_id", e["item_id"]))]) for e in ev[:8]]
        blocks.insert(1, Block(kind="schedule", module="today_shape", title="Today, per your calendar", items=items, priority=3,
                               reason="latest calendar for the completed day"))
    p = _pick_passage(ctx, ["evening", "review"] if not flags.get("travel") else ["travel"])
    if p:
        blocks.append(_passage_block(p))
        notes["passage_id"] = p["id"]
    blocks.append(_prompt_block(P["evening.sketch"], "sketch", 2, "room for a freeform sketch or thought", ctx, min_height=96))
    return blocks, notes


BRIEF_SCHEMA = {"type": "object", "required": ["at_a_glance", "llm_work", "open_decisions", "priorities"], "properties": {
    "at_a_glance": {"type": "object", "required": ["text", "evidence_ids"], "properties": {
        "text": {"type": "string", "description": "2-3 plain sentences: the shape of the day and what matters most"},
        "evidence_ids": {"type": "array", "items": {"type": "string"}}}},
    "priorities": {"type": "array", "maxItems": 5, "items": {"type": "object", "required": ["text", "evidence_ids", "origin"], "properties": {
        "text": {"type": "string"}, "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "origin": {"type": "string", "enum": ["user_stated", "model_interpretation"]}}}},
    "llm_work": {"type": "array", "maxItems": 4, "items": {"type": "object", "required": ["text", "evidence_ids"], "properties": {
        "text": {"type": "string", "description": "what was worked through / decided / left open"}, "evidence_ids": {"type": "array", "items": {"type": "string"}}}}},
    "open_decisions": {"type": "array", "maxItems": 3, "items": {"type": "object", "required": ["text", "evidence_ids"], "properties": {
        "text": {"type": "string"}, "evidence_ids": {"type": "array", "items": {"type": "string"}}}}}}}


def plan_briefing(ctx: Context, flags: dict, writer: str) -> tuple[list[Block], dict]:
    cfg, d = ctx.cfg, ctx.local_date
    mods = cfg.artifacts["briefing"].modules
    prev = d - timedelta(days=1)
    notes: dict = {"flags": flags}
    tz = cfg.tz()
    events = day_events(ctx, d)
    emails = [r for r in ctx.recs("gmail") if (r.get("data") or {}).get("action") in ("reply_needed", "decision_needed", "deadline")][:3]
    sessions = ctx.recs("cc_sessions") + ctx.recs("cowork") + ctx.recs("chatgpt") + ctx.recs("claude_web")
    # user-stated carry-overs from handwriting
    carry = []
    for pid, label in (("evening.open_loops", "evening open loops"), ("evening.tomorrow_first", "first thing tomorrow")):
        o = _ans(ctx, pid, prev)
        for ln in [x.strip().lstrip("0123456789.) ").strip() for x in _text(o).splitlines() if x.strip()]:
            carry.append({"id": o["id"], "text": ln, "label": label})
    mi = _ans(ctx, "morning.intention_primary", prev)
    ir = _ans(ctx, "evening.intention_review", prev)
    if _text(mi) and ir and ir["state"] == "answered" and (json.loads(ir["value_json"] or "null") in ("partly", "not today")):
        carry.append({"id": mi["id"], "text": _text(mi), "label": f"intention marked '{json.loads(ir['value_json'])}'"})
    evidence_pool = {}
    for r in events:
        evidence_pool[r["record_id"]] = {"type": "calendar", "title": r["title"], "start": r["_start"].isoformat(), "end": r["_end"].isoformat() if r["_end"] else None,
                                         "location": (r.get("data") or {}).get("location"), "prep": r.get("excerpt")}
    for r in emails:
        evidence_pool[r["record_id"]] = {"type": "email", "subject": r["title"], "summary": r["excerpt"], **(r.get("data") or {})}
    for r in sessions:
        evidence_pool[r["record_id"]] = {"type": "llm_session", "tool": (r.get("data") or {}).get("tool", "Claude Code"), "title": r["title"], "prompts": r["excerpt"][:1200],
                                         "last_reply": (r.get("data") or {}).get("assistant_tail", "")[:300]}
    for c in carry:
        evidence_pool[c["id"]] = {"type": "handwriting_user_stated", "text": c["text"], "label": c["label"]}
    cal_on = any(x.enabled for x in cfg.sources if x.provider == "google_calendar")
    llm_flags = flags if cal_on else {k: v for k, v in flags.items() if k not in ("calendar_known", "n_meetings", "heavy", "quiet", "high_stakes")}
    todo_top = _todo_top(ctx, 5)  # None when the to-do list is off: then the composer proposes priorities as before
    pri_rule = ("Priorities: return an empty list (they come from his to-do list). " if todo_top is not None else
                "Priorities: at most 5, most important first; prefer user-stated carry-overs. ")
    llm_out, usage = None, {}
    if writer == "claude_cli" and evidence_pool:
        prompt = ("You write parts of Luis's printed daily briefing for "
                  f"{WEEKDAY[d.weekday()]} {d.isoformat()} (timezone {cfg.timezone}). Tone: {cfg.tone}. "
                  "Use ONLY the evidence below; cite evidence ids for every item; if evidence is thin, write less. "
                  "Never invent meetings, people, feelings, or deadlines. Handwriting items are Luis's own words: keep their meaning, "
                  "mark them origin=user_stated. " + pri_rule +
                  "llm_work: what he worked through with his AI tools (Claude Code, Cowork, ChatGPT — name the tool), decisions made, questions left open, from the session excerpts. "
                  "open_decisions: only real unresolved decisions visible in evidence. Short lines; no exclamation marks.\n\n"
                  f"Interests: {cfg.interests}. Standing priorities: {cfg.priorities}.\n"
                  + ("" if cal_on else "There is no calendar connected, by choice: never mention calendars, schedules or meetings being unknown. ")
                  + f"Day flags: {json.dumps(llm_flags)}\nEVIDENCE:\n{json.dumps(evidence_pool, ensure_ascii=False, default=str)[:24000]}")
        try:
            r = llm.run_claude(prompt, BRIEF_SCHEMA, model=cfg.model.compose_model, claude_bin=cfg.model.claude_bin,
                               workdir=cfg.state_dir / "llm-work", tools=[], max_turns=3, timeout=cfg.model.timeout_seconds)
            llm_out, usage = r.data, {"model": r.model, "usage": r.usage, "cost_usd_estimate": r.cost_usd_estimate,
                                      "seconds": r.duration_s, "credential_expires_at": r.credential_expires_at}
        except llm.LLMError as e:
            notes["writer_error"] = str(e)[:300]
    notes["writer_usage"] = usage

    def evs(ids):
        out = []
        for i in ids or []:
            if i in evidence_pool:
                kind = "observation" if evidence_pool[i]["type"].startswith("handwriting") else "source_record"
                out.append(Evidence(kind=kind, ref=i))
        return out

    def valid(items):
        return [x for x in items or [] if evs(x.get("evidence_ids"))]

    blocks: list[Block] = []
    if mods.get("at_a_glance", True):
        if llm_out and evs(llm_out["at_a_glance"].get("evidence_ids")):
            blocks.append(Block(kind="paragraph", module="at_a_glance", title="At a glance", text=llm_out["at_a_glance"]["text"],
                                evidence=evs(llm_out["at_a_glance"]["evidence_ids"]), reason="LLM summary over cited evidence", priority=1))
        elif ctx.status("gcal") in ("ok", "empty"):
            n = len([e for e in events if not (e.get("data") or {}).get("all_day")])
            first = next((e for e in events if not (e.get("data") or {}).get("all_day")), None)
            txt = f"{n} calendar event{'s' if n != 1 else ''} today" + (f", the first at {first['_start']:%H:%M}." if first else ".")
            blocks.append(Block(kind="paragraph", module="at_a_glance", title="At a glance", text=txt, reason="deterministic fallback", priority=1))
    if mods.get("meetings", True) and events:
        items = []
        for e in events:
            data = e.get("data") or {}
            meta = "all day" if data.get("all_day") else f"{e['_start']:%H:%M}" + (f"–{e['_end']:%H:%M}" if e.get("_end") and (e['_end'] - e['_start']).seconds >= 5400 else "")
            title = e["title"] + (f" — {data['location']}" if data.get("location") and len(data["location"]) < 40 else "")
            items.append(Item(text=title, meta=meta, flag="act" if e.get("excerpt") else "",
                              evidence=[Evidence(kind="source_record", ref=e["record_id"])]))
        blocks.append(Block(kind="schedule", module="meetings", title="Today", items=items[:12], priority=1, reason="calendar events today"))
    pri = valid(llm_out["priorities"]) if llm_out else [{"text": c["text"], "evidence_ids": [c["id"]], "origin": "user_stated"} for c in carry[:5]]
    if mods.get("priorities", True) and todo_top:
        blocks.append(Block(kind="checklist", module="priorities", title="Priorities", priority=1,
                            reason="top of today's to-do list (deterministic); ticks here mark the item done",
                            items=[Item(text=i.text, meta=f"todo.{i.id}.done", origin="user_stated", base=_base(i),
                                        evidence=[Evidence(kind="rule", ref=f"todo:{i.id}", note="to-do list")]) for i in todo_top]))
    elif mods.get("priorities", True) and pri and todo_top is None:
        items = [Item(text=p["text"], meta=f"task.{k + 1}", evidence=evs(p["evidence_ids"]),
                      origin="user_stated" if p.get("origin") == "user_stated" else "model_interpretation") for k, p in enumerate(pri[:5])]
        blocks.append(Block(kind="checklist", module="priorities", title="Priorities", items=items, priority=1,
                            reason="carry-overs from handwriting + evidence-backed priorities"))
    if mods.get("updates", True) and emails:
        blocks.append(Block(kind="list", module="updates", title="Needs a reply or decision", priority=2, reason="Gmail threads flagged actionable (max 3)",
                            items=[Item(text=f"{r['title']} — {r['excerpt']}", meta=f"{(r.get('data') or {}).get('from', '')} · {(r.get('data') or {}).get('action', '').replace('_', ' ')}",
                                        flag="act", evidence=[Evidence(kind="source_record", ref=r["record_id"])]) for r in emails]))
    if mods.get("llm_work", True) and llm_out and valid(llm_out["llm_work"]):
        blocks.append(Block(kind="list", module="llm_work", title="Yesterday with your AI tools", priority=2,
                            reason="Claude Code + Cowork local sessions + ChatGPT export, as covered (see coverage line)",
                            items=[Item(text=x["text"], evidence=evs(x["evidence_ids"])) for x in valid(llm_out["llm_work"])]))
    if mods.get("open_decisions", True) and llm_out and valid(llm_out["open_decisions"]):
        blocks.append(Block(kind="list", module="open_decisions", title="Open decisions", priority=3, reason="unresolved decisions in evidence",
                            items=[Item(text=x["text"], evidence=evs(x["evidence_ids"])) for x in valid(llm_out["open_decisions"])]))
    blocks.append(Block(kind="status", module="coverage", text=coverage_line(ctx), priority=1, reason="source coverage disclosure"))
    if mods.get("capture", True):
        blocks.append(Block(kind="notes", module="capture", prompt_id="briefing.capture_notes", title="Notes & captures", min_height=100, priority=2,
                            reason="writable capture space"))
    return blocks, notes


LABELS = {"gcal": "Calendar", "gmail": "Gmail", "cc_sessions": "Claude Code", "cowork": "Cowork", "chatgpt": "ChatGPT", "claude_web": "claude.ai", "handwriting": "Handwriting"}


def coverage_line(ctx: Context) -> str:
    parts = []
    for sid in ctx.cfg.artifacts[ctx.artifact_type].sources:
        if sid in ("handwriting", "prior"):
            continue
        b = next((x for x in ctx.cfg.sources if x.id == sid), None)
        if b is not None and not b.enabled:
            continue  # switched off on purpose: not a missing source, so don't list it
        st = ctx.status(sid)
        n = len(ctx.recs(sid))
        r = ctx.fetches.get(sid)
        stale = " — " + r.detail.split(" — ")[0] if r is not None and r.detail and (st != "ok" or "partial" in r.detail) and sid in ("chatgpt", "claude_web") else ""
        parts.append(f"{LABELS.get(sid, sid)} {'ok (' + str(n) + ')' if st == 'ok' else ('none found' if st == 'empty' else st)}{stale}")
    
    return f"Sources as of {ctx.as_of:%a %H:%M}: " + " · ".join(parts)


# ---------------- to-do sheet ----------------

def _todo_top(ctx: Context, n: int):
    """Top n of today's to-do list, or None when the to-do list is disabled or missing."""
    from . import todo as todo_mod

    if not ctx.cfg.todo.enabled:
        return None
    path = todo_mod.path_for(ctx.cfg.project_root)
    if not path.exists():
        return None
    return todo_mod.load(path).today_list(ctx.local_date, ctx.cfg.todo.max_today)[:n]


TODO_PAGE_LIMIT = 3


def _todo_note(it, today: date) -> str:
    """Why an item is where it is: ★ for Luis's own priority, else the inferred reason (overdue, due Fri, carried 3×)."""
    if it.starred:
        return "priority"
    if it.inferred and it.inferred.reason:
        return it.inferred.reason
    if it.due is not None:
        return f"due {it.due:%a %-d}"
    return f"carried {it.carried}×" if it.carried else ""


def _human(field: str, v: str | None) -> str:
    if field == "priority":
        return "priority" if v == "on" else "not priority"
    if field == "due":
        return f"due {date.fromisoformat(v):%a %b %-d}" if v else "no due date"
    return {"open": "open", "done": "done", "dropped": "dropped"}.get(v or "", v or "—")


def conflict_text(t, c) -> str:
    """One line per conflict: the item, then what paper says vs what it is now and who changed it."""
    who = {"chat": "chat/voice", "cli": "the Mac", "claude-reclassify": "Claude"}.get(c.current_via, c.current_via or "another change")
    if c.field == "duplicate":
        return f"New on paper “{c.paper}” looks like “{c.current}” ({who}). Paper = add it anyway · now = skip it"
    try:
        name = t.item(c.item_id).text
    except KeyError:
        name = c.item_id or ""
    name = name[:70] + ("…" if len(name) > 70 else "")
    return f"{name} — paper: {_human(c.field, c.paper)} · now: {_human(c.field, c.current)} (by {who})"


def _base(it) -> dict:
    """What the sheet shows for an item: the merge base when ink on it comes back."""
    return {f: it.value(f) for f in ("status", "due", "priority")}


def _shown_note(t, it) -> str:
    """The latest note as printed: arrows normalised, and 'follow-up of td-012' shown with the parent's words."""
    n = it.latest_note()
    m = re.fullmatch(r"follow-up of (td-\d+)", n)
    if m:
        try:
            parent = t.item(m.group(1)).text
            return f"follow-up of: {parent[:48]}{'…' if len(parent) > 48 else ''}"
        except KeyError:
            return n
    return re.sub(r"^\s*-+>\s*", "→ ", n)


def plan_todo(ctx: Context) -> tuple[list[Block], dict]:
    """Page 1: today's list grouped by area · category · who. Page 2: everything else, each with a ★ priority box and a
    done box, then write-in lines.

    Deterministic: no model call. Reads the to-do file only; carry-over has already been applied by the pipeline."""
    from . import todo as todo_mod

    today = ctx.local_date
    t = todo_mod.load(todo_mod.path_for(ctx.cfg.project_root))
    today_items = t.today_list(today, ctx.cfg.todo.max_today)  # also refreshes each item's inferred priority
    today_ids = {i.id for i in today_items}
    order = t.category_order()
    lvl = {"must": 0, "should": 1, "could": 2}

    def place(i):
        return (order.get(i.category, len(order)), (i.who or "").lower())

    rest = [i for i in t.items if i.status == "open" and i.id not in today_ids]
    rest.sort(key=lambda i: (lvl.get(i.inferred.level if i.inferred else "could", 2), i.due or date.max, -i.carried, place(i), i.id))
    notes = {"todo_rev": t.rev, "today_ids": sorted(today_ids), "backlog_ids": [i.id for i in rest]}
    blocks: list[Block] = []
    stars = sum(1 for i in today_items if i.starred)
    carried = sum(1 for i in today_items if i.carried)
    head = f"{len(today_items)} for today" + (f" · {stars} marked priority" if stars else "") + (f" · {carried} carried over" if carried else "")
    blocks.append(Block(kind="status", module="todo.summary", text=head if today_items else
                        "Nothing for today yet. Tick 'priority' next to an item on page 2 to put it here.",
                        priority=1, reason="today's list size"))

    def grouped(items, boxes_for, module, priority, first_extra=None, prefix=""):
        out, groups = [], {}
        for i in items:
            groups.setdefault(place(i), []).append(i)
        for key in sorted(groups):
            its = groups[key]
            b = Block(kind="todo", module=module, title=prefix + t.label(its[0]), priority=priority,
                      reason=f"open items in {its[0].category}" + (f" / {its[0].who}" if its[0].who else ""),
                      items=[Item(text=i.text, todo_id=i.id, boxes=boxes_for(i), meta=_todo_note(i, today), note=_shown_note(t, i),
                                  base=_base(i)) for i in its])
            out.append(b)
        if out and first_extra:
            for k, v in first_extra.items():
                setattr(out[0], k, v)
        return out

    calls = t.open_conflicts()
    if calls:
        blocks.append(Block(kind="todo", module="todo.conflicts", title="Needs your call", priority=1, labels=["paper", "now"],
                            reason="paper and another channel (chat, voice, CLI) disagree; nothing changed until you pick",
                            items=[Item(text=conflict_text(t, c), todo_id=c.id, boxes=["paper", "current"]) for c in calls]))
        notes["conflict_ids"] = [c.id for c in calls]
    day_boxes = lambda i: ["done"] + (["misread"] if i.origin == "tablet" and i.needs_review else [])  # noqa: E731
    blocks += grouped([i for i in today_items if i.starred], day_boxes, "todo.today", 1, prefix="Priority · ")  # your picks first
    blocks += grouped([i for i in today_items if not i.starred], day_boxes, "todo.today", 1)
    mode = ctx.cfg.todo.layout
    if mode == "full":
        back = grouped(rest, lambda i: ["priority", "done"], "todo.backlog", 3, {"page_break_before": True, "labels": ["priority", "done"]})
        for b in back:
            b.bookmark = b.title
    else:
        back = backlog_blocks(t, rest, today, mode)
    blocks += back
    notes["layout"] = mode
    new = [Block(kind="prompt", module="todo.new", prompt_id=pid, input_type="lines3", title=title, priority=1, reason="write-in lines for new items",
                 page_break_before=not back and k == 0)
           for k, (pid, title) in enumerate((("todo.new.work", "New — work"), ("todo.new.personal", "New — personal")))]
    blocks += new
    return blocks, notes


DATE_BUCKETS = ("Overdue", "This week", "Next week", "Later", "No date")


def _bucket(it, today: date) -> str:
    if it.due is None:
        return "No date"
    if it.due < today:
        return "Overdue"
    end_week = today + timedelta(days=6 - today.weekday())
    if it.due <= end_week:
        return "This week"
    return "Next week" if it.due <= end_week + timedelta(days=7) else "Later"


def _short_place(t, it) -> str:
    """'Acme', 'Pipeline · Prospect X', 'Home & errands' — the heading without repeating the area."""
    c = t.categories().get(it.category)
    if c is not None and c.kind == "client" and it.who:
        return it.who
    return " · ".join(x for x in ((c.label if c else it.category), it.who) if x)


def _chunks(block: Block, rows: int) -> list[Block]:
    """Long sections continue across pages: split into blocks of at most `rows` items ('… cont.' on later parts)."""
    if len(block.items) <= rows:
        return [block]
    out = []
    for k in range(0, len(block.items), rows):
        b = block.model_copy(deep=True)
        b.items = block.items[k:k + rows]
        if k:
            b.title, b.bookmark, b.labels, b.page_break_before = f"{block.title} · cont.", "", [], False
        out.append(b)
    return out


def backlog_blocks(t, rest, today: date, mode: str) -> list[Block]:
    """Page 2 onward for the compact layouts. compact: two columns per category with short headings.
    by_date: one compact column per due-date group (the undated group split by place), each item tagged with its place."""
    out: list[Block] = []
    order = t.category_order()
    area_rank = {a.id: k for k, a in enumerate(t.areas)}

    def row(i, meta):
        return Item(text=i.text, todo_id=i.id, boxes=["priority", "done"], meta=meta, note=_shown_note(t, i), base=_base(i))

    if mode == "compact":
        groups: dict = {}
        for i in rest:
            groups.setdefault((area_rank.get(i.area, 9), order.get(i.category, 99), (i.who or "").lower()), []).append(i)
        area_seen = set()
        for key in sorted(groups):
            its = groups[key]
            area = next((a.label for a in t.areas if a.id == its[0].area), its[0].area)
            title = _short_place(t, its[0])
            b = Block(kind="todo", module="todo.backlog", title=(f"{area.upper()} — " if key[0] not in area_seen else "") + title,
                      priority=3, columns=2, compact=True, bookmark=f"{area} · {title}", reason=f"open items in {its[0].category}",
                      items=[row(i, _todo_note(i, today)) for i in its])
            out += _chunks(b, 24)
            area_seen.add(key[0])
    else:  # by_date
        groups = {}
        for i in rest:
            groups.setdefault(_bucket(i, today), []).append(i)
        for name in DATE_BUCKETS:
            its = groups.get(name, [])
            if not its:
                continue
            if name != "No date":
                its = sorted(its, key=lambda i: (i.due, area_rank.get(i.area, 9), order.get(i.category, 99), (i.who or "").lower(), i.id))
                b = Block(kind="todo", module="todo.backlog", title=f"{name} · {len(its)}", priority=3, compact=True, bookmark=name,
                          reason=f"open items due: {name.lower()}", items=[row(i, _short_place(t, i) + f" · {i.due:%a %-d}") for i in its])
                out += _chunks(b, 14)
                continue
            places: dict = {}
            for i in its:
                places.setdefault((area_rank.get(i.area, 9), order.get(i.category, 99), (i.who or "").lower()), []).append(i)
            for n, key in enumerate(sorted(places)):
                sub = places[key]
                label = _short_place(t, sub[0])
                b = Block(kind="todo", module="todo.backlog", title=(f"No date · {len(its)} — " if n == 0 else "") + label, priority=3, compact=True,
                          bookmark=("No date · " if n == 0 else "") + label, reason="open items with no due date", items=[row(i, "") for i in sub])
                out += _chunks(b, 14)
    if out:
        out[0].labels = ["prio", "done"]
        out.insert(0, Block(kind="schedule", module="todo.index", title="In this list", priority=1, reason="index of the sections below",
                            page_break_before=False))
    return out


def fill_index(spec: DocSpec, direction: str) -> DocSpec:
    """Two passes: lay the sheet out once to learn each section's page, then fill the index (one line per section)."""
    from .render.pdf import STYLES, Layout, _fonts, paginate

    idx = next((b for b in spec.blocks if b.module == "todo.index"), None)
    if idx is None:
        return spec
    secs = [b for b in spec.blocks if b.module == "todo.backlog" and b.bookmark]
    counts = {}
    cur = None
    for b in spec.blocks:
        if b.module == "todo.backlog":
            cur = b if b.bookmark else cur
            if cur is not None:
                counts[id(cur)] = counts.get(id(cur), 0) + len(b.items)
    idx.items = [Item(text=f"{b.bookmark} · {counts.get(id(b), len(b.items))}", meta="p00") for b in secs]
    _fonts()
    pages, _ = paginate(Layout(spec, STYLES[direction]), spec.blocks, 99)
    where = {id(b): n + 1 for n, pg in enumerate(pages) for b in pg}
    for it, b in zip(idx.items, secs):
        it.meta = f"p{where.get(id(b), '?')}"
    return spec


def fit_todo(spec: DocSpec, direction: str, notes: dict, max_pages: int | None = TODO_PAGE_LIMIT) -> DocSpec:
    """Keep the sheet within TODO_PAGE_LIMIT pages by dropping the lowest-priority backlog items, with an 'N more' note."""
    from .render.pdf import STYLES, Layout, _fonts, paginate

    _fonts()
    lay = Layout(spec, STYLES[direction])
    backlog = list(notes.get("backlog_ids", []))
    hidden: list[str] = []
    while max_pages is not None:
        pages, _ = paginate(lay, spec.blocks, 99)
        if len(pages) <= max_pages or not backlog:
            break
        victim = backlog.pop()  # least urgent: no due date, least carried, last section
        hidden.append(victim)
        for b in [b for b in spec.blocks if b.module == "todo.backlog"]:
            b.items = [it for it in b.items if it.todo_id != victim]
        keep = [b for b in spec.blocks if not (b.module == "todo.backlog" and not b.items)]
        first_back = next((b for b in keep if b.module == "todo.backlog"), None)
        if first_back and not first_back.page_break_before:
            first_back.page_break_before, first_back.labels = True, ["priority", "done"]
        spec.blocks = keep
        more = next((b for b in spec.blocks if b.module == "todo.more"), None)
        if more is None:
            idx = max((k for k, b in enumerate(spec.blocks) if b.module == "todo.backlog"), default=None)
            more = Block(kind="status", module="todo.more", priority=1, reason="backlog items not shown to keep the sheet short")
            spec.blocks.insert(idx + 1 if idx is not None else len(spec.blocks) - 2, more)
        more.text = f"{len(hidden)} more not shown — see the to-do list on the Mac or in Claude."
    if not any(b.module == "todo.backlog" for b in spec.blocks):
        nb = next((b for b in spec.blocks if b.module in ("todo.more", "todo.new")), None)
        if nb:
            nb.page_break_before = True
    notes["hidden_ids"] = hidden
    return spec


def compose(ctx: Context, artifact_id: str, revision: int, profile: str) -> tuple[DocSpec, dict]:
    flags = day_flags(ctx)
    writer = ctx.cfg.model.backend
    t = ctx.artifact_type
    if t == "todo":
        blocks, notes = plan_todo(ctx)
        title_kind = "To-do"
    elif t == "morning":
        blocks, notes = plan_morning(ctx, flags)
        title_kind = "Morning"
    elif t == "evening":
        blocks, notes = plan_evening(ctx, flags)
        title_kind = "Evening"
    else:
        blocks, notes = plan_briefing(ctx, flags, writer)
        title_kind = "Briefing"
    d = ctx.local_date
    sub = [f"Week {d.isocalendar().week}", ctx.cfg.timezone.split("/")[-1].replace("_", " ")]
    if flags["n_meetings"] is not None:
        sub.append(f"{flags['n_meetings']} meeting{'s' if flags['n_meetings'] != 1 else ''}")
    elif any(sc.enabled for sc in ctx.cfg.sources if sc.provider == "google_calendar"):
        sub.append("calendar unavailable")  # enabled but failed; a disabled source is not "missing"
    if flags.get("travel"):
        sub.append("travel day")
    if profile != "prod":
        sub.append(f"{profile.upper()} PROFILE")
    page_limit = ctx.cfg.artifacts[t].page_limit
    if t == "todo":
        page_limit = ctx.cfg.todo.max_pages or 99
    elif t != "briefing" and (flags.get("travel") or flags.get("heavy")):
        page_limit = 1
    spec = DocSpec(workspace_id=ctx.cfg.workspace_id, artifact_type=t, artifact_id=artifact_id, local_date=d.isoformat(),
                   revision=revision, title=f"{WEEKDAY[d.weekday()]}, {d.day} {d:%B}", subtitle=" · ".join(sub),
                   as_of=ctx.as_of.isoformat(timespec="minutes"), page_limit=page_limit, profile=profile, blocks=blocks,
                   composer=f"rules+{writer}:{ctx.cfg.model.compose_model}" if t == "briefing" else "rules")
    if t == "todo":
        spec = fit_todo(spec, ctx.cfg.layout.direction, notes, ctx.cfg.todo.max_pages)
        spec = fill_index(spec, ctx.cfg.layout.direction)
    lh = pick_letterhead(ctx, flags) if t != "todo" else None  # the list gets the room
    if lh:
        spec.letterhead = lh
        notes["letterhead_id"] = lh["id"]
    notes["title_kind"] = title_kind
    return spec, notes
