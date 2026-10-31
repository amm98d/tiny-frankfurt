"""QA preview of raw data: DOP20 mosaic + LoD2 ground footprints + square grid.

Reads data/raw/{dop20,lod2}, writes out/qa/raw_preview_<name>.png.
Purpose: eyeball that the fetched data is the right place and lines up.
"""
from __future__ import annotations

import math
import mmap
import re
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from common import Bbox, base_args, intersects, load_config, path, resolve_squares, square_bbox, union_bbox

Image.MAX_IMAGE_PIXELS = None  # DOP20 tiles are 5000x5000
GROUND_RE = re.compile(rb"<bldg:GroundSurface.*?</bldg:GroundSurface>", re.S)
POSLIST_RE = re.compile(rb"<gml:posList[^>]*>([^<]+)</gml:posList>")


def footprints(gml_dir: Path, area: Bbox) -> list[list[tuple[float, float]]]:
    """2D rings of all LoD2 GroundSurfaces inside area (regex scan, no full XML parse)."""
    rings: list[list[tuple[float, float]]] = []
    for gml in sorted(gml_dir.glob("*.gml")):
        with gml.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            for g in GROUND_RE.finditer(mm):
                for p in POSLIST_RE.finditer(g[0]):
                    v = [float(t) for t in p[1].split()]
                    ring = list(zip(v[0::3], v[1::3]))
                    xs, ys = [q[0] for q in ring], [q[1] for q in ring]
                    if intersects((min(xs), min(ys), max(xs), max(ys)), area):
                        rings.append(ring)
    return rings


def dop_mosaic(dop_dir: Path, area: Bbox, m_per_px: float) -> Image.Image:
    """Paste downscaled DOP20 tiles onto a canvas covering area (north up)."""
    w, h = math.ceil((area[2] - area[0]) / m_per_px), math.ceil((area[3] - area[1]) / m_per_px)
    canvas = Image.new("RGB", (w, h), "black")
    for jgw in sorted(dop_dir.glob("*.jgw")):
        a, _, _, e, cx, cy = (float(t) for t in jgw.read_text().split())
        # .jgw origin is the centre of the top-left pixel
        x0, y1 = cx - a / 2, cy - e / 2
        img = Image.open(jgw.with_suffix(".jpg"))
        tile = (x0, y1 - img.height * a, x0 + img.width * a, y1)
        if not intersects(tile, area):
            continue
        size = (round(img.width * a / m_per_px), round(img.height * a / m_per_px))
        canvas.paste(img.resize(size, Image.LANCZOS), (round((x0 - area[0]) / m_per_px), round((area[3] - y1) / m_per_px)))
    return canvas


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    qc: dict[str, Any] = cfg["qa"]
    squares = resolve_squares(cfg, args)
    boxes = [square_bbox(cfg, s) for s in squares]
    area = union_bbox(boxes, qc["preview_margin_m"])
    name = args.district or "_".join(squares)
    out = path(cfg, "qa") / f"raw_preview_{name}.png"
    if out.exists() and not args.force:
        print(f"skip {out} (exists, use --force)")
        return 0

    m = qc["preview_m_per_px"]

    def px(x: float, y: float) -> tuple[float, float]:
        return ((x - area[0]) / m, (area[3] - y) / m)

    img = dop_mosaic(path(cfg, "raw") / "dop20", area, m)
    draw = ImageDraw.Draw(img)
    rings = footprints(path(cfg, "raw") / "lod2", area)
    for ring in rings:
        draw.line([px(*q) for q in ring], fill=tuple(qc["footprint_rgb"]), width=1)
    for sid, b in zip(squares, boxes):
        draw.rectangle([px(b[0], b[3]), px(b[2], b[1])], outline=tuple(qc["grid_rgb"]), width=3)
        draw.text((px(b[0], b[3])[0] + 8, px(b[0], b[3])[1] + 8), sid, fill=tuple(qc["grid_rgb"]))
    if lm := cfg["districts"].get(args.district or "", {}).get("landmark"):
        cx, cy = px(*lm)
        r = qc["landmark_radius_px"]
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=tuple(qc["landmark_rgb"]), width=3)

    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(f"{len(rings)} footprints, {img.width}x{img.height} px -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
