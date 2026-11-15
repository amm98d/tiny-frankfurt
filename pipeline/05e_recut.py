"""Re-cut a drawn district's mosaics to its current 05_stitch crop (#24, no redraw); --force = re-mask too.

After the union_crop rule changed (own area of each square instead of the whole render window), a district that was
already drawn keeps its AI pixels: every out/mosaic/<district>_*.tif / .png that still has the old crop (its own
.json origin_px/size_px, else the size of the AI mosaic) is cut to the crop of <district>_<ai_map.source_style>.json
(re-run 05_stitch --force for B + Z4b first) and set black outside its cover_px. Then re-tile (06_tile --force).

  .venv/Scripts/python pipeline/05e_recut.py --district east [--force]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pyvips

from common import base_args, load_config, path


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    if not args.district:
        print("needs --district")
        return 1
    pyvips.cache_set_max(0)  # Windows: the source file must be closed before tmp replaces it
    cfg = load_config()
    d, mos = args.district, path(cfg, "mosaic")
    m = cfg["ai_map"]
    new = json.loads((mos / f"{d}_{m['source_style']}.json").read_text("utf-8"))
    if "cover_px" not in new:
        print(f"{d}_{m['source_style']}.json has no cover_px (not a union_crop district)")
        return 1
    (nx, ny), (nw, nh) = new["origin_px"], new["size_px"]
    old_ai = json.loads((mos / f"{d}_AI.json").read_text("utf-8"))
    sm = np.zeros((-(-nh // 8), -(-nw // 8)), np.uint8)  # cover mask at 1/8 size (rects on an 8 px grid)
    for a, b, c, e in new["cover_px"]:
        sm[b // 8:-(-e // 8), a // 8:c // 8] = 255
    mask = pyvips.Image.new_from_memory(sm.tobytes(), sm.shape[1], sm.shape[0], 1, "uchar").zoom(8, 8).crop(0, 0, nw, nh)
    wm = Path(m["workdir"]) / d / "meta.json"  # 05b windows stay in the run's frame: record it once (base replay)
    if wm.exists():
        wmeta = json.loads(wm.read_text("utf-8"))
        if "origin_px" not in wmeta:
            wmeta.update(origin_px=old_ai["origin_px"], size_px=old_ai["size_px"])
            wm.write_text(json.dumps(wmeta, indent=1), "utf-8")
    t = cfg["stitch"]["tiff"]
    skip = {f"{d}_{s}" for s in (m["source_style"], m["class_style"])}
    n = 0
    for f in sorted([*mos.glob(f"{d}_*.tif"), *mos.glob(f"{d}_*.png")]):
        if f.stem in skip or f.name.endswith(".tmp.tif"):
            continue
        if any(f.stem.startswith(f"{o}_") for o in cfg["districts"] if o != d and o.startswith(f"{d}_")):
            continue  # another district's file (south_strip_* for south)
        jf = f.with_suffix(".json")
        meta = json.loads(jf.read_text("utf-8")) if jf.exists() and f.suffix == ".tif" else None
        ox, oy = (meta or old_ai)["origin_px"]
        img = pyvips.Image.new_from_file(str(f))
        if [ox, oy] == [nx, ny] and (img.width, img.height) == (nw, nh) and not args.force:
            print(f"skip {f.name} (already cut)")
            continue
        if (meta is None or "size_px" not in meta) and (img.width, img.height) != tuple(old_ai["size_px"]):
            print(f"skip {f.name}: size {img.width}x{img.height} is not the AI mosaic's (not a full mosaic layer)")
            continue
        cut = img.embed(ox - nx, oy - ny, nw, nh)  # crop + pad (0) to the new crop
        cut = (mask > 0).ifthenelse(cut, 0).cast(img.format).copy(interpretation=img.interpretation)
        tmp = f.with_name(f.stem + ".tmp" + f.suffix)
        if f.suffix == ".tif":
            cut.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"],
                         tile_height=t["tile_px"], bigtiff=True)
        else:
            cut.pngsave(str(tmp))
        w0, h0 = img.width, img.height
        del img, cut
        tmp.replace(f)
        if meta is not None:
            meta.update(origin_px=[nx, ny], size_px=[nw, nh], squares=new["squares"], cover_px=new["cover_px"])
            jf.write_text(json.dumps(meta, indent=1), "utf-8")
        print(f"{f.name}: ({ox}, {oy}) {w0}x{h0} -> ({nx}, {ny}) {nw}x{nh}")
        n += 1
    print(f"{n} files re-cut")
    return 0


if __name__ == "__main__":
    sys.exit(main())
