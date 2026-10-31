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

    k, zoom = q["style_full_scale"], q["style_crop_zoom"]
    parts = [
        f"<html><head><meta charset='utf-8'><title>T30 style variants {s}</title><style>"
        "body{font-family:sans-serif;background:#222;color:#eee;margin:16px}"
        "img{image-rendering:pixelated;margin:2px;vertical-align:top}h2{margin:24px 0 4px}"
        f"</style></head><body><h1>T30 style variants, square {s}</h1>"
        f"<p>Active: <b>{html.escape(cfg['style']['active'])}</b>. Full view at {k:g}x, crops at {zoom}x (nearest).</p>"
    ]
    for name, label, img in rows:
        small = img.resize((round(img.width * k), round(img.height * k)), Image.Resampling.LANCZOS)
        small.save(out / f"{name}_small.png")
        parts.append(f"<h2>{html.escape(name)}: {html.escape(label)}</h2><img src='style/{name}_small.png'><br>")
        for i, (x, y, w, h) in enumerate(q["style_crops"]):
            img.crop((x, y, x + w, y + h)).save(out / f"{name}_crop{i}.png")
            parts.append(f"<img src='style/{name}_crop{i}.png' width={w * zoom} height={h * zoom}>")
    parts.append("</body></html>")
    page = path(cfg, "qa") / "style_variants.html"
    page.write_text("\n".join(parts), "utf-8")
    print(f"wrote {page}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
