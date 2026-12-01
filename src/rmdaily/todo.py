"""The to-do list: one JSON file (<project_root>/todo/todo.json) that the app and Claude sessions can both edit.

The file is canonical. Writers use optimistic concurrency: `save` refuses to write when the `rev` on disk is not
the one that was read, and otherwise writes `rev + 1`. Every operation appends a history event; an operation
carrying a `ref` that was already applied to that item is a no-op, so replaying the same tablet page revision
changes nothing.

Schema v2: items sit in area -> category -> who (e.g. Work · Client · Acme, Personal · Family · Sam). A category
says whether "who" is required (client), optional (pipeline, family…) or not used (admin, health…). Priority is two
separate values: `priority` is Luis's own flag (sticky until done or cleared) and `inferred` is the app's daily
estimate with a reason; the app never writes `priority` on its own. Version-1 files are upgraded on load.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 2
Status = Literal["open", "done", "dropped"]
Origin = Literal["seed", "tablet", "chat"]
Who = Literal["required", "optional", "none"]
Level = Literal["must", "should", "could"]

# The default taxonomy. Categories are editable in the file; these are the starting set.
DEFAULT_AREAS = [
    {"id": "work", "label": "Work", "categories": [
        {"id": "work.client", "label": "Client", "kind": "client", "who": "required"},
        {"id": "work.pipeline", "label": "Pipeline", "kind": "pipeline", "who": "optional"},
        {"id": "work.internal", "label": "Internal", "kind": "internal", "who": "optional"},
        {"id": "work.admin", "label": "Admin", "kind": "admin", "who": "none"},
        {"id": "work.other", "label": "Other", "kind": "other", "who": "optional"}]},
    {"id": "personal", "label": "Personal", "categories": [
        {"id": "personal.development", "label": "Development", "kind": "development", "who": "optional"},
        {"id": "personal.relationships", "label": "Relationships", "kind": "relationships", "who": "optional"},
        {"id": "personal.family", "label": "Family", "kind": "family", "who": "optional"},
        {"id": "personal.health", "label": "Health", "kind": "health", "who": "none"},
        {"id": "personal.home", "label": "Home & errands", "kind": "home", "who": "none"},
        {"id": "personal.other", "label": "Other", "kind": "other", "who": "optional"}]},
]
# v1 section id -> v2 category id (v1 client sections become work.client + who = the old label)
V1_SECTION_MAP = {"work.other": "work.other", "work.admin": "work.admin", "personal.development": "personal.development",
                  "personal.relationships": "personal.relationships", "personal.family": "personal.family",
                  "personal.gym": "personal.health", "personal.other": "personal.other"}


class RevConflict(RuntimeError):
    """The file changed on disk since it was read; re-read and re-apply."""


class Category(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    label: str
    kind: str = "other"
    who: Who = "optional"


class Area(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    label: str
    categories: list[Category] = Field(default_factory=list)


class Event(BaseModel):
    model_config = ConfigDict(extra="allow")
    at: str | None = None  # seeded history can lack a timestamp
    event: str
    via: str = ""
    ref: str | None = None
    detail: str | None = None


class Priority(BaseModel):
    """Luis's own priority flag: sticky until the item is done or he clears it."""
    model_config = ConfigDict(extra="allow")
    user: bool = True
    set_at: str | None = None
    via: str = ""


class Inferred(BaseModel):
    """The app's daily estimate. Derived and regenerated each morning; never treated as Luis's decision."""
    model_config = ConfigDict(extra="allow")
    level: Level
    reason: str = ""
    as_of: date


class Conflict(BaseModel):
    """A change from paper that disagrees with a change made elsewhere (chat, voice, CLI) since the sheet was printed.
    Nothing is applied until Luis picks one; the current value stays meanwhile."""
    model_config = ConfigDict(extra="allow")
    id: str
    item_id: str | None = None
    field: Literal["status", "due", "priority", "duplicate"]
    base: str | None = None  # value printed on the sheet
    paper: str | None = None  # what the ink asks for
    current: str | None = None  # value in the file now
    current_via: str = ""  # who set the current value (chat, cli, …)
    paper_ref: str  # page revision the ink came from
    sheet: str = ""  # artifact id of the sheet
    detected_at: str
    status: Literal["open", "resolved"] = "open"
    resolution: Literal["paper", "current"] | None = None
    resolved_at: str | None = None
    resolved_via: str | None = None
    detail: dict = Field(default_factory=dict)  # e.g. a proposed item's text/category for duplicates


# event → the item field it changes (notes never conflict: they only add)
FIELD_OF_EVENT = {"done": "status", "reopened": "status", "dropped": "status",
                  "prioritized": "priority", "unprioritized": "priority"}
LOCAL_CHANNELS = ("tablet", "app")  # changes that come from the sheet itself or the app's own bookkeeping


class Item(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    text: str
    category: str
    who: str | None = None
    status: Status = "open"
    due: date | None = None
    planned_for: date | None = None
    priority: Priority | None = None
    inferred: Inferred | None = None
    created: date
    closed: date | None = None
    carried: int = Field(0, ge=0)
    origin: Origin = "chat"
    needs_review: bool = False
    history: list[Event] = Field(default_factory=list)

    @property
    def area(self) -> str:
        return self.category.split(".", 1)[0]

    @property
    def starred(self) -> bool:
        return bool(self.priority and self.priority.user)

    def applied(self, event: str, ref: str | None) -> bool:
        return ref is not None and any(e.ref == ref and e.event == event for e in self.history)

    def latest_note(self) -> str:
        return next((e.detail or "" for e in reversed(self.history) if e.event == "noted"), "")

    def value(self, field: str) -> str | None:
        """An item field as a plain string, for comparing paper vs current."""
        if field == "status":
            return self.status
        if field == "due":
            return self.due.isoformat() if self.due else None
        if field == "priority":
            return "on" if self.starred else "off"
        raise KeyError(field)

    def changed_elsewhere_since(self, field: str, since: datetime | None) -> Event | None:
        """The latest change to `field` made outside the sheet (chat, voice, CLI…) after `since`, if any."""
        if since is None:
            return None
        for e in reversed(self.history):
            f = FIELD_OF_EVENT.get(e.event) or ("due" if e.event == "edited" and (e.detail or "").find("due:") >= 0 else None)
            if f != field or e.via in LOCAL_CHANNELS or not e.at or len(e.at) <= 10:
                continue
            try:
                when = datetime.fromisoformat(e.at)
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.astimezone()
            if when >= since:  # same second counts; the printed-value check in the merge keeps that safe
                return e
        return None

    def touched_by_user(self) -> bool:
        """Changed after creation by Luis or an assistant (not by tablet reading)? Then automated refinements leave it alone."""
        return any(e.event in ("edited", "added") and e.via not in ("tablet", "app", "") for e in self.history[1:])


class TodoFile(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: Literal[2] = SCHEMA_VERSION
    rev: int = Field(0, ge=0)
    updated_at: str = ""
    areas: list[Area] = Field(default_factory=list)
    next_id: int = Field(1, ge=1)
    items: list[Item] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)

    # ---------- lookups ----------

    def item(self, item_id: str) -> Item:
        for it in self.items:
            if it.id == item_id:
                return it
        raise KeyError(f"no to-do item {item_id}")

    def categories(self) -> dict[str, Category]:
        return {c.id: c for a in self.areas for c in a.categories}

    def category_order(self) -> dict[str, int]:
        return {c.id: k for k, c in enumerate(c for a in self.areas for c in a.categories)}

    def other_category(self, area: str) -> str:
        a = next((x for x in self.areas if x.id == area), None)
        if a is None or not a.categories:
            raise ValueError(f"unknown area {area!r}")
        return next((c.id for c in a.categories if c.kind == "other"), a.categories[-1].id)

    def label(self, it: Item) -> str:
        """'Work · Client · Acme' style heading for an item's place in the hierarchy."""
        c = self.categories().get(it.category)
        area = next((a.label for a in self.areas if a.id == it.area), it.area)
        return " · ".join(x for x in (area, c.label if c else it.category, it.who) if x)

    def _check_place(self, category: str, who: str | None) -> str | None:
        c = self.categories().get(category)
        if c is None:
            raise ValueError(f"unknown category {category!r}")
        who = (who or "").strip() or None
        if c.who == "required" and not who:
            raise ValueError(f"{category} needs a 'who' (e.g. the client's name)")
        return None if c.who == "none" else who

    # ---------- operations ----------

    def _event(self, it: Item, event: str, via: str, ref: str | None, at: datetime | None, detail: str | None = None) -> None:
        it.history.append(Event(at=(at or datetime.now().astimezone()).isoformat(timespec="seconds"), event=event, via=via, ref=ref, detail=detail))

    def add(self, text: str, category: str, *, via: str, who: str | None = None, origin: Origin = "chat", ref: str | None = None,
            planned_for: date | None = None, due: date | None = None, needs_review: bool = False, today: date | None = None,
            at: datetime | None = None) -> Item:
        if ref is not None:
            for it in self.items:
                if it.applied("added", ref):
                    return it
        who = self._check_place(category, who)
        text = text.strip()
        if not text:
            raise ValueError("empty to-do text")
        it = Item(id=f"td-{self.next_id:03d}", text=text, category=category, who=who, due=due, planned_for=planned_for,
                  created=today or date.today(), origin=origin, needs_review=needs_review)
        self.next_id += 1
        self._event(it, "added", via, ref, at)
        self.items.append(it)
        return it

    def done(self, item_id: str, *, via: str, ref: str | None = None, today: date | None = None, at: datetime | None = None) -> Item:
        it = self.item(item_id)
        if it.applied("done", ref) or it.status == "done":
            return it
        it.status, it.closed = "done", today or date.today()
        self._event(it, "done", via, ref, at)
        return it

    def reopen(self, item_id: str, *, via: str, ref: str | None = None, at: datetime | None = None) -> Item:
        it = self.item(item_id)
        if it.applied("reopened", ref) or it.status == "open":
            return it
        it.status, it.closed = "open", None
        self._event(it, "reopened", via, ref, at)
        return it

    def set_priority(self, item_id: str, on: bool, *, via: str, ref: str | None = None, at: datetime | None = None) -> Item:
        """Luis's own priority flag (the ★ box). Sticky across days until done or cleared."""
        it = self.item(item_id)
        event = "prioritized" if on else "unprioritized"
        if it.applied(event, ref) or it.starred == on:
            return it
        stamp = (at or datetime.now().astimezone()).isoformat(timespec="seconds")
        it.priority = Priority(user=True, set_at=stamp, via=via) if on else None
        self._event(it, event, via, ref, at)
        return it

    def move(self, item_id: str, day: date, *, via: str, ref: str | None = None, at: datetime | None = None) -> Item:
        """Plan an item for a day. Moving to a later day than it was planned for counts as carrying it."""
        it = self.item(item_id)
        if it.applied("moved", ref) or it.planned_for == day:
            return it
        if it.planned_for is not None and day > it.planned_for:
            it.carried += 1
        detail = f"{it.planned_for.isoformat() if it.planned_for else 'unplanned'} -> {day.isoformat()}"
        it.planned_for = day
        self._event(it, "moved", via, ref, at, detail)
        return it

    def drop(self, item_id: str, *, via: str, ref: str | None = None, today: date | None = None, at: datetime | None = None) -> Item:
        it = self.item(item_id)
        if it.applied("dropped", ref) or it.status == "dropped":
            return it
        it.status, it.closed = "dropped", today or date.today()
        self._event(it, "dropped", via, ref, at)
        return it

    def edit(self, item_id: str, *, via: str, ref: str | None = None, text: str | None = None, category: str | None = None,
             who: str | None = None, clear_who: bool = False, due: date | None = None, clear_due: bool = False,
             at: datetime | None = None) -> Item:
        """Change text, place (category/who) or due date. The history records each change as 'field: old → new'."""
        it = self.item(item_id)
        if it.applied("edited", ref):
            return it
        changes = []
        if text is not None and text.strip() and text.strip() != it.text:
            changes.append(f"text: {it.text!r} → {text.strip()!r}")
            it.text = text.strip()
        new_cat = category if category is not None else it.category
        new_who = None if clear_who else (who if who is not None else it.who)
        if (new_cat, new_who) != (it.category, it.who):
            new_who = self._check_place(new_cat, new_who)
            if new_cat != it.category:
                changes.append(f"category: {it.category} → {new_cat}")
            if new_who != it.who:
                changes.append(f"who: {it.who or 'none'} → {new_who or 'none'}")
            it.category, it.who = new_cat, new_who
        if clear_due or (due is not None and due != it.due):
            new_due = None if clear_due else due
            if new_due != it.due:
                changes.append(f"due: {it.due or 'none'} → {new_due or 'none'}")
                it.due = new_due
        if changes:
            self._event(it, "edited", via, ref, at, "; ".join(changes))
        return it

    def note(self, item_id: str, text: str, *, via: str, ref: str | None = None, at: datetime | None = None) -> Item:
        """Attach a short status note (e.g. a handwritten '-> asked Dana'); the latest note prints under the item."""
        it = self.item(item_id)
        text = " ".join((text or "").split())
        if it.applied("noted", ref) or not text or it.latest_note() == text:
            return it
        self._event(it, "noted", via, ref, at, text[:200])
        return it

    # ---------- conflicts ----------

    def open_conflicts(self) -> list[Conflict]:
        return [c for c in self.conflicts if c.status == "open"]

    def flag_conflict(self, *, field: str, paper_ref: str, item_id: str | None = None, base: str | None = None,
                      paper: str | None = None, current: str | None = None, current_via: str = "", sheet: str = "",
                      detail: dict | None = None, at: datetime | None = None) -> Conflict:
        """Record a conflict once per (item, field, page revision); re-ingesting the same ink does not duplicate it."""
        for c in self.conflicts:
            if c.item_id == item_id and c.field == field and c.paper_ref == paper_ref and c.detail.get("text") == (detail or {}).get("text"):
                return c
        c = Conflict(id=f"cf-{len(self.conflicts) + 1:03d}", item_id=item_id, field=field, base=base, paper=paper, current=current,
                     current_via=current_via, paper_ref=paper_ref, sheet=sheet, detail=detail or {},
                     detected_at=(at or datetime.now().astimezone()).isoformat(timespec="seconds"))
        self.conflicts.append(c)
        return c

    def resolve_conflict(self, conflict_id: str, keep: Literal["paper", "current"], *, via: str, ref: str | None = None,
                         today: date | None = None, at: datetime | None = None) -> Conflict:
        """Settle a conflict. keep='paper' applies what the ink asked for; keep='current' leaves the file as it is."""
        c = next((x for x in self.conflicts if x.id == conflict_id), None)
        if c is None:
            raise KeyError(f"no conflict {conflict_id}")
        if c.status == "resolved":
            return c
        r = ref or f"resolve:{c.id}"
        if keep == "paper":
            if c.field == "duplicate":
                d = c.detail
                self.add(d["text"], d["category"], who=d.get("who"), via="tablet", origin="tablet", needs_review=True,
                         due=date.fromisoformat(d["due"]) if d.get("due") else None,
                         planned_for=date.fromisoformat(d["planned_for"]) if d.get("planned_for") else None, today=today, ref=d.get("ref"))
            elif c.field == "status":
                {"done": lambda: self.done(c.item_id, via=via, ref=r, today=today), "open": lambda: self.reopen(c.item_id, via=via, ref=r),
                 "dropped": lambda: self.drop(c.item_id, via=via, ref=r, today=today)}[c.paper]()
            elif c.field == "due":
                self.edit(c.item_id, via=via, ref=r, due=date.fromisoformat(c.paper) if c.paper else None, clear_due=not c.paper)
            elif c.field == "priority":
                self.set_priority(c.item_id, c.paper == "on", via=via, ref=r)
        c.status, c.resolution, c.resolved_via = "resolved", keep, via
        c.resolved_at = (at or datetime.now().astimezone()).isoformat(timespec="seconds")
        return c

    def carry_over(self, today: date, *, via: str = "app", at: datetime | None = None) -> list[Item]:
        """Move every open item planned for an earlier day to today (carried + 1, once per day however many days passed)."""
        moved = []
        ref = f"carry:{today.isoformat()}"
        for it in self.items:
            if it.status == "open" and it.planned_for is not None and it.planned_for < today and not it.applied("carried", ref):
                detail = f"{it.planned_for.isoformat()} -> {today.isoformat()}"
                it.planned_for = today
                it.carried += 1
                self._event(it, "carried", via, ref, at, detail)
                moved.append(it)
        return moved

    def infer(self, today: date) -> None:
        """Recompute every open item's inferred priority (must / should / could, with a reason). Rules, no model."""
        for it in self.items:
            if it.status != "open":
                it.inferred = None
                continue
            if it.due is not None and it.due < today:
                lvl, why = "must", f"overdue {it.due:%b %-d}"
            elif it.due == today:
                lvl, why = "must", "due today"
            elif it.due is not None and it.due <= today + timedelta(days=3):
                lvl, why = "should", f"due {it.due:%a %-d}"
            elif it.carried >= 2:
                lvl, why = "should", f"carried {it.carried}×"
            else:
                lvl, why = "could", ""
            it.inferred = Inferred(level=lvl, reason=why, as_of=today)

    def today_list(self, today: date, max_today: int = 14) -> list[Item]:
        """Page 1: ★ (Luis's priority) first, then must, then planned for today, then should; capped at max_today."""
        self.infer(today)
        order = self.category_order()

        def rank(it: Item) -> int | None:
            if it.starred:
                return 0
            lvl = it.inferred.level if it.inferred else "could"
            if lvl == "must":
                return 1
            if it.planned_for == today:
                return 2
            if lvl == "should":
                return 3
            return None

        pick = [(r, it) for it in self.items if it.status == "open" and (r := rank(it)) is not None]
        pick.sort(key=lambda x: (x[0], x[1].due or date.max, -x[1].carried, order.get(x[1].category, len(order)), x[1].who or "", x[1].id))
        return [it for _, it in pick][:max_today]


# ---------- file I/O ----------

def path_for(project_root: Path) -> Path:
    return Path(project_root) / "todo" / "todo.json"


def upgrade(data: dict) -> dict:
    """v1 (area -> sections, one section per client) to v2 (area -> category -> who). Pure; history is kept."""
    if data.get("schema_version", 1) >= 2:
        return data
    labels = {s["id"]: s for a in data.get("areas", []) for s in a.get("sections", [])}
    out = {k: v for k, v in data.items() if k not in ("areas", "items", "schema_version")}
    out["schema_version"] = 2
    out["areas"] = json.loads(json.dumps(DEFAULT_AREAS))
    items = []
    for it in data.get("items", []):
        it = dict(it)
        sec = it.pop("section")
        s = labels.get(sec, {})
        if s.get("kind") == "client" or sec.startswith("work.client."):
            it["category"], it["who"] = "work.client", s.get("label") or sec.rsplit(".", 1)[-1]
        else:
            it["category"], it["who"] = V1_SECTION_MAP.get(sec, "personal.other" if sec.startswith("personal") else "work.other"), None
        it.setdefault("priority", None)
        it.setdefault("inferred", None)
        items.append(it)
    out["items"] = items
    return out


def load(path: Path) -> TodoFile:
    return TodoFile.model_validate(upgrade(json.loads(Path(path).read_text())))


def save(path: Path, todo: TodoFile, *, read_rev: int | None = None) -> TodoFile:
    """Write atomically. `read_rev` is the rev the caller loaded (defaults to todo.rev); a different rev on disk raises."""
    path = Path(path)
    expected = todo.rev if read_rev is None else read_rev
    if path.exists():
        on_disk = json.loads(path.read_text()).get("rev")
        if on_disk != expected:
            raise RevConflict(f"{path} is at rev {on_disk}, expected {expected}; re-read before writing")
    todo.rev = expected + 1
    todo.updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    data = todo.model_dump(mode="json")
    if not data.get("conflicts"):
        data.pop("conflicts", None)  # keep the file unchanged until there is something to show
    for it in data["items"]:  # keep optional event fields off the file when unset (item nulls like due stay explicit)
        it["history"] = [{k: v for k, v in e.items() if not (k in ("ref", "detail", "via") and v in (None, ""))} for e in it["history"]]
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    return todo
