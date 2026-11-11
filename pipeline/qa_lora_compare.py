"""#16: LoRA vs AIC3 sheet: Z4b | AIC3roads5 | LORA1roads5 (config lora_train.compare) -> out/lora/compare_<out_dir>.png.

Top: one row per spot (crop_px around the centre, nearest-upscaled x zoom). Bottom: one row per style at the default
zoom (whole mosaic fitted to `screen`, like the viewer's home view). Reads out/mosaic/<district>_<style>.tif.
--set newarea (#17, config lora_train.compare_newarea): same sheet for a district the LoRA never saw -> out/lora/<out>.png,
the part of it that the reference (training) mosaic also covers is marked red. Plus <out>_look.png: reference crops of
the current map style next to the new area's two versions (which one matches our look).
"""
from __future__ import annotations

import json
import sys
from typing import Any

from PIL import Image, ImageDraw

from common import ROOT, base_args, load_config, path

Image.MAX_IMAGE_PIXELS = None
GAP, LAB = 8, 22   # sheet layout px (gap between cells, label strip)
RED = (230, 40, 40)


def crop(im: Image.Image, cx: int, cy: int, n: int, z: int) -> Image.Image:
    w, h = im.size
    x0, y0 = min(max(cx - n // 2, 0), w - n), min(max(cy - n // 2, 0), h - n)
    return im.crop((x0, y0, x0 + n, y0 + n)).resize((n * z, n * z), Image.NEAREST)


def train_line(cfg: dict[str, Any], d: str, ref: str, style: str) -> int | None:
    """Mosaic row of `d` from which on the reference (training) district's mosaic covers it too (None = no overlap)."""
    mos = path(cfg, "mosaic")
    a = json.loads((mos / f"{d}_{style}.json").read_text("utf-8"))
    b = json.loads((mos / f"{ref}_{style}.json").read_text("utf-8"))
    (ax, ay), (aw, ah) = a["origin_px"], a["size_px"]
    (bx, by), (bw, bh) = b["origin_px"], b["size_px"]
    if bx >= ax + aw or bx + bw <= ax or by >= ay + ah or by + bh <= ay or by <= ay:
        return None
    return by - ay


def sheet(c: dict[str, Any], d: str, ims: dict[str, Image.Image], line: int | None = None) -> Image.Image:
    n, z = c["crop_px"], c["zoom"]
    cell = n * z
    sw, sh = c["screen"]
    w, h = next(iter(ims.values())).size
    f = min(sw / w, sh / h)
    dw, dh = round(w * f), round(h * f)
    width = max(len(ims) * (cell + GAP), dw)
    height = len(c["spots"]) * (cell + LAB) + len(ims) * (dh + LAB)
    out = Image.new("RGB", (width, height), (30, 30, 30))
    dr = ImageDraw.Draw(out)
    y = 0
    for name, (cx, cy) in c["spots"].items():
        for j, (s, im) in enumerate(ims.items()):
            out.paste(crop(im, cx, cy, n, z), (j * (cell + GAP), y + LAB))
            dr.text((j * (cell + GAP) + 4, y + 5), f"{c.get('labels', {}).get(s, s)}  {name} ({cx}, {cy})", fill=(235, 235, 235))
        y += cell + LAB
    for s, im in ims.items():  # default zoom: Lanczos like the browser's downscaled pyramid
        out.paste(im.resize((dw, dh), Image.LANCZOS), (0, y + LAB))
        note = ""
        if line is not None:
            ly = y + LAB + round(line * f)
            for x in range(0, dw, 12):  # dashed: below = also in the training mosaic
                dr.line([(x, ly), (min(x + 6, dw), ly)], fill=RED, width=2)
            note = "  (below red line = also in training data)"
        dr.text((4, y + 5), f"{c.get('labels', {}).get(s, s)}  {d}  default zoom ({sw}x{sh} screen){note}", fill=(235, 235, 235))
        y += dh + LAB
    return out


def look_sheet(c: dict[str, Any], d: str, ims: dict[str, Image.Image], ref_im: Image.Image) -> Image.Image:
    """Row 1: current map (reference district + style); then one row per new-area version, same spot kinds."""
    lk = c["look"]
    n, z = lk["crop_px"], lk["zoom"]
    cell = n * z
    rows = [(f"current map: {c['reference']['district']} {c['reference']['style']}", ref_im, lk["ref_spots"])]
    rows += [(f"{d} {c.get('labels', {}).get(s, s)}", ims[s], lk["spots"]) for s in lk["styles"]]
    cols = max(len(r[2]) for r in rows)
    out = Image.new("RGB", (cols * (cell + GAP), len(rows) * (cell + LAB)), (30, 30, 30))
    dr = ImageDraw.Draw(out)
    for i, (title, im, spots) in enumerate(rows):
        y = i * (cell + LAB)
        for j, (name, (cx, cy)) in enumerate(spots.items()):
            out.paste(crop(im, cx, cy, n, z), (j * (cell + GAP), y + LAB))
            dr.text((j * (cell + GAP) + 4, y + 5), f"{title}  {name}", fill=(235, 235, 235))
    return out


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--set", default="", help="newarea: config lora_train.compare_newarea (#17)")
    args = ap.parse_args()
    cfg = load_config()
    lt = cfg["lora_train"]
    c = lt[f"compare_{args.set}"] if args.set else lt["compare"]
    d = c.get("district", args.district)
    out = ROOT / "out" / "lora" / f"{c.get('out', 'compare_' + lt['out_dir'])}.png"
    if out.exists() and not args.force:
        print(f"skip ({out} exists, --force to redo)")
        return 0
    mos = path(cfg, "mosaic")
    need = {s: mos / f"{d}_{s}.tif" for s in c["styles"]}
    if "reference" in c:
        need["_ref"] = mos / f"{c['reference']['district']}_{c['reference']['style']}.tif"
    for p in need.values():
        if not p.exists():
            print(f"missing {p}")
            return 1
    ims = {s: Image.open(need[s]).convert("RGB") for s in c["styles"]}
    line = train_line(cfg, d, c["reference"]["district"], c["styles"][0]) if "reference" in c else None
    sh = sheet(c, d, ims, line)
    sh.save(out)
    print(out, sh.size, f"training overlap from mosaic row {line}" if line is not None else "")
    if "look" in c:
        lo = out.with_name(out.stem + "_look.png")
        ls = look_sheet(c, d, ims, Image.open(need["_ref"]).convert("RGB"))
        ls.save(lo)
        print(lo, ls.size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
