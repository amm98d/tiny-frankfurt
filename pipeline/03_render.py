"""Render squares with Blender headless (ortho camera, see common.render_frame), then apply the pixel style.

Reads data/scene/<id>/. Writes out/render/<id>.exr (render passes), out/render/<id>.png (styled with
config style.active, see shader_style.py) and out/render/<id>.json (frame + params, T10).
The JSON's frame.px_window = [x0, y0, w, h] places the PNG in the global image (05_stitch).
--restyle: keep existing EXRs, only redo the PNGs (fast, no Blender).
--style NAME: style with variant NAME instead of style.active and write out/styled/<NAME>/<id>.png
(per-style copies for 05_stitch; out/render/<id>.png and T41's out/styled/<id>.png stay untouched).
A variant with a `blender:` key (e.g. B = pre-T34 wall_weights) gets its own EXRs in out/render/<NAME>/,
rendered with those config sections overridden.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from common import ROOT, base_args, load_config, path, render_frame, resolve_squares
from shader_style import style_exr
from tools import find_blender

BLENDER_SCRIPT = ROOT / "pipeline" / "blender" / "render_square.py"


def blender_render(blender: str, cfg: dict[str, Any], s: str, exr: Path, job_path: Path) -> bool:
    scene_dir = path(cfg, "scene") / s
    frame = render_frame(cfg, s)
    meta = json.loads((scene_dir / "meta.json").read_text("utf-8"))
    if [round(v) for v in meta["extent"]] != list(frame["ground_extent"]):
        print(f"{s}: scene extent is stale (camera/render config changed), run 02_prepare_scene.py --force")
        return False
    job = {
        "scene_dir": str(scene_dir),
        "output": str(exr),
        "frame": frame,
        "render": {**cfg["render"], "material_rgb": cfg["scene"]["material_rgb"]},
        "camera": cfg["camera"],
        "seed": cfg["seed"],
        "trees": cfg["trees"]["mesh"] if cfg["trees"]["cadastre"]["enabled"] else None,
        "facades": cfg["facades"] if cfg["facades"]["enabled"] else None,
    }
    job_path.write_text(json.dumps(job, indent=1), "utf-8")
    print(f"render {s} {frame['px_window'][2]}x{frame['px_window'][3]} px")
    res = subprocess.run(
        [blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(BLENDER_SCRIPT), "--", str(job_path)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not exr.exists():
        job_path.unlink(missing_ok=True)  # not done: next run retries
        print(res.stdout[-3000:], res.stderr[-3000:])
        return False
    return True


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--restyle", action="store_true", help="reuse EXRs, only redo the styled PNGs")
    ap.add_argument("--style", help="variant name (default style.active); writes out/styled/<style>/<id>.png")
    args = ap.parse_args()
    cfg = load_config()
    out = path(cfg, "render")
    out.mkdir(parents=True, exist_ok=True)
    name = args.style or cfg["style"]["active"]
    if name not in cfg["style"]["variants"]:
        print(f"unknown style {name}, have: {', '.join(cfg['style']['variants'])}")
        return 1
    png_dir = path(cfg, "styled") / name if args.style else out
    png_dir.mkdir(parents=True, exist_ok=True)
    over = cfg["style"]["variants"][name].get("blender")  # {config section: {key: value}} for Blender only
    if over:
        out = out / name
        out.mkdir(parents=True, exist_ok=True)
        cfg = {**cfg, **{k: {**cfg[k], **v} for k, v in over.items()}}
    blender = find_blender()

    for s in resolve_squares(cfg, args):
        exr, png, job_path = out / f"{s}.exr", png_dir / f"{s}.png", out / f"{s}.json"
        have_exr = exr.exists() and job_path.exists()
        if have_exr and png.exists() and not (args.force or args.restyle):
            print(f"skip {s} (exists)")
            continue
        if not have_exr or (args.force and not args.restyle):
            if not blender:
                print("Blender not found, run pipeline/00_check_env.py")
                return 1
            if not blender_render(blender, cfg, s, exr, job_path):
                return 1
        frame = json.loads(job_path.read_text("utf-8"))["frame"]
        style_exr(exr, frame, cfg["style"]["variants"][name], cfg).save(png)
        print(f"style {s} ({name}) -> {png.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
