"""Before/after page for the 3D trees (T32), made for a phone.

Reads out/qa/trees/<id>_before.png (B render saved by hand before T32, never overwritten) and
out/render/<id>.png (current B render). Writes crops to out/qa/trees/ and the page out/qa/trees.html.
Only the first square of --tiles/--district is used. Spots = config qa.compare_crops (tree spots) + qa.style_crops.
"""
from __future__ import annotations

import html
import os
import sys
from pathlib import Path

from PIL import Image

from common import base_args, load_config, path, resolve_squares


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    s = resolve_squares(cfg, args)[0]
    q = cfg["qa"]
    out = path(cfg, "qa") / "trees"
    srcs = {"Before (B)": out / f"{s}_before.png", "After (trees)": path(cfg, "render") / f"{s}.png"}
    missing = [str(p) for p in srcs.values() if not p.exists()]
    if missing:
        print(f"missing input: {', '.join(missing)}")
        return 1
    page = path(cfg, "qa") / "trees.html"
    if not args.force and page.exists() and page.stat().st_mtime > max(p.stat().st_mtime for p in srcs.values()):
        print(f"skip, up to date: {page}")
        return 0

    imgs = {k: Image.open(p).convert("RGB") for k, p in srcs.items()}
    spots = {**q["compare_crops"], **q["style_crops"]}  # tree spots first
    k = q["style_full_scale"]
    sections: dict[str, list[tuple[str, str, str]]] = {}  # title -> [(label, img src, link)]
    for label, (key, img) in zip(("before", "after"), imgs.items()):
        for j, (spot, (x, y, w, h)) in enumerate(spots.items()):
            f = f"{s}_{label}_spot{j}.png"
            img.crop((x, y, x + w, y + h)).save(out / f)
            sections.setdefault(spot, []).append((key, f"trees/{f}", f"trees/{f}"))
        f = f"{s}_{label}_small.png"
        img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.LANCZOS).save(out / f)
        full = Path(os.path.relpath(srcs[key], page.parent)).as_posix()
        sections.setdefault("Overview", []).append((key, f"trees/{f}", full))

    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Trees before/after {s}</title><style>"
        "body{font-family:system-ui,sans-serif;background:#1b1b1b;color:#eee;margin:0;padding:10px}"
        "h1{font-size:17px;margin:0 0 4px}.hint{color:#aaa;font-size:13px;margin:0 0 6px}"
        "h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid #333;padding-bottom:4px}"
        ".grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}"
        ".tile{font-size:13px}.tile b{display:inline-block;margin:0 0 3px}"
        "img{width:100%;height:auto;display:block;border-radius:4px;image-rendering:pixelated}"
        "</style></head><body>"
        f"<h1>Trees: square {s}</h1>"
        "<p class='hint'>Before = shader B. After = B + 3D trees from the Frankfurt tree cadastre "
        "(+ photo canopy blobs). Tap = full size.</p>"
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
