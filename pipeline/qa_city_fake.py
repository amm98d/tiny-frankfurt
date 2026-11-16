"""#24 city mode test: a FAKE neighbour district to prove joining (no new renders needed).

--district <fake name> (e.g. fake_n): copies the anchor's final mosaic (config city.anchor / city.style), shifted
north by qa.city_fake.shift_px so it overlaps the anchor's top edge by overlap_px (like a real batch: its windows reach
into the neighbour). As with 05b's ai_base, the overlap band holds the anchor's own px (a real batch redraws its
neighbour's AI px as fixed context). Cover = stair step (union crop: px outside it black, cover_px in the JSON), squares =
config qa.city_fake.squares_of (for the progress count). Its data dirs (life, ui, light, towers) are hard links of the
anchor's (positions in its own mosaic px = the shifted copy). Then: 20_city.py --name citytest --extra <fake> ...
"""
from __future__ import annotations

import json
import os
import shutil
import sys

import pyvips

from common import base_args, district_squares, load_config, path


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    if not args.district:
        print("qa_city_fake needs --district <fake name>")
        return 1
    cfg = load_config()
    q, c = cfg["qa"]["city_fake"], cfg["city"]
    a, style, fake = c["anchor"], c["style"], args.district
    mos = path(cfg, "mosaic")
    tif, meta_p = mos / f"{fake}_{style}.tif", mos / f"{fake}_{style}.json"
    src = pyvips.Image.new_from_file(str(mos / f"{a}_{style}.tif"))
    am = json.loads((mos / f"{a}_{style}.json").read_text("utf-8"))
    D, ov = q["shift_px"], q["overlap_px"]
    h = D + ov
    if not tif.exists() or args.force:
        img = src.crop(0, 0, src.width, h)
        img = img.insert(src.crop(0, 0, src.width, ov), 0, D)   # overlap band = the anchor's own px there
        cover = [[0, y0, round(f * src.width), y1 if y1 > 0 else h] for f, y0, y1 in q["cover_steps"]]   # [x1 share, y0, y1]
        m = pyvips.Image.black(src.width, h)
        for x0, y0, x1, y1 in cover:
            m = m.draw_rect(255, x0, y0, x1 - x0, y1 - y0, fill=True)
        img = (m > 0).ifthenelse(img, 0).cast("uchar").copy(interpretation="srgb")
        tmp = tif.with_suffix(".tmp.tif")
        t = cfg["stitch"]["tiff"]
        img.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"],
                     bigtiff=True)
        tmp.replace(tif)
        meta = {"style": style, "fake_of": a, "squares": district_squares(cfg, q["squares_of"]),
                "origin_px": [am["origin_px"][0], am["origin_px"][1] - D], "size_px": [src.width, h], "cover_px": cover}
        meta_p.write_text(json.dumps(meta, indent=1), "utf-8")
        print(f"{tif.name}: {src.width}x{h} px at {meta['origin_px']}, cover {cover}")
    tiles = path(cfg, "tiles")
    for kind in q["data"]:
        s, d = tiles / f"{a}_{kind}", tiles / f"{fake}_{kind}"
        if not s.exists() or (d.exists() and not args.force):
            continue
        if d.exists():
            shutil.rmtree(d)
        for f in s.rglob("*"):
            if f.is_file():
                g = d / f.relative_to(s)
                g.parent.mkdir(parents=True, exist_ok=True)
                os.link(f, g)
        print(f"{d.name}: hard links of {s.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
