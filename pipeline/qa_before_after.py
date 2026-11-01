"""Before/after phone page for one enrichment step (T32 trees, T33 facades, ...): --page <key>.

Reads out/qa/<page>/<id>_before.png (B render copied by hand BEFORE the step, never overwritten) and
out/render/<id>.png (current render). Writes crops to out/qa/<page>/ and the page out/qa/<page>.html.
Spots (config qa.before_after.<page>.spots, else qa.compare_crops + qa.style_crops) come from the first square of --tiles/--district;
every square gets an overview row. Texts per page: config qa.before_after.
"""
from __future__ import annotations

import html
import os
import sys
from pathlib import Path

from PIL import Image

from common import base_args, load_config, path, resolve_squares


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--page", required=True, help="key in config qa.before_after (trees, facades)")
    args = ap.parse_args()
    cfg = load_config()
    q = cfg["qa"]
    pc = q["before_after"][args.page]
    squares = resolve_squares(cfg, args)
    out = path(cfg, "qa") / args.page
    srcs = {s: {"Before": out / f"{s}_before.png", pc["after"]: path(cfg, "render") / f"{s}.png"} for s in squares}
    missing = [str(p) for d in srcs.values() for p in d.values() if not p.exists()]
    if missing:
        print(f"missing input: {', '.join(missing)}")
        return 1
    page = path(cfg, "qa") / f"{args.page}.html"
    newest = max(p.stat().st_mtime for d in srcs.values() for p in d.values())
    if not args.force and page.exists() and page.stat().st_mtime > newest:
        print(f"skip, up to date: {page}")
        return 0

    spots = pc.get("spots") or {**q["compare_crops"], **q["style_crops"]}  # T38: a page may list its own spots
    k = q["style_full_scale"]
    sections: dict[str, list[tuple[str, str, str]]] = {}  # title -> [(label, img src, link)]
    for n, (s, pair) in enumerate(srcs.items()):
        for label, (key, src) in zip(("before", "after"), pair.items()):
            img = Image.open(src).convert("RGB")
            if n == 0:
                for j, (spot, (x, y, w, h)) in enumerate(spots.items()):
                    f = f"{s}_{label}_spot{j}.png"
                    img.crop((x, y, x + w, y + h)).save(out / f)
                    sections.setdefault(spot, []).append((key, f"{args.page}/{f}", f"{args.page}/{f}"))
            f = f"{s}_{label}_small.png"
            img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.LANCZOS).save(out / f)
            full = Path(os.path.relpath(src, page.parent)).as_posix()
            sections.setdefault(f"Overview {s}", []).append((key, f"{args.page}/{f}", full))

    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(pc['title'])} before/after</title><style>"
        "body{font-family:system-ui,sans-serif;background:#1b1b1b;color:#eee;margin:0;padding:10px}"
        "h1{font-size:17px;margin:0 0 4px}.hint{color:#aaa;font-size:13px;margin:0 0 6px}"
        "h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid #333;padding-bottom:4px}"
        ".grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;width:100%}"
        ".tile{font-size:13px}.tile b{display:inline-block;margin:0 0 3px}"
        "img{width:100%;height:auto;display:block;border-radius:4px;image-rendering:pixelated}"
        "</style></head><body>"
        f"<h1>{html.escape(pc['title'])}: {html.escape(squares[0])}</h1>"
        f"<p class='hint'>{html.escape(pc['hint'])} Tap = full size.</p>"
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
