"""#16: LoRA vs AIC3 sheet: Z4b | AIC3roads5 | LORA1roads5 (config lora_train.compare) -> out/lora/compare_<out_dir>.png.

Top: one row per spot (crop_px around the centre, nearest-upscaled x zoom). Bottom: one row per style at the default
zoom (whole mosaic fitted to `screen`, like the viewer's home view). Reads out/mosaic/<district>_<style>.tif.
"""
from __future__ import annotations

import sys

from PIL import Image, ImageDraw

from common import ROOT, base_args, load_config, path

Image.MAX_IMAGE_PIXELS = None


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    c = cfg["lora_train"]["compare"]
    out = ROOT / "out" / "lora" / f"compare_{cfg['lora_train']['out_dir']}.png"
    if out.exists() and not args.force:
        print(f"skip ({out} exists, --force to redo)")
        return 0
    mos = path(cfg, "mosaic")
    ims = {}
    for s in c["styles"]:
        p = mos / f"{args.district}_{s}.tif"
        if not p.exists():
            print(f"missing {p}")
            return 1
        ims[s] = Image.open(p).convert("RGB")
    n, z, gap, lab = c["crop_px"], c["zoom"], 8, 22
    cell = n * z
    sw, sh = c["screen"]
    w, h = next(iter(ims.values())).size
    f = min(sw / w, sh / h)
    dw, dh = round(w * f), round(h * f)
    width = max(len(ims) * (cell + gap), dw)
    height = len(c["spots"]) * (cell + lab) + len(ims) * (dh + lab)
    sheet = Image.new("RGB", (width, height), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    y = 0
    for name, (cx, cy) in c["spots"].items():
        for j, (s, im) in enumerate(ims.items()):
            x0, y0 = min(max(cx - n // 2, 0), w - n), min(max(cy - n // 2, 0), h - n)
            sheet.paste(im.crop((x0, y0, x0 + n, y0 + n)).resize((cell, cell), Image.NEAREST), (j * (cell + gap), y + lab))
            dr.text((j * (cell + gap) + 4, y + 5), f"{s}  {name} ({cx}, {cy})", fill=(235, 235, 235))
        y += cell + lab
    for s, im in ims.items():  # default zoom: Lanczos like the browser's downscaled pyramid
        sheet.paste(im.resize((dw, dh), Image.LANCZOS), (0, y + lab))
        dr.text((4, y + 5), f"{s}  default zoom ({sw}x{sh} screen, whole map fitted)", fill=(235, 235, 235))
        y += dh + lab
    sheet.save(out)
    print(out, sheet.size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
