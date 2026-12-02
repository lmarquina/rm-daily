"""Document specification produced by the composer and consumed by the renderer."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

InputType = Literal["rating5", "check", "choice", "line", "lines3", "box_s", "box_m", "sketch", "ifthen", "split2"]


class Evidence(BaseModel):
    """Why something is on the page. Points at source records / observations / memory items."""

    kind: Literal["source_record", "observation", "memory_item", "rule", "config"]
    ref: str
    note: str = ""


class Item(BaseModel):
    text: str
    meta: str = ""  # time, location, due date…
    flag: Literal["act", "warn", ""] = ""
    evidence: list[Evidence] = Field(default_factory=list)
    origin: Literal["user_stated", "model_interpretation", ""] = ""  # for printed tasks: whose words the text is
    # todo blocks: the to-do item id and which boxes to print, in order (e.g. ["done", "misread"] or ["today", "done"])
    todo_id: str = ""
    boxes: list[str] = Field(default_factory=list)
    note: str = ""  # latest handwritten status note, printed small under the item
    base: dict = Field(default_factory=dict)  # to-do item state as printed (status/due/priority): the merge base for ink


class Block(BaseModel):
    kind: Literal["paragraph", "list", "schedule", "checklist", "prompt", "passage", "notes", "status", "todo"]
    module: str  # module id, e.g. "meetings", "checkin"
    title: str = ""
    priority: int = 1  # 1 = core (never dropped), 2 = useful, 3 = optional
    reason: str = ""  # why this module was included (recorded in manifest)
    page_break_before: bool = False  # start this block on a new page
    columns: int = 1  # todo blocks: 1 or 2 columns of rows
    compact: bool = False  # todo blocks: smaller type, tighter rows, smaller boxes
    bookmark: str = ""  # PDF outline entry (the tablet's table of contents) pointing at this block
    evidence: list[Evidence] = Field(default_factory=list)
    # paragraph / status
    text: str = ""
    # list / schedule / checklist
    items: list[Item] = Field(default_factory=list)
    # prompt
    prompt_id: str = ""
    input_type: InputType | None = None
    options: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    reference: str = ""  # a quoted prior answer shown above the field (user's own words, verbatim)
    reference_label: str = ""  # e.g. "You wrote, Sun evening" — outside the quotation
    refs: list[str] = Field(default_factory=list)  # observation/memory ids referenced
    # passage
    passage_id: str = ""
    attribution: str = ""
    # notes
    min_height: float = 120


class DocSpec(BaseModel):
    workspace_id: str
    artifact_type: Literal["briefing", "morning", "evening", "todo"]
    artifact_id: str
    local_date: str
    revision: int = 1
    title: str
    subtitle: str = ""
    as_of: str
    page_limit: int = 2
    profile: str = "prod"
    blocks: list[Block]
    composer: str = "deterministic"  # or claude_cli:<model>
    letterhead: dict | None = None  # gallery entry (file, format, caption, credit, id)
