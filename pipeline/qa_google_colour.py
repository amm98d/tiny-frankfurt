"""T56 QA: B vs G (B + Google 3D Tiles colours) phone page + one combined preview PNG.

Reads out/styled/B/<id>.png, out/styled/G/<id>.png (03_render.py --restyle --style G) and, if present, the
Google source image (<google_colour.dir>/<id>.png, else the stand-in). Spots = config qa.style_crops + an overview.
Writes crops to out/qa/google_colour/, the page out/qa/google_colour.html and out/qa/google_colour_preview.png
(B | G per spot, stacked, nearest upscale x qa.style_crop_zoom). Only the first square of --tiles/--district.
"""
from __future__ import annotations

import html
import json
import sys

from PIL import Image, ImageDraw

from common import ROOT, base_args, load_config, path, resolve_squares


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    q, gc = cfg["qa"], cfg["google_colour"]
    s = resolve_squares(cfg, args)[0]
    sty = path(cfg, "styled")
    cols = {"B (now)": sty / "B" / f"{s}.png", "G (Google colours)": sty / "G" / f"{s}.png"}
    missing = [str(p) for p in cols.values() if not p.exists()]
    if missing:
        print(f"missing input: {', '.join(missing)}")
        return 1
    cj = ROOT / gc["dir"] / f"{s}_colours.json"
    doc = json.loads(cj.read_text("utf-8")) if cj.exists() else {}
    src_name = "standin_dir" if doc.get("source") == "standin" else "dir"
    gsrc = ROOT / gc[src_name] / f"{s}.png"
    page_cols = {**cols, **({"Google source": gsrc} if gsrc.exists() else {})}

    out = path(cfg, "qa") / "google_colour"
    out.mkdir(parents=True, exist_ok=True)
    spots = q["style_crops"]
    k, z = q["style_full_scale"], q["style_crop_zoom"]
    imgs = {name: Image.open(f).convert("RGB") for name, f in page_cols.items()}
    sections: dict[str, list[tuple[str, str, str]]] = {}
    for ci, (name, img) in enumerate(imgs.items()):
        for j, (spot, (x, y, w, h)) in enumerate(spots.items()):
            f = f"c{ci}_spot{j}.png"
            img.crop((x, y, x + w, y + h)).save(out / f)
            sections.setdefault(spot, []).append((name, f"google_colour/{f}", f"google_colour/{f}"))
        f = f"c{ci}_small.png"
        img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.LANCZOS).save(out / f)
        full = f"c{ci}_full.png"
        img.save(out / full)
        sections.setdefault("Overview", []).append((name, f"google_colour/{f}", f"google_colour/{full}"))

    st = doc.get("stats", {})
    share = " · ".join(f"{p}s: {v['buildings_coloured']}/{v['buildings_visible']} buildings ({v['share']:.0%})" for p, v in st.items())
    src_note = "STAND-IN (fake Google image, pipeline test only)" if doc.get("source") == "standin" else "real Google 3D Tiles"
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Google colours {s}</title><style>"
        "body{font-family:system-ui,sans-serif;background:#1b1b1b;color:#eee;margin:0;padding:10px}"
        "h1{font-size:17px;margin:0 0 4px}.hint{color:#aaa;font-size:13px;margin:0 0 6px}"
        "h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid #333;padding-bottom:4px}"
        f".grid{{display:grid;grid-template-columns:repeat({min(len(imgs), 2)},1fr);gap:8px;width:100%}}"
        ".tile{font-size:13px}.tile b{display:inline-block;margin:0 0 3px}"
        "img{width:100%;height:auto;display:block;border-radius:4px;image-rendering:pixelated}"
        "</style></head><body>"
        f"<h1>Real colours from Google: {html.escape(s)}</h1>"
        "<p class='hint'>B = now (invented wall colours). G = same look, wall + roof colour per building taken from "
        "Google 3D Tiles. Tap = full size.</p>"
        f"<p class='hint'>Source: {html.escape(src_note)}. {html.escape(share)}</p>"
    ]
    for title in [*spots, "Overview"]:
        parts.append(f"<h2>{html.escape(title)}</h2><div class='grid'>")
        for name, src, href in sections[title]:
            parts.append(f"<div class='tile'><b>{html.escape(name)}</b><a href='{href}'><img src='{src}' loading='lazy'></a></div>")
        parts.append("</div>")
    parts.append("</body></html>")
    page = path(cfg, "qa") / "google_colour.html"
    page.write_text("\n".join(parts), "utf-8")

    # one PNG: per spot a label row + B | G side by side, nearest upscale
    gap, lab = 8, 22
    row_imgs = []
    for spot, (x, y, w, h) in spots.items():
        pair = [imgs[n].crop((x, y, x + w, y + h)).resize((w * z, h * z), Image.Resampling.NEAREST) for n in cols]
        r = Image.new("RGB", (2 * w * z + gap, h * z + lab), (27, 27, 27))
        d = ImageDraw.Draw(r)
        for i, (n, im) in enumerate(zip(cols, pair)):
            r.paste(im, (i * (w * z + gap), lab))
            d.text((i * (w * z + gap) + 4, 5), f"{spot}: {n}", fill=(238, 238, 238))
        row_imgs.append(r)
    W = max(r.width for r in row_imgs)
    prev = Image.new("RGB", (W, sum(r.height for r in row_imgs) + gap * (len(row_imgs) - 1)), (27, 27, 27))
    yy = 0
    for r in row_imgs:
        prev.paste(r, (0, yy))
        yy += r.height + gap
    pp = path(cfg, "qa") / "google_colour_preview.png"
    prev.save(pp)
    print(f"wrote {page}\nwrote {pp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
