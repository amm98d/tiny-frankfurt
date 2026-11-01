"""Side-by-side page shader (B) vs AI redraw for one square, made for a phone (T42).

Reads out/render/<id>.png (shader, style.active) + out/styled/<id>.png (AI, 04_style.py).
Writes crops to out/qa/compare/ and the page out/qa/compare.html. Never runs Blender or the AI:
a missing input is an error. Only the first square of --tiles/--district is used.
Spots = config qa.style_crops + qa.compare_crops, then 2x zoom rows (qa.compare_zoom) and an overview.
"""
from __future__ import annotations

import html
import sys
from pathlib import Path

from PIL import Image

from common import base_args, load_config, path, resolve_squares

Box = tuple[int, int, int, int]  # x, y, w, h px


def zoom_box(box: Box, factor: int) -> Box:
    """Centre part of box, 1/factor of its size (shown nearest-upscaled by factor)."""
    x, y, w, h = box
    zw, zh = w // factor, h // factor
    return x + (w - zw) // 2, y + (h - zh) // 2, zw, zh


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    s = resolve_squares(cfg, args)[0]
    q = cfg["qa"]
    srcs = {"B (shader)": path(cfg, "render") / f"{s}.png", "AI": path(cfg, "styled") / f"{s}.png"}
    missing = [str(p) for p in srcs.values() if not p.exists()]
    if missing:
        print(f"missing input (run 03_render / 04_style first): {', '.join(missing)}")
        return 1
    page = path(cfg, "qa") / "compare.html"
    if not args.force and page.exists() and page.stat().st_mtime > max(p.stat().st_mtime for p in srcs.values()):
        print(f"skip, up to date: {page}")
        return 0

    out = path(cfg, "qa") / "compare"
    out.mkdir(parents=True, exist_ok=True)
    imgs = {k: Image.open(p).convert("RGB") for k, p in srcs.items()}
    spots: dict[str, Box] = {**q["style_crops"], **q["compare_crops"]}
    z = q["compare_zoom"]
    k = q["style_full_scale"]

    # section title -> [(label, image file rel. to page, link target rel. to page)]
    sections: dict[str, list[tuple[str, str, str]]] = {}
    for i, (label, (key, img)) in enumerate(zip(("b", "ai"), imgs.items())):
        for j, (spot, (x, y, w, h)) in enumerate(spots.items()):
            f = f"{s}_{label}_spot{j}.png"
            img.crop((x, y, x + w, y + h)).save(out / f)
            sections.setdefault(spot, []).append((key, f"compare/{f}", f"compare/{f}"))
        for j, spot in enumerate(z["spots"]):
            zx, zy, zw, zh = zoom_box(tuple(spots[spot]), z["factor"])
            f = f"{s}_{label}_zoom{j}.png"
            img.crop((zx, zy, zx + zw, zy + zh)).resize((zw * z["factor"], zh * z["factor"]), Image.Resampling.NEAREST).save(out / f)
            sections.setdefault(f"{spot} {z['factor']}× zoom (outlines)", []).append((key, f"compare/{f}", f"compare/{f}"))
        f = f"{s}_{label}_small.png"
        img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.LANCZOS).save(out / f)
        full = Path("..", srcs[key].relative_to(page.parent.parent)).as_posix()
        sections.setdefault("Overview", []).append((key, f"compare/{f}", full))

    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Shader vs AI {s}</title><style>"
        "body{font-family:system-ui,sans-serif;background:#1b1b1b;color:#eee;margin:0;padding:10px}"
        "h1{font-size:17px;margin:0 0 4px}.hint{color:#aaa;font-size:13px;margin:0 0 6px}"
        "h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid #333;padding-bottom:4px}"
        ".grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}"
        ".tile{font-size:13px}.tile b{display:inline-block;margin:0 0 3px}"
        "img{width:100%;height:auto;display:block;border-radius:4px;image-rendering:pixelated}"
        "</style></head><body>"
        f"<h1>Shader vs AI: square {s}</h1>"
        "<p class='hint'><b>B</b> = Blender shader look (fast). <b>AI</b> = SDXL redraw of B (16.5 min/square). Tap = full size.</p>"
    ]
    for title, tiles in sections.items():
        parts.append(f"<h2>{html.escape(title)}</h2><div class='grid'>")
        for key, src, href in tiles:
            parts.append(f"<div class='tile'><b>{html.escape(key)}</b><a href='{href}'><img src='{src}' loading='lazy'></a></div>")
        parts.append("</div>")
    parts.append("</body></html>")
    page.write_text("\n".join(parts), "utf-8")
    print(f"wrote {page}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
