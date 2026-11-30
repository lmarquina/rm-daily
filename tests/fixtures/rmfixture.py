"""FIXTURE generator: synthetic reMarkable v6 .rm pages and .rmdoc-style archives.

Text "handwriting" is drawn as strokes along font glyph outlines. This exercises parsing, rendering,
routing and extraction code paths; it is NOT evidence that real handwriting works.
"""
from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path

from rmscene import scene_items as si
from rmscene.crdt_sequence import CrdtSequenceItem
from rmscene.scene_stream import (AuthorIdsBlock, MigrationInfoBlock, PageInfoBlock, SceneGroupItemBlock, SceneLineItemBlock,
                                  SceneTreeBlock, TreeNodeBlock, write_blocks)
from rmscene.tagged_block_common import CrdtId, LwwValue

UNITS_PER_PT = 226 / 72
PAGE_W = 509.0
FONT = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "IBMPlexSans-Regular.ttf"


def pt_to_units(x_pt: float, y_pt: float) -> tuple[float, float]:
    return (x_pt - PAGE_W / 2) * UNITS_PER_PT, y_pt * UNITS_PER_PT


def _line(points_pt, tool=si.Pen.FINELINER_2, color=si.PenColor.BLACK, width=8):
    pts = []
    for x, y in points_pt:
        ux, uy = pt_to_units(x, y)
        pts.append(si.Point(x=ux, y=uy, speed=10, direction=0, width=width, pressure=100))
    return si.Line(color=color, tool=tool, points=pts, thickness_scale=1.0, starting_length=0.0)


def text_strokes(text: str, x_pt: float, baseline_pt: float, size_pt: float = 14.0) -> list[list[tuple[float, float]]]:
    """Glyph outlines → polylines in page points (fixture 'handwriting')."""
    from fontTools.pens.recordingPen import RecordingPen
    from fontTools.ttLib import TTFont

    f = TTFont(str(FONT))
    gs, cmap, upm = f.getGlyphSet(), f.getBestCmap(), f["head"].unitsPerEm
    hmtx = f["hmtx"]
    s = size_pt / upm
    strokes, cx = [], x_pt
    for ch in text:
        g = cmap.get(ord(ch))
        if g is None:
            cx += size_pt * 0.5
            continue
        pen = RecordingPen()
        gs[g].draw(pen)
        cur, start = [], None
        for op, args in pen.value:
            if op == "moveTo":
                if cur:
                    strokes.append(cur)
                start = args[0]
                cur = [(cx + start[0] * s, baseline_pt - start[1] * s)]
            elif op in ("lineTo",):
                p = args[0]
                cur.append((cx + p[0] * s, baseline_pt - p[1] * s))
            elif op in ("qCurveTo", "curveTo"):
                for p in args:
                    if p is not None:
                        cur.append((cx + p[0] * s, baseline_pt - p[1] * s))
            elif op in ("closePath", "endPath"):
                if cur and start:
                    cur.append((cx + start[0] * s, baseline_pt - start[1] * s))
                    strokes.append(cur)
                cur = []
        if cur:
            strokes.append(cur)
        cx += hmtx[g][0] * s
    return strokes


def page_rm(lines: list[si.Line]) -> bytes:
    author = uuid.UUID(int=1)
    blocks = [
        AuthorIdsBlock(author_uuids={1: author}),
        MigrationInfoBlock(migration_id=CrdtId(1, 1), is_device=True),
        PageInfoBlock(loads_count=1, merges_count=0, text_chars_count=0, text_lines_count=0),
        SceneTreeBlock(tree_id=CrdtId(0, 11), node_id=CrdtId(0, 0), is_update=True, parent_id=CrdtId(0, 1)),
        TreeNodeBlock(si.Group(node_id=CrdtId(0, 1))),
        TreeNodeBlock(si.Group(node_id=CrdtId(0, 11), label=LwwValue(CrdtId(0, 12), "Layer 1"))),
        SceneGroupItemBlock(parent_id=CrdtId(0, 1), item=CrdtSequenceItem(item_id=CrdtId(0, 13), left_id=CrdtId(0, 0), right_id=CrdtId(0, 0),
                                                                          deleted_length=0, value=CrdtId(0, 11))),
    ]
    prev = CrdtId(0, 0)
    for k, ln in enumerate(lines):
        iid = CrdtId(1, 100 + k)
        blocks.append(SceneLineItemBlock(parent_id=CrdtId(0, 11), item=CrdtSequenceItem(item_id=iid, left_id=prev, right_id=CrdtId(0, 0),
                                                                                        deleted_length=0, value=ln)))
        prev = iid
    buf = io.BytesIO()
    write_blocks(buf, blocks, options={"version": "3.1"})
    return buf.getvalue()


def write_text(text, x, baseline, size=14.0, color=si.PenColor.BLACK):
    return [_line(s, color=color, width=6) for s in text_strokes(text, x, baseline, size)]


def checkmark(bbox_pt):
    x0, y0, x1, y1 = bbox_pt
    return [_line([(x0 + 2, (y0 + y1) / 2), ((x0 + x1) / 2 - 1, y1 - 2), (x1 + 3, y0 - 3)], width=10)]


def circle(cx, cy, r=10):
    import math

    return [_line([(cx + r * math.cos(t / 20 * 2 * math.pi), cy + r * math.sin(t / 20 * 2 * math.pi)) for t in range(21)], width=8)]


def eraser_over(bbox_pt):
    x0, y0, x1, y1 = bbox_pt
    pts, y, flip = [], y0, False
    while y <= y1:
        pts += [(x1, y), (x0, y)] if flip else [(x0, y), (x1, y)]
        y += 3
        flip = not flip
    return [_line(pts, tool=si.Pen.ERASER, width=40)]


def archive(doc_id: str, pdf_bytes: bytes, pages: list[dict], out: Path) -> Path:
    """pages: [{id, idx, redir|None, rm: bytes|None, deleted: bool}] → zip like `rmapi get`."""
    content = {"fileType": "pdf", "formatVersion": 2, "orientation": "portrait",
               "cPages": {"pages": [{"id": p["id"], "idx": {"timestamp": "1:2", "value": p["idx"]},
                                     **({"redir": {"timestamp": "1:2", "value": p["redir"]}} if p.get("redir") is not None else {}),
                                     **({"deleted": {"timestamp": "1:2", "value": 1}} if p.get("deleted") else {})} for p in pages]}}
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(f"{doc_id}.content", json.dumps(content))
        z.writestr(f"{doc_id}.metadata", json.dumps({"visibleName": "fixture", "type": "DocumentType"}))
        z.writestr(f"{doc_id}.pdf", pdf_bytes)
        for p in pages:
            if p.get("rm") is not None:
                z.writestr(f"{doc_id}/{p['id']}.rm", p["rm"])
    return out
