"""#3: crisp details for Z4b (drawn INTO Z4b before the AI redraw) + a stamp layer (put on AIC3 after the AI).

Called from google_z4.style_z4 when the variant has `z4.details` (config style.variants.Z4b.z4.details).
Audit lesson (#1): Qwen only redraws what it sees, and everything thin dies in Z's Kuwahara/majority. So:
  pre (into Z4b, the AI redraws them):  OSM lines from B (kerbs, rails + tram tracks, lane dashes, zebras,
      landing piers, fountain rims), red cycle-lane strips (OSM cycleway[:side]=lane) + Google red on roads -> road
      grey, B's 3D street objects (cars, shelters, ad columns, parasols, boats) + rooftop objects, bridge stone
      (B's LoD2 piers, no windows), small 3D models (bridge piers, Eiserner Steg truss, Justitia column),
      landmark colours (Paulskirche copper dome, Nikolaikirche sandstone + copper spire, IG Metall tower stone).
  stamp (after AIC3, 05c `stamp`): tiny things the AI would mush: lamps, benches / bins / bollards (B sprites),
      U-Bahn signs, stop signs, love locks, and (config) the truss + Justitia again; landmarks with post_ai as a
      recolour (alpha ai_recolour.stamp_recolour.alpha: colour from here, AIC3 lightness detail kept).
B's colours are snapped to Z's drawn palette (+ a few extra hexes) -> Z4b's muted Frankfurt colours.
Every item only depends on world coords + our render passes -> identical pixels in every square (seam-safe).
Stamps: out/styled/<stamp_style>/<id>.png RGBA, alpha 255 = upright object, 128 = ground mark (05c skips it where
AIC3 shows tree green). CLI: z4_details.py --district pilot -> out/mosaic/<d>_<stamp_style>.png (05c input).
"""
from __future__ import annotations

import json
import math
import sys
from typing import Any

import numpy as np
import shapely
from PIL import Image
from shapely.geometry import Point, Polygon

from common import ROOT, data_root, base_args, load_config, path, resolve_squares, view_axes
from osm_ground import Canvas, find_osm, load_osm
from osm_layers import layers
from shader_style import (GROUND, ROOF, STREET, WALL, building_id_image, hex_rgb, linear, light_levels, nearest_colour, neighbour,
                          oklab, oklab_to_rgb8, srgb, street_sprites, style_table, stylize, world_pos)

Item = tuple[str, np.ndarray, np.ndarray, np.ndarray, int]  # name, ys, xs, rgb (n, 3) uint8, stamp alpha
UP, FLAT = 255, 128


def hexes(h: list[str]) -> np.ndarray:
    return np.array([hex_rgb(x) for x in h], np.uint8)


class Proj:
    """World (EPSG:25832, z up) -> this square's pixel (col, row) + ortho depth (same maths as street_sprites)."""

    def __init__(self, frame: dict[str, Any], cfg: dict[str, Any]) -> None:
        self.right, self.up, self.back = (np.array(a) for a in view_axes(cfg))
        g = cfg["grid"]
        self.o = np.array([g["origin_x"], g["origin_y"], 0.0])
        self.m = frame["m_per_px"]
        self.x0, self.y0 = frame["px_window"][:2]
        self.cb = (np.array(frame["camera_location"]) - self.o) @ self.back
        self.dz = self.m / self.up[2]  # metres of height per screen row

    def px(self, P: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        Q = np.asarray(P, np.float64) - self.o
        gx = np.floor(Q @ self.right / self.m).astype(np.int64)
        gy = np.floor(-(Q @ self.up) / self.m).astype(np.int64)
        return gx - self.x0, gy - self.y0, self.cb - Q @ self.back, gx, gy


def splat(pr: Proj, P: np.ndarray, rgb: np.ndarray, depth: np.ndarray, tol: float) -> tuple[np.ndarray, ...]:
    """Nearest visible point per pixel: (ys, xs, rgb, depth, point index). Hidden where our scene is nearer."""
    xs, ys, d, _, _ = pr.px(P)
    H, W = depth.shape
    ok = (xs >= 0) & (xs < W) & (ys >= 0) & (ys < H)
    idx = np.flatnonzero(ok)
    ok2 = depth[ys[idx], xs[idx]] >= d[idx] - tol
    idx = idx[ok2]
    if not len(idx):
        e = np.zeros(0, np.int64)
        return e, e, np.zeros((0, 3), np.uint8), np.zeros(0), e
    key = ys[idx] * W + xs[idx]
    o = np.lexsort((d[idx], key))
    idx = idx[o]
    first = np.r_[True, key[o][1:] != key[o][:-1]]
    idx = idx[first]
    return ys[idx], xs[idx], rgb[idx], d[idx], idx


def outline_solid(ys: np.ndarray, xs: np.ndarray, rgb: np.ndarray, shape: tuple[int, int], darken: float) -> np.ndarray:
    """Silhouette px of a splatted solid (4-neighbour outside it) -> darker (as our outlines)."""
    m = np.zeros(shape, bool)
    m[ys, xs] = True
    e = np.zeros(len(ys), bool)
    for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        e |= ~neighbour(m, dy, dx)[ys, xs]
    out = rgb.copy()
    out[e] = (out[e] * darken).astype(np.uint8)
    return out


# --- 3D sample points (small models) --------------------------------------------------------------------


def prism(xy: np.ndarray, z0: float, z1: float, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Points + normals on the sides and top of a vertical prism over polygon xy (k, 2), counter-clockwise."""
    pts, nrm = [], []
    zs = np.arange(z0, z1 + 1e-6, step)
    for a, b in zip(xy, np.roll(xy, -1, 0)):
        e = b - a
        L = float(np.hypot(*e))
        if L < 1e-6:
            continue
        n = np.array([e[1], -e[0], 0.0]) / L  # outward for ccw
        t = np.arange(0, L + 1e-6, step) / L
        gx, gz = np.meshgrid(t, zs)
        P = np.c_[(a[0] + gx.ravel() * e[0]), (a[1] + gx.ravel() * e[1]), gz.ravel()]
        pts.append(P)
        nrm.append(np.repeat(n[None], len(P), 0))
    poly = Polygon(xy)
    b = poly.bounds
    gx, gy = np.meshgrid(np.arange(b[0], b[2], step), np.arange(b[1], b[3], step))
    inside = shapely.contains_xy(poly, gx.ravel(), gy.ravel())
    top = np.c_[gx.ravel()[inside], gy.ravel()[inside], np.full(inside.sum(), z1)]
    pts.append(top)
    nrm.append(np.repeat(np.array([[0, 0, 1.0]]), len(top), 0))
    return np.concatenate(pts), np.concatenate(nrm)


def segment(a: np.ndarray, b: np.ndarray, step: float) -> np.ndarray:
    n = max(2, int(math.ceil(np.linalg.norm(b - a) / step)) + 1)
    return a[None] + np.linspace(0, 1, n)[:, None] * (b - a)[None]


def sun_dir(cfg: dict[str, Any]) -> np.ndarray:
    r = cfg["render"]
    az, el = math.radians(r["sun_azimuth_deg"]), math.radians(r["sun_elevation_deg"])
    return np.array([math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el)])


def face_colour(nrm: np.ndarray, tri: np.ndarray, cfg: dict[str, Any], cut: list[float]) -> np.ndarray:
    """Toon colour per point from its normal: lit / mid / shade hex (tri (3, 3)) by n . sun."""
    s = nrm @ sun_dir(cfg)
    return tri[np.where(s > cut[0], 0, np.where(s > cut[1], 1, 2))]


def bridge_axis(cfg: dict[str, Any], name: str, osm: Any) -> tuple[np.ndarray, np.ndarray, float, float]:
    """(centre-line start, unit direction, length, width) of the OSM man_made=bridge outline `name`."""
    polys = [Polygon(w.xy) for w in osm.ways if w.tags.get("man_made") == "bridge" and w.tags.get("name") == name]
    if not polys:
        raise KeyError(name)
    r = polys[0].minimum_rotated_rectangle
    c = np.array(r.exterior.coords)[:4]
    i = int(np.argmax([np.linalg.norm(c[(k + 1) % 4] - c[k]) for k in range(4)]))
    a, b = c[i], c[(i + 1) % 4]
    L = float(np.linalg.norm(b - a))
    d = (b - a) / L
    if d[1] > 0 or (d[1] == 0 and d[0] < 0):  # fixed direction (north -> south) whatever the ring order
        a, d = b, -d
    n = np.array([-d[1], d[0]])
    cen = np.array(r.centroid.coords[0])
    w = float(np.linalg.norm(c[(i + 2) % 4] - c[(i + 1) % 4]))
    return a + n * ((cen - a) @ n), d, L, w


# --- the items ------------------------------------------------------------------------------------------


class Ctx:
    def __init__(self, out: np.ndarray, p: dict[str, np.ndarray], frame: dict[str, Any], cfg: dict[str, Any],
                 show: np.ndarray, green: np.ndarray, edge: np.ndarray, ids: np.ndarray | None) -> None:
        self.out, self.p, self.frame, self.cfg = out, p, frame, cfg
        self.d = cfg["style"]["variants"]["Z4b"]["z4"]["details"]
        self.cw = cfg["style"]["palette_chroma_weight"]
        self.cand = np.concatenate([show, hexes(self.d["extra_hex"])])
        self.green, self.edge, self.ids = green, edge, ids
        self.names = list(cfg["osm_ground"]["classes"])
        self.shape = p["depth"].shape
        self.pr = Proj(frame, cfg)
        raw = path(cfg, "raw") / "osm"
        ext = frame["ground_extent"]
        self.osm = load_osm(find_osm(raw, ext), cfg["crs"])
        self.bld = load_osm(find_osm(raw, ext, "buildings"), cfg["crs"])
        self.street = load_osm(find_osm(raw, ext, "street"), cfg["crs"])
        self.ground = (p["mat"] == GROUND) & ~(p.get("so", np.zeros(1)) > cfg["street"]["so_min"])
        if self.d["skip_green"]:
            self.ground &= ~green
        self.items: list[Item] = []
        self._wpos: np.ndarray | None = None
        self.ghost = np.zeros(self.shape, bool)  # our LoD2 px that are not really there (Steg box below the deck)

    @property
    def mdepth(self) -> np.ndarray:
        """Depth for 3D models: ghost px count as far away (models show through them)."""
        return np.where(self.ghost, np.float32(1e9), self.p["depth"])

    def snap(self, rgb: np.ndarray) -> np.ndarray:
        return self.cand[nearest_colour(rgb.reshape(-1, 3), self.cand, self.cw)]

    def add(self, name: str, mask: np.ndarray, rgb: np.ndarray, alpha: int) -> None:
        ys, xs = np.nonzero(mask)
        if len(ys):
            self.items.append((name, ys, xs, rgb[ys, xs] if rgb.ndim == 3 else rgb, alpha))

    def cls(self, *names: str) -> np.ndarray:
        if self.ids is None:
            return np.zeros(self.shape, bool)
        return np.isin(self.ids, [self.names.index(n) for n in names if n in self.names])

    def wpos(self) -> np.ndarray:
        """World xyz (EPSG:25832) of every pixel (H, W, 3), cached."""
        if self._wpos is None:
            H, W = self.shape
            ys, xs = np.mgrid[0:H, 0:W]
            P = world_pos(self.p["depth"], ys.ravel(), xs.ravel(), self.frame, self.cfg) + self.pr.o
            self._wpos = P.reshape(H, W, 3).astype(np.float32)
        return self._wpos

    def tone(self, tri: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """lit / mid / shade colour per masked pixel from our light pass (+ darker on our outlines)."""
        amb, sun = light_levels(self.cfg["render"])
        s = np.clip((self.p["light"][mask] - amb) / sun, 0, 1)
        c = tri[np.where(s > 0.66, 0, np.where(s > 0.33, 1, 2))].astype(np.float32)
        e = self.edge[mask]
        c[e] *= self.d["outline_darken"]
        return c.astype(np.uint8)


def b_items(c: Ctx, B: np.ndarray) -> None:
    """OSM lines, 3D street + roof objects: B's pixels snapped into Z's colours."""
    d, p, sc = c.d, c.p, c.cfg["street"]
    for name in d["osm"]:
        m = c.cls(name) & c.ground
        c.add(name, m, c.snap(B[m]).reshape(-1, 3) if m.any() else B, FLAT)
    if d["street"] and "so" in p:
        m = p["so"] > sc["so_min"]
        if d["skip_green"]:
            m &= ~(c.green & ~c.cls("water"))  # parked cars under Google tree canopy stay hidden (boats stay)
        c.add("street", m, c.snap(B[m]) if m.any() else B, UP)
    if d["roofobj"] and "ro" in p:
        m = (p["mat"] == ROOF) & (p["ro"] > c.cfg["roofs"]["ro_min"])
        c.add("roofobj", m, c.snap(B[m]) if m.any() else B, UP)


def towers(c: Ctx, B: np.ndarray) -> None:
    """#1 glass towers: Google shows much tower glass as dark sky reflection (black slabs at the default zoom). Our
    LoD2 tower walls (AOV ft > 0, facades.tower) of DARK, grey towers (median Google L / chroma per building, so red
    granite + white towers keep their real colour) keep Google's texture as lightness, lifted into l_range, hue pulled
    `tint` of the way to B's glass colour; share w per building fades in between the dark / chroma limits. Snapped to
    Z's palette + `hex`. Outline px stay."""
    t = c.d.get("towers")
    if not t or "ft" not in c.p or "bid" not in c.p:
        return
    m = (c.p["mat"] == WALL) & (np.rint(c.p["ft"]) > 0) & ~c.edge
    if not m.any():
        return
    lz, lb = oklab(c.out[m]), oklab(B[m])
    bi = building_id_image(c.p)[m]
    u, inv = np.unique(bi, return_inverse=True)
    w = np.zeros(len(u), np.float32)
    (l0, l1), (c0, c1) = t["dark_l"], t["grey_c"]
    chroma = np.hypot(lz[:, 1], lz[:, 2])
    for i in range(len(u)):
        k = inv == i
        L, C = float(np.median(lz[k, 0])), float(np.median(chroma[k]))
        w[i] = np.clip((l1 - L) / (l1 - l0), 0, 1) * np.clip((c1 - C) / (c1 - c0), 0, 1)
    w = w[inv][:, None]
    lo, hi = t["l_range"]
    lift = np.empty_like(lz)
    lift[:, 0] = lo + (hi - lo) * np.clip(lz[:, 0], 0, 1)
    lift[:, 1:] = lz[:, 1:] * (1 - t["tint"]) + lb[:, 1:] * t["tint"]
    lab = lz + w * (lift - lz)
    rgb = oklab_to_rgb8(np.clip(lab, [0, -0.4, -0.4], [1, 0.4, 0.4]))
    cand = np.concatenate([c.cand, hexes(t["hex"])])
    snap = cand[nearest_colour(rgb.reshape(-1, 3), cand, c.cw)]
    keep = w[:, 0] > 0
    ys, xs = np.nonzero(m)
    if keep.any():
        c.items.append(("towers", ys[keep], xs[keep], snap[keep], FLAT))


def sprites(c: Ctx, Bv: dict[str, Any]) -> None:
    """B's 2D street sprites (lamps, benches, bins, bollards, bike racks), split into lamps / other."""
    f = data_root() / c.cfg["paths"]["scene"] / c.frame["square"] / "street.json"
    if not f.exists():
        return
    magic = np.full((*c.shape, 3), 1, np.uint8)  # (1, 1, 1) is never a sprite colour
    js = json.loads(f.read_text("utf-8"))["objects"]
    for name, keep in (("lamps", lambda o: o["k"] == "lamp"), ("sprites", lambda o: o["k"] != "lamp")):
        img = _sprites_from(c, Bv, [o for o in js if keep(o)], magic)
        m = (img != 1).any(-1)
        c.add(name, m, c.snap(img[m]) if m.any() else img, UP)


def _sprites_from(c: Ctx, Bv: dict[str, Any], objs: list[dict[str, Any]], base: np.ndarray) -> np.ndarray:
    """street_sprites on a given object list (it reads <scene>/<id>/street.json: point it at a temp scene dir)."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        sq = c.frame["square"]
        (Path(td) / sq).mkdir()
        (Path(td) / sq / "street.json").write_text(json.dumps({"objects": objs}), "utf-8")
        cfg = {**c.cfg, "paths": {**c.cfg["paths"], "scene": td}}  # ROOT / absolute td = td
        return street_sprites(base, c.p, c.frame, cfg, Bv, Bv["street"])


def bike(c: Ctx, lay: dict[str, Any]) -> None:
    """Red cycle-lane strips (OSM) on carriageway px + Google red on roads -> nearby road grey."""
    bk = c.d["bike"]
    cv = Canvas(c.cfg, c.frame)
    for g, _ in lay["bike_lanes"]:
        if cv.visible(g):
            cv.fill(g, 1)
    road = c.cls(*bk["classes"]) & c.ground
    m = (np.asarray(cv.img) > 0) & road
    rr = c.d["road_red"]
    lab = oklab(c.out.reshape(-1, 3)).reshape(*c.shape, 3)
    red = (lab[..., 1] >= rr["a_min"]) & (np.hypot(lab[..., 1], lab[..., 2]) >= rr["c_min"])
    rm = c.cls(*rr["classes"]) & c.ground & red & ~m
    if rm.any():  # grow non-red road colours into the red px (4-neighbours, fixed order), rest -> fallback grey
        img = np.where((c.cls(*rr["classes"]) & ~red)[..., None], c.out, 0).astype(np.int32)
        have = c.cls(*rr["classes"]) & ~red
        todo = rm.copy()
        for _ in range(rr["fill_px"]):
            if not todo.any():
                break
            for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                nh = neighbour(have, dy, dx)
                put = todo & nh
                if put.any():
                    src = np.stack([neighbour(img[..., k], dy, dx) for k in range(3)], -1)
                    img[put] = src[put]
                    have |= put
                    todo &= ~put
        img[todo] = hexes([rr["fallback_hex"]])[0]
        c.add("road_red", rm, img.astype(np.uint8), FLAT)
    c.add("bike", m, np.repeat(hexes([bk["hex"]]), int(m.sum()), 0) if m.any() else c.out, FLAT)


def bridges(c: Ctx) -> None:
    """Bridge stone on B's LoD2 bridge walls (piers, no windows); Eiserner Steg box below the deck girder -> water."""
    br = c.d["bridges"]
    if "fk" not in c.p:
        return
    names = list(c.cfg["facades"]["styles"])
    fk = np.rint(c.p["fk"]).astype(np.int64) - 1
    wall = c.p["mat"] == WALL
    m = wall & np.isin(fk, [names.index(s) for s in br["stone_styles"]])
    polys = [Polygon(w.xy).buffer(br["stone_grow_m"]) for w in c.osm.ways
             if w.tags.get("man_made") == "bridge" and w.tags.get("name") in br["stone_bridges"]]
    if polys:  # LoD2 bridges often get plain facade styles: walls inside the OSM bridge outline count too
        ys, xs = np.nonzero(wall)
        W = c.wpos()
        ins = shapely.contains_xy(shapely.union_all(polys), W[ys, xs, 0], W[ys, xs, 1])
        m[ys[ins], xs[ins]] = True
    c.add("bridges", m, c.tone(hexes(br["stone_hex"]), m), UP)
    st = br["steg"]
    sm = wall & (fk == names.index(st["style"]))
    if sm.any():
        z = c.wpos()[..., 2]
        under = sm & (z < st["deck_z_m"] - st["girder_m"])
        girder = sm & ~under
        c.ghost |= under
        c.add("bridges", girder, c.tone(hexes(st["girder_hex"]), girder), UP)
        c.add("bridges", under, np.repeat(hexes([st["water_hex"]]), int(under.sum()), 0) if under.any() else c.out, FLAT)


def models(c: Ctx) -> None:
    """Small 3D models: bridge piers (prisms), Eiserner Steg truss + love locks, monuments (column + statue)."""
    d = c.d
    step = d["model_step_m"]
    for pc in d["piers"]:
        try:
            a, u, L, _ = bridge_axis(c.cfg, pc["bridge"], c.osm)
        except KeyError:  # #24: bridge not in this square's OSM area (squares away from the Main) -> not in view
            continue
        n = np.array([-u[1], u[0]])
        tri = hexes(pc.get("hex", d["pier_hex"]))
        for s in pc["s_m"]:
            ctr = a + u * s
            h, t, k = pc["across_m"] / 2, pc["along_m"] / 2, pc["nose_m"]
            loc = np.array([[-h - k, 0], [-h, -t], [h, -t], [h + k, 0], [h, t], [-h, t]])  # across, along (cutwaters)
            xy = ctr + loc[:, :1] * n + loc[:, 1:] * u
            if Polygon(xy).exterior.is_ccw is False:
                xy = xy[::-1]
            P, N = prism(xy, 0.0, pc["z_m"], step)
            ys, xs, col, _, _ = splat(c.pr, P, face_colour(N, tri, c.cfg, d["face_cut"]), c.mdepth, d["depth_tol_m"])
            col = outline_solid(ys, xs, col, c.shape, d["outline_darken"])
            c.items.append(("piers", ys, xs, col, UP))
    tr = d.get("truss")
    if tr:
        truss(c, tr)
    for cb in d.get("cables", []):
        cables(c, cb)
    for mo in d["monuments"]:
        monument(c, mo)


def truss(c: Ctx, tr: dict[str, Any]) -> None:
    try:
        a, u, L, w = bridge_axis(c.cfg, tr["bridge"], c.osm)
    except KeyError:  # #24: bridge not in this square's OSM area -> not in view
        return
    n = np.array([-u[1], u[0]])
    piers, z0 = sorted(tr["piers_s_m"]), tr["deck_z_m"]
    step = c.d["model_step_m"] / 2

    def height(s: float) -> float:  # top chord above the deck: peaks over the piers, sags to the ends / mid-span
        knots = [0.0, *piers, L]
        for i in range(len(knots) - 1):
            s0, s1 = knots[i], knots[i + 1]
            if s0 <= s <= s1:
                lo = tr["end_m"] if (i == 0 or i == len(knots) - 2) else tr["mid_m"]
                if i == 0:
                    t = (s1 - s) / (s1 - s0)
                elif i == len(knots) - 2:
                    t = (s - s0) / (s1 - s0)
                else:
                    t = min(s - s0, s1 - s) / ((s1 - s0) / 2)
                return lo + (tr["peak_m"] - lo) * (1 - t) ** tr["sag_pow"]
        return tr["end_m"]

    ss = np.arange(0, L + 1e-6, tr["panel_m"])
    lines: list[tuple[np.ndarray, int]] = []  # points, colour index (0 = chord, 1 = web)
    off = w / 2 - tr["inset_m"]
    for side in (-1, 1):
        base = a + n * side * off
        top = [np.r_[base + u * s, z0 + height(s)] for s in ss]
        bot = [np.r_[base + u * s, z0 + tr["rail_m"]] for s in ss]
        for i in range(len(ss) - 1):
            lines.append((segment(top[i], top[i + 1], step), 0))
            lines.append((segment(bot[i], bot[i + 1], step), 0))
            diag = (bot[i], top[i + 1]) if i % 2 == 0 else (top[i], bot[i + 1])  # alternating web (Warren)
            lines.append((segment(*diag, step), 1))
        for i in range(len(ss)):
            lines.append((segment(bot[i], top[i], step), 1))
        lk = tr.get("locks")
        if lk:  # love locks: colour speckle on the railing mesh (1 px, hash of the global pixel)
            s_ = np.arange(lk["from_m"], L - lk["from_m"], step)
            zz = np.arange(z0 + lk["z_m"][0], z0 + lk["z_m"][1], step)
            gs, gz = np.meshgrid(s_, zz)
            P = np.c_[(base[0] + u[0] * gs.ravel()), (base[1] + u[1] * gs.ravel()), gz.ravel()]
            _, _, _, gx, gy = c.pr.px(P)
            hsh = (gx * 73856093 ^ gy * 19349663) & 0xFFFF
            pick = (hsh % 1000) < lk["share"] * 1000
            cols = hexes(lk["hex"])[(hsh // 1000) % len(lk["hex"])]
            ys, xs, col, _, _ = splat(c.pr, P[pick], cols[pick], c.mdepth, c.d["depth_tol_m"])
            c.items.append(("locks", ys, xs, col, UP))
    P = np.concatenate([q for q, _ in lines])
    ci = np.concatenate([np.full(len(q), k) for q, k in lines])
    cols = hexes(tr["hex"])[ci]
    ys, xs, col, _, _ = splat(c.pr, P, cols, c.mdepth, c.d["depth_tol_m"])
    c.items.append(("truss", ys, xs, col, UP))


def cables(c: Ctx, cb: dict[str, Any]) -> None:
    """Suspension footbridge (Holbeinsteg): pylon legs + cross beam, main cables (parabola) on both deck edges,
    hangers, back stays to the deck ends. Axis = OSM way id (deck centre line), s from its first node."""
    w = next((w for w in c.osm.ways if w.id == cb["way"]), None)
    if w is None:
        return
    a, b = w.xy[0], w.xy[-1]
    L = float(np.linalg.norm(b - a))
    u = (b - a) / L
    n = np.array([-u[1], u[0]])
    z0, top = cb["deck_z_m"], cb["top_z_m"]
    s0, s1 = cb["pylons_s_m"]
    step = c.d["model_step_m"] / 2
    pts, kind = [], []

    def P(s: float, t: float, z: float) -> np.ndarray:
        return np.r_[a + u * s + n * t, z]

    def line(p: np.ndarray, q: np.ndarray, k: int) -> None:
        pts.append(segment(p, q, step))
        kind.append(np.full(len(pts[-1]), k))

    for s in (s0, s1):  # pylon: two legs + cross beam
        for t in (-cb["leg_t_m"], cb["leg_t_m"]):
            for dt in np.arange(-cb["leg_w_m"] / 2, cb["leg_w_m"] / 2 + 1e-6, step):
                line(P(s, t + dt, 0.0), P(s, t + dt, top), 0)
        for dz in np.arange(0, cb["beam_m"], step):
            line(P(s, -cb["leg_t_m"], top - dz), P(s, cb["leg_t_m"], top - dz), 0)
    for t in (-cb["cable_t_m"], cb["cable_t_m"]):
        ss = np.arange(s0, s1 + 1e-6, step)
        x = (ss - (s0 + s1) / 2) / ((s1 - s0) / 2)
        zc = z0 + cb["sag_low_m"] + (top - z0 - cb["sag_low_m"]) * x ** 2
        pts.append(np.c_[(a[0] + u[0] * ss + n[0] * t), (a[1] + u[1] * ss + n[1] * t), zc])
        kind.append(np.full(len(ss), 1))
        for sh in np.arange(s0 + cb["hanger_m"], s1, cb["hanger_m"]):
            xh = (sh - (s0 + s1) / 2) / ((s1 - s0) / 2)
            line(P(sh, t, z0 + cb["rail_m"]), P(sh, t, z0 + cb["sag_low_m"] + (top - z0 - cb["sag_low_m"]) * xh ** 2), 2)
        for s, e in ((s0, cb["anchors_s_m"][0]), (s1, cb["anchors_s_m"][1])):
            line(P(s, t, top), P(e, t, z0), 1)
    Pa = np.concatenate(pts)
    cols = hexes(cb["hex"])[np.concatenate(kind)]
    ys, xs, col, _, _ = splat(c.pr, Pa, cols, c.mdepth, c.d["depth_tol_m"])
    c.items.append(("cables", ys, xs, col, UP))


def find_point(c: Ctx, mo: dict[str, Any]) -> np.ndarray | None:
    for o in (c.street, c.osm):
        for t, xy in o.nodes.values():
            if any(k in t.get("name", "") for k in mo["names"]):
                return xy
    return np.array(mo["at"], np.float64) if mo.get("at") else None


def monument(c: Ctx, mo: dict[str, Any]) -> None:
    """Column (cylinder) + statue (small box) on a fountain / square: real shape from config, OSM position."""
    xy = find_point(c, mo)
    if xy is None:
        return
    step = c.d["model_step_m"] / 2
    pts, cols = [], []
    for part in mo["parts"]:
        k = part.get("sides", 10)
        ang = np.linspace(0, 2 * np.pi, k, endpoint=False)
        ring = xy + part["r_m"] * np.c_[np.cos(ang), np.sin(ang)]
        P, N = prism(ring, part["z_m"][0], part["z_m"][1], step)
        pts.append(P)
        cols.append(face_colour(N, hexes(part["hex"]), c.cfg, c.d["face_cut"]))
    ys, xs, col, _, _ = splat(c.pr, np.concatenate(pts), np.concatenate(cols), c.mdepth, c.d["depth_tol_m"])
    c.items.append(("monuments", ys, xs, outline_solid(ys, xs, col, c.shape, c.d["outline_darken"]), UP))


def landmark_hit(lm: dict[str, Any], tags: dict[str, str], osm_id: int | None) -> bool:
    """A landmark entry matches an OSM building by `osm_id` (way id or list), `addr` (addr:* tags) or `name`."""
    if "osm_id" in lm:
        ids = lm["osm_id"] if isinstance(lm["osm_id"], list) else [lm["osm_id"]]
        return osm_id in ids
    if "addr" in lm:
        return all(tags.get(f"addr:{k}") == v for k, v in lm["addr"].items())
    return tags.get("name") == lm["name"]


def landmarks(c: Ctx) -> None:
    """Colour fixes per OSM building (osm_id / addr / name): parts wall / roof, optional z range, lit/mid/shade hexes.
    post_ai: the same pixels also go into the stamp layer as a recolour (05c: colour from here, AI lightness kept)."""
    W = c.wpos()
    recol = c.cfg["ai_recolour"]["stamp_recolour"]["alpha"]
    for lm in c.d["landmarks"]:
        label = lm.get("label", lm.get("name", lm.get("osm_id")))
        polys = [Polygon(w.xy).buffer(lm.get("grow_m", 1.0)) for w in c.bld.ways
                 if w.closed and landmark_hit(lm, w.tags, w.id)]
        polys += [g.buffer(lm.get("grow_m", 1.0)) for t, g in c.bld.areas if landmark_hit(lm, t, None)]
        if not polys:
            print(f"  landmark {label}: not in OSM buildings")
            continue
        g = shapely.union_all(polys)
        for part in lm["parts"]:
            mat = {"wall": WALL, "roof": ROOF}[part["mat"]]
            m = c.p["mat"] == mat
            z0, z1 = part.get("z_m", [-1e9, 1e9])
            m &= (W[..., 2] >= z0) & (W[..., 2] < z1)
            ys, xs = np.nonzero(m)
            ins = shapely.contains_xy(g, W[ys, xs, 0], W[ys, xs, 1])
            mm = np.zeros(c.shape, bool)
            mm[ys[ins], xs[ins]] = True
            rgb = c.tone(hexes(part["hex"]), mm)
            c.add("landmarks", mm, rgb, UP)
            if lm.get("post_ai"):
                c.add("landmarks_post", mm, rgb, recol)


def signs(c: Ctx, lay: dict[str, Any]) -> None:
    """Pixel signs on a pole at OSM points (U-Bahn entrance: blue U; stop: green H on yellow), depth-tested."""
    for name, sg in c.d["signs"].items():
        pal = {k: np.array(hex_rgb(v), np.uint8) for k, v in sg["colours"].items()}
        rows = sg["pattern"]  # top -> bottom; bottom row stands on the ground point
        pts, cols = [], []
        for g, _ in lay[sg["layer"]]:
            P0 = np.array([g.x, g.y, 0.0])
            for k, row in enumerate(reversed(rows)):
                for j, ch in enumerate(row):
                    if ch == " ":
                        continue
                    pts.append((P0 + np.array([0, 0, k * c.pr.dz]), j - len(row) // 2))
                    cols.append(pal[ch])
        if not pts:
            continue
        P = np.array([q for q, _ in pts])
        xs0, ys0, d, _, _ = c.pr.px(P)
        xs0 = xs0 + np.array([o for _, o in pts])
        H, Wd = c.shape
        ok = (xs0 >= 0) & (xs0 < Wd) & (ys0 >= 0) & (ys0 < H)
        ok[ok] &= c.p["depth"][ys0[ok], xs0[ok]] >= d[ok] - c.cfg["street"]["sprite_depth_tol_m"]
        c.items.append((name, ys0[ok], xs0[ok], np.array(cols, np.uint8)[ok], UP))


def z4_details(out: np.ndarray, p: dict[str, np.ndarray], frame: dict[str, Any], cfg: dict[str, Any],
               show: np.ndarray, green: np.ndarray, edge: np.ndarray, ids: np.ndarray | None) -> np.ndarray:
    """Draw the `pre` items into out (copy returned) and write the stamp PNG (items in `stamp`)."""
    d = cfg["style"]["variants"]["Z4b"]["z4"]["details"]
    Bv = cfg["style"]["variants"][d["from"]]
    B = np.asarray(stylize(p, frame, Bv, cfg))
    c = Ctx(out, p, frame, cfg, show, green, edge, ids)
    ext = frame["ground_extent"]
    lay = layers(cfg, (ext[0], ext[1], ext[2], ext[3]))
    bike(c, lay)
    b_items(c, B)
    towers(c, B)
    bridges(c)
    landmarks(c)
    models(c)
    sprites(c, Bv)
    signs(c, lay)
    res = out.copy()
    stamp = np.zeros((*c.shape, 4), np.uint8)
    order = {k: i for i, k in enumerate(d["order"])}
    counts: dict[str, int] = {}
    for name, ys, xs, rgb, alpha in sorted(c.items, key=lambda it: order.get(it[0], len(order))):
        counts[name] = counts.get(name, 0) + len(ys)
        if name in d["pre"]:
            res[ys, xs] = rgb
        if name in d["stamp"]:
            stamp[ys, xs, :3] = rgb
            stamp[ys, xs, 3] = alpha
    sd = path(cfg, "styled") / d["stamp_style"]
    sd.mkdir(parents=True, exist_ok=True)
    Image.fromarray(stamp, "RGBA").save(sd / f"{frame['square']}.png")
    print(f"z4 details {frame['square']}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return res


def stamp_mosaic(cfg: dict[str, Any], district: str) -> None:
    """Per-square stamp PNGs -> one RGBA mosaic in the Z4b mosaic's pixel space (union, no feather)."""
    d = cfg["style"]["variants"]["Z4b"]["z4"]["details"]
    mos = path(cfg, "mosaic")
    meta = json.loads((mos / f"{district}_Z4b.json").read_text("utf-8"))
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    out = np.zeros((h, w, 4), np.uint8)
    for s in meta["squares"]:
        x0, y0, sw, sh = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]["px_window"]
        a = np.asarray(Image.open(path(cfg, "styled") / d["stamp_style"] / f"{s}.png").convert("RGBA"))
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        src = a[ya - Y0:yb - Y0, xa - X0:xb - X0]
        dst = out[ya:yb, xa:xb]
        m = src[..., 3] > 0
        dst[m] = src[m]
    f = mos / f"{district}_{d['stamp_style']}.png"
    Image.fromarray(out, "RGBA").save(f)
    print(f, f"{int((out[..., 3] > 0).sum())} stamp px")


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    if not args.district:
        print("needs --district (stamp mosaic in the district's Z4b mosaic space)")
        return 1
    resolve_squares(cfg, args)
    stamp_mosaic(cfg, args.district)
    return 0


if __name__ == "__main__":
    sys.exit(main())
