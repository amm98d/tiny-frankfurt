"""Map edge outline (web/edge.js draws a line along it, owner 2026-12-10): the city's drawn outline, traced from its
tile pyramid (so it follows every cover change and city.trim_px cut), as polygon rings in map px.

reads  out/tiles/<city>_<style>/ (pyramid level with config ui.edge.trace_px map px per px + its .json manifest)
writes out/tiles/<city>_ui/edge.json  {"rings": [[x0, y0, x1, y1, ...], ...] (map px, outer rings + holes; fill even-odd),
                                        "box": [x0, y0, x1, y1], "sig": ...}
Skips when edge.json was made from the same pyramid manifest + numbers (--force = again).
Usage: 24_edge.py --district city
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from shapely.affinity import affine_transform
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).parent))
from common import base_args, load_config, path  # noqa: E402


def level_mask(pyr: Path, key: str, level: int, w: int, h: int, tile: int) -> np.ndarray:
    """Alpha > 0 of one pyramid level, stitched (w x h px)."""
    m = np.zeros((h, w), bool)
    d = pyr / f"{key}_files" / str(level)
    for f in d.glob("*.*"):
        c, r = (int(v) for v in f.stem.split("_"))
        a = np.asarray(Image.open(f).convert("RGBA"))[:, :, 3] > 0
        y0, x0 = r * tile, c * tile
        m[y0:y0 + a.shape[0], x0:x0 + a.shape[1]] = a[: h - y0, : w - x0]
    return m


def mask_polygon(m: np.ndarray) -> Polygon | MultiPolygon:
    """Mask -> polygon (px): row runs, rows with the same runs merged into one rect, then one union."""
    rects: list[Polygon] = []
    open_: dict[tuple[int, int], int] = {}
    prev: list[tuple[int, int]] = []
    for y in range(m.shape[0] + 1):
        row = m[y] if y < m.shape[0] else np.zeros(m.shape[1], bool)
        d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
        runs = list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))
        if runs != prev:
            for r in prev:
                rects.append(box(r[0], open_.pop(r), r[1], y))
            open_ = {r: y for r in runs}
            prev = runs
    return unary_union(rects)


def keep_parts(g: Polygon | MultiPolygon, min_area: float, min_hole: float) -> MultiPolygon:
    """Parts at least min_area big, holes at least min_hole big (map px^2)."""
    return MultiPolygon([Polygon(p.exterior, [i for i in p.interiors if Polygon(i).area >= min_hole])
                         for p in getattr(g, "geoms", [g]) if p.area >= min_area])


def rings_of(g: MultiPolygon) -> list[list[int]]:
    return [[int(round(v)) for xy in list(r.coords)[:-1] for v in xy] for p in g.geoms for r in [p.exterior, *p.interiors]]


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    name = args.district or "city"
    E = cfg["ui"]["edge"]
    style = cfg["deploy"]["styles"][0]
    key, tiles = f"{name}_{style}", path(cfg, "tiles")
    pyr = tiles / key
    man_f = pyr / f"{key}.json"
    if not man_f.exists():
        print(f"no city pyramid {key}: run 20_city.py --district all")
        return 1
    man = json.loads(man_f.read_text("utf-8"))
    anchor = json.loads((path(cfg, "mosaic") / f"{man['anchor']}_{style}.json").read_text("utf-8"))["origin_px"]
    fx, fy, fw, fh = man["frame"]
    ox, oy = fx - anchor[0], fy - anchor[1]   # pyramid px -> map px (as 08_deploy.city_config)
    k = E["trace_px"]
    level = man["levels"] - 1 - int(round(math.log2(k)))
    num = {n: E[n] for n in ("trace_px", "close_px", "inset_px", "round_px", "simplify_px", "min_area_px", "min_hole_px")}
    sig = [hashlib.sha1(man_f.read_bytes()).hexdigest()[:12], num]
    out_f = tiles / f"{name}_ui" / "edge.json"
    if out_f.exists() and not args.force and json.loads(out_f.read_text("utf-8")).get("sig") == sig:
        print(f"{out_f}: up to date")
        return 0
    w, h = math.ceil(fw / k), math.ceil(fh / k)
    m = level_mask(pyr, key, level, w, h, man["tile"])
    c = max(1, round(E["close_px"] / k)) * 2 + 1   # closing: pinholes / hairline gaps in the alpha go
    m = np.asarray(Image.fromarray(m).convert("L").filter(ImageFilter.MaxFilter(c)).filter(ImageFilter.MinFilter(c))) > 127
    g = mask_polygon(m)
    g = affine_transform(g, [k, 0, 0, k, ox, oy])   # map px
    # cut line: a bit inside the drawn edge (no ragged fringe), corners rounded, then simplified
    r = E["round_px"]
    g = g.buffer(-E["inset_px"] - r, join_style="mitre").buffer(r, quad_segs=3).simplify(E["simplify_px"])   # stays inside: tol <= inset
    g = keep_parts(g, E["min_area_px"], E["min_hole_px"])
    rings = rings_of(g)
    x0, y0, x1, y1 = g.bounds
    out_f.parent.mkdir(parents=True, exist_ok=True)
    out_f.write_text(json.dumps({"rings": rings, "box": [math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)],
                                 "sig": sig}, separators=(",", ":")), encoding="utf-8")
    print(f"{out_f}: {len(rings)} rings, {sum(len(r) // 2 for r in rings)} points, level {level} ({w}x{h} px)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
