"""Code-native vector PDF renderer for the reMarkable Paper Pro (11.8", 2160x1620 @ 229 PPI, 3:4).

Two design directions share one layout engine:
  ledger — structured sans, numbered sections, dot-grid answer boxes, cool blue accent.
  margin — editorial serif, prompts in a left margin column, ruled writing lines, warm accent.

Rules: fixed type sizes (never shrink to fit); answer boxes have minimum sizes; overflow drops
optional blocks (priority 3, then 2) instead of compressing. Every input is registered in a
field manifest with page-relative bounding boxes so ingestion can route ink to prompts.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from ..config import REPO_ROOT
from ..models import Block, DocSpec

PAGE_PORTRAIT = (509.0, 679.0)  # pt; 3:4, fills the Paper Pro screen
TEMPLATE_VERSION = "layout-2"
BAND_H, VIG_W, VIG_H = 85.0, 91.0, 108.0
LETTERHEAD_DIR = REPO_ROOT / "assets" / "letterhead"
FONT_DIR = REPO_ROOT / "assets" / "fonts"
_FONTS_DONE = False


def _fonts():
    global _FONTS_DONE
    if _FONTS_DONE:
        return
    for fam in ("IBMPlexSans", "IBMPlexSerif"):
        for w in ("Regular", "Italic", "Medium", "SemiBold", "Light"):
            pdfmetrics.registerFont(TTFont(f"{fam}-{w}", str(FONT_DIR / f"{fam}-{w}.ttf")))
    _FONTS_DONE = True


@dataclass
class Style:
    name: str
    body: str
    body_size: float
    leading: float
    label: str
    label_size: float
    title: str
    title_size: float
    prompt_font: str
    prompt_size: float
    accent: Color
    ink: Color = field(default_factory=lambda: HexColor("#1A1A1A"))
    muted: Color = field(default_factory=lambda: HexColor("#5E5E5E"))
    faint: Color = field(default_factory=lambda: HexColor("#B4B4B4"))
    rule: Color = field(default_factory=lambda: HexColor("#8A8A8A"))
    margins: tuple = (44.0, 34.0, 30.0, 34.0)  # left (toolbar side), top, right, bottom
    line_gap: float = 27.0  # handwriting line pitch ≈ 9.5 mm
    label_col: float = 0.0  # margin direction puts prompt text in a left column
    box_texture: str = "dots"  # dots | lines


STYLES = {
    "ledger": Style("ledger", "IBMPlexSans-Regular", 10.5, 14.5, "IBMPlexSans-SemiBold", 7.6,
                    "IBMPlexSans-SemiBold", 21, "IBMPlexSans-Medium", 10.5, HexColor("#1E5A85"),
                    box_texture="dots"),
    "margin": Style("margin", "IBMPlexSerif-Regular", 11, 15.5, "IBMPlexSans-Medium", 7.4,
                    "IBMPlexSerif-Medium", 23, "IBMPlexSerif-Italic", 10.5, HexColor("#A4442C"),
                    label_col=132.0, box_texture="lines"),
}

TODO_INDENT = 20  # width of each box column in a to-do row


def _todo_reserve(it, size: float = 12.0) -> float:
    """Right-hand space kept free in a to-do row: the misread box and the due/carried/category note."""
    meta = pdfmetrics.stringWidth(it.meta[:28], "IBMPlexSerif-Regular", size - 2.5) + 8 if it.meta else 0
    return (58 if "misread" in it.boxes else 0) + max(meta, 64 if it.meta else 0)


def _todo_metrics(b, s) -> tuple[float, float, float, float, float]:
    """(font size, leading, box size, box column width, row gap) for a to-do block."""
    if b.compact:
        return s.body_size - 2, s.leading - 5, 9.0, 17.0, 3.5
    return s.body_size, s.leading, 11.0, float(TODO_INDENT), 6.0


TODO_GUTTER = 16  # space between the two columns of a two-column to-do block

INPUT_HEIGHTS = {"rating5": 0, "check": 0, "choice": 26, "line": 34, "lines3": 3 * 27 + 8, "box_s": 86,
                 "box_m": 150, "sketch": 150, "ifthen": 2 * 30 + 6, "split2": 104}
WIDE_TYPES = {"box_m", "sketch", "split2"}


class Layout:
    def __init__(self, spec: DocSpec, style: Style, page_size=PAGE_PORTRAIT):
        self.spec, self.s, self.W, self.H = spec, style, *page_size
        ml, mt, mr, mb = style.margins
        self.x0, self.x1 = ml, self.W - mr
        self.top, self.bottom = mt, self.H - mb - 14  # leave footer band
        self.width = self.x1 - self.x0

    # ---------- measurement ----------
    def wrap(self, text, font, size, width):
        return simpleSplit(text or "", font, size, width) or [""]

    def title_h(self, first: bool) -> float:
        if not first:
            return 26
        lh = self.spec.letterhead
        if lh and lh.get("format") == "band":
            return BAND_H + 14 + 74
        if lh and lh.get("format") == "vignette":
            return VIG_H + 16
        return 74

    def block_h(self, b: Block) -> float:
        s, w = self.s, self.width
        head = 20 if b.title else 0
        if b.kind in ("paragraph", "status"):
            size = s.body_size if b.kind == "paragraph" else s.body_size - 1.5
            return head + len(self.wrap(b.text, s.body, size, w)) * (s.leading if b.kind == "paragraph" else s.leading - 2) + 8
        if b.kind == "todo":
            cols = self.todo_columns(b)
            return head + max((sum(h for _, h in col) for col in cols), default=0) + 6
        if b.kind in ("list", "schedule", "checklist"):
            h = head
            for it in b.items:
                tw = w - (80 if b.kind == "schedule" else 18)
                n = len(self.wrap(it.text, s.body, s.body_size, tw))
                meta = 1 if (it.meta and b.kind != "schedule") else 0
                h += (n + meta) * s.leading + 5
            return h + 6
        if b.kind == "passage":
            lines = self.wrap(b.text, "IBMPlexSerif-Italic", s.body_size, w - 24)
            return head + len(lines) * s.leading + 26
        if b.kind == "notes":
            return head + b.min_height
        if b.kind == "prompt":
            return self.prompt_h(b)
        raise ValueError(b.kind)

    def todo_row_h(self, b: Block, it, width: float) -> float:
        s = self.s
        size, lead, _, ind, gap = _todo_metrics(b, s)
        left = len([x for x in it.boxes if x != "misread"])
        n = len(self.wrap(it.text, s.body, size, width - ind * left - _todo_reserve(it, size)))
        return n * lead + gap + ((lead - 1 if b.compact else lead - 3) if it.note else 0)

    def todo_columns(self, b: Block) -> list[list[tuple[object, float]]]:
        """Rows split into columns: in order, the left column filled to about half the total height."""
        width = self.width if b.columns <= 1 else (self.width - TODO_GUTTER) / 2
        rows = [(it, self.todo_row_h(b, it, width)) for it in b.items]
        if b.columns <= 1:
            return [rows]
        total, acc, k = sum(h for _, h in rows), 0.0, 0
        while k < len(rows) and acc + rows[k][1] / 2 <= total / 2:
            acc += rows[k][1]
            k += 1
        k = max(1, k) if len(rows) > 1 else len(rows)
        return [rows[:k], rows[k:]]

    def prompt_text_width(self, b: Block) -> float:
        if b.input_type in ("rating5", "check"):
            return self.width - (150 if b.input_type == "rating5" else 22)
        if self.s.label_col and b.input_type not in WIDE_TYPES:
            return self.s.label_col - 12
        return self.width

    def prompt_h(self, b: Block) -> float:
        s = self.s
        tl = self.wrap(b.title or "", s.prompt_font, s.prompt_size, self.prompt_text_width(b))
        th = len(tl) * (s.prompt_size + 4)
        ref = 0
        if b.reference:
            ref = len(self.wrap(f"“{b.reference}”", "IBMPlexSerif-Italic", s.body_size - 1, self.width - 14)) * (s.leading - 1) + 6 + (11 if b.reference_label else 0)
        ih = INPUT_HEIGHTS[b.input_type]
        if b.input_type == "sketch":
            ih = max(ih, b.min_height)
        if b.input_type in ("rating5", "check"):
            return ref + max(th, 22) + 14
        if s.label_col and b.input_type not in WIDE_TYPES:
            return ref + max(th, ih) + 14
        return ref + th + 6 + ih + 14


@dataclass
class PageCtx:
    index: int
    fields: list = field(default_factory=list)
    blocks: list = field(default_factory=list)


def paginate(lay: Layout, blocks: list[Block], page_limit: int):
    """Greedy flow. Returns (pages[list[list[Block]]], dropped[list[Block]])."""
    dropped: list[Block] = []
    work = list(blocks)
    while True:
        pages, cur, y = [], [], lay.top + lay.title_h(True)
        for b in work:
            h = lay.block_h(b)
            if (y + h > lay.bottom or b.page_break_before) and cur:
                pages.append(cur)
                cur, y = [], lay.top + lay.title_h(False)
            cur.append(b)
            y += h
        if cur:
            pages.append(cur)
        if len(pages) > 1 and all(b.priority >= 3 for b in pages[-1]):
            # never spend a page on optional material alone (e.g. only a passage)
            for b in pages[-1]:
                work.remove(b)
                dropped.append(b)
            continue
        if len(pages) <= page_limit:
            return pages, dropped
        cand = [b for b in work if b.priority > 1]
        if not cand:
            return pages, dropped  # core alone exceeds limit: allow extra page rather than shrink
        victim = max(cand, key=lambda b: (b.priority, work.index(b)))
        work.remove(victim)
        dropped.append(victim)


class Renderer:
    def __init__(self, spec: DocSpec, direction: str = "ledger"):
        _fonts()
        self.spec, self.s = spec, STYLES[direction]
        self.direction = direction
        self.lay = Layout(spec, self.s)
        self._bookmarks: list[str] = []

    def render(self, out_pdf: Path) -> dict:
        lay, s, spec = self.lay, self.s, self.spec
        pages, dropped = paginate(lay, spec.blocks, spec.page_limit)
        # expand the last notes/sketch block on each page to fill free space
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        c = canvas.Canvas(str(out_pdf), pagesize=(lay.W, lay.H), pageCompression=1)
        c.setTitle(spec.title)
        c.setAuthor("rm-daily")
        c.setSubject(f"{spec.workspace_id} {spec.artifact_type} {spec.local_date} r{spec.revision}")
        c.setCreator(f"rm-daily {TEMPLATE_VERSION} {self.direction}")
        manifest_pages = []
        for pi, blocks in enumerate(pages):
            ctx = PageCtx(pi)
            y = self._page_header(c, pi, len(pages))
            free = lay.bottom - y - sum(lay.block_h(b) for b in blocks)
            fillers = [b for b in blocks if b.kind == "notes" or (b.kind == "prompt" and b.input_type == "sketch")]
            for b in blocks:
                extra = free if (fillers and b is fillers[-1] and free > 0) else 0
                y = self._block(c, b, y, ctx, extra)
                ctx.blocks.append({"module": b.module, "kind": b.kind, "prompt_id": b.prompt_id or None,
                                   "priority": b.priority, "reason": b.reason,
                                   "evidence": [e.model_dump() for e in b.evidence + [e for it in b.items for e in it.evidence]],
                                   "refs": b.refs})
            page_key = f"{spec.artifact_id}:p{pi + 1}"
            self._footer(c, pi, len(pages), page_key)
            c.showPage()
            manifest_pages.append({"page_index": pi, "page_key": page_key, "fields": ctx.fields, "blocks": ctx.blocks})
        c.save()
        pdf_bytes = out_pdf.read_bytes()
        return {
            "manifest_version": 1, "workspace_id": spec.workspace_id, "artifact_id": spec.artifact_id,
            "artifact_type": spec.artifact_type, "local_date": spec.local_date, "revision": spec.revision,
            "template_version": f"{TEMPLATE_VERSION}/{self.direction}", "as_of": spec.as_of, "profile": spec.profile,
            "page_size_pt": [lay.W, lay.H], "composer": spec.composer,
            "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(), "pages": manifest_pages,
            "dropped_modules": [{"module": b.module, "prompt_id": b.prompt_id or None, "priority": b.priority} for b in dropped],
        }

    # ---------- chrome ----------
    def _page_header(self, c, pi, n) -> float:
        lay, s, spec = self.lay, self.s, self.spec
        y = lay.top
        if pi != 0:
            c.setFillColor(s.muted)
            c.setFont(s.label, s.label_size)
            c.drawString(lay.x0, lay.H - (y + 8), _track(f"{spec.title}  ·  continued"))
            c.setStrokeColor(s.faint)
            c.setLineWidth(0.5)
            c.line(lay.x0, lay.H - (y + 16), lay.x1, lay.H - (y + 16))
            return y + lay.title_h(False)
        lh = spec.letterhead or {}
        fmt = lh.get("format")
        text_w = lay.width
        credit = f"{lh.get('caption', '')} · {lh.get('credit', '')}" if lh else ""
        if fmt == "band":
            c.drawImage(str(LETTERHEAD_DIR / lh["file"]), lay.x0, lay.H - (y + BAND_H), lay.width, BAND_H)
            c.setFillColor(s.muted)
            c.setFont("IBMPlexSerif-Italic", 6.4)
            cap = credit
            while pdfmetrics.stringWidth(cap, "IBMPlexSerif-Italic", 6.4) > lay.width and len(cap) > 10:
                cap = cap[:-4] + "…"
            c.drawRightString(lay.x1, lay.H - (y + BAND_H + 9), cap)
            y += BAND_H + 14
        elif fmt == "vignette":
            vx = lay.x1 - VIG_W
            c.drawImage(str(LETTERHEAD_DIR / lh["file"]), vx, lay.H - (y + VIG_H), VIG_W, VIG_H)
            c.setStrokeColor(s.faint)
            c.setLineWidth(0.4)
            c.rect(vx, lay.H - (y + VIG_H), VIG_W, VIG_H, stroke=1, fill=0)
            text_w = lay.width - VIG_W - 16
        c.setFillColor(s.accent)
        c.setFont(s.label, s.label_size)
        kind = {"briefing": "DAILY BRIEFING", "morning": "MORNING", "evening": "EVENING", "todo": "TO-DO"}[spec.artifact_type]
        c.drawString(lay.x0, lay.H - (y + 8), _track(kind))
        c.setFillColor(s.ink)
        c.setFont(s.title, s.title_size)
        c.drawString(lay.x0, lay.H - (y + 8 + s.title_size + 6), spec.title)
        ty = y + 8 + s.title_size + 24
        if spec.subtitle:
            c.setFillColor(s.muted)
            c.setFont(s.body, s.body_size - 0.5)
            for ln in lay.wrap(spec.subtitle, s.body, s.body_size - 0.5, text_w)[:2]:
                c.drawString(lay.x0, lay.H - ty, ln)
                ty += s.leading - 1
        if fmt == "vignette":
            c.setFillColor(s.muted)
            c.setFont("IBMPlexSerif-Italic", 6.6)
            ty += 4
            for ln in lay.wrap(credit, "IBMPlexSerif-Italic", 6.6, text_w)[:3]:
                c.drawString(lay.x0, lay.H - ty, ln)
                ty += 8.5
            rule_y = y + VIG_H + 8
        else:
            rule_y = y + 66
        c.setStrokeColor(s.ink)
        c.setLineWidth(1.2 if self.direction == "ledger" else 0.6)
        c.line(lay.x0, lay.H - rule_y, lay.x1, lay.H - rule_y)
        return lay.top + lay.title_h(True)

    def _footer(self, c, pi, n, page_key):
        lay, s, spec = self.lay, self.s, self.spec
        c.setFillColor(s.faint)
        c.setFont("IBMPlexSans-Regular", 6.2)
        ident = f"{spec.workspace_id} · {spec.artifact_type} · {spec.local_date} · r{spec.revision} · {TEMPLATE_VERSION}/{self.direction} · {page_key.split(':')[0]}"
        c.drawString(lay.x0, 18, ident)
        c.drawRightString(lay.x1, 18, f"{pi + 1} / {n}")

    # ---------- blocks ----------
    def _section_title(self, c, b, y) -> float:
        lay, s = self.lay, self.s
        c.setFillColor(s.accent if self.direction == "ledger" else s.muted)
        c.setFont(s.label, s.label_size)
        c.drawString(lay.x0, lay.H - (y + 9), _track(b.title.upper()))
        if self.direction == "ledger":
            c.setStrokeColor(s.faint)
            c.setLineWidth(0.4)
            tw = pdfmetrics.stringWidth(_track(b.title.upper()), s.label, s.label_size)
            c.line(lay.x0 + tw + 6, lay.H - (y + 6.5), lay.x1, lay.H - (y + 6.5))
        return y + 20

    def _block(self, c, b: Block, y: float, ctx: PageCtx, extra: float) -> float:
        lay, s = self.lay, self.s
        if b.bookmark:  # an entry in the tablet's table of contents
            key = f"bm{len(self._bookmarks)}"
            self._bookmarks.append(key)
            c.bookmarkPage(key)
            c.addOutlineEntry(b.bookmark, key, level=0)
        if b.kind == "prompt":
            return self._prompt(c, b, y, ctx, extra)
        if b.title:
            y = self._section_title(c, b, y)
        if b.kind in ("paragraph", "status"):
            size = s.body_size if b.kind == "paragraph" else s.body_size - 1.5
            lead = s.leading if b.kind == "paragraph" else s.leading - 2
            c.setFillColor(s.ink if b.kind == "paragraph" else s.muted)
            c.setFont(s.body, size)
            for ln in lay.wrap(b.text, s.body, size, lay.width):
                c.drawString(lay.x0, lay.H - (y + size), ln)
                y += lead
            return y + 8
        if b.kind == "todo":
            size, lead, box, ind, gap = _todo_metrics(b, s)
            cols = lay.todo_columns(b)
            cw = lay.width if len(cols) == 1 else (lay.width - TODO_GUTTER) / 2
            y_end = y
            for ci, col in enumerate(cols):
                x0 = lay.x0 + ci * (cw + TODO_GUTTER)
                if b.labels and col:  # captions above the box column, e.g. "priority  done"
                    c.setFillColor(s.muted)
                    c.setFont("IBMPlexSans-Regular", 6.2 if not b.compact else 5.6)
                    for k, lab in enumerate(b.labels):
                        c.drawCentredString(x0 + box / 2 + k * ind, lay.H - (y - 2), lab)
                yy = y
                for it, _h in col:
                    yy = self._todo_item(c, b, it, yy, ctx, x0, cw)
                y_end = max(y_end, yy)
            return y_end + 6
        if b.kind in ("list", "schedule", "checklist"):
            for ii, it in enumerate(b.items):
                y = self._item(c, b, it, ii, y, ctx)
            return y + 6
        if b.kind == "passage":
            c.setStrokeColor(s.accent)
            c.setLineWidth(1.4)
            lines = lay.wrap(b.text, "IBMPlexSerif-Italic", s.body_size, lay.width - 24)
            h = len(lines) * s.leading
            c.line(lay.x0 + 4, lay.H - (y + 2), lay.x0 + 4, lay.H - (y + h + 2))
            c.setFillColor(s.ink)
            c.setFont("IBMPlexSerif-Italic", s.body_size)
            for ln in lines:
                c.drawString(lay.x0 + 16, lay.H - (y + s.body_size), ln)
                y += s.leading
            c.setFillColor(s.muted)
            c.setFont("IBMPlexSans-Regular", 7.8)
            c.drawString(lay.x0 + 16, lay.H - (y + 11), b.attribution)
            return y + 26
        if b.kind == "notes":
            h = b.min_height + extra
            self._box(c, lay.x0, y, lay.width, h - 6, texture=s.box_texture)
            self._register(ctx, b.prompt_id or f"{b.module}.notes", "sketch", b.title, (lay.x0, y, lay.x1, y + h - 6), b)
            return y + h
        raise ValueError(b.kind)

    def _todo_item(self, c, b, it, y, ctx, x0=None, width=None) -> float:
        """One to-do row: a box per action on the left (prompt id todo.<id>.<box>), an optional small misread box on the right."""
        lay, s = self.lay, self.s
        size, lead, box, ind, gap = _todo_metrics(b, s)
        x0 = lay.x0 if x0 is None else x0
        width = lay.width if width is None else width
        x1 = x0 + width
        left = [x for x in it.boxes if x != "misread"]
        c.setStrokeColor(s.ink)
        c.setLineWidth(0.9 if not b.compact else 0.8)
        top = (lead - box) / 2 - 1.5
        for k, bxn in enumerate(left):
            bx = (x0 + k * ind, y + top, x0 + k * ind + box, y + top + box)
            c.rect(bx[0], lay.H - bx[3], box, box, stroke=1, fill=0)
            self._register(ctx, f"todo.{it.todo_id}.{bxn}", "check", f"{bxn}: {it.text}", bx, b)
        tw = width - ind * len(left) - _todo_reserve(it, size)
        y0 = y
        tx = x0 + ind * len(left)
        if "misread" in it.boxes:
            bx = (x1 - 9, y + 2.5, x1, y + 11.5)
            c.setStrokeColor(s.muted)
            c.setLineWidth(0.6)
            c.rect(bx[0], lay.H - bx[3], 9, 9, stroke=1, fill=0)
            c.setFillColor(s.muted)
            c.setFont("IBMPlexSans-Regular", 6.2)
            c.drawRightString(bx[0] - 3, lay.H - (y + 9.5), "misread?")
            self._register(ctx, f"todo.{it.todo_id}.misread", "check", f"misread: {it.text}", bx, b)
        for ln in lay.wrap(it.text, s.body, size, tw):
            c.setFillColor(s.ink)
            c.setFont(s.body, size)
            c.drawString(tx, lay.H - (y + size), ln)
            y += lead
        if it.meta:
            c.setFillColor(s.muted)
            c.setFont(s.body, size - 2.5)
            c.drawRightString(x1 - (58 if "misread" in it.boxes else 0), lay.H - (y0 + size), it.meta[:28])
        if it.note:
            c.setFillColor(s.muted)
            c.setFont("IBMPlexSerif-Italic", size - 2.5)
            note = it.note if it.note.startswith(("→", "↳", "follow-up")) else f"→ {it.note}"
            while pdfmetrics.stringWidth(note, "IBMPlexSerif-Italic", size - 2.5) > tw and len(note) > 8:
                note = note[:-2] + "…"
            c.drawString(tx, lay.H - (y + size - (1 if b.compact else 4)), note)
            y += lead - 1 if b.compact else lead - 3
        return y + gap

    def _item(self, c, b, it, ii, y, ctx) -> float:
        lay, s = self.lay, self.s
        if b.kind == "schedule":
            c.setFillColor(s.accent if it.flag == "act" else s.ink)
            c.setFont(s.label, s.body_size - 1)
            c.drawString(lay.x0, lay.H - (y + s.body_size), it.meta[:12])
            tx, tw = lay.x0 + 80, lay.width - 80
        else:
            tx, tw = lay.x0 + 18, lay.width - 18
            if b.kind == "checklist":
                bx = (lay.x0, y + 1.5, lay.x0 + 11, y + 12.5)
                c.setStrokeColor(s.ink)
                c.setLineWidth(0.9)
                c.rect(bx[0], lay.H - bx[3], 11, 11, stroke=1, fill=0)
                pid = it.meta if it.meta.startswith(("briefing.", "task.", "todo.")) else f"{b.module}.item{ii + 1}"
                self._register(ctx, pid, "check", it.text, bx, b)
            else:
                c.setFillColor(s.accent if it.flag else s.muted)
                c.circle(lay.x0 + 3.5, lay.H - (y + s.body_size - 3.5), 1.8 if not it.flag else 2.6, stroke=0, fill=1)
        lines = lay.wrap(it.text, s.body, s.body_size, tw)
        for k, ln in enumerate(lines):
            c.setFillColor(s.ink)
            c.setFont(s.body if not (b.kind == "schedule" and k == 0) else s.label.replace("SemiBold", "Medium"), s.body_size)
            c.drawString(tx, lay.H - (y + s.body_size), ln)
            y += s.leading
        if it.meta and b.kind != "schedule" and b.kind != "checklist":
            c.setFillColor(s.muted)
            c.setFont(s.body, s.body_size - 1.5)
            c.drawString(tx, lay.H - (y + s.body_size - 2), it.meta[:100])
            y += s.leading
        return y + 5

    def _prompt(self, c, b: Block, y, ctx, extra) -> float:
        lay, s = self.lay, self.s
        if b.reference:
            if b.reference_label:
                c.setFillColor(s.muted)
                c.setFont("IBMPlexSans-Regular", 7.4)
                c.drawString(lay.x0 + 14, lay.H - (y + 7.4), b.reference_label)
                y += 11
            c.setFillColor(s.muted)
            c.setFont("IBMPlexSerif-Italic", s.body_size - 1)
            for ln in lay.wrap(f"“{b.reference}”", "IBMPlexSerif-Italic", s.body_size - 1, lay.width - 14):
                c.drawString(lay.x0 + 14, lay.H - (y + s.body_size - 1), ln)
                y += s.leading - 1
            c.setStrokeColor(s.faint)
            c.setLineWidth(1)
            c.line(lay.x0 + 5, lay.H - (y - 2), lay.x0 + 5, lay.H - (y - (s.leading - 1) * 1 - 2))
            y += 6
        tw = lay.prompt_text_width(b)
        lines = lay.wrap(b.title, s.prompt_font, s.prompt_size, tw)
        c.setFillColor(s.ink)
        c.setFont(s.prompt_font, s.prompt_size)
        ty = y
        for ln in lines:
            c.drawString(lay.x0, lay.H - (ty + s.prompt_size), ln)
            ty += s.prompt_size + 4
        th = ty - y
        t = b.input_type
        if t == "rating5":
            cx0 = lay.x1 - 140
            opts = []
            for k in range(5):
                cx = cx0 + k * 28 + 10
                cy = y + 8
                c.setStrokeColor(s.ink)
                c.setLineWidth(0.8)
                c.circle(cx, lay.H - cy, 9, stroke=1, fill=0)
                c.setFillColor(s.muted)
                c.setFont("IBMPlexSans-Regular", 6.5)
                c.drawCentredString(cx, lay.H - (cy + 2.3), str(k + 1))
                opts.append({"value": k + 1, "bbox": [cx - 11, cy - 11, cx + 11, cy + 11]})
            self._register(ctx, b.prompt_id, t, b.title, (cx0 - 4, y - 4, lay.x1, y + 22), b, opts)
            return y + max(th, 22) + 14
        if t == "check":
            bx = (lay.x1 - 14, y + 1, lay.x1 - 2, y + 13)
            c.setStrokeColor(s.ink)
            c.rect(bx[0], lay.H - bx[3], 12, 12, stroke=1, fill=0)
            self._register(ctx, b.prompt_id, t, b.title, bx, b)
            return y + max(th, 22) + 14
        if s.label_col and t not in WIDE_TYPES:
            ix, iy, iw = lay.x0 + s.label_col, y - 4, lay.width - s.label_col
            bottom = y + max(th, INPUT_HEIGHTS[t])
        else:
            ix, iy, iw = lay.x0, y + th + 6, lay.width
            bottom = iy + INPUT_HEIGHTS[t] + (max(0, b.min_height - INPUT_HEIGHTS[t]) if t == "sketch" else 0)
        bottom += extra
        self._input(c, b, t, ix, iy, iw, bottom - iy, ctx)
        return bottom + 14

    def _input(self, c, b, t, x, y, w, h, ctx):
        lay, s = self.lay, self.s
        c.setStrokeColor(s.rule)
        c.setLineWidth(0.6)
        bbox = (x, y, x + w, y + h)
        opts = None
        if t in ("line", "lines3"):
            n = 1 if t == "line" else 3
            for k in range(n):
                ly = y + (k + 1) * 27
                if t == "lines3":
                    c.setFillColor(s.muted)
                    c.setFont("IBMPlexSans-Regular", 7)
                    c.drawString(x, lay.H - (ly - 3), f"{k + 1}")
                c.line(x + (10 if t == "lines3" else 0), lay.H - ly, x + w, lay.H - ly)
        elif t == "ifthen":
            for k, word in enumerate(("If", "then I will")):
                ly = y + (k + 1) * 30
                c.setFillColor(s.muted)
                c.setFont(s.prompt_font, s.prompt_size - 1)
                c.drawString(x, lay.H - (ly - 4), word)
                off = pdfmetrics.stringWidth(word, s.prompt_font, s.prompt_size - 1) + 6
                c.line(x + off, lay.H - ly, x + w, lay.H - ly)
        elif t == "choice":
            opts, cx = [], x
            for o in b.options:
                c.setStrokeColor(s.ink)
                c.setLineWidth(0.8)
                c.rect(cx, lay.H - (y + 16), 11, 11, stroke=1, fill=0)
                c.setFillColor(s.ink)
                c.setFont(s.body, s.body_size - 0.5)
                c.drawString(cx + 16, lay.H - (y + 14.5), o)
                ow = 16 + pdfmetrics.stringWidth(o, s.body, s.body_size - 0.5) + 18
                opts.append({"value": o, "bbox": [cx - 2, y + 3, cx + ow - 6, y + 19]})
                cx += ow
            bbox = (x, y, x + w, y + 22)
        elif t in ("box_s", "box_m", "sketch"):
            self._box(c, x, y, w, h, texture=("none" if t == "sketch" and self.direction == "margin" else s.box_texture))
        elif t == "split2":
            self._box(c, x, y, w, h, texture=s.box_texture, skip_top=18)
            c.setStrokeColor(s.rule)
            c.line(x + w / 2, lay.H - (y + 6), x + w / 2, lay.H - (y + h - 6))
            c.setFillColor(s.muted)
            c.setFont(s.label, s.label_size - 0.4)
            labels = b.labels or ["", ""]
            c.drawString(x + 8, lay.H - (y + 12), _track(labels[0].upper()))
            c.drawString(x + w / 2 + 8, lay.H - (y + 12), _track(labels[1].upper()))
            opts = [{"value": labels[0], "bbox": [x, y, x + w / 2, y + h]}, {"value": labels[1], "bbox": [x + w / 2, y, x + w, y + h]}]
        self._register(ctx, b.prompt_id, t, b.title, bbox, b, opts)

    def _box(self, c, x, y, w, h, texture="dots", skip_top=0):
        lay, s = self.lay, self.s
        c.setStrokeColor(s.rule)
        c.setLineWidth(0.6)
        c.roundRect(x, lay.H - (y + h), w, h, 3, stroke=1, fill=0)
        if texture == "dots":
            c.setFillColor(s.faint)
            step = 13.5
            yy = y + step + skip_top
            while yy < y + h - 4:
                xx = x + step
                while xx < x + w - 4:
                    c.circle(xx, lay.H - yy, 0.45, stroke=0, fill=1)
                    xx += step
                yy += step
        elif texture == "lines":
            c.setStrokeColor(s.faint)
            c.setLineWidth(0.4)
            yy = y + 27 + skip_top
            while yy < y + h - 6:
                c.line(x + 8, lay.H - yy, x + w - 8, lay.H - yy)
                yy += 27

    def _register(self, ctx, prompt_id, input_type, label, bbox, b, options=None):
        x0, y0, x1, y1 = bbox
        W, H = self.lay.W, self.lay.H
        ctx.fields.append({
            "prompt_id": prompt_id, "input_type": input_type, "label": label, "module": b.module,
            "bbox_pt": [round(v, 1) for v in bbox],
            "bbox_norm": [round(x0 / W, 4), round(y0 / H, 4), round(x1 / W, 4), round(y1 / H, 4)],
            "options": options, "reference": b.reference or None, "refs": b.refs,
        })


def _track(s: str) -> str:
    return s  # letter-spacing via charSpace is not portable across viewers; keep plain caps


def render_doc(spec: DocSpec, out_pdf: Path, direction: str = "ledger") -> dict:
    manifest = Renderer(spec, direction).render(out_pdf)
    out_pdf.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    return manifest


def render_previews(pdf: Path, out_dir: Path, scale: float = 2160 / 679) -> list[Path]:
    """Rasterize at Paper Pro native resolution (1620x2160 portrait)."""
    import pypdfium2 as pdfium

    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(pdf))
    paths = []
    for i in range(len(doc)):
        img = doc[i].render(scale=scale).to_pil()
        p = out_dir / f"{pdf.stem}.p{i + 1}.png"
        img.save(p)
        paths.append(p)
    return paths
