"""Progress for the early launch (#3): how much of Frankfurt is done -> out/tiles/<district>_ui/progress.json.

Y = grid squares (config grid) that touch the city boundary (OSM admin boundary, config progress.boundary_query,
cached once as data/raw/osm/boundary_city.json; >= progress.min_share of the square inside). X = those squares in
the served district (+ progress.done_districts). Also writes, for the viewer: a north-up mini outline (cell bitmap +
boundary path in square units) and, in MOSAIC px (09_life projection, z = 0), the not-yet-done squares + city
boundary, so the paper beyond the map edge shows "coming soon" squares. Text: config ui.progress.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import requests
from shapely.geometry import box

from common import base_args, district_squares, load_config, path, resolve_squares, SQUARE_RE

poi = __import__("importlib").import_module("10_poi")
life = poi.life


def boundary(cfg: dict[str, Any]) -> Any:
    """City boundary polygon (EPSG:25832) from the cached Overpass answer (fetched once)."""
    dst = path(cfg, "raw") / "osm" / "boundary_city.json"
    if not dst.exists():
        oc = cfg["osm"]
        for i, url in enumerate(oc["overpass_urls"]):
            try:
                r = requests.post(url, data={"data": cfg["progress"]["boundary_query"]}, headers={"User-Agent": oc["user_agent"]}, timeout=oc["timeout_s"])
                r.raise_for_status()
                if not r.json()["elements"]:
                    raise requests.RequestException("empty answer")
                break
            except requests.RequestException as e:
                print(f"  {url}: {e}")
                if i == len(oc["overpass_urls"]) - 1:
                    raise
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(r.content)
        print(f"  wrote {dst} ({len(r.content) / 1e6:.1f} MB)")
    els = [e for e in poi.load_elements(dst, cfg["crs"]) if e["type"] == "relation"]
    if not els:
        raise RuntimeError(f"no boundary relation in {dst}")
    return max((e["geom"] for e in els), key=lambda g: g.area)


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    if not args.district:
        print("11_progress needs --district (the served district = done squares)")
        return 1
    cfg = load_config()
    resolve_squares(cfg, args)
    done_ids = set(district_squares(cfg, args.district))
    for d in cfg["progress"]["done_districts"]:
        done_ids |= set(district_squares(cfg, d))
    return write_progress(cfg, args.district, done_ids, path(cfg, "tiles") / f"{args.district}_ui" / "progress.json", args.force)


def write_progress(cfg: dict[str, Any], district: str, done_ids: set[str], out_json: Path, force: bool = False) -> int:
    """progress.json in the MOSAIC px of `district` (#24 city mode: the anchor = map px) with these done squares."""
    pg, g = cfg["progress"], cfg["grid"]
    crop = poi.mosaic_crop(cfg, district)
    if not crop:
        print(f"need {district} mosaics with one common crop (05_stitch.py)")
        return 1
    origin, size = crop
    key = hashlib.sha1(json.dumps([pg, g, cfg["ui"], origin, size, sorted(done_ids)], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    if out_json.exists() and not force and json.loads(out_json.read_text("utf-8")).get("key") == key \
            and out_json.stat().st_mtime > Path(__file__).stat().st_mtime:
        print(f"skip {out_json} (up to date)")
        return 0
    city = boundary(cfg)
    S, ox, oy = g["square_size_m"], g["origin_x"], g["origin_y"]
    x0, y0, x1, y1 = city.bounds
    c0, c1 = math.floor((x0 - ox) / S), math.ceil((x1 - ox) / S)
    r0, r1 = math.floor((y0 - oy) / S), math.ceil((y1 - oy) / S)
    cells: dict[tuple[int, int], bool] = {}
    for r in range(r0, r1):
        for c in range(c0, c1):
            b = box(ox + c * S, oy + r * S, ox + (c + 1) * S, oy + (r + 1) * S)
            if city.intersection(b).area / (S * S) >= pg["min_share"]:
                cells[(c, r)] = f"x{c}_y{r}" in done_ids
    done_in = [k for k, v in cells.items() if v]
    total, done = len(cells), len(done_in)
    pct = 100 * done / total if total else 0
    pct_s = f"{pct:.1f}" if pct < 10 else f"{pct:.0f}"
    # mini outline, north up: rows from the top (max row first), boundary in square units
    nr, nc = r1 - r0, c1 - c0
    bitmap = ["".join(("2" if cells[(c, r)] else "1") if (c, r) in cells else "0" for c in range(c0, c1)) for r in range(r1 - 1, r0 - 1, -1)]
    simp = city.simplify(pg["simplify_m"])
    rings = [np.asarray(p.exterior.coords) for p in getattr(simp, "geoms", [simp])]
    mini_rings = [[[round((x - ox) / S - c0, 2), round(r1 - (y - oy) / S, 2)] for x, y in ring] for ring in rings]
    # beyond the map edge (mosaic px, z = 0)
    pr = life.Proj(cfg, origin)
    soon = []
    for (c, r), d in sorted(cells.items()):
        if d:
            continue
        q = np.array([[ox + c * S, oy + r * S], [ox + (c + 1) * S, oy + r * S], [ox + (c + 1) * S, oy + (r + 1) * S], [ox + c * S, oy + (r + 1) * S]], float)
        soon.append(np.round(pr.img(q)).astype(int).ravel().tolist())
    city_px = [np.round(pr.img(ring)).astype(int).ravel().tolist() for ring in rings]
    data = {"v": 1, "key": key, "district": district, "size": size, "done": done, "total": total, "pct": pct_s,
            "done_cells": sorted(f"x{c}_y{r}" for c, r in done_in),
            "mini": {"cols": nc, "rows": nr, "bitmap": bitmap, "rings": mini_rings},
            "soon": soon, "city": city_px,
            "ui": {**cfg["ui"]["progress"], "fonts": cfg["ui"]["fonts"], "colours_ui": cfg["ui"]["colours"]}}
    out_json.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    out_json.write_text(txt, "utf-8")
    bad = [s for s in done_ids if SQUARE_RE.match(s) and (int(SQUARE_RE.match(s)[1]), int(SQUARE_RE.match(s)[2])) not in cells]
    print(f"{district}: {done} of {total} squares ({pct_s} %), city {city.area / 1e6:.0f} km2, grid {nc}x{nr}"
          f"{f', {len(bad)} done squares outside the city' if bad else ''} -> {out_json} ({len(txt) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
