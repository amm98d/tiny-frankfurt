"""T5D preview: Z4b | AI at config ai_map.preview_spots, plus one spot across a window seam
(Z4b | windows drawn alone + feathered | AI checkerboard). Writes out/qa/t5D_preview.png."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from common import load_config, path

Image.MAX_IMAGE_PIXELS = None


def main() -> int:
    cfg = load_config()
    m = cfg["ai_map"]
    d = "pilot" if len(sys.argv) < 2 else sys.argv[1]
    mos = path(cfg, "mosaic")
    src = Image.open(mos / f"{d}_{m['source_style']}.tif").convert("RGB")
    ai = Image.open(mos / f"{d}_AI.tif").convert("RGB")
    work = Path(m["workdir"]) / d
    naive = Image.open(work / "naive.png").convert("RGB") if (work / "naive.png").exists() else None
    meta = json.loads((work / "meta.json").read_text("utf-8"))
    n = m["preview_px"]
    rows: list[tuple[str, list[Image.Image]]] = []
    for name, (x, y) in m["preview_spots"].items():
        b = (x, y, x + n, y + n)
        rows.append((f"{name}: Z4b | AI", [src.crop(b), ai.crop(b)]))
    # seam spot: centre of the overlap between round-1 window c0_r0 and round-2 window c1_r0
    w = {q["id"]: q for q in meta["windows"]}
    a, c = w["c0_r0"], w["c1_r0"]
    cx = (c["x0"] + a["x0"] + m["window_px"]) // 2
    cy = a["y0"] + m["window_px"] // 2
    b = (cx - n // 2, cy - n // 2, cx + n // 2, cy + n // 2)
    seam = [src.crop(b)] + ([naive.crop(b)] if naive else []) + [ai.crop(b)]
    rows.append(("seam c0_r0/c1_r0: Z4b | alone+feather | AI checkerboard" if naive else "seam: Z4b | AI", seam))
    cols = max(len(r[1]) for r in rows)
    sheet = Image.new("RGB", (cols * (n + 6), len(rows) * (n + 24)), (34, 34, 34))
    dr = ImageDraw.Draw(sheet)
    for i, (label, ims) in enumerate(rows):
        y = i * (n + 24)
        dr.text((4, y + 5), label, fill=(240, 240, 240))
        for j, im in enumerate(ims):
            sheet.paste(im, (j * (n + 6), y + 22))
    out = path(cfg, "qa") / "t5D_preview.png"
    sheet.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
