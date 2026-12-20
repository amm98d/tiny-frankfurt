"""Street life data for the viewer overlay (#9): roads, trams, footpaths, river -> out/tiles/<d>_life/.

From the cached OSM ground file (data/raw/osm, 01_fetch_data) builds compact paths in MOSAIC pixels (same
projection + crop as 05_stitch, so they sit on every style's map): car lanes (driving on the right, one path
per lane), tram tracks (direction guessed from the parallel track), footpaths + stroll lines on plazas,
boat lanes on the river (keep right) and glint lanes (river flow direction). Bridges: paths on a bridge are
lifted to the deck height found in the Google depth (out/google/<id>_depth.exr, else our render EXR).
Also writes occlusion mask chunks (mask_<cx>_<cy>.png, 1-bit): px where something stands > life.mask.z_min_m
above the ground (buildings, trees in front) -> the viewer erases life there; deck_<cx>_<cy>.png = bridge decks
(boats + glints pass under them). #16: cyclist paths (OSM cycleways, bike lanes on roads, river promenade). --qa draws the paths onto the
stitched map: out/qa/life_align.png. Config: life (config/project.yaml). Drawn by web/index.html.
T69: every car lane gets its cars per km (road_km: one density by road type x centre x Stadtteil factor, life.density);
fill / seam / gap / edge districts (life.patches) get life pieces <d>_<n>_life with only the streets no main area has.
--out <dir> writes into another tiles folder (previews).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import shapely
import shapely.affinity
from PIL import Image, ImageDraw
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import linemerge, unary_union

from common import base_args, data_root, district_mosaic_metas, district_squares, load_config, m_per_px, path, render_frame, resolve_squares, union_bbox, square_bbox, view_axes, planned_crop
from google_tiles import read_channel
from osm_ground import Osm, find_osm, load_osm, parse_m

YES = {"yes", "true", "1"}


# --- projection: world (EPSG:25832, z up) -> mosaic px (x right, y down; pixel i covers [i, i+1)) --------------
class Proj:
    def __init__(self, cfg: dict[str, Any], origin_px: list[int]) -> None:
        right, up, _ = view_axes(cfg)
        m = m_per_px(cfg)
        g = cfg["grid"]
        self.A = np.array([[right[0] / m, right[1] / m], [-up[0] / m, -up[1] / m]])
        self.t = -(self.A @ np.array([g["origin_x"], g["origin_y"]])) - np.array(origin_px, float)
        self.uz = -up[2] / m  # image y per metre of height

    def img(self, xy: np.ndarray, z: np.ndarray | float = 0.0) -> np.ndarray:
        p = np.asarray(xy, float) @ self.A.T + self.t
        p[:, 1] += self.uz * np.asarray(z, float)
        return p

    def world(self, px: np.ndarray) -> np.ndarray:
        """Inverse at z = 0."""
        return (np.asarray(px, float) - self.t) @ np.linalg.inv(self.A).T


# --- height above ground per mosaic px (from depth) -------------------------------------------------------------
def height_map(cfg: dict[str, Any], squares: list[str], origin: list[int], size: list[int],
               ground_px: int | None = None) -> tuple[np.ndarray, list[str]]:
    """ground_px (T69 pieces): heights above the LOCAL ground (lowest px within ground_px blocks, min over 3 x 3
    blocks), not above the flat render ground: in some fill / seam squares the depth put open fields 10-35 m "high"
    (terrain), so the mask hid every car there."""
    W, H = size
    right, up, back = view_axes(cfg)
    g = cfg["grid"]
    hm = np.full((H, W), -np.inf, np.float32)
    best = np.full((H, W), -1.0, np.float32)
    used: list[str] = []
    for s in squares:
        f = render_frame(cfg, s)
        x0, y0, w, h = f["px_window"]
        if x0 + w <= origin[0] or x0 >= origin[0] + W or y0 + h <= origin[1] or y0 >= origin[1] + H:
            continue   # window outside this frame
        m = f["m_per_px"]
        src = data_root() / "out" / "google" / f"{s}_depth.exr"   # the data checkout (a worktree has no out/google)
        if not src.exists():
            src = path(cfg, "render") / f"{s}.exr"
        if not src.exists():
            print(f"  {s}: no depth (google or render EXR), no occlusion there")
            continue
        used.append(str(src))
        d = read_channel(src, "Depth.Z")
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        u, v = (x0 + xx + 0.5) * m, -(y0 + yy + 0.5) * m
        px, py, pz = u * right[0] + v * up[0], u * right[1] + v * up[1], v * up[2]
        t = -pz / back[2]
        gx, gy = g["origin_x"] + px + t * back[0], g["origin_y"] + py + t * back[1]
        tx, ty = f["target"]
        ground = cfg["render"]["camera_distance_m"] + (tx - gx) * back[0] + (ty - gy) * back[1]
        z = np.where(d < 1e6, (ground - d) * back[2], -np.inf).astype(np.float32)
        wx = np.minimum(np.arange(w), np.arange(w)[::-1])[None, :]
        wy = np.minimum(np.arange(h), np.arange(h)[::-1])[:, None]
        wt = np.minimum(wx, wy).astype(np.float32)  # nearer the window centre wins
        ax0, ay0 = x0 - origin[0], y0 - origin[1]
        sx0, sy0, sx1, sy1 = max(0, ax0), max(0, ay0), min(W, ax0 + w), min(H, ay0 + h)
        if sx1 <= sx0 or sy1 <= sy0:
            continue
        zz = z[sy0 - ay0:sy1 - ay0, sx0 - ax0:sx1 - ax0]
        ww = wt[sy0 - ay0:sy1 - ay0, sx0 - ax0:sx1 - ax0]
        tgt, bw = hm[sy0:sy1, sx0:sx1], best[sy0:sy1, sx0:sx1]
        take = ww > bw
        tgt[take], bw[take] = zz[take], ww[take]
    if ground_px:
        hm = hm - local_ground(hm, ground_px)
    return hm, used


def local_ground(hm: np.ndarray, B: int) -> np.ndarray:
    """Ground height per px where it lies ABOVE the render ground (raised terrain): the 10th percentile height of each
    B x B block, mean over its 3 x 3 blocks, bilinear between block centres, never below 0 (elsewhere the heights stay
    as for every other area). Whole-block halls / orchards count as ground there (cars show through)."""
    import warnings
    H, W = hm.shape
    gh, gw = -(-H // B), -(-W // B)
    pad = np.full((gh * B, gw * B), np.nan, np.float32)
    pad[:H, :W] = np.where(np.isfinite(hm), hm, np.nan)
    blocks = pad.reshape(gh, B, gw, B).transpose(0, 2, 1, 3).reshape(gh, gw, B * B)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        g = np.nanpercentile(blocks, 10, axis=2)
        p = np.pad(g, 1, constant_values=np.nan)
        g = np.nanmean(np.stack([p[dy:dy + gh, dx:dx + gw] for dy in range(3) for dx in range(3)]), axis=0)
    g = np.clip(np.nan_to_num(g, nan=0.0), 0, None).astype(np.float32)
    fy = np.clip((np.arange(H) + 0.5) / B - 0.5, 0, gh - 1)
    fx = np.clip((np.arange(W) + 0.5) / B - 0.5, 0, gw - 1)
    y0, x0 = np.floor(fy).astype(int), np.floor(fx).astype(int)
    y1, x1 = np.minimum(y0 + 1, gh - 1), np.minimum(x0 + 1, gw - 1)
    wy, wx = (fy - y0)[:, None].astype(np.float32), (fx - x0)[None, :].astype(np.float32)
    top = g[y0][:, x0] * (1 - wx) + g[y0][:, x1] * wx
    bot = g[y1][:, x0] * (1 - wx) + g[y1][:, x1] * wx
    return top * (1 - wy) + bot * wy


def lookup(hm: np.ndarray, p: np.ndarray) -> np.ndarray:
    H, W = hm.shape
    ix, iy = np.floor(p[:, 0]).astype(int), np.floor(p[:, 1]).astype(int)
    ok = (ix >= 0) & (iy >= 0) & (ix < W) & (iy < H)
    out = np.full(len(p), np.nan, np.float32)
    out[ok] = hm[iy[ok], ix[ok]]
    return out


def surface_z(pr: Proj, hm: np.ndarray, pts: np.ndarray, zc: np.ndarray) -> tuple[float, float]:
    """Height z where the depth agrees with points at z (bridge decks, water surface): argmin median |zs - z|."""
    best, cost = 0.0, math.inf
    for z in zc:
        zs = lookup(hm, pr.img(pts, z))
        zs = zs[np.isfinite(zs)]
        if len(zs) < 3:
            continue
        c = float(np.median(np.abs(zs - z)))
        if c < cost:
            best, cost = float(z), c
    return best, cost


def sample_pts(geom: Any, step: float) -> np.ndarray:
    if isinstance(geom, (Polygon, MultiPolygon)):
        b = geom.bounds
        xs, ys = np.meshgrid(np.arange(b[0], b[2], step), np.arange(b[1], b[3], step))
        xs, ys = xs.ravel(), ys.ravel()
        ok = shapely.contains_xy(geom, xs, ys)
        pts = np.c_[xs[ok], ys[ok]]
        return pts if len(pts) else np.array(geom.representative_point().coords)
    n = max(2, int(geom.length / step) + 1)
    return np.array([geom.interpolate(d).coords[0] for d in np.linspace(0, geom.length, n)])


# --- helpers ----------------------------------------------------------------------------------------------------
def layer(tags: dict[str, str]) -> float:
    try:
        return float(tags.get("layer", "0").split(";")[0])
    except ValueError:
        return 0.0


def underground(tags: dict[str, str]) -> bool:
    return tags.get("tunnel", "no") != "no" or layer(tags) < 0 or tags.get("indoor") in YES or tags.get("location") == "underground"


def is_bridge(tags: dict[str, str]) -> bool:
    return tags.get("bridge", "no") != "no" or tags.get("man_made") == "bridge"


def lines_of(g: Any) -> list[LineString]:
    if g.is_empty:
        return []
    if isinstance(g, LineString):
        return [g]
    return [x for x in getattr(g, "geoms", []) for x in lines_of(x)]


def polys_of(g: Any) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [x for x in getattr(g, "geoms", []) for x in polys_of(x)]


def orient(line: LineString, ref: LineString) -> LineString:
    """Flip line if it runs against the nearest direction of ref."""
    c = np.array(line.coords)
    a, b = c[0], c[-1]
    da, db = ref.project(Point(a)), ref.project(Point(b))
    return line if db >= da else LineString(c[::-1])


class Builder:
    def __init__(self, cfg: dict[str, Any], pr: Proj, hm: np.ndarray, size: list[int]) -> None:
        self.cfg, self.lc, self.pr, self.hm = cfg, cfg["life"], pr, hm
        W, H = size
        pad = 40
        self.clip = box(-pad, -pad, W + pad, H + pad)
        self.decks: list[tuple[Polygon, float]] = []  # world polygon, deck z

    def zfield(self, xy: np.ndarray) -> np.ndarray:
        z = np.zeros(len(xy))
        for poly, dz in self.decks:
            inside = shapely.contains_xy(poly, xy[:, 0], xy[:, 1])
            z[inside] = np.maximum(z[inside], dz)
        return z

    def to_img(self, line: LineString, z: float | None = None) -> list[list[int]]:
        """World line -> list of mosaic-px int paths (z None: deck heights from zfield, smoothed)."""
        d = self.lc["deck"]
        ln = shapely.segmentize(line, d["densify_m"])
        xy = np.array(ln.coords)[:, :2]
        if z is None:
            zz = self.zfield(xy)
            if zz.any():
                k = max(1, int(d["smooth_m"] / d["densify_m"]))
                zz = np.convolve(np.pad(zz, k, mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), "valid")
        else:
            zz = np.full(len(xy), z)
        p = self.pr.img(xy, zz)
        out = []
        for piece in lines_of(LineString(p).simplify(0.45).intersection(self.clip)):
            c = np.rint(np.array(piece.coords)).astype(int)
            keep = np.r_[True, np.any(c[1:] != c[:-1], axis=1)]
            c = c[keep]
            if len(c) >= 2:
                out.append(c.ravel().tolist())
        return out

    def to_img_poly(self, poly: Polygon, z: float) -> list[list[int]]:
        """Rings in mosaic px (exterior first, then holes; fill even-odd)."""
        rings = [self.pr.img(np.array(r.coords)[:, :2], z) for r in (poly.exterior, *poly.interiors)]
        p = Polygon(rings[0], rings[1:]).buffer(0).simplify(0.6).intersection(self.clip)
        return [np.rint(np.array(r.coords)).astype(int).ravel().tolist() for q in polys_of(p) if q.area > 4 for r in (q.exterior, *q.interiors)]


def px_len(c: list[int]) -> float:
    a = np.array(c, float).reshape(-1, 2)
    return float(np.hypot(*np.diff(a, axis=0).T).sum())


# --- layers -----------------------------------------------------------------------------------------------------
def find_decks(b: Builder, osm: Osm, ext: Polygon) -> list[tuple[Polygon, float]]:
    lc, d = b.lc, b.lc["deck"]
    zc = np.arange(0.0, d["z_max"] + 1e-6, d["z_step"])
    lw = lc["roads"]["lane_width_m"]
    geoms: list[Polygon] = []
    for w in osm.ways:
        t = w.tags
        if not is_bridge(t) or underground(t):
            continue
        if t.get("man_made") == "bridge" and w.closed:
            geoms.append(Polygon(w.xy).buffer(0))
        elif "highway" in t or "railway" in t:
            n = parse_m(t.get("lanes")) or 1
            width = parse_m(t.get("width")) or max(3.0, n * lw)
            geoms.append(LineString(w.xy).buffer(width / 2 + lc["mask"]["deck_pad_m"], cap_style="flat"))
    for tags, g in osm.areas:
        if tags.get("man_made") == "bridge":
            geoms.extend(polys_of(g))
    decks = []
    for g in geoms:
        if g.is_empty or not g.intersects(ext):
            continue
        z, cost = surface_z(b.pr, b.hm, sample_pts(g, d["sample_m"]), zc)
        if cost < 2.0 and z > 0.4:
            decks.append((g, z))
    return decks


def density_zones(cfg: dict[str, Any]) -> list[tuple[Any, float]]:
    """T69 (owner 2026-12-19): [(world polygon, density x)]: Stadtteile whose factor min(1, today / proposed) < 1
    (life.density.stadtteile, polygons from the districts layer's cached OSM answer), then the centre outline x centre."""
    dc = cfg["life"]["density"]
    zones: list[tuple[Any, float]] = []
    src = path(cfg, "raw") / "osm" / "stadtteile.json"
    want = {n: min(1.0, a / b) for n, (a, b) in dc["stadtteile"].items() if b > 0 and a < b}
    if want:
        if not src.exists():
            raise SystemExit(f"no {src}: run 22_districts.py first (Stadtteil borders for life.density)")
        st = importlib.import_module("22_districts").stadtteile(cfg, json.loads(src.read_text("utf-8")))[0]
        names = {e["tags"]["name"]: p for e, p in st}
        miss = sorted(set(dc["stadtteile"]) - set(names))
        if miss:
            print(f"  warning: life.density.stadtteile not in the districts layer: {', '.join(miss)}")
        zones += [(names[n].buffer(0), f) for n, f in sorted(want.items()) if n in names]
    zones.append((Polygon(cfg["life"]["zone"]["centre"]), float(dc["centre"])))
    for z, _ in zones:
        shapely.prepare(z)
    return zones


def split_density(line: LineString, zones: list[tuple[Any, float]]) -> list[tuple[LineString, float]]:
    """A lane cut at the density zone borders: [(piece, density x)] (x = product of the zones it lies in)."""
    def pieces(g: Any) -> list[LineString]:
        ls = lines_of(g)
        return [q for q in (lines_of(linemerge(ls, directed=True)) if len(ls) > 1 else ls) if q.length > 1.0]   # directed: keep the driving direction

    parts = [(line, 1.0)]
    for poly, mult in zones:
        out = []
        for ln, f in parts:
            if not poly.intersects(ln):
                out.append((ln, f))
            elif poly.contains(ln):
                out.append((ln, f * mult))
            else:
                out += [(q, f * mult) for q in pieces(ln.intersection(poly))] + [(q, f) for q in pieces(ln.difference(poly))]
        parts = out
    return parts


def roads(b: Builder, osm: Osm) -> tuple[list[list[int]], list[float]]:
    """Car lanes [class, x0, y0, ...] + per lane its cars per km (T69): class per_km (per direction) / the lanes of that
    direction x the density zones (centre, Stadtteile) it lies in; classes in life.density.exempt (motorway / trunk) skip them."""
    rc = b.lc["roads"]
    exempt = set(b.lc["density"].get("exempt", []))
    names = list(rc["classes"])
    lw = rc["lane_width_m"]
    zones = density_zones(b.cfg)
    groups: dict[tuple[int, float, int], list[LineString]] = {}   # (class, lane offset, lanes in that direction)
    for w in osm.ways:
        t = w.tags
        hw = t.get("highway")
        if hw not in rc["classes"] or underground(t) or t.get("area") in YES:
            continue
        if any(t.get(k) in v for k, v in rc["skip"].items()):
            continue
        ci = names.index(hw)
        n = int(parse_m(t.get("lanes")) or rc["classes"][hw]["lanes"])
        line = LineString(w.xy)
        ow = t.get("oneway", "")
        if ow == "-1":
            line, ow = line.reverse(), "yes"
        if ow in YES or t.get("junction") in ("roundabout", "circular"):
            n = max(1, int(parse_m(t.get("lanes")) or (1 if hw.endswith("_link") or rc["classes"][hw]["lanes"] <= 2 else 2)))
            for i in range(n):
                groups.setdefault((ci, (i - (n - 1) / 2) * lw, n), []).append(line)
        else:
            nf = int(parse_m(t.get("lanes:forward")) or max(1, n // 2))
            nb = int(parse_m(t.get("lanes:backward")) or max(1, n - nf))
            for i in range(nf):
                groups.setdefault((ci, -(i + 0.5) * lw, nf), []).append(line)
            for i in range(nb):
                groups.setdefault((ci, -(i + 0.5) * lw, nb), []).append(line.reverse())
    out, dens = [], []
    for (ci, off, nd), ls in groups.items():
        per_lane = float(rc["classes"][names[ci]]["per_km"]) / nd
        for chain in lines_of(linemerge(ls, directed=True)):
            if chain.length < b.lc["min_len_m"]:
                continue
            lane = chain if abs(off) < 1e-6 else chain.offset_curve(off, join_style="mitre", mitre_limit=3)
            for ln in lines_of(lane):
                ln = ln.simplify(b.lc["simplify_m"])
                for piece, f in ([(ln, 1.0)] if names[ci] in exempt else split_density(ln, zones)):
                    for c in b.to_img(piece):
                        out.append([ci, *c])
                        dens.append(round(per_lane * f, 3))
    return out, dens


def trams(b: Builder, osm: Osm) -> list[list[int]]:
    tc = b.lc["trams"]
    ls = [LineString(w.xy) for w in osm.ways if w.tags.get("railway") in tc["railways"] and not underground(w.tags)]
    chains = [c for c in lines_of(linemerge(ls)) if c.length >= b.lc["min_len_m"]]
    tree = shapely.STRtree(chains)
    out = []
    for i, c in enumerate(chains):
        vote = 0.0
        for d in np.linspace(0.1, 0.9, 7) * c.length:
            p, q = np.array(c.interpolate(d).coords[0]), np.array(c.interpolate(min(c.length, d + 1)).coords[0])
            tan = q - p
            for j in tree.query(Point(p).buffer(tc["pair_m"])):
                if j == i:
                    continue
                o = chains[j]
                r = np.array(o.interpolate(o.project(Point(p))).coords[0]) - p
                if 0.5 < np.hypot(*r) < tc["pair_m"]:
                    vote += np.sign(tan[0] * r[1] - tan[1] * r[0])  # > 0: other track on the left = right-hand OK
        if vote < 0:
            c = c.reverse()
        for x in b.to_img(c.simplify(b.lc["simplify_m"])):
            out.append(x)
    return out


def walks(b: Builder, osm: Osm, seed: int, water: Any = None) -> tuple[list[list[int]], list[int], list[LineString]]:
    """Footpaths + plaza stroll lines; flags: 1 = plaza, 2 = riverside promenade (#15: crowds drawn on both).
    Also returns the promenade world lines (#16: some cyclists ride there)."""
    wc = b.lc["walk"]
    ls = [LineString(w.xy) for w in osm.ways if w.tags.get("highway") in wc["highways"] and not underground(w.tags)
          and w.tags.get("area") not in YES and not (w.closed and w.tags.get("highway") == "pedestrian" and w.tags.get("area") != "no")]
    out, flags, proms = [], [], []
    shore = water.buffer(wc["promenade_m"]) if water is not None and not water.is_empty else None
    for c in lines_of(linemerge(ls)):
        if c.length >= b.lc["min_len_m"]:
            prom = 0
            if shore is not None:
                inside = c.intersection(shore).length
                prom = 2 if inside > 0.6 * c.length else 0
            if prom:
                proms.append(c)
            for x in b.to_img(c.simplify(b.lc["simplify_m"])):
                out.append(x)
                flags.append(prom)
    # plazas: pedestrian areas + squares -> random stroll lines (deterministic)
    plazas: list[Polygon] = []
    for w in osm.ways:
        t = w.tags
        if w.closed and not underground(t) and ((t.get("highway") == "pedestrian" and t.get("area") != "no") or t.get("place") == "square"
                                                or t.get("area:highway") == "pedestrian"):
            plazas.append(Polygon(w.xy).buffer(0))
    for tags, g in osm.areas:
        if tags.get("highway") == "pedestrian" or tags.get("place") == "square" or tags.get("area:highway") == "pedestrian":
            plazas.extend(polys_of(g))
    rng = np.random.default_rng(seed)
    for poly in plazas:
        inner = poly.buffer(-0.8)
        if inner.is_empty or not inner.intersects(b.ext):
            continue
        n = min(wc["plaza_max_lines"], int(poly.area / wc["plaza_m2_per_line"]))
        bx = inner.bounds
        made, tries = 0, 0
        while made < n and tries < 30 * n:
            tries += 1
            p, q = rng.uniform(bx[:2], bx[2:], (2, 2))
            ln = LineString([p, q])
            if ln.length >= b.lc["min_len_m"] and inner.contains(ln):
                for x in b.to_img(ln):
                    out.append(x)
                    flags.append(1)
                made += 1
    return out, flags, proms


def bikes(b: Builder, osm: Osm, proms: list[LineString]) -> list[list[int]]:
    """#16 cyclist paths [class, x0, y0, ...] in riding direction: 0 = cycleway / designated path (keep right),
    1 = bike lane on a road (OSM cycleway[:right|:left|:both], at the kerb), 2 = river promenade (both ways)."""
    bc, rc = b.lc["bikes"], b.lc["roads"]
    groups: dict[tuple[int, float], list[LineString]] = {}

    def add(cls: int, off: float, ln: LineString) -> None:
        groups.setdefault((cls, round(off, 2)), []).append(ln)

    for w in osm.ways:
        t = w.tags
        if underground(t) or t.get("area") in YES:
            continue
        hw = t.get("highway")
        line = LineString(w.xy)
        if hw == "cycleway" or (hw in bc["path_highways"] and t.get("bicycle") == "designated"):
            ow = t.get("oneway:bicycle", t.get("oneway", ""))
            if ow == "-1":
                line, ow = line.reverse(), "yes"
            add(0, -bc["track_off_m"], line)
            if ow not in YES:
                add(0, -bc["track_off_m"], line.reverse())
            continue
        if hw not in rc["classes"]:
            continue
        side = {"right": t.get("cycleway:right"), "left": t.get("cycleway:left")}
        for k in ("cycleway", "cycleway:both"):
            if t.get(k) in bc["lane_values"]:
                side = {s: side[s] or t[k] for s in side}
        if not any(v in bc["lane_values"] for v in side.values()):
            continue
        n = parse_m(t.get("lanes")) or rc["classes"][hw]["lanes"]
        half = (parse_m(t.get("width")) or n * rc["lane_width_m"]) / 2 - bc["kerb_m"]
        oneway = t.get("oneway") in YES or t.get("junction") in ("roundabout", "circular")
        if t.get("oneway") == "-1":
            line, oneway = line.reverse(), True
        if side["right"] in bc["lane_values"]:
            add(1, -half, line)
        if side["left"] in bc["lane_values"]:
            back = not oneway or t.get("cycleway:left:oneway") == "-1" or str(side["left"]).startswith("opposite")
            if back:
                add(1, -half, line.reverse())
            else:
                add(1, half, line)
    for c in proms:
        add(2, -bc["prom_off_m"], c)
        add(2, -bc["prom_off_m"], c.reverse())
    out = []
    for (cls, off), ls in groups.items():
        for chain in lines_of(linemerge(ls, directed=True)):
            if chain.length < b.lc["min_len_m"]:
                continue
            for ln in lines_of(chain.offset_curve(off, join_style="mitre", mitre_limit=3)):
                for c in b.to_img(ln.simplify(b.lc["simplify_m"])):
                    out.append([cls, *c])
    return out


def river(b: Builder, osm: Osm, ext: Polygon) -> dict[str, Any]:
    rc, d = b.lc["river"], b.lc["deck"]
    cl = [LineString(w.xy) for w in osm.ways if w.tags.get("waterway") == "river" and w.tags.get("name") in rc["names"]]
    water_parts = [Polygon(w.xy).buffer(0) for w in osm.ways if w.closed and w.tags.get("natural") == "water" and w.tags.get("water") == "river"]
    water_parts += [g for tags, g in osm.areas if tags.get("natural") == "water" and tags.get("water") == "river"]
    if not cl or not water_parts:
        return {}
    # closed water ways have no holes: cut islands (relation inner rings + place=island/islet) back out
    holes = [Polygon(r) for g in water_parts for p in polys_of(g) for r in p.interiors]
    holes += [Polygon(w.xy).buffer(0) for w in osm.ways if w.closed and w.tags.get("place") in ("island", "islet")]
    holes += [g for tags, g in osm.areas if tags.get("place") in ("island", "islet")]
    water = unary_union(water_parts).difference(unary_union(holes) if holes else Polygon()).intersection(ext.buffer(200))
    if water.intersection(ext).is_empty:   # #30: the river is in the OSM file but not inside this district (airport, farwest)
        return {}
    merged = lines_of(linemerge(cl, directed=True))
    centre = max(merged, key=lambda c: c.intersection(water).length)
    zw, cost = surface_z(b.pr, b.hm, sample_pts(water.intersection(ext), 25.0), np.arange(d["z_min"], 5.0, d["z_step"]))
    print(f"  river surface z = {zw:+.2f} m (depth fit {cost:.2f} m)")
    out: dict[str, Any] = {"z": zw, "water": [], "boats": [], "glints": [], "geom": water}
    for poly in polys_of(water.simplify(1.0)):
        out["water"].extend(b.to_img_poly(poly, zw))
    lane_area = water.buffer(-rc["bank_pad_m"])
    for direction, ref in ((0, centre), (1, centre.reverse())):
        for ln in lines_of(ref.offset_curve(-rc["boat_lane_m"]).intersection(lane_area)):
            if ln.length >= 100:
                for c in b.to_img(orient(ln, ref).simplify(b.lc["simplify_m"]), zw):
                    out["boats"].append([direction, *c])
    glint_area = water.buffer(-rc["glint_pad_m"])
    reach = 0.5 * max(water.bounds[2] - water.bounds[0], water.bounds[3] - water.bounds[1])
    reach = min(reach, 400.0)
    for off in np.arange(-reach, reach + 1e-6, rc["glint_step_m"]):
        lane = centre if abs(off) < 1e-6 else centre.offset_curve(float(off))
        for ln in lines_of(lane.intersection(glint_area)):
            if ln.length >= 20:
                out["glints"].extend(b.to_img(orient(ln, centre).simplify(1.0), zw))
    return out


# --- occlusion mask ----------------------------------------------------------------------------------------------
def morph(m: np.ndarray, n: int, grow: bool) -> np.ndarray:
    for _ in range(n):
        p = np.pad(m, 1, constant_values=not grow)
        nb = [p[1:-1, 1:-1], p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]]
        m = np.logical_or.reduce(nb) if grow else np.logical_and.reduce(nb)
    return m


def write_chunks(mask: np.ndarray, out_dir: Path, prefix: str, cp: int) -> list[list[int]]:
    """1-bit PNG chunks <prefix>_<cx>_<cy>.png (opaque = set); only chunks with something set."""
    for f in out_dir.glob(f"{prefix}_*.png"):
        f.unlink()
    H, W = mask.shape
    chunks = []
    for cy in range(0, H, cp):
        for cx in range(0, W, cp):
            part = mask[cy:cy + cp, cx:cx + cp]
            if not part.any():
                continue
            im = Image.fromarray(part.astype(np.uint8), "P")
            im.putpalette([0, 0, 0, 0, 0, 0])
            im.save(out_dir / f"{prefix}_{cx // cp}_{cy // cp}.png", transparency=0, bits=1, optimize=True)
            chunks.append([cx // cp, cy // cp])
    return chunks


def deck_mask(b: Builder, out_dir: Path, size: list[int]) -> dict[str, Any]:
    """#16: bridge decks as crisp 1-bit chunks (boats + glints pass under them); was an antialiased Path2D fill."""
    W, H = size
    im = Image.new("1", (W, H), 0)
    dr = ImageDraw.Draw(im)
    for poly, z in b.decks:
        rings = [b.pr.img(np.array(r.coords)[:, :2], z) for r in (poly.exterior, *poly.interiors)]
        for q in polys_of(Polygon(rings[0], rings[1:]).buffer(0).intersection(b.clip)):
            dr.polygon([(x - 0.5, y - 0.5) for x, y in np.array(q.exterior.coords)], fill=1)
            for r in q.interiors:
                dr.polygon([(x - 0.5, y - 0.5) for x, y in np.array(r.coords)], fill=0)
    cp = b.lc["mask"]["chunk_px"]
    return {"chunk": cp, "chunks": write_chunks(np.asarray(im, bool), out_dir, "deck", cp)}


def write_mask(b: Builder, out_dir: Path, size: list[int]) -> tuple[dict[str, Any], np.ndarray]:
    mc = b.lc["mask"]
    W, H = size
    thr = Image.new("F", (W, H), mc["z_min_m"])
    dr = ImageDraw.Draw(thr)
    for poly, z in sorted(b.decks, key=lambda d: d[1]):
        for ring in b.to_img_poly(poly, z):
            dr.polygon([(x - 0.5, y - 0.5) for x, y in np.array(ring).reshape(-1, 2)], fill=z + mc["z_min_m"])
    mask = b.hm > np.asarray(thr)
    if mc["open_px"]:
        mask = morph(morph(mask, mc["open_px"], False), mc["open_px"], True)
    cp = mc["chunk_px"]
    chunks = write_chunks(mask, out_dir, "mask", cp)
    print(f"  mask: {mask.mean() * 100:.1f} % of px hidden, {len(chunks)} chunks")
    return {"chunk": cp, "chunks": chunks}, mask


def visible(mask: np.ndarray, c: list[int]) -> float:
    """Share of a path (mosaic px) not hidden by the occlusion mask (#15: spawn life where it can be seen)."""
    a = np.array(c, float).reshape(-1, 2)
    seg = np.hypot(*np.diff(a, axis=0).T)
    t = [np.linspace(0, 1, max(2, int(L)), endpoint=False) for L in seg]
    p = np.concatenate([a[i] + (a[i + 1] - a[i]) * ti[:, None] for i, ti in enumerate(t)]).astype(int)
    H, W = mask.shape
    ok = (p[:, 0] >= 0) & (p[:, 1] >= 0) & (p[:, 0] < W) & (p[:, 1] < H)
    return round(1.0 - float(mask[p[ok, 1], p[ok, 0]].mean()), 2) if ok.any() else 1.0


# --- QA ----------------------------------------------------------------------------------------------------------
def qa_png(cfg: dict[str, Any], data: dict[str, Any], mosaic_tif: Path, out_dir: Path, spots: list[tuple[str, np.ndarray]]) -> Path:
    import pyvips
    full = pyvips.Image.new_from_file(str(mosaic_tif))
    cw, ch, sc = 720, 480, 2
    mask_full = Image.new("L", (full.width, full.height), 0)
    for cx, cy in data["mask"]["chunks"]:
        cp = data["mask"]["chunk"]
        mk = Image.open(out_dir / f"mask_{cx}_{cy}.png").convert("RGBA").getchannel("A")
        mask_full.paste(mk, (cx * cp, cy * cp))
    tiles = []
    for name, c in spots:
        x0 = int(np.clip(c[0] - cw / 2, 0, full.width - cw))
        y0 = int(np.clip(c[1] - ch / 2, 0, full.height - ch))
        crop = full.crop(x0, y0, cw, ch)
        base = Image.fromarray(np.ndarray(buffer=crop.write_to_memory(), dtype=np.uint8, shape=(ch, cw, crop.bands))[:, :, :3])
        left = base.resize((cw * sc, ch * sc), Image.NEAREST)
        right = base.copy()
        tint = Image.new("RGB", base.size, (255, 0, 255))
        right = Image.composite(Image.blend(right, tint, 0.35), right, mask_full.crop((x0, y0, x0 + cw, y0 + ch)))
        right = right.resize((cw * sc, ch * sc), Image.NEAREST)
        dr = ImageDraw.Draw(right)

        def poly(c: list[int], col: tuple[int, ...], w: int = 1, closed: bool = False) -> None:
            p = [((x - x0) * sc, (y - y0) * sc) for x, y in np.array(c).reshape(-1, 2)]
            if closed:
                p.append(p[0])
            dr.line(p, fill=col, width=w)

        for r in data["water"]:
            poly(r, (0, 200, 255), 1, True)
        for r in data["bridges"]:
            poly(r, (255, 255, 255), 1, True)
        for c in data["walks"]:
            poly(c, (0, 255, 255))
        for c in data["roads"]:
            poly(c[1:], (255, 220, 0), 2)
            a = np.array(c[1:]).reshape(-1, 2)  # direction tick at the end
            if len(a) >= 2:
                e = ((a[-1][0] - x0) * sc, (a[-1][1] - y0) * sc)
                dr.ellipse([e[0] - 3, e[1] - 3, e[0] + 3, e[1] + 3], fill=(255, 60, 0))
        for c in data["bikes"]:
            poly(c[1:], (0, 230, 90), 1)
        for c in data["trams"]:
            poly(c, (255, 0, 140), 3)
        for c in data["boats"]:
            poly(c[1:], (40, 90, 255), 3)
        for c in data["glints"][::3]:
            poly(c, (200, 240, 255))
        both = Image.new("RGB", (cw * sc * 2 + 8, ch * sc + 28), (20, 20, 20))
        both.paste(left, (0, 28))
        both.paste(right, (cw * sc + 8, 28))
        ImageDraw.Draw(both).text((8, 8), f"{name}: map | overlay (yellow lanes, red dot = lane end, magenta tram, cyan walk, blue boats, "
                                          "pink tint = occlusion mask)", fill=(255, 255, 255))
        tiles.append(both)
    sheet = Image.new("RGB", (tiles[0].width, sum(t.height for t in tiles)), (0, 0, 0))
    y = 0
    for t in tiles:
        sheet.paste(t, (0, y))
        y += t.height
    qa = path(cfg, "qa") / "life_align.png"
    qa.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(qa, optimize=True)
    return qa


def zone(cfg: dict[str, Any], pr: Proj, data: dict[str, Any]) -> dict[str, list[float]]:
    """Per path: share outside the centre outline (life.zone), 0 = inside .. 1 = fade_m or more outside (mean of samples)."""
    zc = cfg["life"]["zone"]
    centre, fade, step = Polygon(zc["centre"]), float(zc["fade_m"]), float(zc["sample_m"])
    out: dict[str, list[float]] = {}
    for k, skip in (("roads", 1), ("walks", 0), ("bikes", 1)):
        ws = []
        for c in data[k]:
            line = LineString(pr.world(np.array(c[skip:], float).reshape(-1, 2)))
            n = max(2, int(line.length / step) + 1)
            pts = shapely.points(np.array([line.interpolate(t, normalized=True).coords[0] for t in np.linspace(0, 1, n)]))
            ws.append(round(float(np.clip(shapely.distance(centre, pts) / fade, 0, 1).mean()), 2))
        out[k] = ws
    return out


def cfg_part(lc: dict[str, Any]) -> dict[str, Any]:
    """The parts of life.json that come straight from config (no geometry)."""
    return {
        "road_classes": [{"name": k, **v} for k, v in lc["roads"]["classes"].items()],
        "trams_cfg": {k: v for k, v in lc["trams"].items() if k != "railways"},
        "walk_cfg": {k: lc["walk"][k] for k in ("per_km", "crowd")},
        "river_cfg": {k: lc["river"][k] for k in ("boats_per_km", "glints_per_km", "shimmer_per_km")},
        "bikes_cfg": {"classes": lc["bikes"]["classes"]},
        "view": lc["view"],
    }


def view_only(cfg: dict[str, Any], district: str, tiles: Path) -> int:
    """--view-only: new view / zone / config parts into an existing life.json (paths, masks, key kept: a full run still
    rebuilds once the key differs). Only for config that does not change geometry. T69: car densities (road_km) are made
    per lane from OSM lane counts + Stadtteile, so a change of life.roads.classes / life.density needs a full run."""
    out_json = tiles / f"{district}_life" / "life.json"
    if not out_json.exists():
        print(f"no {out_json}: run without --view-only first")
        return 1
    data = json.loads(out_json.read_text("utf-8"))
    data.update(cfg_part(cfg["life"]))
    data["zone"] = zone(cfg, Proj(cfg, data["origin_px"]), data)
    txt = json.dumps(data, separators=(",", ":"))
    out_json.write_text(txt, "utf-8")
    print(f"  refreshed config parts + zone in {out_json} ({len(txt) / 1024:.0f} KB)")
    return 0


def osm_files(raw: Path, ext: tuple[float, float, float, float]) -> list[Path]:
    """One cached OSM file that covers ext, else every file that meets it (largest share first; T69 pieces)."""
    try:
        return [find_osm(raw, ext)]
    except FileNotFoundError:
        pass
    idx = json.loads((raw / "index.json").read_text("utf-8"))
    hit = [(n, b) for n, b in idx.items() if n.startswith("osm_") and (raw / n).exists()
           and b[0] < ext[2] and b[2] > ext[0] and b[1] < ext[3] and b[3] > ext[1]]
    if not hit:
        raise FileNotFoundError(f"no OSM file in {raw} meets {ext}, run 01_fetch_data.py first")
    cover = box(*ext)
    miss = cover.difference(unary_union([box(*b) for _, b in hit])).area / cover.area * 100
    print(f"  no single OSM file covers it: {len(hit)} files, {miss:.1f} % of it in none")
    return [raw / n for n, b in sorted(hit, key=lambda h: (-box(*h[1]).intersection(cover).area, h[0]))]


def load_osms(srcs: list[Path], crs: str) -> Osm:
    """Several cached OSM files as one (ways once by id, relation areas once by tags + bounds, tagged nodes once)."""
    if len(srcs) == 1:
        return load_osm(srcs[0], crs)
    ways: dict[int, Any] = {}
    areas: dict[str, Any] = {}
    nodes: dict[int, Any] = {}
    for s in srcs:
        o = load_osm(s, crs)
        for w in o.ways:
            ways.setdefault(w.id, w)
        for tags, g in o.areas:
            areas.setdefault(json.dumps([tags, [round(v) for v in g.bounds]], sort_keys=True), (tags, g))
        for k, v in o.nodes.items():
            nodes.setdefault(k, v)
    return Osm(list(ways.values()), list(areas.values()), nodes)


# --- patch pieces (T69) -------------------------------------------------------------------------------------------
def patch_pieces(cfg: dict[str, Any]) -> tuple[list[int], dict[str, list[dict[str, Any]]]]:
    """(anchor origin global px, {patch district: [{name, region (map px polygon)}]}): every life.patches district's
    cover (city manifest, merge order) minus where a main life area has streets (its mosaic frame AND the ground of
    its OSM file: a tilted frame shows ground north of its squares that its OSM file does not reach, e.g. Hoechst) and
    minus earlier pieces, opened by open_px, split into connected parts >= min_mpx. Deterministic."""
    pc, cc = cfg["life"]["patches"], cfg["city"]
    key = f"{cc['name']}_{cc['style']}"
    man = json.loads((path(cfg, "tiles") / key / f"{key}.json").read_text("utf-8"))   # map px (anchor mosaic px)
    anchor = json.loads((path(cfg, "mosaic") / f"{man['anchor']}_{cc['style']}.json").read_text("utf-8"))["origin_px"]
    patch = set(pc["districts"])
    raw = path(cfg, "raw") / "osm"
    idx = json.loads((raw / "index.json").read_text("utf-8"))
    apr = Proj(cfg, anchor)
    has = []
    for d in man["districts"]:
        if d["name"] in patch:
            continue
        src = find_osm(raw, union_bbox([square_bbox(cfg, s) for s in district_squares(cfg, d["name"])]))
        b = idx[src.name]
        ground = Polygon(apr.img(np.array([[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]], float), 0.0))
        has.append(ground.intersection(box(d["origin"][0], d["origin"][1], d["origin"][0] + d["size"][0], d["origin"][1] + d["size"][1])))
    taken = unary_union(has)
    out: dict[str, list[dict[str, Any]]] = {}
    r = pc["open_px"]
    for d in man["districts"]:
        if d["name"] not in patch:
            continue
        reg = unary_union([box(*c) for c in d["cover"]]).difference(taken).buffer(-r, join_style="mitre").buffer(r, join_style="mitre")
        taken = taken.union(reg)
        parts = sorted((p for p in polys_of(reg) if p.area >= pc["min_mpx"] * 1e6), key=lambda p: (round(p.bounds[1]), round(p.bounds[0])))
        out[d["name"]] = [{"name": f"{d['name']}_{i + 1}", "region": p} for i, p in enumerate(parts)]
    return list(anchor), out


def region_rects(reg: Any, cell: int) -> list[list[int]]:
    """Map px polygon -> row-band rects on a cell grid (cells whose centre is inside; equal rows merged)."""
    x0, y0, x1, y1 = (int(math.floor(v / cell)) for v in reg.bounds)
    xs = (np.arange(x0, x1 + 1) + 0.5) * cell
    rows: list[tuple[int, list[tuple[int, int]]]] = []
    for cy in range(y0, y1 + 1):
        inside = shapely.contains_xy(reg, xs, np.full(len(xs), (cy + 0.5) * cell))
        runs, i = [], 0
        while i < len(xs):
            if inside[i]:
                j = i
                while j + 1 < len(xs) and inside[j + 1]:
                    j += 1
                runs.append(((x0 + i) * cell, (x0 + j + 1) * cell))
                i = j + 1
            else:
                i += 1
        rows.append((cy, runs))
    rects: list[list[int]] = []
    open_: dict[tuple[int, int], list[int]] = {}
    for cy, runs in rows:
        nxt = {}
        for a, b in runs:
            r = open_.pop((a, b), None)
            if r is None:
                r = [a, cy * cell, b, (cy + 1) * cell]
                rects.append(r)
            r[3] = (cy + 1) * cell
            nxt[(a, b)] = r
        open_ = nxt
    return rects


# --- main --------------------------------------------------------------------------------------------------------
def build(cfg: dict[str, Any], name: str, squares: list[str], origin: list[int], size: list[int], tiles: Path,
          force: bool, qa: bool = False, style: str = "Z4b", clip: Any = None, extra: dict[str, Any] | None = None) -> int:
    """One life folder tiles/<name>_life: paths in px of the frame origin (global px) + size. clip (frame px polygon):
    only paths inside it (T69 patch pieces); else the frame + a 40 px pad."""
    lc = cfg["life"]
    raw = path(cfg, "raw") / "osm"
    if clip is None:
        srcs = [find_osm(raw, union_bbox([square_bbox(cfg, s) for s in squares]))]
    else:   # T69 piece: the OSM files that cover its ground (a patch district's squares span more than one file)
        g = Proj(cfg, origin).world(np.array(clip.exterior.coords))
        srcs = osm_files(raw, (g[:, 0].min() - 250, g[:, 1].min() - 250, g[:, 0].max() + 250, g[:, 1].max() + 250))
    src_name = " + ".join(s.name for s in srcs)
    out_dir = tiles / f"{name}_life"
    out_json = out_dir / "life.json"
    depth_files = [p for s in squares for p in (data_root() / "out" / "google" / f"{s}_depth.exr",
                                                  path(cfg, "render") / f"{s}.exr") if p.exists()]
    st_src = path(cfg, "raw") / "osm" / "stadtteile.json"
    key = hashlib.sha1(json.dumps([lc, cfg["seed"], origin, size, src_name, clip.wkt if clip is not None else None],
                                  sort_keys=True).encode()).hexdigest()[:12]
    newest = max(p.stat().st_mtime for p in [*srcs, *depth_files, Path(__file__), *([st_src] if st_src.exists() else [])])
    fresh = out_json.exists() and out_json.stat().st_mtime > newest and json.loads(out_json.read_text("utf-8")).get("key") == key
    if fresh and not force and not qa:
        print(f"skip {out_json} (up to date)")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    pr = Proj(cfg, origin)
    print(f"{name}: frame {size[0]}x{size[1]} px at {origin}, OSM {src_name}")
    hm, used = height_map(cfg, squares, origin, size, cfg["life"]["patches"]["ground_px"] if clip is not None else None)
    print(f"  heights from {len(used)} depth files")
    osm = load_osms(srcs, cfg["crs"])
    b = Builder(cfg, pr, hm, size)
    if clip is not None:
        b.clip = clip
    corners = pr.world(np.array([[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]], float))
    b.ext = Polygon(corners).buffer(30)  # ground area seen by the mosaic (z = 0)
    if clip is not None:
        b.ext = Polygon(pr.world(np.array(clip.exterior.coords))).buffer(30).intersection(b.ext)
    b.decks = find_decks(b, osm, b.ext)
    print(f"  {len(b.decks)} bridge decks, z {', '.join(f'{z:.1f}' for _, z in b.decks[:12])}{' ...' if len(b.decks) > 12 else ''}")
    rv = river(b, osm, b.ext)
    walk_paths, walk_flags, proms = walks(b, osm, cfg["seed"], rv.pop("geom", None))
    road_paths, road_km = roads(b, osm)
    data: dict[str, Any] = {
        "v": 3, "key": key, "district": name, "size": size, "origin_px": origin,
        "A": np.round(pr.A, 6).tolist(), "up_px_per_m": round(-pr.uz, 6), "seed": cfg["seed"],
        **cfg_part(lc), **(extra or {}),
        "roads": road_paths, "road_km": road_km, "trams": trams(b, osm), "walks": walk_paths, "walk_flags": walk_flags,
        "bikes": bikes(b, osm, proms),
        "boats": rv.get("boats", []), "glints": rv.get("glints", []), "water": rv.get("water", []),
        "bridges": [r for poly, z in b.decks for r in b.to_img_poly(poly, z)],
    }
    data["mask"], mask = write_mask(b, out_dir, size)
    data["decks"] = deck_mask(b, out_dir, size)
    data["vis"] = {k: [visible(mask, c[1:] if k in ("roads", "bikes") else c) for c in data[k]] for k in ("roads", "trams", "walks", "bikes")}
    data["zone"] = zone(cfg, pr, data)
    txt = json.dumps(data, separators=(",", ":"))
    out_json.write_text(txt, "utf-8")
    Ainv = np.linalg.inv(pr.A)
    ncar = sum(float(np.hypot(*np.diff(np.array(c[1:], float).reshape(-1, 2) @ Ainv.T, axis=0).T).sum()) / 1000 * k for c, k in zip(road_paths, road_km))
    print(f"  roads {len(data['roads'])} lanes ({ncar:.0f} cars), bikes {len(data['bikes'])}, trams {len(data['trams'])}, walks {len(data['walks'])}, boats {len(data['boats'])},"
          f" glint lanes {len(data['glints'])}, water {len(data['water'])}, bridges {len(data['bridges'])}")
    print(f"  wrote {out_json} ({len(txt) / 1024:.0f} KB)")
    if qa:
        tif = path(cfg, "mosaic") / f"{name}_{style}.tif"
        lm = cfg["districts"].get(name, {}).get("landmark")
        spots = []
        if lm:
            spots.append(("landmark", pr.img(np.array([lm], float))[0]))
        if b.decks:
            big = max(b.decks, key=lambda d: d[0].area)
            spots.append(("biggest bridge", pr.img(np.array(big[0].centroid.coords), big[1])[0]))
        spots.append(("centre", np.array(size, float) / 2))
        print(f"  QA: {qa_png(cfg, data, tif, out_dir, spots)}")
    return 0


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="also write out/qa/life_align.png (paths on the stitched map)")
    ap.add_argument("--style", default="Z4b", help="mosaic used for --qa (default Z4b)")
    ap.add_argument("--view-only", action="store_true",
                    help="refresh only the config parts (life.view, zone) of an existing life.json, keep the paths + masks")
    ap.add_argument("--out", help="tiles folder to write into (default paths.tiles; a scratch folder for previews)")
    ap.add_argument("--piece", help="T69 patch district: only this piece (e.g. seam_s_2)")
    args = ap.parse_args()
    if not args.district:
        print("09_life needs --district (output is per district mosaic)")
        return 1
    cfg = load_config()
    tiles = Path(args.out) if args.out else path(cfg, "tiles")
    if args.view_only:
        return view_only(cfg, args.district, tiles)
    squares = resolve_squares(cfg, args)
    if args.district in cfg["life"]["patches"]["districts"]:   # T69: life pieces of a fill / seam / gap / edge mosaic
        anchor, pieces = patch_pieces(cfg)
        cell = cfg["life"]["patches"]["cell_px"]
        todo = [p for p in pieces.get(args.district, []) if not args.piece or p["name"] == args.piece]
        if not todo:
            print(f"{args.district}: no life piece (its cover lies inside the main life areas' mosaics)")
        for p in todo:
            reg = p["region"]
            x0, y0 = (int(math.floor(v)) for v in reg.bounds[:2])
            x1, y1 = (int(math.ceil(v)) for v in reg.bounds[2:])
            origin, size = [x0 + anchor[0], y0 + anchor[1]], [x1 - x0, y1 - y0]
            clip = shapely.affinity.translate(reg, -x0, -y0)
            extra = {"piece_of": args.district, "map_origin": [x0, y0], "region": region_rects(reg, cell)}
            rc = build(cfg, p["name"], squares, origin, size, tiles, args.force, clip=clip, extra=extra)
            if rc:
                return rc
        return 0
    origins = {(tuple(j["origin_px"]), tuple(j["size_px"])) for j in district_mosaic_metas(cfg, args.district)}
    if not origins and (pc := planned_crop(cfg, squares)):   # #24: no mosaic yet -> the crop 05_stitch will use
        print(f"{args.district}: no mosaic yet, crop from the render windows {pc}")
        origins = {(tuple(pc[0]), tuple(pc[1]))}
    if len(origins) != 1:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py), found {origins or 'none'}")
        return 1
    (origin, size), = origins
    return build(cfg, args.district, squares, list(origin), list(size), tiles, args.force, args.qa, args.style)


if __name__ == "__main__":
    sys.exit(main())
