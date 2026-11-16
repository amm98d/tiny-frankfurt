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
from PIL import Image, ImageDraw
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import linemerge, unary_union

from common import ROOT, base_args, load_config, m_per_px, path, render_frame, resolve_squares, union_bbox, square_bbox, view_axes, planned_crop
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
def height_map(cfg: dict[str, Any], squares: list[str], origin: list[int], size: list[int]) -> tuple[np.ndarray, list[str]]:
    W, H = size
    right, up, back = view_axes(cfg)
    g = cfg["grid"]
    hm = np.full((H, W), -np.inf, np.float32)
    best = np.full((H, W), -1.0, np.float32)
    used: list[str] = []
    for s in squares:
        f = render_frame(cfg, s)
        x0, y0, w, h = f["px_window"]
        m = f["m_per_px"]
        src = ROOT / "out" / "google" / f"{s}_depth.exr"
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
    return hm, used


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


def roads(b: Builder, osm: Osm) -> list[list[int]]:
    rc = b.lc["roads"]
    names = list(rc["classes"])
    lw = rc["lane_width_m"]
    groups: dict[tuple[int, float], list[LineString]] = {}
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
                groups.setdefault((ci, (i - (n - 1) / 2) * lw), []).append(line)
        else:
            nf = int(parse_m(t.get("lanes:forward")) or max(1, n // 2))
            nb = int(parse_m(t.get("lanes:backward")) or max(1, n - nf))
            for i in range(nf):
                groups.setdefault((ci, -(i + 0.5) * lw), []).append(line)
            for i in range(nb):
                groups.setdefault((ci, -(i + 0.5) * lw), []).append(line.reverse())
    out = []
    for (ci, off), ls in groups.items():
        for chain in lines_of(linemerge(ls, directed=True)):
            if chain.length < b.lc["min_len_m"]:
                continue
            lane = chain if abs(off) < 1e-6 else chain.offset_curve(off, join_style="mitre", mitre_limit=3)
            for ln in lines_of(lane):
                ln = ln.simplify(b.lc["simplify_m"])
                for c in b.to_img(ln):
                    out.append([ci, *c])
    return out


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


def view_only(cfg: dict[str, Any], district: str) -> int:
    """--view-only: new densities / view / zone into an existing life.json (paths, masks, key kept: a full run still
    rebuilds once the key differs). Only for config that does not change geometry."""
    out_json = path(cfg, "tiles") / f"{district}_life" / "life.json"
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


# --- main --------------------------------------------------------------------------------------------------------
def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="also write out/qa/life_align.png (paths on the stitched map)")
    ap.add_argument("--style", default="Z4b", help="mosaic used for --qa (default Z4b)")
    ap.add_argument("--view-only", action="store_true",
                    help="refresh only the config parts (densities, life.view, zone) of an existing life.json, keep the paths + masks")
    args = ap.parse_args()
    if not args.district:
        print("09_life needs --district (output is per district mosaic)")
        return 1
    cfg = load_config()
    lc = cfg["life"]
    if args.view_only:
        return view_only(cfg, args.district)
    squares = resolve_squares(cfg, args)
    metas = sorted(path(cfg, "mosaic").glob(f"{args.district}_*.json"))
    js = (json.loads(p.read_text("utf-8")) for p in metas)   # skip non-mosaic JSONs (e.g. 17_roads bike masks: lists)
    origins = {(tuple(j["origin_px"]), tuple(j["size_px"])) for j in js if isinstance(j, dict) and "origin_px" in j}
    if not origins and (pc := planned_crop(cfg, squares)):   # #24: no mosaic yet -> the crop 05_stitch will use
        print(f"{args.district}: no mosaic yet, crop from the render windows {pc}")
        origins = {(tuple(pc[0]), tuple(pc[1]))}
    if len(origins) != 1:
        print(f"need {args.district} mosaics with one common crop (05_stitch.py), found {origins or 'none'}")
        return 1
    (origin, size), = origins
    origin, size = list(origin), list(size)
    ext_box = union_bbox([square_bbox(cfg, s) for s in squares], 250)
    src = find_osm(path(cfg, "raw") / "osm", union_bbox([square_bbox(cfg, s) for s in squares]))
    out_dir = path(cfg, "tiles") / f"{args.district}_life"
    out_json = out_dir / "life.json"
    depth_files = [p for s in squares for p in (ROOT / "out" / "google" / f"{s}_depth.exr",
                                                  path(cfg, "render") / f"{s}.exr") if p.exists()]
    key = hashlib.sha1(json.dumps([lc, cfg["seed"], origin, size, src.name], sort_keys=True).encode()).hexdigest()[:12]
    newest = max(p.stat().st_mtime for p in [src, *depth_files, Path(__file__)])
    fresh = out_json.exists() and out_json.stat().st_mtime > newest and json.loads(out_json.read_text("utf-8")).get("key") == key
    if fresh and not args.force and not args.qa:
        print(f"skip {out_json} (up to date)")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    pr = Proj(cfg, origin)
    print(f"{args.district}: mosaic {size[0]}x{size[1]} px at {origin}, OSM {src.name}")
    hm, used = height_map(cfg, squares, origin, size)
    print(f"  heights from {len(used)} depth files")
    osm = load_osm(src, cfg["crs"])
    b = Builder(cfg, pr, hm, size)
    corners = pr.world(np.array([[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]], float))
    b.ext = Polygon(corners).buffer(30)  # ground area seen by the mosaic (z = 0)
    b.decks = find_decks(b, osm, b.ext)
    print(f"  {len(b.decks)} bridge decks, z {', '.join(f'{z:.1f}' for _, z in b.decks[:12])}{' ...' if len(b.decks) > 12 else ''}")
    rv = river(b, osm, b.ext)
    walk_paths, walk_flags, proms = walks(b, osm, cfg["seed"], rv.pop("geom", None))
    data: dict[str, Any] = {
        "v": 3, "key": key, "district": args.district, "size": size, "origin_px": origin,
        "A": np.round(pr.A, 6).tolist(), "up_px_per_m": round(-pr.uz, 6), "seed": cfg["seed"],
        **cfg_part(lc),
        "roads": roads(b, osm), "trams": trams(b, osm), "walks": walk_paths, "walk_flags": walk_flags,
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
    print(f"  roads {len(data['roads'])} lanes, bikes {len(data['bikes'])}, trams {len(data['trams'])}, walks {len(data['walks'])}, boats {len(data['boats'])},"
          f" glint lanes {len(data['glints'])}, water {len(data['water'])}, bridges {len(data['bridges'])}")
    print(f"  wrote {out_json} ({len(txt) / 1024:.0f} KB)")
    if args.qa:
        tif = path(cfg, "mosaic") / f"{args.district}_{args.style}.tif"
        lm = cfg["districts"][args.district].get("landmark")
        spots = []
        if lm:
            spots.append(("landmark", pr.img(np.array([lm], float))[0]))
        if b.decks:
            big = max(b.decks, key=lambda d: d[0].area)
            spots.append(("biggest bridge", pr.img(np.array(big[0].centroid.coords), big[1])[0]))
        spots.append(("centre", np.array(size, float) / 2))
        print(f"  QA: {qa_png(cfg, data, tif, out_dir, spots)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
