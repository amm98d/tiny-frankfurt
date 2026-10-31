"""Render squares with Blender headless (ortho camera, see common.render_frame).

Reads data/scene/<id>/. Writes out/render/<id>.png and out/render/<id>.json (frame + params, T10).
The JSON's frame.px_window = [x0, y0, w, h] places the PNG in the global image (05_stitch).
"""
from __future__ import annotations

import json
import subprocess
import sys

from common import ROOT, base_args, load_config, path, render_frame, resolve_squares
from tools import find_blender

BLENDER_SCRIPT = ROOT / "pipeline" / "blender" / "render_square.py"


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    blender = find_blender()
    if not blender:
        print("Blender not found, run pipeline/00_check_env.py")
        return 1
    out = path(cfg, "render")
    out.mkdir(parents=True, exist_ok=True)

    for s in resolve_squares(cfg, args):
        png, job_path = out / f"{s}.png", out / f"{s}.json"
        if png.exists() and job_path.exists() and not args.force:
            print(f"skip {s} (exists)")
            continue
        scene_dir = path(cfg, "scene") / s
        frame = render_frame(cfg, s)
        meta = json.loads((scene_dir / "meta.json").read_text("utf-8"))
        if [round(v) for v in meta["extent"]] != list(frame["ground_extent"]):
            print(f"{s}: scene extent is stale (camera/render config changed), run 02_prepare_scene.py --force")
            return 1
        job = {
            "scene_dir": str(scene_dir),
            "output": str(png),
            "frame": frame,
            "render": cfg["render"],
            "camera": cfg["camera"],
            "seed": cfg["seed"],
        }
        job_path.write_text(json.dumps(job, indent=1), "utf-8")
        print(f"render {s} {frame['px_window'][2]}x{frame['px_window'][3]} px")
        res = subprocess.run(
            [blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(BLENDER_SCRIPT), "--", str(job_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0 or not png.exists():
            job_path.unlink(missing_ok=True)  # not done: next run retries
            print(res.stdout[-3000:], res.stderr[-3000:])
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
