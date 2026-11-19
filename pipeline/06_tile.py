"""Cut a district mosaic into a Deep Zoom pyramid (T51, DECISIONS T6: vips dzsave, WebP, 256 px).

Reads out/mosaic/<district>_<style>.tif (05_stitch.py). Writes out/tiles/<district>_<style>/
<district>_<style>.dzi + <district>_<style>_files/<level>/<col>_<row>.webp. Tile size, overlap,
format and quality from config tiles.
"""
from __future__ import annotations

import shutil
import sys

import pyvips

from common import base_args, load_config, path


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--style", help="style variant (default style.active)")
    args = ap.parse_args()
    cfg = load_config()
    style = args.style or cfg["style"]["active"]
    name = f"{args.district or 'tiles'}_{style}"
    tif = path(cfg, "mosaic") / f"{name}.tif"
    if not tif.exists():
        print(f"missing {tif}, run 05_stitch.py --style {style} first")
        return 1
    out = path(cfg, "tiles") / name
    dzi = out / f"{name}.dzi"
    if dzi.exists() and dzi.stat().st_mtime > tif.stat().st_mtime and not args.force:
        print(f"skip {name} (up to date)")
        return 0
    if out.is_symlink() or (hasattr(out, "is_junction") and out.is_junction()):
        for c in out.iterdir():  # linked out dir (worktrees share tiles): clear its contents, keep the link + target
            shutil.rmtree(c) if c.is_dir() and not c.is_symlink() else c.unlink()
    elif out.exists():
        shutil.rmtree(out)  # dzsave does not remove stale tiles
    out.mkdir(parents=True, exist_ok=True)
    t = cfg["tiles"]
    img = pyvips.Image.new_from_file(str(tif), access="sequential")
    img.dzsave(str(out / name), tile_size=t["tile_size"], overlap=t["overlap_px"], layout="dz",
               suffix=f".{t['format']}[Q={t['quality']}]")
    n = sum(1 for _ in (out / f"{name}_files").rglob(f"*.{t['format']}"))
    print(f"{dzi.relative_to(path(cfg, 'tiles').parent.parent).as_posix()}: {img.width}x{img.height} px, {n} tiles")
    return 0


if __name__ == "__main__":
    sys.exit(main())
