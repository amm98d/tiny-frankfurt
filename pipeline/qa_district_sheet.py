"""#20 QA sheet for a district (config qa.district_sheet.<district>) -> out/qa/<district>/.

  home.png         final style, whole mosaic fitted to the screen = the viewer's default (home) zoom
  spots.png        landmark crops (world EPSG:25832 points), one column per style, nearest-upscaled
  seams.png        final-style crops on the edges of older districts' mosaics inside this one (old AI <-> new AI)
Reads out/mosaic/<district>_<style>.tif (+ .json origin_px); never loads a full mosaic into RAM (pyvips crops).
"""
from __future__ import annotations

import json
import sys
from typing import Any

import pyvips
from PIL import Image, ImageDraw

from common import base_args, load_config, m_per_px, path, view_axes

Image.MAX_IMAGE_PIXELS = None
LABEL_H = 18


def world_px(cfg: dict[str, Any], x: float, y: float, origin: list[int]) -> tuple[int, int]:
    """Ground point (z = 0) -> px in the mosaic (global image px minus origin_px), same map as common.render_frame."""
    right, up, _ = view_axes(cfg)
    g, m = cfg["grid"], m_per_px(cfg)
    p = (x - g["origin_x"], y - g["origin_y"])
    u, v = p[0] * right[0] + p[1] * right[1], p[0] * up[0] + p[1] * up[1]
    return round(u / m) - origin[0], round(-v / m) - origin[1]


def crop(img: pyvips.Image, cx: int, cy: int, w: int, h: int, zoom: int) -> Image.Image:
    x0 = min(max(cx - w // 2, 0), img.width - w)
    y0 = min(max(cy - h // 2, 0), img.height - h)
    c = img.crop(x0, y0, w, h)
    out = Image.frombytes("RGB", (w, h), c.write_to_memory())
    return out.resize((w * zoom, h * zoom), Image.NEAREST)


def grid(rows: list[list[tuple[str, Image.Image]]], gap: int = 6) -> Image.Image:
    cw = max(im.width for r in rows for _, im in r)
    ch = max(im.height for r in rows for _, im in r) + LABEL_H
    ncol = max(len(r) for r in rows)
    sheet = Image.new("RGB", (ncol * (cw + gap) + gap, len(rows) * (ch + gap) + gap), (30, 30, 30))
    d = ImageDraw.Draw(sheet)
    for j, r in enumerate(rows):
        for i, (lab, im) in enumerate(r):
            x, y = gap + i * (cw + gap), gap + j * (ch + gap)
            d.text((x + 2, y + 2), lab, fill=(240, 240, 240))
            sheet.paste(im, (x, y + LABEL_H))
    return sheet


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    d = args.district
    q = cfg["qa"]["district_sheet"][d]
    mos = path(cfg, "mosaic")
    out = path(cfg, "qa") / d
    out.mkdir(parents=True, exist_ok=True)
    origin = json.loads((mos / f"{d}_{q['final']}.json").read_text("utf-8"))["origin_px"]
    imgs = {s: pyvips.Image.new_from_file(str(mos / f"{d}_{s}.tif"))[0:3] for s in q["styles"]}
    fin = imgs[q["final"]]
    w, h = q["crop_px"]
    z = q["zoom"]

    sw, sh = q["screen"]
    k = min(sw / fin.width, sh / fin.height)
    home = fin.resize(k, kernel="linear")
    Image.frombytes("RGB", (home.width, home.height), home.write_to_memory()).save(out / "home.png")

    rows = []
    for name, (x, y) in q["spots"].items():
        px, py = world_px(cfg, x, y, origin)
        rows.append([(f"{name} {s} ({px},{py})", crop(imgs[s], px, py, w, h, z)) for s in q["styles"]])
    grid(rows).save(out / "spots.png")

    rows = []
    for b in q["seams"]:
        bo, bs = (json.loads((mos / f"{b}_{q['final']}.json").read_text("utf-8"))[k2] for k2 in ("origin_px", "size_px"))
        x0, y0 = bo[0] - origin[0], bo[1] - origin[1]
        x1, y1 = x0 + bs[0], y0 + bs[1]
        n = q["seam_points"]
        ts = [(i + 1) / (n + 1) for i in range(n)]
        edges = {"top": [(x0 + t * (x1 - x0), y0) for t in ts], "bottom": [(x0 + t * (x1 - x0), y1) for t in ts],
                 "left": [(x0, y0 + t * (y1 - y0)) for t in ts], "right": [(x1, y0 + t * (y1 - y0)) for t in ts]}
        for e, pts in edges.items():
            pts = [(int(px), int(py)) for px, py in pts if 0 < px < fin.width and 0 < py < fin.height]
            if pts:
                rows.append([(f"{b} {e} ({px},{py})", crop(fin, px, py, w, h, z)) for px, py in pts])
    grid(rows).save(out / "seams.png")
    print(f"{out / 'home.png'}  ({home.width}x{home.height}, {k:.3f} of full res)\n{out / 'spots.png'}\n{out / 'seams.png'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
