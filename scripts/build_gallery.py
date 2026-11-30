"""Build the letterhead gallery from CC0 Cleveland Museum of Art images (downloaded to var/gallery-dl/img).

Reproducible: crop boxes are fractions of the source image; tone mapping turns aged silk/paper to white
and keeps ink dark for e-ink. Output: assets/letterhead/<id>.png + assets/letterhead/gallery.json.
Run: uv run python scripts/build_gallery.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "var" / "gallery-dl"
OUT = ROOT / "assets" / "letterhead"
BAND = (1384, 270)  # 435 × 85 pt at ~229 dpi (Paper Pro)
VIG = (290, 344)  # 91 × 120 pt

# id: (format, focus box x0,y0,x1,y1 as fractions, themes)
PICKS = {
    113945: ("band", (0.145, 0.04, 0.97, 0.96), ["briefing", "morning", "mountains"]),
    130361: ("band", (0.00, 0.06, 0.62, 0.94), ["briefing", "mountains"]),
    142642: ("band", (0.00, 0.33, 1.00, 0.82), ["briefing", "morning"]),
    140443: ("band", (0.00, 0.28, 1.00, 0.62), ["briefing", "morning", "bamboo"]),
    143879: ("band", (0.045, 0.14, 0.955, 0.62), ["evening", "moon"]),
    86121: ("band", (0.05, 0.24, 0.95, 0.76), ["evening", "moon"]),
    160528: ("band", (0.00, 0.08, 1.00, 0.78), ["evening", "plum"]),
    145010: ("vignette", (0.02, 0.13, 0.98, 0.98), ["morning", "buddha"]),
    137219: ("vignette", (0.04, 0.42, 0.96, 0.98), ["morning", "monk"]),
    154051: ("vignette", (0.08, 0.30, 0.96, 0.98), ["morning", "briefing", "budai"]),
    149394: ("vignette", (0.04, 0.24, 0.96, 0.98), ["briefing", "budai"]),
    79581: ("vignette", (0.06, 0.52, 0.96, 0.99), ["morning", "bodhidharma"]),
    140450: ("vignette", (0.00, 0.00, 0.44, 1.00), ["briefing", "buddhist", "pagoda"]),
    148810: ("vignette", (0.12, 0.42, 0.88, 0.97), ["briefing", "landscape"]),
    130496: ("vignette", (0.02, 0.02, 0.98, 0.98), ["morning", "bamboo"]),
    147906: ("vignette", (0.02, 0.02, 0.98, 0.98), ["evening", "plum", "moon"]),
    149390: ("vignette", (0.10, 0.40, 0.95, 0.97), ["evening", "guanyin"]),
    146713: ("vignette", (0.05, 0.24, 0.95, 0.93), ["evening", "guanyin"]),
    128950: ("vignette", (0.05, 0.15, 0.95, 0.93), ["evening", "guanyin"]),
    152184: ("vignette", (0.07, 0.14, 0.93, 0.95), ["evening", "guanyin", "moon"]),
}


def fit_ratio(w, h, box, ratio):
    x0, y0, x1, y1 = box[0] * w, box[1] * h, box[2] * w, box[3] * h
    cx, cy, bw, bh = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
    if bw / bh > ratio:
        bw = bh * ratio
    else:
        bh = bw / ratio
    l, t = max(0, cx - bw / 2), max(0, cy - bh / 2)
    l, t = min(l, w - bw), min(t, h - bh)
    return int(l), int(t), int(l + bw), int(t + bh)


def tone(im: Image.Image) -> Image.Image:
    g = ImageOps.grayscale(im)
    hist = g.histogram()
    n = sum(hist)

    def pct(p):
        acc = 0
        for v, c in enumerate(hist):
            acc += c
            if acc >= n * p:
                return v
        return 255

    lo, hi = pct(0.01), pct(0.80)  # paper/silk ≈ upper body of histogram → white
    hi = max(hi, lo + 40)
    lut = [0 if v <= lo else 255 if v >= hi else int(((v - lo) / (hi - lo)) ** 1.15 * 255) for v in range(256)]
    return g.point(lut).filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))


def short_creator(s: str) -> str:
    return re.sub(r"\s*\(.*", "", s or "").strip()


def short_culture(cs) -> str:
    c = " ".join(cs or [])
    m = re.search(r"(China|Japan|Korea)[^,]*,\s*([^()]+?)(\s*\(|$)", c)
    return f"{m.group(1)}, {m.group(2).strip()}" if m else c.split("(")[0].strip()


def main():
    meta = {m["id"]: m for m in json.loads((SRC / "shortlist.json").read_text())}
    OUT.mkdir(parents=True, exist_ok=True)
    gallery = []
    for i, (fmt, box, themes) in PICKS.items():
        m = meta[i]
        im = Image.open(SRC / "img" / f"{i}.jpg")
        size = BAND if fmt == "band" else VIG
        crop = im.crop(fit_ratio(*im.size, box, size[0] / size[1]))
        out = tone(crop).resize(size, Image.LANCZOS)
        p = OUT / f"{i}.png"
        out.save(p, optimize=True)
        creator = short_creator((m.get("creators") or [""])[0])
        cap = f"{m['title']}" + (f" — {creator}" if creator else "") + f" · {short_culture(m.get('culture'))}, {m.get('date')}"
        gallery.append({"id": f"cma-{i}", "file": p.name, "format": fmt, "themes": themes, "title": m["title"], "creator": creator,
                        "date": m.get("date"), "culture": m.get("culture"), "accession_number": m.get("accession_number"),
                        "source_url": m.get("url"), "image_url": m.get("image_url"), "license": m.get("license"),
                        "caption": cap, "credit": "Cleveland Museum of Art, CC0", "crop_box": box,
                        "buddhist_figure": any(t in themes for t in ("buddha", "guanyin", "budai", "bodhidharma", "monk"))})
        print(fmt, i, out.size, cap[:90])
    (OUT / "gallery.json").write_text(json.dumps(gallery, indent=1, ensure_ascii=False))
    (OUT / "LICENSE.md").write_text("Images: Cleveland Museum of Art Open Access, CC0 1.0 (https://www.clevelandart.org/open-access). "
                                    "Cropped and tone-mapped for e-ink. Source page per image in gallery.json.\n")


if __name__ == "__main__":
    main()
