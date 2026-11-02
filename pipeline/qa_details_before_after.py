"""#3 QA: before | after crops of the pilot mosaic at the detail spots (config qa.details_before_after), 2x nearest.

Writes out/qa/details_before_after.png. QA only (reads out/mosaic/<district>_<style>.tif).
"""
from __future__ import annotations

import sys

from PIL import Image, ImageDraw

from common import load_config, path

Image.MAX_IMAGE_PIXELS = None


def main() -> int:
    cfg = load_config()
    q = cfg["qa"]["details_before_after"]
    d = sys.argv[1] if len(sys.argv) > 1 else "pilot"
    ims = [Image.open(path(cfg, "mosaic") / f"{d}_{s}.tif").convert("RGB") for s in q["styles"]]
    (w, h), z = q["crop_px"], q["zoom"]
    cw, ch, gap, lab = w * z, h * z, 6, 22
    pair = 2 * cw + gap
    spots = list(q["spots"].items())
    cols = 2
    rows = (len(spots) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * pair + (cols - 1) * 3 * gap, rows * (ch + lab + gap)), (28, 28, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots):
        px, py = (i % cols) * (pair + 3 * gap), (i // cols) * (ch + lab + gap)
        dr.text((px + 4, py + 5), f"{name}:  {q['styles'][0]} (left)  |  {q['styles'][1]} (right)", fill=(235, 235, 235))
        b = (x - w // 2, y - h // 2, x - w // 2 + w, y - h // 2 + h)
        for j, im in enumerate(ims):
            sheet.paste(im.crop(b).resize((cw, ch), Image.NEAREST), (px + j * (cw + gap), py + lab))
    out = path(cfg, "qa") / "details_before_after.png"
    sheet.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
