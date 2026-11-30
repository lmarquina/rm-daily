"""Render reMarkable v6 ink over the source PDF page (annotated page images for the model).

Coordinate model (from rm-mcp render.py / scriptorium, MIT; to be verified against a tablet export):
ink units are 226 per inch; on a PDF page x=0 is the horizontal centre and y=0 the top.
Eraser strokes are painted in paper colour in drawing order, so erased ink does not reappear.
"""
from __future__ import annotations

import io
from pathlib import Path

import pymupdf

UNITS_PER_PT = 226 / 72
PAPER = (1, 1, 1)
COLORS = {0: (0, 0, 0), 1: (144, 144, 144), 2: (255, 255, 255), 3: (250, 231, 25), 4: (145, 218, 113),
          5: (192, 127, 210), 6: (48, 74, 224), 7: (194, 49, 50), 8: (125, 125, 125), 9: (250, 231, 25),
          10: (145, 218, 113), 11: (116, 210, 232), 12: (192, 127, 210), 13: (250, 231, 25)}
HIGHLIGHTERS = {5: 0.35, 18: 0.35, 23: 0.2}
ERASERS = {6, 8}
PENCILS = {1: 0.3, 14: 0.3, 7: 0.2, 13: 0.2}


def read_scene(rm_bytes: bytes):
    from rmscene import read_tree

    return read_tree(io.BytesIO(rm_bytes))


def _items(group):
    from rmscene import scene_items as si

    for child in group.children.values():
        if isinstance(child, si.Group):
            if child.visible is not None and child.visible.value is False:
                continue
            yield from _items(child)
        elif child is not None:
            yield child


def scene_stats(rm_bytes: bytes | None) -> dict:
    if not rm_bytes:
        return {"strokes": 0, "erasers": 0, "text": False, "bbox_pt": None}
    from rmscene import scene_items as si

    tree = read_scene(rm_bytes)
    n = e = 0
    xs, ys = [], []
    for it in _items(tree.root):
        if isinstance(it, si.Line) and it.points:
            if int(it.tool) in ERASERS:
                e += 1
            else:
                n += 1
                xs += [p.x for p in it.points]
                ys += [p.y for p in it.points]
    bbox = [min(xs) / UNITS_PER_PT, min(ys) / UNITS_PER_PT, max(xs) / UNITS_PER_PT, max(ys) / UNITS_PER_PT] if xs else None
    return {"strokes": n, "erasers": e, "text": tree.root_text is not None, "bbox_units_centered": bbox}


def draw_ink(page: pymupdf.Page, rm_bytes: bytes) -> int:
    from rmscene import scene_items as si

    tree = read_scene(rm_bytes)
    ox = page.rect.width / 2  # x=0 is page centre
    count = 0
    for it in _items(tree.root):
        if isinstance(it, si.GlyphRange):  # PDF text highlight
            col = tuple(c / 255 for c in (it.color_rgba[:3] if it.color_rgba is not None else COLORS[3]))
            for r in it.rectangles:
                rect = pymupdf.Rect(ox + r.x / UNITS_PER_PT, r.y / UNITS_PER_PT,
                                    ox + (r.x + r.w) / UNITS_PER_PT, (r.y + r.h) / UNITS_PER_PT)
                page.draw_rect(rect, color=None, fill=col, fill_opacity=0.35, width=0)
            continue
        if not isinstance(it, si.Line) or not it.points:
            continue
        tool = int(it.tool)
        if tool in ERASERS:
            color, opacity = PAPER, 1.0
        else:
            rgb = tuple(it.color_rgba[:3]) if getattr(it, "color_rgba", None) is not None else COLORS.get(int(it.color), (0, 0, 0))
            light = PENCILS.get(tool, 0.0)
            color = tuple((c + (255 - c) * light) / 255 for c in rgb)
            opacity = HIGHLIGHTERS.get(tool, 1.0)
        pts = [pymupdf.Point(ox + p.x / UNITS_PER_PT, p.y / UNITS_PER_PT) for p in it.points]
        widths = sorted(max(p.width / 4 / UNITS_PER_PT, 0.45) for p in it.points)
        w = widths[len(widths) // 2] * (3.0 if tool in ERASERS else 1.0)
        shape = page.new_shape()
        if len(pts) == 1:
            shape.draw_line(pts[0], pts[0])
        else:
            shape.draw_polyline(pts)
        shape.finish(color=color, width=w, lineCap=1, lineJoin=1, closePath=False, stroke_opacity=opacity)
        shape.commit()
        count += 1
    return count


def render_annotated(pdf_bytes: bytes | None, pdf_page: int | None, rm_bytes: bytes | None,
                     page_size_pt=(509.0, 679.0), out_png: Path | None = None, out_pdf: Path | None = None,
                     dpi_scale: float = 2160 / 679) -> dict:
    """Compose one annotated page. Returns stats; writes PNG at Paper Pro native res and/or a 1-page PDF."""
    doc = pymupdf.open()
    if pdf_bytes is not None and pdf_page is not None:
        src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        doc.insert_pdf(src, from_page=pdf_page, to_page=pdf_page)
    else:
        doc.new_page(width=page_size_pt[0], height=page_size_pt[1])
    page = doc[0]
    n = draw_ink(page, rm_bytes) if rm_bytes else 0
    if out_png:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        page.get_pixmap(matrix=pymupdf.Matrix(dpi_scale, dpi_scale), alpha=False).save(str(out_png))
    if out_pdf:
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_pdf), garbage=3, deflate=True)
    return {"strokes_drawn": n}


def crop_field(png: Path, bbox_norm: list[float], out: Path, pad: float = 0.012) -> Path:
    from PIL import Image

    im = Image.open(png)
    W, H = im.size
    x0, y0, x1, y1 = bbox_norm
    box = (max(0, int((x0 - pad) * W)), max(0, int((y0 - pad) * H)), min(W, int((x1 + pad) * W)), min(H, int((y1 + pad) * H)))
    out.parent.mkdir(parents=True, exist_ok=True)
    im.crop(box).save(out)
    return out
