"""Map edge outline for the island edge (web/edge.js, owner pick 2026-12-10): the city's drawn outline, traced from its
tile pyramid (so it follows every cover change and city.trim_px cut), as polygon rings in map px.

reads  out/tiles/<city>_<style>/ (pyramid level with config ui.edge.trace_px map px per px + its .json manifest)
writes out/tiles/<city>_ui/edge.json  {"rings": [[x0, y0, x1, y1, ...], ...] (map px, outer rings + holes; fill even-odd),
                                        "box": [x0, y0, x1, y1], "puffs": [[x, y, w, sprite, alpha, amp, period s, phase]],
                                        "bank": [[x, y, w, sprite, alpha]] (cloud bank behind the back edges, the land hides its foot),
                                        "far": [[x, y, w, sprite, alpha]] (the open cloud sea further out), "sig": ...}
Skips when edge.json was made from the same pyramid manifest + numbers (--force = again).
Usage: 24_edge.py --district city
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

from typing import Any

import numpy as np
import shapely
from PIL import Image, ImageFilter
from shapely.affinity import affine_transform, translate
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


def puffs(g: MultiPolygon, E: dict[str, Any]) -> list[list[float]]:
    """Cloud puffs on the sea along the whole edge (web/edge.js draws them): rows of puffs at a distance out from the edge;
    each is pushed further out until no part of it (drawn top, flat base, wherever it drifts) is on the map, within
    clouds.margin of the edge, or (top) above the block's upper soil (clouds.cut under the edge).
    -> [x, y, w, sprite, alpha, amp, period s, phase] back to front (y)."""
    C = E["clouds"]
    rng = np.random.default_rng(C["seed"])
    sw, sh, sf = C["sprite"]
    flat = np.array([i % 3 == 2 for i in range(C["sprites"])])
    aspect = np.where(flat, sf / sw, sh / sw)
    bad_g = unary_union([g.buffer(C["margin"]), translate(g, 0, C["cut"])])
    shapely.prepare(bad_g)
    reach = E["sea_reach"]
    rings = [np.asarray(r.coords) for p in g.geoms for r in [p.exterior, *p.interiors]]
    cand = []
    B = C["bank"]
    for ri, (step, dr, wr, al, wisp) in enumerate(C["rows"]):
        for R in rings:
            seg = np.diff(R, axis=0)
            L = np.hypot(seg[:, 0], seg[:, 1])
            s = np.concatenate(([0], np.cumsum(L)))
            at = np.arange(step * 0.5, s[-1], step)
            i = np.clip(np.searchsorted(s, at, side="right") - 1, 0, len(seg) - 1)
            t = (at - s[i]) / np.maximum(L[i], 1e-9)
            x, y = R[i, 0] + seg[i, 0] * t, R[i, 1] + seg[i, 1] * t
            nx, ny = -seg[i, 1] / np.maximum(L[i], 1e-9), seg[i, 0] / np.maximum(L[i], 1e-9)
            # void side: flip where a step along the normal lands on the map
            inside = shapely.contains_xy(g, x + nx * 3, y + ny * 3)
            nx, ny = np.where(inside, -nx, nx), np.where(inside, -ny, ny)
            if ri < B["replace_rows"]:   # back edges: the bank (bank()) instead of the first rows
                front = ny > B["ny_max"]
                x, y, nx, ny = x[front], y[front], nx[front], ny[front]
            n = len(x)
            w = wr[0] + (wr[1] - wr[0]) * rng.random(n)
            d = dr[0] + (dr[1] - dr[0]) * rng.random(n)
            j = (rng.random(n) - 0.5) * step * 0.6
            sp = (np.flatnonzero(flat)[rng.integers(0, flat.sum(), n)] if wisp else rng.integers(0, C["sprites"], n))
            amp = C["drift"][0][0] + (C["drift"][0][1] - C["drift"][0][0]) * rng.random(n)
            per = C["drift"][1][0] + (C["drift"][1][1] - C["drift"][1][0]) * rng.random(n)
            ph = rng.random(n) * 2 * math.pi
            cand.append(np.stack([x, y, nx, ny, j, d, w, sp, amp, per, ph, np.full(n, al)], 1))
    A = np.concatenate(cand)
    x, y, nx, ny, j, d, w, sp, amp = (A[:, k] for k in range(9))
    sp = sp.astype(int)
    h, fl = w * aspect[sp], flat[sp]
    u = np.linspace(-1, 1, 9)
    ok = np.zeros(len(A), bool)
    todo = np.ones(len(A), bool)
    for _ in range(C["push_max"]):
        idx = np.flatnonzero(todo)
        if not len(idx):
            break
        cx = x[idx] - ny[idx] * j[idx] + nx[idx] * d[idx]
        cy = y[idx] + nx[idx] * j[idx] + ny[idx] * d[idx]
        hit = np.zeros(len(idx), bool)
        for dx in (-1, 0, 1):
            px = cx[:, None] + dx * amp[idx, None] + u[None] * 0.46 * w[idx, None]
            top = cy[:, None] - 0.7 * h[idx, None] + h[idx, None] * (np.where(fl[idx], 0.22, 0.06)[:, None] + 0.55 * u[None] ** 2) - amp[idx, None] * 0.22
            base = np.repeat((cy + 0.12 * h[idx] + amp[idx] * 0.22)[:, None], len(u), 1)
            hit |= shapely.contains_xy(bad_g, px, top).any(1) | shapely.contains_xy(bad_g, px, base).any(1)
        ok[idx[~hit]] = True
        todo[idx[~hit]] = False
        d[idx[hit]] += C["push_px"]
    cx, cy = x - ny * j + nx * d, y + nx * j + ny * d
    dist = shapely.distance(g, shapely.points(cx, cy))
    a = A[:, 11] * np.clip((reach[1] - dist) / (reach[1] - reach[0]), 0, 1)
    keep = ok & (a >= 0.04)
    out = [[round(float(cx[i])), round(float(cy[i])), round(float(w[i])), int(sp[i]), round(float(a[i]), 2), round(float(amp[i]), 1),
            round(float(A[i, 9]), 1), round(float(A[i, 10]), 2)] for i in np.flatnonzero(keep)]
    out.sort(key=lambda p: p[1])
    return out


def edge_points(g: MultiPolygon, step: float) -> np.ndarray:
    """Points every step map px along every ring: [x, y, outward normal x, outward normal y, tangent x, tangent y]."""
    out = []
    for R in (np.asarray(r.coords) for p in g.geoms for r in [p.exterior, *p.interiors]):
        seg = np.diff(R, axis=0)
        L = np.hypot(seg[:, 0], seg[:, 1])
        s = np.concatenate(([0], np.cumsum(L)))
        at = np.arange(step * 0.5, s[-1], step)
        i = np.clip(np.searchsorted(s, at, side="right") - 1, 0, len(seg) - 1)
        t = (at - s[i]) / np.maximum(L[i], 1e-9)
        tx, ty = seg[i, 0] / np.maximum(L[i], 1e-9), seg[i, 1] / np.maximum(L[i], 1e-9)
        x, y, nx, ny = R[i, 0] + seg[i, 0] * t, R[i, 1] + seg[i, 1] * t, -ty, tx
        inside = shapely.contains_xy(g, x + nx * 3, y + ny * 3)   # void side: flip where a step along the normal lands on the map
        nx, ny = np.where(inside, -nx, nx), np.where(inside, -ny, ny)
        out.append(np.stack([x, y, nx, ny, tx, ty], 1))
    return np.concatenate(out)


def bank(g: MultiPolygon, E: dict[str, Any]) -> list[list[float]]:
    """Cloud bank behind the back edges (outward normal pointing up the screen or sideways: no block side shows there):
    puffs whose flat base sits sink px inside the land, so the map (drawn over them) hides their foot and only their
    tops rise behind the cut. web/edge.js bakes them under the block side. -> [x, y, w, sprite, alpha] back to front."""
    C, B = E["clouds"], E["clouds"]["bank"]
    rng = np.random.default_rng(C["seed"] + 1)
    sw, sh, sf = C["sprite"]
    flat = np.array([i % 3 == 2 for i in range(C["sprites"])])
    aspect = np.where(flat, sf / sw, sh / sw)
    out = []
    for step, sink, wr, al in B["rows"]:
        P = edge_points(g, step)
        P = P[P[:, 3] <= B["ny_max"]]
        n = len(P)
        w = wr[0] + (wr[1] - wr[0]) * rng.random(n)
        k = sink[0] + (sink[1] - sink[0]) * rng.random(n)
        j = (rng.random(n) - 0.5) * step * 0.7
        sp = rng.integers(0, C["sprites"], n)
        h = w * aspect[sp]
        bx = P[:, 0] + P[:, 4] * j - P[:, 2] * k
        by = P[:, 1] + P[:, 5] * j - P[:, 3] * k
        out += [[round(float(bx[i])), round(float(by[i] - 0.1 * h[i])), round(float(w[i])), int(sp[i]), al] for i in range(n)]
    out.sort(key=lambda p: p[1])
    return out


def far(g: MultiPolygon, E: dict[str, Any]) -> list[list[float]]:
    """The open cloud sea beyond the edge rows, out to far.reach (what the widest zoomed-out view can show): a jittered
    grid of puffs, sparser and bigger the further out (density (1 + d / grow)^-2, width x (1 + d / grow)), none within
    far.min_px of the edge. -> [x, y, w, sprite, alpha] back to front."""
    C, F = E["clouds"], E["clouds"]["far"]
    rng = np.random.default_rng(C["seed"] + 2)
    x0, y0, x1, y1 = g.bounds
    rx, ry = F["reach"]
    S = F["step"]
    gx, gy = np.meshgrid(np.arange(x0 - rx, x1 + rx, S), np.arange(y0 - ry, y1 + ry, S))
    x = gx.ravel() + (rng.random(gx.size) - 0.5) * S
    y = gy.ravel() + (rng.random(gx.size) - 0.5) * S
    d = shapely.distance(g, shapely.points(x, y))
    f = 1 + d / F["grow"]
    keep = (rng.random(len(x)) < f ** -2) & (d >= F["min_px"])
    x, y, d, f = x[keep], y[keep], d[keep], f[keep]
    n = len(x)
    w = (F["width"][0] + (F["width"][1] - F["width"][0]) * rng.random(n)) * f
    flat = np.flatnonzero([i % 3 == 2 for i in range(C["sprites"])])
    sp = np.where(rng.random(n) < F["flat_share"], flat[rng.integers(0, len(flat), n)], rng.integers(0, C["sprites"], n))
    keep = d >= F["min_px"] + w * 0.5   # the whole puff stays clear of the edge rows
    a = F["alpha"][0] + (F["alpha"][1] - F["alpha"][0]) * rng.random(n)
    out = [[round(float(x[i])), round(float(y[i])), round(float(w[i])), int(sp[i]), round(float(a[i]), 2)] for i in np.flatnonzero(keep)]
    out.sort(key=lambda p: p[1])
    return out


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
    num = {n: E[n] for n in ("trace_px", "close_px", "inset_px", "round_px", "simplify_px", "min_area_px", "min_hole_px", "sea_reach", "clouds")}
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
    pf, bk, fr = puffs(g, E), bank(g, E), far(g, E)
    x0, y0, x1, y1 = g.bounds
    out_f.parent.mkdir(parents=True, exist_ok=True)
    out_f.write_text(json.dumps({"rings": rings, "box": [math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)],
                                 "puffs": pf, "bank": bk, "far": fr, "sig": sig}, separators=(",", ":")), encoding="utf-8")
    print(f"{out_f}: {len(rings)} rings, {sum(len(r) // 2 for r in rings)} points, {len(pf)} puffs, {len(bk)} bank, {len(fr)} far, level {level} ({w}x{h} px)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
