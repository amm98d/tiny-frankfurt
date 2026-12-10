"""Hand-made landmark tower sprites (#26): out/tiles/<district>_towers/ for web/towers.js (?towers=sprite).

The image model drew the skyscrapers generically. This builds the key towers (config tower_sprites.towers) as small
procedural 3D models: real OSM footprints (cached Overpass files in data/raw/osm, found by name), real heights,
lofted polygons sampled as dense points. They are splatted with the map camera into MOSAIC px (same projection as
05_stitch / 09_life), shaded like AIC3 (3 flat light levels from the render sun, facade patterns, dark 2 px outlines,
colours sampled from AIC3) and written as one RGBA overlay per tower:
  <key>.png    ground patch (old tower px the sprite does not cover, filled from the surroundings) + sprite
               (hidden where a nearer building of our render covers it)
  towers.json  boxes + mast-top lights + light settings for web/towers.js
Towers outside the district are only drawn as previews (--qa). Needs the render passes (15_light's cached stitch).
--qa: out/qa/tower_sprites/<key>_{old,new,sprite}.png.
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
import pyvips
import shapely
from PIL import Image
from pyproj import Transformer
from shapely.geometry import Point, Polygon
from shapely.geometry.polygon import orient

from common import base_args, data_root, load_config, m_per_px, path, render_frame, view_axes

Image.MAX_IMAGE_PIXELS = None
light = importlib.import_module("15_light")   # stitch(): render passes -> mosaic px (cached npz)
ROOF_N = 0.7                                  # normal z above this = roof / cap


def hx(h: str) -> np.ndarray:
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], np.uint8)


def h01(a: np.ndarray, seed: int) -> np.ndarray:
    return light.h01(a, seed)


# --- camera: world (EPSG:25832, z up) <-> mosaic px ----------------------------------------------------------------
class Cam:
    def __init__(self, cfg: dict[str, Any], origin: list[int]) -> None:
        self.r, self.u, self.b = (np.array(a) for a in view_axes(cfg))
        self.m = m_per_px(cfg)
        g = cfg["grid"]
        self.o = np.array([g["origin_x"], g["origin_y"], 0.0])
        self.org = np.array(origin, float)

    def px(self, P: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """x, y (float mosaic px, pixel = floor) and depth (m, bigger = farther)."""
        Q = P - self.o
        return Q @ self.r / self.m - self.org[0], -(Q @ self.u) / self.m - self.org[1], -(Q @ self.b)

    def world(self, x: np.ndarray, y: np.ndarray, z: np.ndarray) -> np.ndarray:
        """World xy of mosaic px (x, y) at height z."""
        M = np.array([[self.r[0], self.r[1]], [-self.u[0], -self.u[1]]]) / self.m
        rhs = np.c_[x + self.org[0], y + self.org[1] + z * self.u[2] / self.m]
        return rhs @ np.linalg.inv(M).T + self.o[:2]


# --- geometry -------------------------------------------------------------------------------------------------------
class Mesh:
    """Sample points of one tower: position, normal, facade u (m along the wall), local height v (m, for storey
    patterns), material name, part id (outlines between parts)."""

    def __init__(self) -> None:
        self.parts: list[tuple[np.ndarray, ...]] = []
        self.mats: list[str] = []
        self.lights: list[np.ndarray] = []

    def add(self, P: np.ndarray, N: np.ndarray, U: np.ndarray, V: np.ndarray, mat: str | np.ndarray) -> None:
        if not len(P):
            return
        names = np.broadcast_to(np.asarray(mat), (len(P),))
        ids = np.array([self.mid(m) for m in names], np.int16) if names.ndim and len(set(names.tolist())) > 1 \
            else np.full(len(P), self.mid(str(names[0])), np.int16)
        self.parts.append((P, N, U, V, ids, np.full(len(P), len(self.parts), np.int16)))

    def mid(self, m: str) -> int:
        if m not in self.mats:
            self.mats.append(m)
        return self.mats.index(m)

    def arrays(self) -> tuple[np.ndarray, ...]:
        return tuple(np.concatenate([p[i] for p in self.parts]) for i in range(6))


def ccw(xy: np.ndarray) -> np.ndarray:
    xy = np.asarray(xy, float)
    if np.allclose(xy[0], xy[-1]):
        xy = xy[:-1]
    return np.asarray(orient(Polygon(xy), 1).exterior.coords)[:-1]


def circle(c: np.ndarray, r: float, n: int) -> np.ndarray:
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.c_[c[0] + r * np.cos(a), c[1] + r * np.sin(a)]


def loft(bot: np.ndarray, top: np.ndarray, z0: float, z1: float, step: float, back: np.ndarray,
         smooth: bool = False, cap: bool = True) -> tuple[np.ndarray, ...]:
    """Points on the side faces (bilinear: bottom polygon at z0 -> top polygon at z1, same vertex count, ccw) + top
    cap. Faces turned away from the camera are dropped. Returns P, N, U (m along the bottom perimeter), V (z - z0)."""
    k = len(bot)
    out: list[list[np.ndarray]] = [[], [], [], []]
    vn = None
    if smooth:   # vertex normals = mean of the two edge normals (curved walls shade smoothly)
        e = np.roll(bot, -1, 0) - bot
        en = np.c_[e[:, 1], -e[:, 0]] / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-9)
        vn = en + np.roll(en, 1, 0)
        vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-9)
    per = 0.0
    for i in range(k):
        j = (i + 1) % k
        a0, a1, b0, b1 = bot[i], bot[j], top[i], top[j]
        La = float(np.linalg.norm(a1 - a0))
        L = max(La, float(np.linalg.norm(b1 - b0)))
        if L < 1e-6:
            continue
        H = math.hypot(z1 - z0, float(max(np.linalg.norm(b0 - a0), np.linalg.norm(b1 - a1))))
        s, t = (g.ravel() for g in np.meshgrid(np.linspace(0, 1, int(math.ceil(L / step)) + 1),
                                                np.linspace(0, 1, int(math.ceil(H / step)) + 1)))
        s, t = s[:, None], t[:, None]
        lo, hi = (1 - s) * a0 + s * a1, (1 - s) * b0 + s * b1
        xy = (1 - t) * lo + t * hi
        ds = (1 - t) * (a1 - a0) + t * (b1 - b0)
        dt = hi - lo
        dS = np.c_[ds, np.zeros(len(s))]
        dT = np.c_[dt, np.full(len(s), z1 - z0)]
        n = np.cross(dS, dT)
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
        if vn is not None:
            h = (1 - s) * vn[i] + s * vn[j]
            h /= np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)
            n = np.c_[h * np.linalg.norm(n[:, :2], axis=1, keepdims=True), n[:, 2]]
        keep = n @ back > -0.02
        z = z0 + t[:, 0] * (z1 - z0)
        out[0].append(np.c_[xy, z][keep])
        out[1].append(n[keep])
        out[2].append(per + s[keep, 0] * La)
        out[3].append(z[keep] - z0)
        per += La
    if cap and Polygon(top).area > 1:
        poly = Polygon(top)
        b = poly.bounds
        gx, gy = (g.ravel() for g in np.meshgrid(np.arange(b[0], b[2], step), np.arange(b[1], b[3], step)))
        m = shapely.contains_xy(poly, gx, gy)
        out[0].append(np.c_[gx[m], gy[m], np.full(m.sum(), z1)])
        out[1].append(np.repeat([[0.0, 0.0, 1.0]], m.sum(), 0))
        out[2].append(np.zeros(m.sum()))
        out[3].append(np.full(m.sum(), z1 - z0))
    return tuple(np.concatenate(o) for o in out)


def folded(bot: np.ndarray, top: np.ndarray, z0: float, z1: float, step: float, back: np.ndarray) -> tuple[np.ndarray, ...]:
    """Like loft, but each side quad is split into 2 flat triangles along its diagonal (crystal folds, EZB) + top cap."""
    k = len(bot)
    ctr = bot.mean(0)
    out: list[list[np.ndarray]] = [[], [], [], []]
    per = 0.0
    for i in range(k):
        j = (i + 1) % k
        a0, a1 = np.r_[bot[i], z0], np.r_[bot[j], z0]
        b0, b1 = np.r_[top[i], z1], np.r_[top[j], z1]
        e = (bot[j] - bot[i]) / max(float(np.linalg.norm(bot[j] - bot[i])), 1e-9)
        for p0, p1, p2 in ((a0, a1, b1), (a0, b1, b0)):
            n = int(math.ceil(max(np.linalg.norm(p1 - p0), np.linalg.norm(p2 - p0), np.linalg.norm(p2 - p1)) / step)) + 1
            s_, t_ = (g.ravel() for g in np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n)))
            m = s_ + t_ <= 1 + 1e-9
            P = p0 + s_[m, None] * (p1 - p0) + t_[m, None] * (p2 - p0)
            nr = np.cross(p1 - p0, p2 - p0)
            nr /= np.linalg.norm(nr)
            if nr[:2] @ ((p0[:2] + p1[:2] + p2[:2]) / 3 - ctr) < 0:
                nr = -nr
            if nr @ back <= -0.02:
                continue
            out[0].append(P)
            out[1].append(np.repeat(nr[None], len(P), 0))
            out[2].append(per + (P[:, :2] - bot[i]) @ e)
            out[3].append(P[:, 2] - z0)
        per += float(np.linalg.norm(bot[j] - bot[i]))
    P, N, U, V = loft(top, top, z1, z1, step, back)   # cap only (no side area)
    for o, a in zip(out, (P, N, U, V)):
        o.append(a)
    return tuple(np.concatenate(o) for o in out)


def mast(mesh: Mesh, c: np.ndarray, z0: float, mc: dict[str, Any], step: float, back: np.ndarray) -> None:
    """Antenna mast (tapered 8-gon, red/white bands via the 'mast' material or mc.mat) + its light point on top."""
    P, N, U, V = loft(circle(c, mc["r_m"][0], 8), circle(c, mc["r_m"][1], 8), z0, mc["top_m"], step / 2, back, smooth=True)
    mesh.add(P, N, U, V, mc.get("mat", "mast"))
    if mc.get("light", True):   # light: false = a cross on a church (#30 farnorth_e), no blinking mast light
        mesh.lights.append(np.array([c[0], c[1], mc["top_m"]]))


def corners3(F: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Three corners of a rounded triangle: farthest vertices from the centroid, >= 80 deg apart (ccw order)."""
    d = np.linalg.norm(F - c, axis=1)
    ang = np.degrees(np.arctan2(F[:, 1] - c[1], F[:, 0] - c[0]))
    picked: list[int] = []
    for i in np.argsort(-d):
        if all(abs((ang[i] - ang[j] + 180) % 360 - 180) > 80 for j in picked):
            picked.append(int(i))
        if len(picked) == 3:
            break
    picked.sort(key=lambda i: ang[i])
    return F[picked]


def az_of(v: np.ndarray) -> float:
    return math.degrees(math.atan2(v[0], v[1])) % 360   # 0 = north, clockwise


def nearest_az(items: list[dict[str, Any]], az: float) -> dict[str, Any]:
    return min(items, key=lambda it: abs((it["az"] - az + 180) % 360 - 180))


def build_commerzbank(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """Rounded triangle: office body + 3 corner cores (taller than the body), crown box + mast on one core, 4-storey
    sky gardens on the 3 sides, spiralling up (one side per garden)."""
    mesh = Mesh()
    c = np.asarray(Polygon(F).centroid.coords[0])
    cor = corners3(F, c)
    R = tc["core_r_m"]
    cc = np.array([k - (k - c) / np.linalg.norm(k - c) * R for k in cor])
    poly = Polygon(F)
    # body (points inside a core disc belong to that core)
    P, N, U, V = loft(F, F, 0.0, tc["body_m"], step, back)
    dc = np.min(np.linalg.norm(P[:, None, :2] - cc[None], axis=2), axis=1)
    keep = dc > R * 1.04
    P, N, U, V = P[keep], N[keep], U[keep], V[keep]
    dc = dc[keep]
    # sides: side j between corner j and j+1 (ccw); gardens spiral round them
    ca = np.arctan2(cor[:, 1] - c[1], cor[:, 0] - c[0])
    pa = np.arctan2(P[:, 1] - c[1], P[:, 0] - c[0])
    side = np.zeros(len(P), int)
    for j in range(3):
        side[((pa - ca[j]) % (2 * np.pi)) < ((ca[(j + 1) % 3] - ca[j]) % (2 * np.pi))] = j
    mids = [(cor[j] + cor[(j + 1) % 3]) / 2 - c for j in range(3)]
    gc = tc["gardens"]
    s0 = int(np.argmin([abs((az_of(m) - gc["side0_az"] + 180) % 360 - 180) for m in mids]))
    floor = np.floor(P[:, 2] / tc["storey_m"]).astype(int)
    mat = np.full(len(P), "office", object)
    gv = V.copy()
    wall = N[:, 2] < ROOF_N
    for g in range(gc["count"]):
        f0 = gc["first_floor"] + g * gc["floors"]
        on = wall & (side == (s0 + g * gc["turn"]) % 3) & (floor >= f0) & (floor < f0 + gc["floors"]) & (dc > R + gc["margin_m"])
        mat[on] = "garden"
        gv[on] = P[on, 2] - f0 * tc["storey_m"]
    mat[~wall] = "roof"
    mesh.add(P, N, U, gv, mat.astype(str))
    # cores (+ crown and mast on the core nearest crown.az)
    for k in range(3):
        top = nearest_az(tc["cores"], az_of(cor[k] - c))["top_m"]
        cp = poly.intersection(Point(cc[k]).buffer(R * 1.04, 24))
        cp = max(getattr(cp, "geoms", [cp]), key=lambda g: g.area)
        P, N, U, V = loft(ccw(cp.exterior.coords), ccw(cp.exterior.coords), 0.0, top, step, back)
        mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "core"))
    cr = tc["crown"]
    k = int(np.argmin([abs((az_of(q - c) - cr["az"] + 180) % 360 - 180) for q in cor]))
    base = nearest_az(tc["cores"], cr["az"])["top_m"]
    u = (cor[k] - c) / np.linalg.norm(cor[k] - c)
    w = np.array([-u[1], u[0]])
    ctr = cc[k] + u * cr.get("out_m", 0.0)
    h = cr["side_m"] / 2
    sq = np.array([ctr + u * a * h + w * b * h for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
    P, N, U, V = loft(ccw(sq), ccw(sq), base, cr["top_m"], step, back)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "core"))
    mast(mesh, ctr, cr["top_m"], tc["mast"], step, back)
    return mesh


def square_frame(F: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Centre, long axis unit, short axis unit, length, width of the minimum rotated rectangle."""
    r = np.asarray(Polygon(F).minimum_rotated_rectangle.exterior.coords)[:4]
    e1, e2 = r[1] - r[0], r[2] - r[1]
    if np.linalg.norm(e1) < np.linalg.norm(e2):
        e1, e2 = e2, e1
    a, b = e1 / np.linalg.norm(e1), e2 / np.linalg.norm(e2)
    if b[1] < 0:
        b = -b
    return r.mean(0), a, b, float(np.linalg.norm(e1)), float(np.linalg.norm(e2))


def build_messeturm(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """Square granite shaft with notched corners -> round drum -> pyramid ('pencil')."""
    mesh = Mesh()
    c, a, b, L, W = square_frame(F)
    h, n = tc.get("side_m", (L + W) / 2) / 2, tc["notch_m"]
    loc: list[tuple[float, float]] = []
    seq = [((h, -h), (1, 0), (0, 1)), ((h, h), (0, 1), (-1, 0)), ((-h, h), (-1, 0), (0, -1)), ((-h, -h), (0, -1), (1, 0))]
    for C, din, dout in seq:
        C, din, dout = np.array(C), np.array(din), np.array(dout)
        loc += [tuple(C - din * n), tuple(C - din * n + dout * n), tuple(C + dout * n)]
    shaft = np.array([c + x * a + y * b for x, y in loc])
    P, N, U, V = loft(ccw(shaft), ccw(shaft), 0.0, tc["shaft_m"], step, back)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "granite"))
    dr = circle(c, tc["drum_r"] * h * 2, 40)
    P, N, U, V = loft(dr, dr, tc["shaft_m"], tc["drum_m"], step, back, smooth=True, cap=False)
    mesh.add(P, N, U, V, "granite_top")
    ph = tc["pyr_side"] * h
    sq = np.array([c + x * a * ph + y * b * ph for x, y in ((1, -1), (1, 1), (-1, 1), (-1, -1))])
    apex = np.repeat(c[None], 4, 0)
    P, N, U, V = loft(ccw(sq), apex, tc["drum_m"], tc["top_m"], step, back, cap=False)
    mesh.add(P, N, U, V, "pyramid")
    # drum roof ring under the pyramid
    ring = Polygon(dr).difference(Polygon(sq))
    for g in getattr(ring, "geoms", [ring]):
        bx = g.bounds
        gx, gy = (q.ravel() for q in np.meshgrid(np.arange(bx[0], bx[2], step), np.arange(bx[1], bx[3], step)))
        m = shapely.contains_xy(g, gx, gy)
        mesh.add(np.c_[gx[m], gy[m], np.full(m.sum(), tc["drum_m"])], np.repeat([[0, 0, 1.0]], m.sum(), 0),
                 np.zeros(m.sum()), np.zeros(m.sum()), "roof")
    mesh.lights.append(np.array([c[0], c[1], tc["top_m"]]))
    return mesh


def fit_circle(F: np.ndarray, rmin: float, rmax: float) -> tuple[np.ndarray, float]:
    """Centre + radius that put the most footprint vertices on one circle (grid search, 0.5 m)."""
    b = Polygon(F).bounds
    gx, gy = np.meshgrid(np.arange(b[0], b[2], 0.5), np.arange(b[1], b[3], 0.5))
    C = np.c_[gx.ravel(), gy.ravel()]
    d = np.linalg.norm(C[:, None] - F[None], axis=2)
    best = (-1, None, 0.0)
    for r in np.arange(rmin, rmax, 0.25):
        cnt = (np.abs(d - r) < 0.6).sum(1)
        i = int(np.argmax(cnt))
        if cnt[i] > best[0]:
            best = (int(cnt[i]), C[i], float(r))
    return best[1], best[2]


def build_main_tower(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """Round blue-glass cylinder (+ mast) joined to a lower square stone tower."""
    mesh = Mesh()
    c, r = fit_circle(F, *tc["cyl_r_range_m"])
    cy = circle(c, r, 56)
    P, N, U, V = loft(cy, cy, 0.0, tc["cyl_m"], step, back, smooth=True)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "glass_blue"))
    sq = Polygon(F).difference(Point(c).buffer(r - 0.3, 48))
    sq = max(getattr(sq, "geoms", [sq]), key=lambda g: g.area).simplify(0.3)
    xy = ccw(sq.exterior.coords)
    P, N, U, V = loft(xy, xy, 0.0, tc["square_m"], step, back)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "stone"))
    base = tc.get("mast_base")
    z = tc["cyl_m"]
    if base:
        b = circle(c, base["r_m"], 12)
        P, N, U, V = loft(b, b, z, z + base["h_m"], step, back, smooth=True)
        mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "core"))
        z += base["h_m"]
    mast(mesh, c, z, tc["mast"], step, back)
    return mesh


def build_ecb(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """Two twisted glass slabs (top quad turned against the bottom: hypar faces) + glass atrium between them."""
    mesh = Mesh()
    c, a, b, _, _ = square_frame(F)
    w, g, Lt = tc["tower_w_m"], tc["atrium_w_m"], tc["tower_len_m"]
    for sgn, top, tw in ((1, tc["north_m"], tc["twist_deg"]), (-1, tc["south_m"], -tc["twist_deg"])):
        ctr = c + b * sgn * (g / 2 + w / 2)
        q = np.array([[-Lt / 2, -w / 2], [Lt / 2, -w / 2], [Lt / 2, w / 2], [-Lt / 2, w / 2]])
        t = math.radians(tw)
        qt = q @ np.array([[math.cos(t), math.sin(t)], [-math.sin(t), math.cos(t)]]) * tc["top_scale"]
        bot = np.array([ctr + x * a + y * b for x, y in q])
        tp = np.array([ctr + x * a + y * b for x, y in qt])
        if not Polygon(bot).exterior.is_ccw:
            bot, tp = bot[::-1], tp[::-1]
        P, N, U, V = folded(bot, tp, 0.0, top, step, back)
        mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "glass_ecb"))
        if sgn == 1:
            mtop = (ctr + a * tc["mast_along_m"], top)
    La = tc["atrium_len_m"]
    at = np.array([c + x * a + y * b for x, y in ((-La / 2, -g / 2 - 1), (La / 2, -g / 2 - 1), (La / 2, g / 2 + 1), (-La / 2, g / 2 + 1))])
    P, N, U, V = loft(ccw(at), ccw(at), 0.0, tc["atrium_m"], step, back)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof", "atrium"))
    mast(mesh, mtop[0], mtop[1], tc["mast"], step, back)
    return mesh


def edge_spans(F: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per edge of a ccw polygon: perimeter start (= loft's U), length, outward normal azimuth."""
    e = np.roll(F, -1, 0) - F
    L = np.linalg.norm(e, axis=1)
    return np.r_[0.0, np.cumsum(L)[:-1]], L, np.array([az_of(np.array([v[1], -v[0]])) for v in e])


def ang(a: float | np.ndarray, b: float) -> np.ndarray:
    return np.abs((np.asarray(a) - b + 180) % 360 - 180)


def build_igmetall(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """Terracotta slab with a punched window grid; a full-height glass slice (glass.share of the narrow end facing
    glass.az, at its end away from the long face facing glass.away_az, panel grid);
    red/white logo (pixel pattern) near the top of the face facing logo.face_az; low base building (second OSM way,
    minus the slab) next to it."""
    mesh = Mesh()
    P, N, U, V = loft(F, F, 0.0, tc["top_m"], step, back)
    wall = N[:, 2] < ROOF_N
    naz = np.degrees(np.arctan2(N[:, 0], N[:, 1])) % 360
    roof = tc.get("roof_mat", "roof")
    mat = np.where(wall, "terracotta", roof).astype(object)
    U = U.copy()
    start, L, az = edge_spans(F)
    gc = tc["glass"]
    i = max((k for k in range(len(F)) if ang(az[k], gc["az"]) <= gc["tol_deg"]), key=lambda k: L[k])
    on = wall & (U >= start[i] - 1e-6) & (U <= start[i] + L[i] + 1e-6) & (ang(naz, az[i]) < 1)
    # only a vertical slice is glass: share of the end face, at the end AWAY from the corner with the long face
    # facing glass.away_az (that corner's side stays terracotta with windows)
    k = len(F)
    near_start = ang(az[(i - 1) % k], gc["away_az"]) < ang(az[(i + 1) % k], gc["away_az"])   # that face ends at F[i]
    t = (U - start[i]) / L[i]
    on &= (t >= 1 - gc["share"]) if near_start else (t <= gc["share"])
    mat[on] = "glass_ig"
    U[on] -= start[i]   # panel grid starts at the corner
    # logo: cells of pattern ('0' red, '1' white) on the face's points, centred at `at` along the long axis
    lc = tc["logo"]
    c, a, _, La, _ = square_frame(F)
    if a @ np.array([-back[1], back[0]]) < 0:   # long axis points screen-right (pattern reads left -> right)
        a = -a
    rows, cols, cm = len(lc["pattern"]), len(lc["pattern"][0]), lc["cell_m"]
    lu = (P[:, :2] - c) @ a - ((lc["at"] - 0.5) * La - cols * cm / 2)
    lv = lc["top_m"] - P[:, 2]
    on = wall & (ang(naz, lc["face_az"]) <= lc["tol_deg"]) & (lu >= 0) & (lu < cols * cm) & (lv >= 0) & (lv < rows * cm)
    pat = np.array([[ch == "1" for ch in r] for r in lc["pattern"]])
    white = pat[(lv[on] / cm).astype(int), (lu[on] / cm).astype(int)]
    mat[np.flatnonzero(on)] = np.where(white, "logo_white", "logo")
    mesh.add(P, N, U, V, mat.astype(str))
    if tc.get("base_xy") is not None:
        rest = Polygon(tc["base_xy"]).difference(Polygon(F).buffer(0.05))
        for g in getattr(rest, "geoms", [rest]):
            if g.area < 5:
                continue
            xy = ccw(g.simplify(0.2).exterior.coords)
            P, N, U, V = loft(xy, xy, 0.0, tc["base"]["top_m"], step, back)
            mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, roof, "terracotta_base"))
    return mesh


def build_tv_tower(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """Round TV tower (#30 Europaturm): stacked round sections (shaft, pod rings, antenna rings) on the footprint
    centre, each a frustum r[0] -> r[1] from z[0] to z[1] in its material, + the striped mast with its light."""
    mesh = Mesh()
    c = np.asarray(Polygon(F).centroid.coords[0])
    a = np.array([math.sin(math.radians(tc.get("az", 0))), math.cos(math.radians(tc.get("az", 0)))])
    stack(mesh, c, a, tc["sections"], tc.get("seg_m", 1.5), step, back)
    mast(mesh, c, tc["sections"][-1]["z"][1], tc["mast"], step, back)
    return mesh


def sec_ring(c: np.ndarray, a: np.ndarray, sec: dict[str, Any], k: int, seg_m: float) -> np.ndarray:
    """Ring k (0 bottom, 1 top) of a stacked section: square of side w[k] with faces along a (#30 farnorth_e church
    towers) or a round / n-gon of radius r[k]."""
    if sec.get("w"):
        b = np.array([-a[1], a[0]])
        h = sec["w"][k] / 2
        return np.array([c + (a * x + b * y) * h for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))])   # ccw
    r = sec["r"]
    return circle(c, r[k], sec.get("n") or max(16, int(2 * math.pi * max(r) / seg_m)))   # n: 8 = octagon storey / spire


def stack(mesh: Mesh, c: np.ndarray, a: np.ndarray, secs: list[dict[str, Any]], seg_m: float, step: float,
          back: np.ndarray) -> None:
    """Stacked sections (z: [bottom, top] m) on centre c, each in its wall material, caps in sec.top (default roof)."""
    for sec in secs:
        z0, z1 = sec["z"]
        P, N, U, V = loft(sec_ring(c, a, sec, 0, seg_m), sec_ring(c, a, sec, 1, seg_m), z0, z1, step, back,
                          smooth=not sec.get("w"))
        mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, sec.get("top", "roof"), sec["mat"]))


def build_lattice(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """#30 Goetheturm: square timber lattice tower on the footprint frame, base_m -> top_m wide up to platform_m. Its
    sides are solid tapered faces in the 'lattice' material: raster() keeps only the members of the pattern (corner
    posts, a ring per landing, an X per panel) and leaves the gaps see-through (U = m across the face, V = z). Covered
    platform on top: slatted cabin + overhanging flat roof with a low peak."""
    mesh = Mesh()
    c, a, b, _, _ = square_frame(F)
    H = tc["platform_m"]
    # square of width w (not ccw(): its first == last check uses allclose, which merges close corners at UTM coordinates)
    sq = lambda w: np.asarray(orient(Polygon([c + (a * x + b * y) * w / 2 for x, y in ((1, -1), (1, 1), (-1, 1), (-1, -1))]), 1).exterior.coords)[:-1]
    bot, top = sq(tc["base_m"]), sq(tc["top_m"])
    for k in range(4):
        j = (k + 1) % 4
        P, N, _, _ = loft(bot[[k, j]], top[[k, j]], 0.0, H, step, back, cap=False)   # one face (2-vertex 'polygon')
        if not len(P):
            continue
        e0 = bot[k] + (top[k] - bot[k]) * (P[:, 2:3] / H)   # face start corner at the point's height
        mesh.add(P, N, np.linalg.norm(P[:, :2] - e0, axis=1), P[:, 2], "lattice")
    cab, rf = tc["cabin"], tc["roof"]
    P, N, U, V = loft(sq(cab["w_m"]), sq(cab["w_m"]), H, H + cab["h_m"], step, back, cap=False)
    mesh.add(P, N, U, V, "slats")
    P, N, U, V = loft(sq(rf["w_m"]), sq(rf["w_m"]), H + cab["h_m"], H + cab["h_m"] + rf["slab_m"], step, back)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, "roof_wood", "timber"))
    z = H + cab["h_m"] + rf["slab_m"]
    P, N, U, V = loft(sq(rf["w_m"]), sq(0.4), z, z + rf["peak_m"], step, back, cap=False)
    mesh.add(P, N, U, V, "roof_wood")
    return mesh


def build_church(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """#30 old churches: square brick tower (+ belfry openings, slate spire, cross mast) at the footprint end facing
    tower_az, gabled nave over the rest of the footprint's rectangle (walls to eave_m, slate roof to ridge_m)."""
    mesh = Mesh()
    c, a, b, L, W = square_frame(F)
    if abs((az_of(a) - tc["tower_az"] + 180) % 360 - 180) > 90:
        a = -a
    b = np.array([-a[1], a[0]])   # a: towards the tower, b: left of it (a x b = +z: ccw corners below)
    t = tc["tower_m"]
    rect = lambda u0, u1, w: np.array([c + a * u0 - b * w / 2, c + a * u1 - b * w / 2, c + a * u1 + b * w / 2, c + a * u0 + b * w / 2])
    tw = tc.get("tower_w_m", t)
    box = lambda m, u0, u1, w: np.array([m + a * u0 - b * w / 2, m + a * u1 - b * w / 2, m + a * u1 + b * w / 2, m + a * u0 + b * w / 2])
    if tc.get("tower_at"):   # farnorth_e St. Jakobus: own LoD2 tower beside the footprint end; nave up to it
        tc_ = np.asarray(tc["tower_at"], float)
        end = min(float((tc_ - c) @ a) - t / 2, L / 2)
    elif tc.get("turret_m") is not None:   # roof turret (Dachreiter, Ev. Kirche Bonames): nave over the whole footprint,
        end = L / 2                           # the tower box sits on the roof at the tower_az gable from z turret_m
        tc_ = c + a * (L / 2 - t / 2 - tc.get("turret_in_m", 0.5))
    else:                    # tower = the footprint's end facing tower_az
        end = L / 2 - t + 0.5
        tc_ = c + a * (L / 2 - t / 2)
    nave = rect(-L / 2, end, tc.get("nave_w_m", W))
    P, N, U, V = loft(nave, nave, 0.0, tc["eave_m"], step, back, cap=False)
    mesh.add(P, N, U, V, tc.get("wall", "brick"))
    ridge = rect(-L / 2, end, 0.2)
    P, N, U, V = loft(nave, ridge, tc["eave_m"], tc["ridge_m"], step, back, cap=False)
    mesh.add(P, N, U, V, np.where(np.abs(N[:, 2]) > 0.2, tc.get("roof", "slate_roof"), tc.get("wall", "brick")))   # gables = wall
    tow = box(tc_, -t / 2, t / 2, tw)
    P, N, U, V = loft(tow, tow, tc.get("turret_m") or 0.0, tc["tower_body_m"], step, back)
    mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, tc.get("roof", "slate_roof"), tc.get("tower_wall", "brick_tower")))
    stack(mesh, tc_, a, tc.get("tower_sections", []), 1.0, step, back)   # farnorth_e: slate belfry + octagonal lantern
    z0 = tc.get("spire_base_m", tc["tower_body_m"])
    if tc.get("tower_roof") == "gable":   # farnorth_e St. Jakobus: low gable roof across the tower (ridge along b)
        P, N, U, V = loft(tow, box(tc_, -0.1, 0.1, tw), z0, tc["spire_m"], step, back, cap=False)
        mesh.add(P, N, U, V, np.where(np.abs(N[:, 2]) > 0.2, tc.get("roof", "slate_roof"), tc.get("tower_wall", "brick_tower")))
    else:
        sp = circle(tc_, tc.get("spire_r_m", t / 2 * 1.02), 8)
        P, N, U, V = loft(sp, circle(tc_, 0.15, 8), z0, tc["spire_m"], step, back, cap=False)
        mesh.add(P, N, U, V, tc.get("spire", "slate_dome"))
    mast(mesh, tc_, tc["spire_m"], tc["mast"], step, back)
    return mesh


def build_gate_tower(F: np.ndarray, tc: dict[str, Any], step: float, back: np.ndarray) -> Mesh:
    """#30 Eschenheimer Turm (1428 gate tower): square stone shaft (tc.shaft: z sections, each its material; tc.side_m
    square around tc.centre, axes of the footprint frame), overhanging parapet, a small round turret on each corner with
    a pointed slate cap, a round upper tower in the middle with a tall pointed slate helm + vane (no mast light)."""
    mesh = Mesh()
    _, a, b, _, _ = square_frame(F)
    c = np.asarray(tc.get("centre", Polygon(F).centroid.coords[0]), float)
    sq = lambda w: np.asarray(orient(Polygon([c + (a * x + b * y) * w / 2 for x, y in ((1, -1), (1, 1), (-1, 1), (-1, -1))]), 1).exterior.coords)[:-1]
    s = tc["side_m"]
    for sec in tc["shaft"]:
        (z0, z1), w = sec["z"], s + 2 * sec.get("out_m", 0.0)
        P, N, U, V = loft(sq(w), sq(w), z0, z1, step, back)
        mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, sec.get("top", "gatestone"), sec["mat"]))
    ct = tc["corner"]
    for x, y in ((1, -1), (1, 1), (-1, 1), (-1, -1)):
        cc = c + (a * x + b * y) * (s / 2 - ct["inset_m"])
        for sec in ct["sections"]:
            (r0, r1), (z0, z1) = sec["r"], sec["z"]
            n = sec.get("n") or max(12, int(2 * math.pi * max(r0, r1) / tc["seg_m"]))
            P, N, U, V = loft(circle(cc, r0, n), circle(cc, max(r1, 0.05), n), z0, z1, step, back, smooth=True, cap=r1 > 0.3)
            mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, sec.get("top", "gatestone"), sec["mat"]))
    for sec in tc["sections"]:   # round upper tower + helm
        (r0, r1), (z0, z1) = sec["r"], sec["z"]
        n = sec.get("n") or max(16, int(2 * math.pi * max(r0, r1) / tc["seg_m"]))
        P, N, U, V = loft(circle(c, r0, n), circle(c, max(r1, 0.05), n), z0, z1, step, back, smooth=True, cap=r1 > 0.3)
        mesh.add(P, N, U, V, np.where(N[:, 2] > ROOF_N, sec.get("top", "gatestone"), sec["mat"]))
    vc = tc["vane"]
    P, N, U, V = loft(circle(c, vc["r_m"][0], 8), circle(c, vc["r_m"][1], 8), tc["sections"][-1]["z"][1], vc["top_m"], step / 2, back, smooth=True)
    mesh.add(P, N, U, V, vc.get("mat", "spire"))
    return mesh


def google_heights(cfg: dict[str, Any], origin: list[int], box: list[int]) -> np.ndarray:
    """Height (m) of the Google mesh surface seen at each px of a window (mosaic px of `origin`), -inf where none;
    window centre of a square wins (as 09_life.height_map, but reading the data checkout's out/google)."""
    right, up, bk = view_axes(cfg)
    g = cfg["grid"]
    o2 = [origin[0] + box[0], origin[1] + box[1]]
    W, H = box[2] - box[0], box[3] - box[1]
    hm = np.full((H, W), -np.inf, np.float32)
    best = np.full((H, W), -1.0, np.float32)
    gt = importlib.import_module("google_tiles")
    for f in sorted((data_root() / "out" / "google").glob("x*_y*_depth.exr")):
        s = f.stem[:-6]
        fr = render_frame(cfg, s)
        x0, y0, w, h = fr["px_window"]
        ax0, ay0 = x0 - o2[0], y0 - o2[1]
        sx0, sy0, sx1, sy1 = max(0, ax0), max(0, ay0), min(W, ax0 + w), min(H, ay0 + h)
        if sx1 <= sx0 or sy1 <= sy0:
            continue
        d = gt.read_channel(f, "Depth.Z")[sy0 - ay0:sy1 - ay0, sx0 - ax0:sx1 - ax0]
        m = fr["m_per_px"]
        yy, xx = np.mgrid[sy0 - ay0:sy1 - ay0, sx0 - ax0:sx1 - ax0].astype(np.float32)
        u, v = (x0 + xx + 0.5) * m, -(y0 + yy + 0.5) * m
        px, py, pz = u * right[0] + v * up[0], u * right[1] + v * up[1], v * up[2]
        t = -pz / bk[2]
        gx, gy = g["origin_x"] + px + t * bk[0], g["origin_y"] + py + t * bk[1]
        tx, ty = fr["target"]
        ground = cfg["render"]["camera_distance_m"] + (tx - gx) * bk[0] + (ty - gy) * bk[1]
        z = np.where(d < 1e6, (ground - d) * bk[2], -np.inf).astype(np.float32)
        wt = np.minimum(np.minimum(xx, w - 1 - xx), np.minimum(yy, h - 1 - yy))
        tgt, bw = hm[sy0:sy1, sx0:sx1], best[sy0:sy1, sx0:sx1]
        take = wt > bw
        tgt[take], bw[take] = z[take], wt[take]
    return hm


def stitch_window(cfg: dict[str, Any], origin: list[int], box: list[int], cache: Path) -> dict[str, np.ndarray]:
    """Render passes (light.stitch) for a window box (mosaic px) that leaves the district mosaic: every rendered
    square whose render window overlaps it (#30: the Europaturm stands on north's cropped south edge)."""
    o2 = [origin[0] + box[0], origin[1] + box[1]]
    size = [box[2] - box[0], box[3] - box[1]]
    sq = []
    for f in sorted(path(cfg, "render").glob("x*_y*.exr")):
        x0, y0, w, h = render_frame(cfg, f.stem)["px_window"]
        if x0 < o2[0] + size[0] and o2[0] < x0 + w and y0 < o2[1] + size[1] and o2[1] < y0 + h:
            sq.append(f.stem)
    return light.stitch(cfg, sq, o2, size, cache)


BUILDERS = {"commerzbank": build_commerzbank, "messeturm": build_messeturm, "main_tower": build_main_tower, "ecb": build_ecb,
            "igmetall": build_igmetall, "tv_tower": build_tv_tower, "lattice": build_lattice, "church": build_church,
            "gate_tower": build_gate_tower}


# --- footprints from the cached OSM files ---------------------------------------------------------------------------
def osm_footprint(cfg: dict[str, Any], name: str | int, prefixes: list[str]) -> np.ndarray:
    """Footprint of the OSM building way with this name tag (str) or way id (int)."""
    tr = Transformer.from_crs("EPSG:4326", cfg["crs"], always_xy=True)
    for pre in prefixes:
        for f in sorted((path(cfg, "raw") / "osm").glob(f"{pre}_*.json")):
            for e in json.loads(f.read_text("utf-8"))["elements"]:
                hit = e.get("id") == name if isinstance(name, int) else e.get("tags", {}).get("name") == name
                if e.get("type") == "way" and hit and "building" in e.get("tags", {}) and e.get("geometry"):
                    g = [p for p in e["geometry"] if p]
                    x, y = tr.transform([p["lon"] for p in g], [p["lat"] for p in g])
                    return ccw(np.c_[x, y])
    raise SystemExit(f"no OSM footprint named {name!r} in data/raw/osm/{prefixes}_*.json")


# --- raster: splat, shade, outline ----------------------------------------------------------------------------------
def sun_dir(cfg: dict[str, Any]) -> np.ndarray:
    r = cfg["render"]
    az, el = math.radians(r["sun_azimuth_deg"]), math.radians(r["sun_elevation_deg"])
    return np.array([math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el)])


def frac(x: np.ndarray) -> np.ndarray:
    return x - np.floor(x)


def raster(mesh: Mesh, cam: Cam, cfg: dict[str, Any], ts: dict[str, Any], seed: int) -> dict[str, Any]:
    """Nearest point per px -> RGBA sprite (box in mosaic px), depth, world z per px, light points in px."""
    P, N, U, V, M, part = mesh.arrays()
    x, y, d = cam.px(P)
    ix, iy = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    x0, y0 = int(ix.min()) - 3, int(iy.min()) - 3
    W, H = int(ix.max()) - x0 + 4, int(iy.max()) - y0 + 4
    key = (iy - y0) * W + (ix - x0)
    o = np.lexsort((d, key))
    first = np.r_[True, key[o][1:] != key[o][:-1]]
    idx = o[first]
    k = key[idx]
    A = {"mask": np.zeros(H * W, bool), "i": np.full(H * W, -1, np.int64)}
    A["mask"][k] = True
    A["i"][k] = idx
    mask = A["mask"].reshape(H, W)
    pi = A["i"].reshape(H, W)
    # close 1-px holes (grazing faces): take a filled 4-neighbour
    for _ in range(2):
        nb = [np.roll(pi, s, ax) for s, ax in ((1, 0), (-1, 0), (1, 1), (-1, 1))]
        cnt = sum((n >= 0).astype(int) for n in nb)
        hole = (pi < 0) & (cnt >= 3)
        for n in nb:
            take = hole & (n >= 0) & (pi < 0)
            pi[take] = n[take]
    lat = ts["materials"].get("lattice")
    if lat and "lattice" in mesh.mats:   # #30: lattice faces keep only their members (gaps see-through)
        ys, xs = np.nonzero(pi >= 0)
        i = pi[ys, xs]
        on = M[i] == mesh.mats.index("lattice")
        z, u = P[i, 2], U[i]
        H0, (w0, w1) = lat["h_m"], lat["w_m"]
        w = w0 + (w1 - w0) * z / H0
        f = frac(z / lat["panel_m"])
        k = lat["brace_m"] * np.sqrt(1 + (w / lat["panel_m"]) ** 2) / 2   # horizontal half width of a diagonal
        member = (u < lat["post_m"]) | (u > w - lat["post_m"]) | (f * lat["panel_m"] < lat["ring_m"])             | (np.abs(u - w * f) < k) | (np.abs(u - w * (1 - f)) < k)
        pi[ys[on & ~member], xs[on & ~member]] = -1
    mask = pi >= 0
    ys, xs = np.nonzero(mask)
    i = pi[ys, xs]
    n, u, v, mt, pt, z = N[i], U[i], V[i], M[i], part[i], P[i, 2]
    s = n @ sun_dir(cfg)
    cut = ts["face_cut"]
    band = np.where(s > cut[0], 0, np.where(s > cut[1], 1, 2))
    rgb = np.zeros((len(i), 3), np.uint8)
    for mi, name in enumerate(mesh.mats):
        sel = mt == mi
        if not sel.any():
            continue
        mc = ts["materials"][name]
        tones = np.array([[hx(c) for c in mc["tones"][b]] for b in range(3)])   # (3 bands, k colours, 3)
        line = np.zeros(sel.sum(), bool)
        vv, uu = v[sel], u[sel]
        if mc.get("storey_m") and mc.get("band"):
            line |= frac(vv / mc["storey_m"]) < mc["band"]
        if mc.get("bay_m") and mc.get("mullion"):
            line |= frac(uu / mc["bay_m"]) < mc["mullion"]
        if mc.get("windows"):
            (fz0, fz1), (fu0, fu1) = mc["windows"]
            fz, fu = frac(vv / mc["storey_m"]), frac(uu / mc["bay_m"])
            line |= (fz >= fz0) & (fz < fz1) & (fu >= fu0) & (fu < fu1)
        if mc.get("stripe_m"):
            line = frac(z[sel] / mc["stripe_m"]) < 0.5
        col = tones[band[sel], np.minimum(line.astype(int), tones.shape[1] - 1)]
        if mc.get("noise"):   # gardens: tree blobs (cell hash -> 3rd tone)
            nz = mc["noise"]
            cell = np.floor(uu / nz["cell_m"]).astype(np.int64) * 7919 + np.floor(vv / nz["cell_m"]).astype(np.int64)
            blob = (h01(cell, seed + 11) < nz["share"]) & ~line
            col[blob] = tones[band[sel][blob], 2]
        if mc.get("streak"):  # glass: light vertical streaks on some bays (lit + mid faces)
            st = mc["streak"]
            bay = np.floor(uu / st["bay_m"]).astype(np.int64) + pt[sel].astype(np.int64) * 104729
            ln = st["len"][0] + (st["len"][1] - st["len"][0]) * h01(bay, seed + 3)
            z0 = h01(bay, seed + 4) * (1 - ln) * st["h_m"]
            on = (h01(bay, seed + 5) < st["share"]) & (vv >= z0) & (vv < z0 + ln * st["h_m"]) & np.isin(band[sel], st.get("bands", [0, 1]))
            on &= frac(uu / st["bay_m"]) < st.get("width", 1.0)   # streak = this share of the bay
            if st.get("keep_lines"):
                on &= ~line
            col[on] = hx(st["hex"])
        rgb[sel] = col
    # outlines: silhouette (outline.px thick) + creases (part change, normal turn, depth jump)
    oc = ts["outline"]
    sil = np.zeros_like(mask)
    inner = mask.copy()
    for _ in range(oc["px"]):
        inner = light.morph(inner, 1, False)
    sil = mask & ~inner
    dmap = np.full((H, W), 1e9, np.float32)
    dmap[ys, xs] = d[i]
    nmap = np.zeros((H, W, 3), np.float32)
    nmap[ys, xs] = n
    pmap = np.full((H, W), -1, np.int32)
    pmap[ys, xs] = pt
    crease = np.zeros_like(mask)
    cosmax = math.cos(math.radians(oc["crease_deg"]))
    for dy, dx in ((0, 1), (1, 0)):
        a = (slice(0, H - dy), slice(0, W - dx))
        bsl = (slice(dy, H), slice(dx, W))
        both = mask[a] & mask[bsl]
        diff = both & (((pmap[a] != pmap[bsl]) & oc.get("parts", True)) | ((nmap[a] * nmap[bsl]).sum(-1) < cosmax)
                       | (np.abs(dmap[a] - dmap[bsl]) > oc["crease_depth_m"]))
        far = dmap[a] >= dmap[bsl]   # line goes on the farther px (keeps the nearer face whole)
        crease[a] |= diff & far
        crease[bsl] |= diff & ~far
    line_px = (sil | crease)[ys, xs]
    if ts.get("rim"):   # variants: sunlit edge highlight just inside the outline / creases
        rc = ts["rim"]
        near = light.morph(sil | crease, rc["px"], True)[ys, xs] & ~line_px
        rmat = np.isin(mt, [mesh.mats.index(m) for m in rc["mats"] if m in mesh.mats])
        rgb[near & rmat & np.isin(band, rc["bands"])] = hx(rc["hex"])
    rgb[line_px] = hx(oc["hex"])
    img = np.zeros((H, W, 4), np.uint8)
    img[ys, xs, :3] = rgb
    img[ys, xs, 3] = 255
    zmap = np.full((H, W), -1e9, np.float32)
    zmap[ys, xs] = z
    lights = []
    if mesh.lights:
        lx, ly, _ = cam.px(np.array(mesh.lights))
        lights = [[float(a), float(b)] for a, b in zip(lx, ly)]
    return {"img": img, "box": [x0, y0, x0 + W, y0 + H], "z": zmap, "depth": dmap, "lights": lights}


def fill_from_around(rgb: np.ndarray, hole: np.ndarray, iters: int = 400) -> np.ndarray:
    """Grow known colours into the hole (mean of known 8-neighbours, ring by ring)."""
    out = rgb.astype(np.float32)
    known = ~hole
    for _ in range(iters):
        if known.all():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros(known.shape, np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == dx == 0:
                    continue
                k = np.roll(known, (dy, dx), (0, 1))
                acc += np.roll(out, (dy, dx), (0, 1)) * k[..., None]
                cnt += k
        new = ~known & (cnt > 0)
        if not new.any():
            break
        out[new] = acc[new] / cnt[new, None]
        known |= new
    return np.clip(out, 0, 255).astype(np.uint8)


def fill_mirror(rgb: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """#30: each row's hole run: its left half = the px just left of it shifted right, its right half = the px just
    right shifted left (keeps the drawn texture crisp: trees, roads keep their direction; tall thin holes like a
    tower's ghost). Px with no known source: fill_from_around."""
    out = rgb.copy()
    H, W = hole.shape
    left = hole.copy()
    for y in range(H):
        row = hole[y]
        if not row.any():
            continue
        d = np.diff(np.r_[0, row.astype(np.int8), 0])
        for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            mid = (a + b) // 2
            for i in range(a, b):
                j = i - (mid - a) if i < mid else i + (b - mid)   # shifted copy (lines keep their direction)
                if not (0 <= j < W) or hole[y, j]:
                    j = i + (b - a) if i < mid else i - (b - a)   # the other side
                if 0 <= j < W and not hole[y, j]:
                    out[y, i] = rgb[y, j]
                    left[y, i] = False
    return fill_from_around(out, left) if left.any() else out


def place(sp: dict[str, Any], F: np.ndarray, A: dict[str, np.ndarray], cam: Cam, mos: np.ndarray, ts: dict[str, Any]) -> tuple[Image.Image, list[int], dict[str, int]]:
    """Sprite on the map: hide px where a nearer building of our render covers it; old tower px (render parts of
    this footprint) the sprite leaves bare are filled from the surroundings. Returns RGBA + box + stats."""
    Hm, Wm = A["g"].shape
    x0, y0, x1, y1 = sp["box"]
    g = ts["patch_grow_px"] + 2
    bx0, by0, bx1, by1 = max(0, x0 - g), max(0, y0 - g), min(Wm, x1 + g), min(Hm, y1 + g)
    if ts.get("ghost") is not None:   # put() window: the ghost + the mirror sources reach past the sprite box
        bx0, by0, bx1, by1 = 0, 0, Wm, Hm
    gg = A["g"][by0:by1, bx0:bx1]
    zz = A["z"][by0:by1, bx0:bx1]
    # own render parts: building ids whose px mostly sit over this footprint (wall/roof px back-projected at their z)
    ys, xs = np.nonzero(gg >= 0)
    wxy = cam.world(xs + bx0 + 0.5, ys + by0 + 0.5, zz[ys, xs])
    inside = shapely.contains_xy(Polygon(F).buffer(ts["own_buffer_m"]), wxy[:, 0], wxy[:, 1])
    ids = gg[ys, xs]
    tot = np.bincount(ids, minlength=int(gg.max()) + 1)
    ins = np.bincount(ids[inside], minlength=len(tot))
    own_ids = np.flatnonzero((ins > ts["own_min_px"]) & (ins >= ts["own_share"] * np.maximum(tot, 1)))
    own = np.isin(gg, own_ids) & ts.get("patch", True)   # patch false: the render has no old tower (nothing to refill)
    # sprite in this window
    S = np.zeros((by1 - by0, bx1 - bx0, 4), np.uint8)
    sz = np.full(S.shape[:2], -1e9, np.float32)
    ox, oy = x0 - bx0, y0 - by0
    sy0, sx0 = max(0, -oy), max(0, -ox)
    sy1, sx1 = min(sp["img"].shape[0], S.shape[0] - oy), min(sp["img"].shape[1], S.shape[1] - ox)
    S[oy + sy0:oy + sy1, ox + sx0:ox + sx1] = sp["img"][sy0:sy1, sx0:sx1]
    sz[oy + sy0:oy + sy1, ox + sx0:ox + sx1] = sp["z"][sy0:sy1, sx0:sx1]
    on = S[..., 3] > 0
    other = (gg >= 0) & ~own
    hidden = on & other & (zz > sz + ts["occlude_tol_m"])
    if ts.get("hm") is not None:   # #30: Google surface clearly above the sprite point = something in front (trees)
        gh = ts["hm"][by0:by1, bx0:bx1]
        hidden |= on & np.isfinite(gh) & (gh > sz + ts["google_tol_m"])
    # the AI drew the buildings in front a little bigger than our render: grow the cut by occlude_grow_px (never
    # into the old tower) and drop thin sprite slivers next to buildings (gaps between them in the render)
    hidden = light.morph(hidden, ts["occlude_grow_px"], True) & on
    vis = on & ~hidden
    near = light.morph(other, ts["sliver_px"] + 1, True) & ~own
    opened = light.morph(light.morph(vis, ts["sliver_px"], False), ts["sliver_px"], True)
    hidden |= vis & ~opened & near
    # keep only the sprite part connected to its top (drops stray bits peeking between the buildings in front)
    vis = on & ~hidden
    ys_, xs_ = np.nonzero(vis)
    main = np.zeros_like(vis)
    if len(ys_):
        main[ys_[0], xs_[0]] = True
        while True:
            grown = light.morph(main, 8, True) & vis
            if grown.sum() == main.sum():
                break
            main = grown
    hidden |= vis & ~main
    sil = on.copy()   # sprite silhouette before the cut: where it is hidden the AI's own px stay (buildings in front)
    S[hidden] = 0
    on &= ~hidden
    # patch: old tower px (grown a little: the AI drew soft edges) outside the sprite silhouette, not another building
    if ts.get("ghost") is not None:   # put(): the AI's drawn tower (no render part): refilled where the sprite is not
        own = own | ts["ghost"][by0:by1, bx0:bx1]
    old = light.morph(own, ts["patch_grow_px"], True)
    patch = old & ~sil & ~other
    src = mos[by0:by1, bx0:bx1]
    fill = fill_mirror(src, old) if ts.get("fill") == "mirror" else fill_from_around(src, old)
    out = np.zeros_like(S)
    out[patch, :3] = fill[patch]
    out[patch, 3] = 255
    out[on] = S[on]
    stats = {"own_px": int(own.sum()), "own_not_covered": int((own & ~on).sum()), "patch_px": int(patch.sum()),
             "hidden_px": int(hidden.sum()), "sprite_px": int(on.sum())}
    ys_, xs_ = np.nonzero(out[..., 3])   # ghost window: trim to the painted px
    if ts.get("ghost") is not None and len(ys_):
        out = out[ys_.min():ys_.max() + 1, xs_.min():xs_.max() + 1]
        bx0, by0, bx1, by1 = bx0 + int(xs_.min()), by0 + int(ys_.min()), bx0 + int(xs_.max()) + 1, by0 + int(ys_.max()) + 1
    return Image.fromarray(out, "RGBA"), [bx0, by0, bx1, by1], stats


def variant_ts(ts: dict[str, Any], vc: dict[str, Any]) -> dict[str, Any]:
    """tower_sprites with a variant's outline / materials merged over (per material, keys replaced) + its rim."""
    mats = {k: {**m, **vc.get("materials", {}).get(k, {})} for k, m in ts["materials"].items()}
    return {**ts, "outline": {**ts["outline"], **vc.get("outline", {})}, "materials": mats, "rim": vc.get("rim")}


# --- main -----------------------------------------------------------------------------------------------------------
def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="also write crops + standalone sprites to out/qa/tower_sprites/")
    args = ap.parse_args()
    if not args.district:
        print("16_towers needs --district")
        return 1
    cfg = load_config()
    ts = cfg["tower_sprites"]
    meta_f = path(cfg, "mosaic") / f"{args.district}_{ts['style']}.json"
    meta = json.loads(meta_f.read_text("utf-8"))
    origin, size, squares = meta["origin_px"], meta["size_px"], meta["squares"]
    out_dir = path(cfg, "tiles") / f"{args.district}_towers"
    out_json = out_dir / "towers.json"
    key = hashlib.sha1(json.dumps([ts, origin, size, squares, cfg["seed"], cfg["camera"], cfg["render"]["sun_azimuth_deg"],
                                   hashlib.sha1(Path(__file__).read_bytes()).hexdigest()], sort_keys=True).encode()).hexdigest()[:12]
    if out_json.exists() and not args.force and not args.qa and json.loads(out_json.read_text("utf-8")).get("key") == key \
            and out_json.stat().st_mtime > max(meta_f.stat().st_mtime, Path(__file__).stat().st_mtime):
        print(f"skip {out_json} (up to date)")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    cam = Cam(cfg, origin)
    back = cam.b
    lazy: dict[str, Any] = {}   # district render passes + mosaic: only loaded when a tower is placed on them (#30: towers
                                # with a district use a small window; south / east are ~30k px wide)

    def dA() -> dict[str, np.ndarray]:
        if "A" not in lazy:
            lazy["A"] = light.stitch(cfg, squares, origin, size, path(cfg, "mosaic") / f"{args.district}_light_aov.npz")
        return lazy["A"]

    def dmos() -> np.ndarray:
        if "mos" not in lazy:
            lazy["mos"] = np.asarray(Image.open(path(cfg, "mosaic") / f"{args.district}_{ts['style']}.tif").convert("RGB"))
        return lazy["mos"]
    qa = path(cfg, "qa") / "tower_sprites"
    if args.qa:
        qa.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {"v": 1, "key": key, "district": args.district, "style": ts["style"], "size": size,
                            "layers": [], "lights": [], "light": ts["lights"], "towers": []}
    built: dict[str, tuple[np.ndarray, Mesh]] = {}

    def put(name: str, sp: dict[str, Any], F: np.ndarray, tsx: dict[str, Any]) -> tuple[Image.Image, list[int], dict[str, int]]:
        """place() on the district mosaic, or on a window around the sprite (+ ghost) when it leaves the mosaic or has
        a ghost (render passes stitched for the window; picture = tc.picture districts' live-style mosaics, else this
        mosaic, black outside). tc.ghost: sections of what the AI drew (no LoD2 part = no 'own' px): those px outside
        the new sprite are refilled from around too (#30 Europaturm: the AI's wider shaft / rings); ghost.shift_px moves it
        (mosaic px) when the AI drew the tower off its real spot."""
        tc = ts["towers"][name]
        tsx = {**tsx, "patch": tc.get("patch", True), "fill": tc.get("fill")}
        x0, y0, x1, y1 = sp["box"]
        gh = raster(BUILDERS["tv_tower"](F, {"seg_m": tc.get("seg_m", 1.5), **tc["ghost"]}, ts["step_m"], back), cam, cfg, ts,
                    cfg["seed"]) if tc.get("ghost") else None
        if gh is not None and tc["ghost"].get("shift_px"):   # the AI drew it off the real spot (#30 Berger Warte)
            dx, dy = tc["ghost"]["shift_px"]
            gh = {**gh, "box": [gh["box"][0] + dx, gh["box"][1] + dy, gh["box"][2] + dx, gh["box"][3] + dy]}
        if gh is None and not tc.get("district") and x0 >= 0 and y0 >= 0 and x1 <= size[0] and y1 <= size[1]:
            return place(sp, F, dA(), cam, dmos(), tsx)
        g = tsx["patch_grow_px"] + 2
        ub = sp["box"] if gh is None else [min(x0, gh["box"][0]), min(y0, gh["box"][1]), max(x1, gh["box"][2]), max(y1, gh["box"][3])]
        gx = g + ((ub[2] - ub[0]) // 2 + 2 if tc.get("fill") == "mirror" else 0)   # mirror refill reads beside the ghost
        wb = [ub[0] - gx, ub[1] - g, ub[2] + gx, ub[3] + g]
        Aw = stitch_window(cfg, origin, wb, path(cfg, "mosaic") / f"{args.district}_{name}_aov.npz")
        H, W = wb[3] - wb[1], wb[2] - wb[0]
        mw = np.zeros((H, W, 3), np.uint8)
        pics = tc.get("picture") or ([d for d in cfg["city"]["districts"] if (path(cfg, "mosaic") / f"{d}_{cfg['city']['style']}.json").exists()]
                                     if tc.get("district") else [])   # default: the city's merge order (earlier wins)
        for dn in pics:   # first district with a non-black px wins
            mj = json.loads((path(cfg, "mosaic") / f"{dn}_{cfg['city']['style']}.json").read_text("utf-8"))
            vi = pyvips.Image.new_from_file(str(path(cfg, "mosaic") / f"{dn}_{cfg['city']['style']}.tif"))
            ox, oy = origin[0] + wb[0] - mj["origin_px"][0], origin[1] + wb[1] - mj["origin_px"][1]
            cx0, cy0, cx1, cy1 = max(0, ox), max(0, oy), min(vi.width, ox + W), min(vi.height, oy + H)
            if cx1 <= cx0 or cy1 <= cy0:
                continue
            cut = np.ndarray(buffer=vi.crop(cx0, cy0, cx1 - cx0, cy1 - cy0).extract_band(0, n=3).write_to_memory(),
                             dtype=np.uint8, shape=(cy1 - cy0, cx1 - cx0, 3))
            dst = mw[cy0 - oy:cy1 - oy, cx0 - ox:cx1 - ox]
            empty = dst.max(-1) == 0
            dst[empty] = cut[empty]
        if not pics:
            mos = dmos()
            cx0, cy0, cx1, cy1 = max(0, wb[0]), max(0, wb[1]), min(size[0], wb[2]), min(size[1], wb[3])
            if cx1 > cx0 and cy1 > cy0:
                mw[cy0 - wb[1]:cy1 - wb[1], cx0 - wb[0]:cx1 - wb[0]] = mos[cy0:cy1, cx0:cx1]
        if tc.get("google_occlude"):
            tsx = {**tsx, "hm": google_heights(cfg, origin, wb)}
        if gh is not None:
            gm = np.zeros((H, W), bool)
            a = gh["img"][..., 3] > 0
            gx, gy = gh["box"][0] - wb[0], gh["box"][1] - wb[1]
            gm[gy:gy + a.shape[0], gx:gx + a.shape[1]] = a
            tsx = {**tsx, "ghost": gm}
        spw = {**sp, "box": [x0 - wb[0], y0 - wb[1], x1 - wb[0], y1 - wb[1]]}
        im, b, st = place(spw, F, Aw, Cam(cfg, [origin[0] + wb[0], origin[1] + wb[1]]), mw, tsx)
        return im, [b[0] + wb[0], b[1] + wb[1], b[2] + wb[0], b[3] + wb[1]], st
    for name, tc in ts["towers"].items():
        # tc.at: world xy of an OSM node (towers without a building way, #30 Bockenheimer Warte) -> a small circle
        F = ccw(circle(np.array(tc["at"], float), tc.get("at_r_m", 4.0), 24)) if tc.get("at") else             osm_footprint(cfg, tc.get("osm_id", tc.get("osm")), ts["osm_files"])
        if tc.get("base"):   # second OSM way (low base building) for the builder
            tc = {**tc, "base_xy": osm_footprint(cfg, tc["base"]["osm_id"], ts["osm_files"])}
        mesh = BUILDERS[tc["kind"]](F, tc, ts["step_m"], back)
        built[name] = (F, mesh)
        sp = raster(mesh, cam, cfg, {**ts, "outline": {**ts["outline"], **tc.get("outline", {})}}, cfg["seed"])
        x0, y0, x1, y1 = sp["box"]
        # tc.district: only that district draws it (#30: sprite reaches past its mosaic edge, place() uses a window)
        # towers without one: on any district whose mosaic their box touches, but only in the districts that had them
        # before #30 (tower_sprites.box_districts); the newer districts draw only their own towers (no centre duplicates)
        on_map = tc["district"] == args.district if tc.get("district") else             args.district in ts["box_districts"] and x1 > 0 and y1 > 0 and x0 < size[0] and y0 < size[1]
        print(f"  {name}: {len(mesh.arrays()[0]) / 1e6:.1f} M points, sprite {x1 - x0}x{y1 - y0} px at {x0},{y0}"
              + ("" if on_map else " (outside the district: preview only)"))
        if args.qa:
            Image.fromarray(sp["img"], "RGBA").save(qa / f"{name}_sprite.png")
        data["towers"].append({"name": tc.get("osm", tc.get("label")), "key": name, "on_map": on_map, "box": sp["box"]})
        if not on_map:
            continue
        im, box, st = put(name, sp, F, ts)
        print(f"    {st}")
        im.save(out_dir / f"{name}.png", optimize=True)
        data["layers"].append({"file": f"{name}.png", "box": box, **({"always": True} if tc.get("always") else {})})
        data["lights"] += [[round(a, 1), round(b, 1)] for a, b in sp["lights"]]
        if args.qa:
            m = ts["qa_margin_px"]
            cb = [max(0, box[0] - m), max(0, box[1] - m), min(size[0], box[2] + m), min(size[1], box[3] + m)]
            base = Image.fromarray(dmos()[cb[1]:cb[3], cb[0]:cb[2]]).convert("RGBA")
            base.convert("RGB").save(qa / f"{name}_old.png")
            lay = Image.new("RGBA", base.size)
            lay.paste(im, (box[0] - cb[0], box[1] - cb[1]))
            Image.alpha_composite(base, lay).convert("RGB").save(qa / f"{name}_new.png")
    for vname, vc in ts.get("variants", {}).items():   # same model, other look: <key>_<variant>.png (no own lights)
        tsv = variant_ts(ts, vc)
        for name in vc["towers"]:
            F, mesh = built[name]
            sp = raster(mesh, cam, cfg, tsv, cfg["seed"])
            if not next(t["on_map"] for t in data["towers"] if t["key"] == name):
                continue
            im, box, st = put(name, sp, F, tsv)
            print(f"  {name}_{vname}: {st}")
            im.save(out_dir / f"{name}_{vname}.png", optimize=True)
            data["layers"].append({"file": f"{name}_{vname}.png", "box": box, "variant": vname})
            if args.qa:
                Image.fromarray(sp["img"], "RGBA").save(qa / f"{name}_{vname}_sprite.png")
                m = ts["qa_margin_px"]
                cb = [max(0, box[0] - m), max(0, box[1] - m), min(size[0], box[2] + m), min(size[1], box[3] + m)]
                base = Image.fromarray(dmos()[cb[1]:cb[3], cb[0]:cb[2]]).convert("RGBA")
                lay = Image.new("RGBA", base.size)
                lay.paste(im, (box[0] - cb[0], box[1] - cb[1]))
                Image.alpha_composite(base, lay).convert("RGB").save(qa / f"{name}_{vname}_new.png")
    out_json.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), "utf-8")
    tot = sum(p.stat().st_size for p in out_dir.iterdir())
    print(f"  wrote {out_dir} ({tot / 1024:.0f} KB), {len(data['layers'])} towers on the map")
    return 0


if __name__ == "__main__":
    sys.exit(main())
