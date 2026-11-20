"""#24 before/after sheet of city-mode fixes: one row per spot (before = a published city pyramid, after = the local one).

Spots in config qa_city_fixes.spots (global map px box + pyramid level, 16 = full size). Before = --before dir (default
qa_city_fixes.before, e.g. the dev mirror out/mirror/city_AIC3roads5-<hash>), after = out/tiles/<city.name>_<city.style>.
Writes out/qa/city_fixes/sheet.png.

  .venv/Scripts/python pipeline/qa_city_fixes.py --district city [--before out/mirror/city_AIC3roads5-1dea4ccc]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from common import base_args, load_config, path


def crop(d: Path, name: str, gx: int, gy: int, w: int, h: int, lv: int, bg: tuple[int, int, int]) -> Image.Image:
    j = json.loads((d / f"{name}.json").read_text("utf-8"))
    fx, fy = j["frame"][:2]
    t, s = j["tile"], 2 ** (j["levels"] - 1 - lv)
    x0, y0, W, H = (gx - fx) / s, (gy - fy) / s, max(1, round(w / s)), max(1, round(h / s))
    im = Image.new("RGBA", (W, H), bg + (255,))
    fd = d / f"{name}_files" / str(lv)
    for ty in range(int(y0 // t), int((y0 + H) // t) + 1):
        for tx in range(int(x0 // t), int((x0 + W) // t) + 1):
            p = fd / f"{tx}_{ty}.{j['fmt']}"
            if p.exists():
                im.alpha_composite(Image.open(p).convert("RGBA"), (round(tx * t - x0), round(ty * t - y0)))
    return im.convert("RGB")


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--before", default="")
    args = ap.parse_args()
    cfg = load_config()
    q = cfg["qa_city_fixes"]
    name = f"{cfg['city']['name']}_{cfg['city']['style']}"
    root = Path(__file__).resolve().parent.parent
    before = root / (args.before or q["before"])
    after = path(cfg, "tiles") / name
    bg = tuple(q["bg_rgb"])
    rows = []
    for sp in q["spots"]:
        gx, gy, w, h = sp["box"]
        b, a = (crop(d, name, gx, gy, w, h, sp["level"], bg) for d in (before, after))
        sc = q["row_w"] / (2 * b.width + q["gap"])
        b, a = (im.resize((round(im.width * sc), round(im.height * sc)), Image.LANCZOS) for im in (b, a))
        rows.append((sp["label"], b, a))
    W = q["row_w"]
    H = sum(q["label_h"] + b.height + q["gap"] for _, b, _ in rows) + q["label_h"]
    sheet = Image.new("RGB", (W, H), (255, 255, 255))
    dr = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("arial.ttf", q["font_px"])
    except OSError:
        font = ImageFont.load_default()
    dr.text((8, 6), q["title"], fill=(0, 0, 0), font=font)
    y = q["label_h"]
    for lab, b, a in rows:
        dr.text((8, y + 6), lab, fill=(0, 0, 0), font=font)
        y += q["label_h"]
        sheet.paste(b, (0, y))
        sheet.paste(a, (b.width + q["gap"], y))
        y += b.height + q["gap"]
    out = path(cfg, "qa") / "city_fixes"
    out.mkdir(parents=True, exist_ok=True)
    sheet.save(out / "sheet.png")
    print(out / "sheet.png", sheet.size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
