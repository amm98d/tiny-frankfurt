"""QA: apply every style variant (config style.variants) to one square, side by side in HTML (T30).

Uses out/render/<id>.exr (runs 03_render.py first if missing). Writes out/qa/style/<variant>.png
(full) + crops, and out/qa/style_variants.html. Only the first square of --tiles/--district is used.
--make-palette G,R,W --variant V: print a fixed palette (G ground, R roof, W wall colours) from variant V (palette off) to freeze in config.
"""
from __future__ import annotations

import html
import json
import subprocess
import sys

from PIL import Image

from common import ROOT, base_args, load_config, path, resolve_squares
from shader_style import load_passes, make_palette, stylize


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--make-palette", help="print a palette (ground,roof,wall colour counts, e.g. 20,8,4) and exit")
    ap.add_argument("--variant", help="variant used for --make-palette")
    args = ap.parse_args()
    cfg = load_config()
    s = resolve_squares(cfg, args)[0]
    rdir = path(cfg, "render")
    exr, job = rdir / f"{s}.exr", rdir / f"{s}.json"
    if args.force or not (exr.exists() and job.exists()):
        cmd = [sys.executable, str(ROOT / "pipeline" / "03_render.py"), "--tiles", s] + (["--force"] if args.force else [])
        if subprocess.run(cmd).returncode != 0:
            return 1
    frame = json.loads(job.read_text("utf-8"))["frame"]
    passes = load_passes(exr)
    variants = cfg["style"]["variants"]

    q = cfg["qa"]
    if args.make_palette:
        v = {**variants[args.variant], "palette": "", "mode_filter": 0, "outline": None}
        sizes = dict(zip(("ground", "roof", "wall"), (int(n) for n in args.make_palette.split(","))))
        print(json.dumps(make_palette(stylize(passes, frame, v, cfg), passes["mat"], sizes, cfg["style"]["palette_chroma_weight"], cfg["seed"])))
        return 0

    out = path(cfg, "qa") / "style"
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for name, v in variants.items():
        img = stylize(passes, frame, v, cfg)
        img.save(out / f"{name}.png")
        rows.append((name, v["label"], img))
    old = out / f"_old_flat_{s}.png"  # M2 placeholder look, kept by hand for reference
    if old.exists():
        rows.append(("old", "M2 placeholder (flat colours)", Image.open(old).convert("RGB")))

    k = q["style_full_scale"]
    active = cfg["style"]["active"]
    crops = q["style_crops"]
    views = {"Overview": [], **{c: [] for c in crops}}  # view -> [(name, label, img file)]
    for name, label, img in rows:
        small = img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.LANCZOS)
        small.save(out / f"{name}_small.png")
        views["Overview"].append((name, label, f"{name}_small.png"))
        for i, (c, (x, y, w, h)) in enumerate(crops.items()):
            img.crop((x, y, x + w, y + h)).save(out / f"{name}_crop{i}.png")
            views[c].append((name, label, f"{name}_crop{i}.png"))
    # One section per view; inside it all variants side by side (2 columns on a phone). Tap = full size.
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Style variants {s}</title><style>"
        "body{font-family:system-ui,sans-serif;background:#1b1b1b;color:#eee;margin:0;padding:10px}"
        "h1{font-size:17px;margin:0 0 4px}.hint{color:#aaa;font-size:13px;margin:0 0 6px}"
        "h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid #333;padding-bottom:4px}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px}"
        ".tile{font-size:13px}.tile b{display:inline-block;margin:0 0 3px}"
        ".rec{background:#2e7d32;color:#fff;font-size:11px;padding:1px 6px;border-radius:8px;margin-left:4px}"
        "img{width:100%;height:auto;display:block;border-radius:4px;image-rendering:pixelated}"
        "</style></head><body>"
        f"<h1>Pick a look: square {s}</h1><p class='hint'>Same spot, every variant side by side. Tap an image for full size.</p>"
        "<p class='hint'>" + " · ".join(f"<b>{html.escape(n)}</b> {html.escape(l)}" for n, l, _ in rows) + "</p>"
    ]
    for v in [*crops, "Overview"]:
        parts.append(f"<h2>{html.escape(v)}</h2><div class='grid'>")
        for name, label, f in views[v]:
            rec = "<span class='rec'>pick</span>" if name == active else ""
            parts.append(
                f"<div class='tile'><b>{html.escape(name)}</b>{rec}"
                f"<a href='style/{f}'><img src='style/{f}' loading='lazy' title='{html.escape(label)}'></a></div>"
            )
        parts.append("</div>")
    parts.append("</body></html>")
    page = path(cfg, "qa") / "style_variants.html"
    page.write_text("\n".join(parts), "utf-8")
    print(f"wrote {page}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
