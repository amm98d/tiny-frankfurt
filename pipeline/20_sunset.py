"""#19 sunset button (owner 2026-11-16, DECISIONS T41): the #26 living-sunset look baked into its own tile pyramid.

Reads the live mosaic out/mosaic/<d>_<style>.tif + the 15_light layers (out/tiles/<d>_light/: tower overlay, ss_cool,
ss_shadow_*, sun2 warm + river sheen) and composites them exactly as the viewer drew ?sunset=1 (web/light.js +
web/sunset.js: GL blends normal / multiply / screen, soft-light = half-strength normal, dusk = multiply fill) at ONE
moment of the sunset timeline (config sunset_button.at_min, minutes vs sunset; timeline = light.sunset).
Writes out/tiles/<d>_sunset/<d>_sunset.dzi + _files/ (same DZI grid + WebP settings as 06_tile). The viewer draws it
as a map look (web/sunset.js): a second tile per map tile, only while the button is on (no extra GPU memory when off,
memory per view like the map tiles, DECISIONS T38). Tower sprites + their sun2 light stay live layers.
Idempotent: skips when the output is newer than all inputs + config values (--force redoes it).

City (#19 on the whole city map, owner 2026-11-18): --mosaic writes out/sunset/<d>_sunset.tif + .json (crop + cover of the
colour mosaic) instead; 20_city.py --look sunset merges them into out/tiles/city_sunset (same grid + covers as the live
city pyramid). A district with 15_light sunset layers uses them (= the centre look, tower overlay baked in); any other
district gets the same layers computed here, window by window (sunset_button.window_px: 16 GB RAM, a big district never
whole in memory): 15_light's math on render passes + the river mask of 09_life (its life.json, else the same steps on
an on-disk height map). --calc forces that path (QA: writes <d>_sunsetcalc to compare with the layer path).
Usage: python pipeline/20_sunset.py --district centre [--force]               one district's own pyramid (single-district site)
       python pipeline/20_sunset.py --district all --mosaic [--force]          every city district with a colour mosaic
       then python pipeline/20_city.py --look sunset --district all
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw
from shapely import affinity
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from common import base_args, load_config, m_per_px, path, render_frame, square_bbox, union_bbox, view_axes
from shader_style import GROUND, ROOF, ROOFOBJ, STREET, TREE, WALL

Image.MAX_IMAGE_PIXELS = None
QA: dict[str, Any] = {"keep_tmp": False, "near": None, "tmp": None}   # QA run options (main)


def timeline_at(TL: list[dict[str, float]], m: float) -> dict[str, float]:
    """= web/sunset.js at(m): linear between the keys, clamped at both ends."""
    keys = ("warm", "sun", "shade", "dusk")
    if m <= TL[0]["t"]:
        return {k: TL[0][k] for k in keys}
    for a, b in zip(TL, TL[1:]):
        if m <= b["t"]:
            f = (m - a["t"]) / (b["t"] - a["t"])
            return {k: a[k] + (b[k] - a[k]) * f for k in keys}
    return {k: TL[-1][k] for k in keys}


def layer_alphas(S: dict[str, Any], st: dict[str, float]) -> dict[str, float]:
    """= web/sunset.js setAlphas: shadow states cross-faded by st['sun'], cool = shade, warm + water = warm."""
    n = len(S["shadows"]) - 1
    s = max(0.0, min(float(n), st["sun"]))
    i = min(n - 1, int(s))
    f = s - i
    a = {k: st["shade"] * ((1 - f) if j == i else f if j == i + 1 else 0.0) for j, k in enumerate(S["shadows"])}
    a[S["cool"]] = st["shade"]
    a[S["warm"]] = st["warm"]
    a[S["water"]] = st["warm"]
    return a


def strip_of(im: pyvips.Image, L: dict[str, Any], y0: int, y1: int, W: int, x0: int = 0) -> tuple[np.ndarray, np.ndarray] | None:
    """Layer px over map rows y0..y1, columns x0..x0+W: straight rgb (float 0..1) + alpha, nearest (as the viewer's
    mip-0 cells). None = the layer has nothing there."""
    bx0, by0, bx1, by1 = L["box"]
    s = int(L.get("scale", 1))
    a, b = max(y0, by0), min(y1, by1)
    if a >= b or bx0 >= x0 + W or bx0 + im.width * s <= x0:
        return None
    iy0, iy1 = (a - by0) // s, min(im.height, -(-(b - by0) // s))
    if iy1 <= iy0:
        return None
    px = np.asarray(im.crop(0, iy0, im.width, iy1 - iy0).numpy(), np.float32) / 255
    if s > 1:
        px = px.repeat(s, 0).repeat(s, 1)
    off = a - (by0 + iy0 * s)
    px = px[off:off + (b - a)]
    out = np.zeros((y1 - y0, W, 4), np.float32)
    c0, c1 = max(x0, bx0), min(x0 + W, bx0 + px.shape[1])
    if c0 < c1:
        out[a - y0:a - y0 + px.shape[0], c0 - x0:c1 - x0] = px[:, c0 - bx0:c1 - bx0]
    return out[..., :3], out[..., 3:4]


def blend_into(dst: np.ndarray, c: np.ndarray, a: np.ndarray, blend: str) -> np.ndarray:
    """One layer over dst (straight rgb 0..1) with the viewer's GL blend; soft-light = half-strength normal."""
    if blend == "multiply":
        dst *= 1 - a + a * c
        return dst
    if blend == "screen":
        sp = c * a
        return sp + dst * (1 - sp)
    return c * a + dst * (1 - a)


def finish(dst: np.ndarray, m: np.ndarray, nb: int, dc: np.ndarray, da: float) -> np.ndarray:
    """Dusk grade (multiply fill) + uint8; alpha of the colour mosaic kept."""
    if da > 0:
        dst *= 1 - da + da * dc
    o = np.clip(np.round(dst * 255), 0, 255).astype(np.uint8)
    res = np.zeros((*dst.shape[:2], nb), np.uint8)
    res[..., :3] = o if nb >= 3 else o[..., :1]
    if nb == 4:
        res[..., 3] = np.round(m[..., 3] * 255).astype(np.uint8)
    return res


def base_px(mos: pyvips.Image, x0: int, y0: int, x1: int, y1: int) -> tuple[np.ndarray, np.ndarray]:
    """Colour mosaic px (float 0..1, all bands) + its rgb copy (the blend target)."""
    m = np.asarray(mos.crop(x0, y0, x1 - x0, y1 - y0).numpy(), np.float32) / 255
    if m.ndim == 2:
        m = m[..., None]
    return m, (m[..., :3].copy() if m.shape[2] >= 3 else np.repeat(m[..., :1], 3, -1))


# --- the 15_light sunset layers, window by window ------------------------------------------------------------------
class Water:
    """09_life's river px seen from above (water polygons minus the occlusion mask and bridge decks), for any window.
    From <d>_life/life.json when it exists; else the same steps (river + decks from OSM, mask from the height map),
    the height map on disk (memmap) so a big district never sits in RAM."""

    def __init__(self, cfg: dict[str, Any], d: str, meta: dict[str, Any], tmp: Path, near: Any) -> None:
        self.cfg, self.W, self.H = cfg, *meta["size_px"]
        self.chunk_cache: dict[tuple[str, int, int], np.ndarray] = {}
        self.rings: list[np.ndarray] = []
        lj = path(cfg, "tiles") / f"{d}_life" / "life.json"
        data = json.loads(lj.read_text("utf-8")) if lj.exists() else None
        self.srcs: list[Path] = []
        if data and data.get("size") == meta["size_px"]:
            self.life_dir, self.srcs = lj.parent, [lj]
            self.rings = [np.array(r, float).reshape(-1, 2) for r in data["water"]]
            self.chunks = {pre: (data[key]["chunk"], {tuple(c) for c in data[key]["chunks"]}) for key, pre in (("mask", "mask"), ("decks", "deck"))}
            print(f"  water: {lj} ({len(self.rings)} rings)")
            return
        self.life_dir = None
        life = importlib.import_module("09_life")
        squares, origin = meta["squares"], meta["origin_px"]
        raw, bb = path(cfg, "raw") / "osm", union_bbox([square_bbox(cfg, s) for s in squares])
        try:
            srcs = [life.find_osm(raw, bb)]
        except FileNotFoundError:   # scattered gap districts (gapw / gape): no one fetch covers them -> every file that touches
            idx = json.loads((raw / "index.json").read_text("utf-8"))
            srcs = [raw / n for n, b in idx.items() if n.startswith("osm_") and (raw / n).exists()
                    and b[0] < bb[2] and bb[0] < b[2] and b[1] < bb[3] and bb[1] < b[3]]
            if not srcs:
                raise
        self.srcs = srcs
        osm = life.load_osm(srcs[0], cfg["crs"])
        if len(srcs) > 1:
            seen = {w.id for w in osm.ways}
            ways, areas = list(osm.ways), list(osm.areas)
            for s in srcs[1:]:
                o = life.load_osm(s, cfg["crs"])
                ways += [w for w in o.ways if w.id not in seen]
                seen |= {w.id for w in o.ways}
                areas += o.areas
            osm = type(osm)(ways, areas, {})
            print(f"  OSM: {len(srcs)} files merged")
        pr = life.Proj(cfg, origin)
        rc = cfg["life"]["river"]
        corners = pr.world(np.array([[0, 0], [self.W, 0], [self.W, self.H], [0, self.H]], float))
        ext = Polygon(corners).buffer(30)
        cl = [w for w in osm.ways if w.tags.get("waterway") == "river" and w.tags.get("name") in rc["names"]]
        parts = [Polygon(w.xy).buffer(0) for w in osm.ways if w.closed and w.tags.get("natural") == "water" and w.tags.get("water") == "river"]
        parts += [g for tags, g in osm.areas if tags.get("natural") == "water" and tags.get("water") == "river"]
        big = ext.buffer(200)
        if not cl or not any(p.intersects(big) for p in parts):   # = 09_life.river() finds nothing here
            print("  water: no river in this district")
            return
        hm = self.height_map(meta, tmp, near, life)
        b = life.Builder(cfg, pr, hm, meta["size_px"])
        b.ext = ext
        b.decks = life.find_decks(b, osm, ext)
        rv = life.river(b, osm, ext)
        self.rings = [np.array(r, float).reshape(-1, 2) for r in rv.get("water", [])]
        self.hm, self.zmin, self.open_px = hm, cfg["life"]["mask"]["z_min_m"], cfg["life"]["mask"]["open_px"]
        self.thr = [(np.array(r, float).reshape(-1, 2), z + self.zmin)
                    for poly, z in sorted(b.decks, key=lambda d: d[1]) for r in b.to_img_poly(poly, z)]
        self.deck_polys = []   # = 09_life.deck_mask
        for poly, z in b.decks:
            rings = [pr.img(np.array(r.coords)[:, :2], z) for r in (poly.exterior, *poly.interiors)]
            for q in life.polys_of(Polygon(rings[0], rings[1:]).buffer(0).intersection(b.clip)):
                self.deck_polys.append((np.array(q.exterior.coords), [np.array(r.coords) for r in q.interiors]))
        print(f"  water: {len(self.rings)} rings, {len(b.decks)} bridge decks (computed, river z {rv.get('z', 0):+.2f} m)")

    def height_map(self, meta: dict[str, Any], tmp: Path, near: Any, life: Any) -> np.ndarray:
        """09_life.height_map of the whole district, made window by window into a float32 memmap on disk."""
        W, H, ox, oy = self.W, self.H, *meta["origin_px"]
        f = tmp / "hm.f32"
        done = tmp / "hm.done"
        if done.exists():
            return np.memmap(f, np.float32, "r", shape=(H, W))
        mm = np.memmap(f, np.float32, "w+", shape=(H, W))
        step = int(self.cfg["sunset_button"]["window_px"])
        for y0 in range(0, H, step):
            for x0 in range(0, W, step):
                x1, y1 = min(W, x0 + step), min(H, y0 + step)
                hm, _ = life.height_map(self.cfg, near(x0, y0, x1, y1), [ox + x0, oy + y0], [x1 - x0, y1 - y0])
                mm[y0:y1, x0:x1] = hm
        mm.flush()
        del mm
        done.write_text("ok")
        return np.memmap(f, np.float32, "r", shape=(H, W))

    def chunk(self, pre: str, cx: int, cy: int) -> np.ndarray:
        k = (pre, cx, cy)
        if k not in self.chunk_cache:
            if len(self.chunk_cache) > 64:
                self.chunk_cache.clear()
            self.chunk_cache[k] = np.asarray(Image.open(self.life_dir / f"{pre}_{cx}_{cy}.png").convert("RGBA"))[:, :, 3] > 0
        return self.chunk_cache[k]

    def mask(self, x0: int, y0: int, x1: int, y1: int) -> np.ndarray:
        w, h = x1 - x0, y1 - y0
        if not self.rings:
            return np.zeros((h, w), bool)
        im = Image.new("1", (w, h), 0)
        dr = ImageDraw.Draw(im)
        for a in self.rings:
            if a[:, 0].max() < x0 - 1 or a[:, 0].min() > x1 + 1 or a[:, 1].max() < y0 - 1 or a[:, 1].min() > y1 + 1:
                continue
            dr.polygon([(x - 0.5 - x0, y - 0.5 - y0) for x, y in a], fill=1)
        m = np.asarray(im, bool).copy()
        if not m.any():
            return m
        if self.life_dir:   # life.json: mask + deck chunks
            for pre, (cp, have) in self.chunks.items():
                for cy in range(y0 // cp, (y1 - 1) // cp + 1):
                    for cx in range(x0 // cp, (x1 - 1) // cp + 1):
                        if (cx, cy) not in have:
                            continue
                        ch = self.chunk(pre, cx, cy)
                        X0, Y0 = cx * cp, cy * cp
                        a0, b0 = max(x0, X0), max(y0, Y0)
                        a1, b1 = min(x1, X0 + ch.shape[1]), min(y1, Y0 + ch.shape[0])
                        if a0 < a1 and b0 < b1:
                            m[b0 - y0:b1 - y0, a0 - x0:a1 - x0] &= ~ch[b0 - Y0:b1 - Y0, a0 - X0:a1 - X0]
            return m
        # computed: 09_life.write_mask (deck-raised threshold, opened) + deck_mask, on the window + a small margin
        p = 2 * self.open_px + 2
        ex0, ey0, ex1, ey1 = max(0, x0 - p), max(0, y0 - p), min(self.W, x1 + p), min(self.H, y1 + p)
        thr = Image.new("F", (ex1 - ex0, ey1 - ey0), self.zmin)
        dt = ImageDraw.Draw(thr)
        for a, z in self.thr:
            dt.polygon([(x - 0.5 - ex0, y - 0.5 - ey0) for x, y in a], fill=z)
        occ = np.asarray(self.hm[ey0:ey1, ex0:ex1]) > np.asarray(thr)
        if self.open_px:
            light = importlib.import_module("15_light")
            occ = light.morph(light.morph(occ, self.open_px, False), self.open_px, True)
        occ = occ[y0 - ey0:y1 - ey0, x0 - ex0:x1 - ex0]
        dk = Image.new("1", (w, h), 0)
        dd = ImageDraw.Draw(dk)
        for ext, holes in self.deck_polys:
            dd.polygon([(x - 0.5 - x0, y - 0.5 - y0) for x, y in ext], fill=1)
            for r in holes:
                dd.polygon([(x - 0.5 - x0, y - 0.5 - y0) for x, y in r], fill=0)
        return m & ~occ & ~np.asarray(dk, bool)


class Calc:
    """15_light's sunset layers (ss_cool, ss_shadow_<state>, sun_warm_<base>, water_<base>) for any window of a
    district, the same math as 15_light.sunset_layers / sun2_layers on the whole mosaic: per-building ground height and
    the roof samples that cast the long shadows are collected over the whole district first (prepare), so a window's
    shadows include the ones cast into it from outside. Window = core + margin_px (blurs, morphs, river measure)."""

    def __init__(self, cfg: dict[str, Any], d: str, meta: dict[str, Any], tmp: Path, ref: dict[str, float] | None = None,
                 land: bool = False) -> None:
        self.ref = ref   # #32 city band (city_ref), None = the district's own river (old per-district band)
        self.light = importlib.import_module("15_light")
        self.cfg, self.d, self.tmp = cfg, d, tmp
        lc = cfg["light"]
        self.lc, self.S = lc, lc["sunset"]
        self.su = lc["golden"][self.S["base"]]["sun2"]
        self.ox, self.oy = meta["origin_px"]
        self.W, self.H = meta["size_px"]
        self.squares = meta["squares"]
        self.win = {s: render_frame(cfg, s)["px_window"] for s in self.squares}
        TS = cfg["sunset_button"]
        self.step, self.M = int(TS["window_px"]), int(TS["margin_px"])
        sc, k, ws = self.su["shadow_scale"], self.S["shadow_store_scale"], lc["water_scale"]
        if self.step % (2 * sc * k * ws) or self.M % (2 * sc * k * ws):
            raise SystemExit("sunset_button.window_px / margin_px must be multiples of 2 x shadow_scale x shadow_store_scale x water_scale")
        dark = path(cfg, "mosaic") / f"{d}_{lc['style']}.tif"   # 15_light: dark glass test on light.style's px
        if not dark.exists() or json.loads(dark.with_suffix(".json").read_text("utf-8")).get("size_px") != meta["size_px"]:
            dark = path(cfg, "mosaic") / f"{d}_{TS.get('style') or cfg['deploy']['styles'][0]}.tif"
        self.dark = pyvips.Image.new_from_file(str(dark), access="random")
        self.srcs = [dark, *(p for s in self.squares for p in [path(cfg, "render") / f"{s}.exr"] if p.exists())]
        self.water = Water(cfg, d, meta, tmp, self.near)
        self.srcs += self.water.srcs
        self.land = Land(cfg, d, meta, self) if land else None   # #32 sunset on open land (not the anchor)
        self.sw: dict[str, float] = {}   # shadow state weights (cross-fade), set by the caller

    def near(self, x0: int, y0: int, x1: int, y1: int) -> list[str]:
        """Squares whose render window meets this box (district px), in district order."""
        out = []
        for s in self.squares:
            a, b, w, h = self.win[s]
            a, b = a - self.ox, b - self.oy
            if a < x1 and x0 < a + w and b < y1 and y0 < b + h:
                out.append(s)
        return out

    def windows(self) -> list[tuple[int, int, int, int]]:
        return [(x0, y0, min(self.W, x0 + self.step), min(self.H, y0 + self.step))
                for y0 in range(0, self.H, self.step) for x0 in range(0, self.W, self.step)]

    def ext(self, x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
        M = self.M
        return max(0, x0 - M), max(0, y0 - M), min(self.W, x1 + M), min(self.H, y1 + M)

    def stitch(self, e: tuple[int, int, int, int]) -> dict[str, np.ndarray]:
        ex0, ey0, ex1, ey1 = e
        return self.light.stitch(self.cfg, self.near(*e), [self.ox + ex0, self.oy + ey0], [ex1 - ex0, ey1 - ey0],
                                 self.tmp / f"A_{ex0}_{ey0}_{ex1}_{ey1}.npz", land=self.land is not None)

    def sun_dir(self) -> tuple[float, float]:
        """Sun direction on screen (= 15_light.sun2_layers sx, sy)."""
        su = self.su
        az, el = math.radians(su["azimuth_deg"]), math.radians(su["elevation_deg"])
        sd = np.array([math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el)], np.float32)
        right, up, _ = (np.array(x) for x in view_axes(self.cfg))
        return float(sd @ right), -float(sd @ up)

    def prepare(self) -> None:
        """Whole district, window by window: lowest px z per building (ground under the roofs), roof samples on the
        shadow_scale grid, the river's extent along the sun's screen direction (sheen measure)."""
        sc, su = self.su["shadow_scale"], self.su
        ids: dict[str, int] = {}
        zlo = np.zeros(0, np.float32)
        Y, X, Z, G = [], [], [], []
        sx, sy = self.sun_dir()
        nr = math.hypot(sx, sy)
        ws = self.lc["water_scale"]
        umin, umax = math.inf, -math.inf
        t0 = time.time()
        wins = self.windows()
        for i, (x0, y0, x1, y1) in enumerate(wins):
            e = self.ext(x0, y0, x1, y1)
            A = self.stitch(e)
            g = A["g"]
            bld = g >= 0
            if bld.any():
                zl = np.full(len(A["gids"]), np.inf, np.float32)
                np.minimum.at(zl, g[bld], A["z"][bld])
                have = np.flatnonzero(np.isfinite(zl))
                gi = np.array([ids.setdefault(str(A["gids"][j]), len(ids)) for j in have], np.int64)
                if len(ids) > len(zlo):
                    zlo = np.concatenate([zlo, np.full(len(ids) - len(zlo), 1e9, np.float32)])
                np.minimum.at(zlo, gi, zl[have])
                remap = np.full(len(A["gids"]), -1, np.int64)
                remap[have] = gi
                cy0, cx0 = y0 - e[1], x0 - e[0]
                core = (slice(cy0, cy0 + y1 - y0), slice(cx0, cx0 + x1 - x0))
                ys, xs = np.nonzero(A["mat"][core] == ROOF)
                ys, xs = ys + y0, xs + x0
                k = (ys % sc == 0) & (xs % sc == 0)
                ys, xs = ys[k], xs[k]
                Y.append(ys.astype(np.int32)); X.append(xs.astype(np.int32))
                Z.append(A["z"][ys - e[1], xs - e[0]]); G.append(remap[g[ys - e[1], xs - e[0]]])
            if self.land:
                self.land.collect(A, e, (x0, y0, x1, y1))
            del A, g, bld
            wm = self.water.mask(x0, y0, x1, y1)
            if wm.any():   # = sun2_layers: on = small(wm) > 0, u over the whole district (water_scale grid)
                h, w = wm.shape
                h2, w2 = (h - h % ws), (w - w % ws)
                on = wm[:h2, :w2].reshape(h2 // ws, ws, w2 // ws, ws).any(axis=(1, 3))
                yy, xx = np.nonzero(on)
                u = ((xx + x0 // ws).astype(np.float32) * sx + (yy + y0 // ws).astype(np.float32) * sy) / nr
                if len(u):
                    umin, umax = min(umin, float(u.min())), max(umax, float(u.max()))
            print(f"  prepare {i + 1}/{len(wins)} ({time.time() - t0:.0f} s)", end="\r", flush=True)
        print()
        ys, xs = np.concatenate(Y) if Y else np.zeros(0, np.int32), np.concatenate(X) if X else np.zeros(0, np.int32)
        z, g = (np.concatenate(Z) if Z else np.zeros(0, np.float32)), (np.concatenate(G) if G else np.zeros(0, np.int64))
        h = np.minimum(z - zlo[g], su["shadow_max_m"]).astype(np.float32)
        k = h > su["shadow_min_m"]
        o = np.argsort(ys[k], kind="stable")
        self.sy, self.sx, self.sh = ys[k][o], xs[k][o], h[k][o]
        self.urange = (umin, umax) if umax >= umin else None
        print(f"  {len(ids)} buildings, {len(self.sh)} shadow casters, river {'yes' if self.urange else 'no'}")
        if self.land:
            self.land.finish_prepare()

    def shadow(self, s: dict[str, Any], az_deg: float, el_deg: float, hb: tuple[int, int, int, int],
               casters: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None) -> tuple[np.ndarray, np.ndarray]:
        """15_light.shadow_soft (closed mask, t) on the shadow_scale grid box hb = (x0, y0, x1, y1), from every roof
        sample whose shadow reaches it (casters = other samples (y, x, height m) sorted by y: #32 trees)."""
        right, up, _ = (np.array(a) for a in view_axes(self.cfg))
        m = m_per_px(self.cfg)
        sc = s["shadow_scale"]
        a = math.radians(az_deg)
        d = -np.array([math.sin(a), math.cos(a), 0.0]) / math.tan(math.radians(el_deg))
        w = np.array([d @ right / m, -(d @ up) / m])
        down = up[2] / m
        hx0, hy0, hx1, hy1 = hb
        # roof samples that can reach the box: start (ground) = roof + h * down, end = start + h * w (h <= shadow_max_m)
        L = s["shadow_max_m"]
        ylo = hy0 * sc - max(0.0, L * w[1]) - L * max(0.0, down) - 2 * sc
        yhi = hy1 * sc - min(0.0, L * w[1]) - L * min(0.0, down) + 2 * sc
        cy, cx, ch = casters if casters is not None else (self.sy, self.sx, self.sh)
        i0, i1 = np.searchsorted(cy, ylo, "left"), np.searchsorted(cy, yhi, "right")
        ys, xs, h = cy[i0:i1].astype(np.int64), cx[i0:i1], ch[i0:i1]
        gy, gx = ys + h * down, xs.astype(np.float32)
        ex, ey = (gx + h * w[0]) / sc, (gy + h * w[1]) / sc
        k = ((np.maximum(gx / sc, ex) >= hx0 - 1) & (np.minimum(gx / sc, ex) <= hx1 + 1)
             & (np.maximum(gy / sc, ey) >= hy0 - 1) & (np.minimum(gy / sc, ey) <= hy1 + 1))
        gy, gx, h = gy[k], gx[k], h[k]
        bw, bh = hx1 - hx0, hy1 - hy0
        tm = np.full(bh * bw, 2.0, np.float32)
        n = np.ceil(h * np.hypot(*w) / sc).astype(np.int32) + 1
        for c0 in range(0, len(h), 200_000):
            sl = slice(c0, c0 + 200_000)
            rep = np.repeat(np.arange(len(h[sl])), n[sl])
            t = (np.arange(len(rep)) - np.repeat(np.cumsum(n[sl]) - n[sl], n[sl])) / np.maximum(np.repeat(n[sl] - 1, n[sl]), 1)
            hh = h[sl][rep] * t
            px = ((gx[sl][rep] + hh * w[0]) / sc).astype(np.int32)
            py = ((gy[sl][rep] + hh * w[1]) / sc).astype(np.int32)
            ok = (px >= hx0) & (px < hx1) & (py >= hy0) & (py < hy1)
            np.minimum.at(tm, (py[ok] - hy0) * bw + (px[ok] - hx0), np.clip(hh[ok] / s["shadow_fade_m"], 0, 1).astype(np.float32))
        tm = tm.reshape(bh, bw)
        mk = tm <= 1
        morph = self.light.morph
        closed = morph(morph(mk, 1, True), 1, False)
        p = np.pad(np.where(mk, tm, 2.0), 1, constant_values=2.0)
        nb = np.minimum.reduce([p[1 + dy:bh + 1 + dy, 1 + dx:bw + 1 + dx] for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
        return closed, np.where(mk, tm, np.minimum(nb, 1))

    def layers(self, x0: int, y0: int, x1: int, y1: int) -> dict[str, tuple[np.ndarray, int, tuple[int, int]]]:
        """Layer name -> (RGBA uint8 at 1/scale, scale, its top-left in district px) over the window (+ margin)."""
        lt, su, S, lc = self.light, self.su, self.S, self.lc
        e = self.ext(x0, y0, x1, y1)
        ex0, ey0, ex1, ey1 = e
        A = self.stitch(e)
        mos = np.asarray(self.dark.crop(ex0, ey0, ex1 - ex0, ey1 - ey0).numpy())
        mos = mos[..., :3] if mos.ndim == 3 and mos.shape[2] >= 3 else np.repeat(mos.reshape(*mos.shape[:2], -1)[..., :1], 3, -1)
        wm = self.water.mask(*e)
        g = A["g"]
        bld = g >= 0
        warm, cool, _, _ = lt.surface_light(A, mos, su)
        del mos
        out = {"ss_cool": (lt.flat_layer(cool, su["cool_hex"], su["levels"]), 1, (ex0, ey0)),
               f"sun_warm_{S['base']}": (lt.flat_layer(warm, su["warm_hex"], su["levels"]), 1, (ex0, ey0))}
        LA = {k: A[k] for k in ("lm", "lx", "ly", "lz", "ls")} if self.land else None
        del warm, cool, A
        sc = su["shadow_scale"]
        hs, hw = -(-self.H // sc), -(-self.W // sc)
        hb = (max(0, ex0 // sc - 4), max(0, ey0 // sc - 4), min(hw, -(-ex1 // sc) + 4), min(hs, -(-ey1 // sc) + 4))

        def full(x: np.ndarray) -> np.ndarray:
            oy, ox = ey0 - hb[1] * sc, ex0 - hb[0] * sc
            return np.repeat(np.repeat(x, sc, 0), sc, 1)[oy:oy + ey1 - ey0, ox:ox + ex1 - ex0]
        r = self.cfg["render"]
        old = full(self.shadow(su, r["sun_azimuth_deg"], r["sun_elevation_deg"], hb)[0])
        ground = ~lt.morph(bld, su["ground_gap_px"], True)
        gnd = ground & ~wm
        del ground
        k = S["shadow_store_scale"]
        new2 = None
        bsh = np.zeros(g.shape, np.float32)   # #32 land: building ground shadow, weighted like the viewer's cross-fade
        for name, st in S["states"].items():
            s2 = {**su, **st}
            closed, tm = self.shadow(s2, s2["azimuth_deg"], s2["elevation_deg"], hb)
            new, t = full(closed), full(tm)
            if (s2["azimuth_deg"], s2["elevation_deg"]) == (su["azimuth_deg"], su["elevation_deg"]):
                new2 = new
            sh = np.where(old, su["shadow_old_a"], 0.0) + np.where(new & ~old, su["shadow_new_a"] * (1 - su["shadow_fade"] * t), 0.0)
            sh = lt.box_blur(sh, su["shadow_blur_px"])
            if self.land and self.sw.get(name, 0) > 0:
                bsh += self.sw[name] * sh
            a = np.zeros(g.shape, np.float32)
            a[gnd] = sh[gnd]
            a[wm] = su["water"]["shadow_a"] * (lt.box_blur((new | old).astype(np.float32), su["shadow_blur_px"]) * wm)[wm]
            H, W = a.shape
            a = np.pad(a, ((0, -H % k), (0, -W % k))).reshape((H + -H % k) // k, k, (W + -W % k) // k, k).mean(axis=(1, 3))
            out[f"ss_shadow_{name}"] = (lt.flat_layer(a, su["cool_hex"], su["levels"]), k, (ex0, ey0))
        if new2 is None:
            new2 = full(self.shadow(su, su["azimuth_deg"], su["elevation_deg"], hb)[0])
        out[f"water_{S['base']}"] = (self.water_layer(wm, new2 | old, ex0, ey0), lc["water_scale"], (ex0, ey0))
        if self.land:
            out["_land"] = self.land.maps(LA, wm, bsh, e, (x0, y0, x1, y1))
        return out

    def water_layer(self, wm: np.ndarray, shadowed: np.ndarray, ex0: int, ey0: int) -> np.ndarray:
        """15_light.sun2_layers' river sheen (1/water_scale px), u measured over the whole district's river."""
        lt, su = self.light, self.su
        wa, sc = su["water"], self.lc["water_scale"]
        H, W = wm.shape
        if not wm.any():
            return np.zeros((H // sc, W // sc, 4), np.uint8)
        wsh = lt.box_blur(shadowed.astype(np.float32), su["shadow_blur_px"]) * wm

        def small(x: np.ndarray) -> np.ndarray:
            return x[:H - H % sc, :W - W % sc].reshape(H // sc, sc, W // sc, sc).mean(axis=(1, 3))
        wsm, shs = small(wm.astype(np.float32)), small(wsh)
        sx, sy = self.sun_dir()
        nr = math.hypot(sx, sy)
        yy, xx = np.mgrid[0:wsm.shape[0], 0:wsm.shape[1]].astype(np.float32)
        yy += ey0 // sc
        xx += ex0 // sc
        u = (xx * sx + yy * sy) / nr
        if self.ref:   # #32: one band for the whole city, measured on the centre's river (global px)
            u = u + (self.ox * sx + self.oy * sy) / (sc * nr)
            u = (u - self.ref["u0"]) / max(self.ref["u1"] - self.ref["u0"], 1e-3)
            band = city_band(u, wa, self.ref["ramp"])
        else:
            if self.urange:
                u = (u - self.urange[0]) / max(self.urange[1] - self.urange[0], 1e-3)
            band = np.exp(-(((1 - u) - wa["center"]) / wa["width"]) ** 2)
        mid = np.clip((lt.box_blur(lt.box_blur(wsm, wa["bank_px"] // sc // 2), wa["bank_px"] // sc // 2) - wa["bank_lo"]) / (1 - wa["bank_lo"]), 0, 1)
        lit_w = 1 - np.clip(shs, 0, 1)
        sheen = band * (wa["edge_min"] + (1 - wa["edge_min"]) * mid ** wa["mid_pow"]) * lit_w
        sa = wa["peak_a"] * sheen ** wa["gamma"]
        a = np.maximum(wa["base_a"] * lit_w, sa) * wsm
        t1 = np.clip(sa / max(wa["base_a"] * 3, 1e-3), 0, 1)[..., None]
        t2 = np.clip(sheen / wa["core_at"], 0, 1)[..., None] ** 2
        rgb = (lt.hx(wa["base_hex"]) * (1 - t1) + lt.hx(wa["edge_hex"]) * t1) * (1 - t2) + lt.hx(wa["core_hex"]) * t2
        q = np.round(np.clip(a, 0, 1) * wa["levels"]) / wa["levels"]
        im = np.zeros((*wsm.shape, 4), np.uint8)
        im[..., :3] = np.clip(rgb + 0.5, 0, 255).astype(np.uint8)
        im[..., 3] = np.round(q * 255).astype(np.uint8)
        im[q == 0] = 0
        return im


# --- #32 sunset on open land (owner 2026-12-18: outside the centre it looked like a colour grade) ---------------------
def district_osm(cfg: dict[str, Any], meta: dict[str, Any]) -> tuple[Any, list[Path]]:
    """The district's OSM ground data (= Water: one covering file, else every file that touches it, merged)."""
    life = importlib.import_module("09_life")
    raw, bb = path(cfg, "raw") / "osm", union_bbox([square_bbox(cfg, s) for s in meta["squares"]])
    try:
        srcs = [life.find_osm(raw, bb)]
    except FileNotFoundError:
        idx = json.loads((raw / "index.json").read_text("utf-8"))
        srcs = [raw / n for n, b in idx.items() if n.startswith("osm_") and (raw / n).exists()
                and b[0] < bb[2] and bb[0] < b[2] and b[1] < bb[3] and bb[1] < b[3]]
        if not srcs:
            raise
    osm = life.load_osm(srcs[0], cfg["crs"])
    if len(srcs) > 1:
        seen = {w.id for w in osm.ways}
        ways, areas = list(osm.ways), list(osm.areas)
        for s in srcs[1:]:
            o = life.load_osm(s, cfg["crs"])
            ways += [w for w in o.ways if w.id not in seen]
            seen |= {w.id for w in o.ways}
            areas += o.areas
        osm = type(osm)(ways, areas, {})
    return osm, srcs


def nan_fill(a: np.ndarray) -> np.ndarray:
    """Fill NaN cells from coarser levels (mean of 2x2 blocks, recursively): terrain under forests."""
    if not np.isnan(a).any():
        return a
    if not np.isfinite(a).any():
        return np.zeros_like(a)
    h2, w2 = -(-a.shape[0] // 2), -(-a.shape[1] // 2)
    p = np.pad(a, ((0, 2 * h2 - a.shape[0]), (0, 2 * w2 - a.shape[1])), constant_values=np.nan).reshape(h2, 2, w2, 2)
    n = np.isfinite(p).sum(axis=(1, 3))
    sm = np.where(n > 0, np.nansum(p, axis=(1, 3)) / np.maximum(n, 1), np.nan).astype(np.float32)
    up = nan_fill(sm).repeat(2, 0).repeat(2, 1)[:a.shape[0], :a.shape[1]]
    return np.where(np.isnan(a), up, a)


def shift(a: np.ndarray, dy: int, dx: int, fill: float) -> np.ndarray:
    """out[y, x] = a[y + dy, x + dx] (fill outside)."""
    out = np.full_like(a, fill)
    H, W = a.shape
    ys, yd = slice(max(0, dy), H + min(0, dy)), slice(max(0, -dy), H - max(0, dy))
    xs, xd = slice(max(0, dx), W + min(0, dx)), slice(max(0, -dx), W - max(0, dx))
    out[yd, xd] = a[ys, xs]
    return out


def rgb_oklab(rgb: np.ndarray) -> np.ndarray:
    """straight sRGB 0..1 -> Oklab (L 0..1)."""
    c = np.clip(rgb, 0, 1)
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                   [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
    M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                   [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)
    return (np.cbrt(c @ M1.T) @ M2.T).astype(np.float32)


def oklab_rgb(lab: np.ndarray) -> np.ndarray:
    """Oklab -> straight sRGB 0..1 (clipped to the gamut)."""
    M2i = np.array([[1.0, 0.3963377774, 0.2158037573], [1.0, -0.1055613458, -0.0638541728], [1.0, -0.0894841775, -1.2914855480]], np.float32)
    M1i = np.array([[4.0767416621, -3.3077115913, 0.2309699292], [-1.2684380046, 2.6097574011, -0.3413193965],
                    [-0.0041960863, -0.7034186147, 1.7076147010]], np.float32)
    lin = np.clip((lab @ M2i.T) ** 3 @ M1i.T, 0, 1)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055).astype(np.float32)


class Land:
    """#32 the sunset on everything that is not a building (every area but the anchor, whose own look stays): warm
    soft light on lit ground + trees, trees lit / shaded by their render sun share, long tree shadows (tree px of the
    render = casters, height over the terrain under them), a rim of light on sun-facing silhouettes, a sheen on all
    water that is not the Main (OSM lakes, ponds, Nidda, canals, streams) and on runways + taxiways. maps() = the
    strength-free maps of a window, apply() = one strength set (config sunset_button.land.variants). Masks come from
    the render's world position of every px (no projection guess): px whose ground point lies in an OSM polygon."""

    def __init__(self, cfg: dict[str, Any], d: str, meta: dict[str, Any], calc: Any) -> None:
        self.cfg, self.c, self.calc = cfg, cfg["sunset_button"]["land"], calc
        self.su = calc.su
        az = math.radians(self.su["azimuth_deg"])
        self.ud = (math.sin(az), math.cos(az))   # world direction towards the sun
        g = cfg["grid"]
        self.go = (g["origin_x"], g["origin_y"])
        life = importlib.import_module("09_life")
        pr = life.Proj(cfg, meta["origin_px"])
        W, H = meta["size_px"]
        wc = np.array([pr.world(np.array([[x, y]], float))[0] for x in (0, W) for y in (0, H)]) - self.go
        mg = 800.0   # m: terrain heights move px up / down
        self.wb = (wc[:, 0].min() - mg, wc[:, 1].min() - mg, wc[:, 0].max() + mg, wc[:, 1].max() + mg)
        cm = float(self.c["terrain_cell_m"])
        self.tw, self.th = int((self.wb[2] - self.wb[0]) / cm) + 1, int((self.wb[3] - self.wb[1]) / cm) + 1
        self.terr = np.full((self.th, self.tw), np.inf, np.float32)
        self.T: list[tuple[np.ndarray, ...]] = []
        self.polys: list[tuple[Polygon, str, float, float]] = []
        self.srcs: list[Path] = []
        self.mos: Any = None   # the colour mosaic (pyvips), set by the caller: drawn light + shade
        self.load_polys(meta)
        st = path(cfg, "mosaic").parent / "city" / f"{cfg['city']['name']}_{cfg['city']['style']}" / "state.json"
        ds = json.loads(st.read_text("utf-8"))["districts"] if st.exists() else {}
        a = cfg["sunset_button"].get("city_sheen", {}).get("ref") or cfg["city"]["anchor"]
        ox, oy = meta["origin_px"]
        self.anchor = [(r[0] - ox, r[1] - oy, r[2] - ox, r[3] - oy) for r in (ds.get(a, {}).get("cover") or [])]
        print(f"  land: {sum(1 for p in self.polys if p[1] in ('lake', 'stream'))} water + "
              f"{sum(1 for p in self.polys if p[1] in ('runway', 'taxi'))} runway/taxiway polygons, anchor cover {len(self.anchor)} rects")

    def load_polys(self, meta: dict[str, Any]) -> None:
        c, cfg = self.c, self.cfg
        area = box(*self.wb)
        osm, self.srcs = district_osm(cfg, meta)
        life = importlib.import_module("09_life")
        main = set(cfg["life"]["river"]["names"])
        mains = [LineString(w.xy) for w in osm.ways if w.tags.get("waterway") == "river" and w.tags.get("name") in main and len(w.xy) > 1]
        mainU = affinity.translate(unary_union(mains), -self.go[0], -self.go[1]) if mains else None

        def wet(t: dict[str, str]) -> bool:
            return t.get("natural") == "water" or t.get("waterway") == "riverbank" or t.get("landuse") in ("reservoir", "basin")
        found: list[tuple[Any, str]] = []
        for w in osm.ways:
            t = w.tags
            if w.closed and wet(t) and len(w.xy) >= 4:
                found.append((Polygon(w.xy).buffer(0), "stream" if t.get("water") in ("river", "canal", "stream") else "lake"))
            elif not w.closed and t.get("waterway") in c["stream_w_m"] and t.get("name") not in main and len(w.xy) > 1 \
                    and t.get("tunnel") in (None, "no") and t.get("covered") in (None, "no"):
                wd = importlib.import_module("09_life").parse_m(t.get("width")) or float(c["stream_w_m"][t["waterway"]])
                found.append((LineString(w.xy).buffer(wd / 2), "stream"))
        found += [(g, "stream" if t.get("water") in ("river", "canal", "stream") else "lake") for t, g in osm.areas if wet(t)]
        for g, kind in found:
            g = affinity.translate(g, -self.go[0], -self.go[1])
            if not g.intersects(area):
                continue
            for p in life.polys_of(g.intersection(area)):
                if mainU is not None and p.intersects(mainU):
                    continue   # the Main keeps its own sheen (city band)
                if p.area >= c["water_min_m2"]:
                    self.polys.append(self.with_u(p, kind))
        rc = cfg.get("runways")
        if rc:
            ra = box(rc["area"][0] - self.go[0], rc["area"][1] - self.go[1], rc["area"][2] - self.go[0], rc["area"][3] - self.go[1])
            if ra.intersects(area):
                rw = importlib.import_module("05h_runways")
                G = rw.geometry(cfg, rw.aeroway_osm(cfg))
                run = affinity.translate(G["run"], -self.go[0], -self.go[1])
                taxi = affinity.translate(G["taxi"].difference(G["run"]).difference(G["apron"]), -self.go[0], -self.go[1])
                grow = float(c["runway"].get("grow_m", 0))   # drawn asphalt incl. shoulders is wider than OSM
                run, taxi = run.buffer(grow), taxi.buffer(grow).difference(run.buffer(grow))
                for g, kind in ((run, "runway"), (taxi, "taxi")):
                    for p in life.polys_of(g.intersection(area)):
                        if p.area >= c["water_min_m2"]:
                            self.polys.append(self.with_u(p, kind))

    def with_u(self, p: Polygon, kind: str) -> tuple[Polygon, str, float, float]:
        xy = np.array(p.exterior.coords)
        u = xy[:, 0] * self.ud[0] + xy[:, 1] * self.ud[1]
        return p, kind, float(u.min()), float(u.max())

    # -- prepare: terrain under the trees + tree casters, window by window
    def collect(self, A: dict[str, np.ndarray], e: tuple[int, int, int, int], core: tuple[int, int, int, int]) -> None:
        x0, y0, x1, y1 = core
        sl = (slice(y0 - e[1], y1 - e[1]), slice(x0 - e[0], x1 - e[0]))
        lm, lx, ly, lz = A["lm"][sl], A["lx"][sl], A["ly"][sl], A["lz"][sl]
        cm = float(self.c["terrain_cell_m"])
        gm = ((lm == GROUND) | (lm == STREET)) & np.isfinite(lz)
        gm[1::2] = False   # every other row is plenty for a 4 m grid
        if gm.any():
            cx = ((lx[gm] - self.wb[0]) / cm).astype(np.int64)
            cy = ((ly[gm] - self.wb[1]) / cm).astype(np.int64)
            k = (cx >= 0) & (cx < self.tw) & (cy >= 0) & (cy < self.th)
            np.minimum.at(self.terr.reshape(-1), cy[k] * self.tw + cx[k], lz[gm][k])
        ts = int(self.c["tree_scale"])
        yy, xx = np.mgrid[y0:y1, x0:x1]
        tm = (lm == TREE) & np.isfinite(lz) & (yy % ts == 0) & (xx % ts == 0)
        if tm.any():
            self.T.append((yy[tm].astype(np.int32), xx[tm].astype(np.int32), lx[tm], ly[tm], lz[tm]))

    def finish_prepare(self) -> None:
        t = np.where(np.isfinite(self.terr), self.terr, np.nan).astype(np.float32)
        have = float(np.isfinite(t).mean())
        self.terr = nan_fill(t)
        if self.T:
            ys, xs, wx, wy, z = (np.concatenate(a) for a in zip(*self.T))
        else:
            ys = xs = np.zeros(0, np.int32)
            wx = wy = z = np.zeros(0, np.float32)
        self.T = []
        h = z - self.terrain(wx, wy)
        k = h > self.c["tree_min_m"]
        h = np.minimum(h[k], self.c["tree_max_m"]).astype(np.float32)
        o = np.argsort(ys[k], kind="stable")
        self.casters = (ys[k][o], xs[k][o], h[o])
        print(f"  land: terrain grid {self.tw}x{self.th} ({have:.0%} seen), {len(h)} tree casters"
              + (f", height median {np.median(h):.1f} m" if len(h) else ""))

    def terrain(self, wx: np.ndarray, wy: np.ndarray) -> np.ndarray:
        cm = float(self.c["terrain_cell_m"])
        cx = np.clip(((wx - self.wb[0]) / cm).astype(np.int64), 0, self.tw - 1)
        cy = np.clip(((wy - self.wb[1]) / cm).astype(np.int64), 0, self.th - 1)
        return self.terr[cy, cx]

    # -- one window
    def anchor_dist(self, e: tuple[int, int, int, int]) -> np.ndarray | float:
        """px distance to the anchor's cover (inf = farther than any set's fade): apply() fades the light in over it
        (0 inside the centre's cover: the centre keeps its look, no step at its edge)."""
        F = max([float(self.c["anchor_fade_px"])] + [float(v.get("fade_px", 0)) for v in self.c["variants"].values()])
        ex0, ey0, ex1, ey1 = e
        near = [r for r in self.anchor if r[0] - F < ex1 and ex0 < r[2] + F and r[1] - F < ey1 and ey0 < r[3] + F]
        if not near:
            return math.inf
        yy, xx = np.mgrid[ey0:ey1, ex0:ex1].astype(np.float32)
        d = np.full(yy.shape, np.inf, np.float32)
        for a, b, c, e2 in near:
            dx = np.maximum(np.maximum(a - xx, 0), xx - c)
            dy = np.maximum(np.maximum(b - yy, 0), yy - e2)
            d = np.minimum(d, np.hypot(dx, dy))
        return d

    def poly_ids(self, lx: np.ndarray, ly: np.ndarray) -> np.ndarray:
        """Index + 1 of the polygon each px's world point lies in (0 = none), via a world raster of the window."""
        out = np.zeros(lx.shape, np.int32)
        ok = np.isfinite(lx)
        if not ok.any() or not self.polys:
            return out
        r = float(self.c["raster_m"])
        bx0, by0, bx1, by1 = float(lx[ok].min()), float(ly[ok].min()), float(lx[ok].max()), float(ly[ok].max())
        wb = box(bx0, by0, bx1, by1)
        hit = [(i, p) for i, (p, _, _, _) in enumerate(self.polys) if p.intersects(wb)]
        if not hit:
            return out
        Wr, Hr = int((bx1 - bx0) / r) + 2, int((by1 - by0) / r) + 2
        im = Image.new("I", (Wr, Hr), 0)
        dr = ImageDraw.Draw(im)

        def pts(c: Any) -> list[tuple[float, float]]:
            a = np.asarray(c)[:, :2]
            return list(zip((a[:, 0] - bx0) / r, (a[:, 1] - by0) / r))
        for i, p in hit:
            for q in importlib.import_module("09_life").polys_of(p.intersection(wb.buffer(2 * r))):
                dr.polygon(pts(q.exterior.coords), fill=i + 1)
                for h in q.interiors:
                    dr.polygon(pts(h.coords), fill=0)
        ras = np.asarray(im, np.int32)
        cx = np.clip(((np.where(ok, lx, bx0) - bx0) / r).astype(np.int64), 0, Wr - 1)
        cy = np.clip(((np.where(ok, ly, by0) - by0) / r).astype(np.int64), 0, Hr - 1)
        out[ok] = ras[cy[ok], cx[ok]]
        return out

    def maps(self, LA: dict[str, np.ndarray], wm: np.ndarray, bsh: np.ndarray, e: tuple[int, int, int, int],
             core: tuple[int, int, int, int]) -> dict[str, Any]:
        """Strength-free maps over the window core: what the light does where (apply() scales them)."""
        lt, c, su = self.calc.light, self.c, self.su
        lm, lx, ly, lz = LA["lm"], LA["lx"], LA["ly"], LA["lz"]
        ex0, ey0, ex1, ey1 = e
        ground = ((lm == GROUND) | (lm == STREET)) & ~wm
        tree = lm == TREE
        # tree shadows (weighted over the sun states like the building ones), ground only
        ts = int(c["tree_scale"])
        hs, hw = -(-self.calc.H // ts), -(-self.calc.W // ts)
        hb = (max(0, ex0 // ts - 2), max(0, ey0 // ts - 2), min(hw, -(-ex1 // ts) + 2), min(hs, -(-ey1 // ts) + 2))
        oy, ox = ey0 - hb[1] * ts, ex0 - hb[0] * ts

        def full(x: np.ndarray) -> np.ndarray:
            return np.repeat(np.repeat(x, ts, 0), ts, 1)[oy:oy + ey1 - ey0, ox:ox + ex1 - ex0]
        tsh = np.zeros(lm.shape, np.float32)
        S = self.calc.S
        for name, st in S["states"].items():
            wgt = self.calc.sw.get(name, 0.0)
            if wgt <= 0 or not len(self.casters[0]):
                continue
            s2 = {**su, **st, "shadow_scale": ts, "shadow_max_m": c["tree_max_m"], "shadow_fade_m": c["tree_fade_m"]}
            closed, t = self.calc.shadow(s2, s2["azimuth_deg"], s2["elevation_deg"], hb, self.casters)
            tsh += wgt * full(np.where(closed, 1 - c["tree_shadow_fade"] * t, 0.0).astype(np.float32))
        tsh = lt.box_blur(tsh, int(c["tree_blur_px"])) * ground
        bnorm = np.clip(bsh / max(su["shadow_new_a"], 1e-3), 0, 1) * ground
        lit = 1 - np.clip(np.maximum(tsh, bnorm), 0, 1)
        s_tree = np.clip(LA["ls"].astype(np.float32), 0, 1) * tree
        # rim: px standing rim_dz_m above the px rim_px towards the sun on screen
        sx, sy = self.calc.sun_dir()
        nr = math.hypot(sx, sy)
        zz = np.where(np.isfinite(lz), lz, -1e4).astype(np.float32)
        solid = tree | (lm == WALL) | (lm == ROOF) | (lm == ROOFOBJ)
        rim = np.zeros(lm.shape, bool)
        for k in range(1, int(c["rim_px"]) + 1):
            dy, dx = int(round(sy / nr * k)), int(round(sx / nr * k))
            rim |= (zz - shift(zz, dy, dx, -1e4)) > c["rim_dz_m"]
        rim = lt.box_blur((rim & solid).astype(np.float32), 1)
        # water + runway sheen
        ids = self.poly_ids(lx, ly)
        u = np.where(np.isfinite(lx), lx * self.ud[0] + ly * self.ud[1], 0).astype(np.float32)
        out: dict[str, Any] = {}
        for grp, kinds in (("water", ("lake", "stream")), ("runway", ("runway", "taxi"))):
            P = c[grp]
            band = np.zeros(lm.shape, np.float32)
            msk = np.zeros(lm.shape, bool)
            for i in np.unique(ids):
                if i == 0 or self.polys[i - 1][1] not in kinds:
                    continue
                _, kind, u0, u1 = self.polys[i - 1]
                m = (ids == i) & ((lm == GROUND) | (lm == STREET)) & ~wm
                if not m.any():
                    continue
                msk |= m
                if kind == "stream":
                    band[m] = P["stream_band"]
                else:
                    tt = 1 - (u[m] - u0) / max(u1 - u0, 1.0)   # 0 = the end towards the sun
                    band[m] = P["band_min"] + (1 - P["band_min"]) * np.exp(-((tt - P["center"]) / P["width"]) ** 2)
            if msk.any():
                r = int(P["bank_px"]) // 2
                mid = np.clip((lt.box_blur(lt.box_blur(msk.astype(np.float32), r), r) - P["bank_lo"]) / (1 - P["bank_lo"]), 0, 1)
                lit_w = 1 - np.clip(np.maximum(lt.box_blur(tsh, 1), bnorm) + bsh * ~ground, 0, 1)
                out[grp] = (msk[sl_core(e, core)], (band * (P["edge_min"] + (1 - P["edge_min"]) * mid ** P["mid_pow"]) * lit_w)[sl_core(e, core)],
                            lit_w[sl_core(e, core)])
        f = self.anchor_dist(e)
        cs = sl_core(e, core)
        # drawn light + shade: the picture's own local brightness (Oklab L minus its local mean), the raking-light texture
        day = np.asarray(self.mos.crop(ex0, ey0, ex1 - ex0, ey1 - ey0).numpy(), np.float32)[..., :3] / 255
        L = rgb_oklab(day)[..., 0]
        r = int(c["tex_r"])
        hp = L - lt.box_blur(lt.box_blur(L, r), r)
        out |= {"adist": f[cs] if isinstance(f, np.ndarray) else f, "ground": ground[cs], "tree": tree[cs], "tsh": tsh[cs],
                "lit": lit[cs], "s_tree": s_tree[cs], "rim": rim[cs], "hp": hp[cs], "bn": bnorm[cs]}
        return out

    def sheen(self, out: np.ndarray, M: dict[str, Any], V: dict[str, Any]) -> np.ndarray:
        """Lakes + streams = darker cool body + sheen towards the sun; runways + taxiways = dark wet asphalt + glint."""
        for grp in ("water", "runway"):
            if grp not in M:
                continue
            msk, sheen, lit_w = M[grp]
            P = self.c[grp]
            hexes = P if "core_hex" in P else self.su["water"]
            k = msk[..., None].astype(np.float32)
            hn = self.calc.light.hx(P["dark_hex"]) / 255
            hn = hn / max(float(hn.max()), 1e-3)
            ad = V[f"{grp}_dark"] * k   # wet / deep body away from the sun: darker + cooler (multiply by the cool hue)
            out = out * (1 - ad) * (1 - ad + ad * hn)
            sa = np.clip(V[f"{grp}_peak_a"] * sheen ** P["gamma"], 0, 1) * msk
            t2 = (np.clip(sheen / P["core_at"], 0, 1) ** 2)[..., None]
            rgb = (self.calc.light.hx(hexes["edge_hex"]) * (1 - t2) + self.calc.light.hx(hexes["core_hex"]) * t2) / 255
            sp = rgb * sa[..., None]
            out = sp + out * (1 - sp)
        return out

    def apply_centre(self, dst: np.ndarray, M: dict[str, Any], V: dict[str, Any], Fa: Any) -> np.ndarray:
        """#32 S4 (kind centre): the centre's own sunset recipe (15_light sun2 on buildings) on open land, measured on
        screen: no lift of lit ground (the centre's lit ground stays), long tree shadows = the building shadows' cool
        multiply (sun2 cool_hex, shadow_new_a at the root, fading to the tip), trees lit like walls (sunny side = the warm
        wall colour as a normal blend, fading out on dark px; shaded side = the cool multiply like walls facing away), a
        faint warm glow on lit bare ground (fields, paths: the facades' orange, never yellow), lakes + runways their sheen."""
        c, su, lt = self.c, self.su, self.calc.light
        g, tr = M["ground"], M["tree"]
        for grp in ("water", "runway"):
            if grp in M:
                g = g & ~M[grp][0]
        cool = lt.hx(su["cool_hex"]) / 255
        warm = lt.hx(su["warm_hex"]) / 255
        L = rgb_oklab(dst)[..., 0]
        dk = np.clip((L - su["dark_l"][0]) / (su["dark_l"][1] - su["dark_l"][0]), 0, 1)
        lab = rgb_oklab(dst)
        gr = np.clip(-lab[..., 1] / float(c["green_a"]), 0, 1)   # 1 = green (grass, crops): less warm glow
        s = np.clip(M["s_tree"], 0, 1)
        # cool multiply: tree shadows on ground (not where a building shadow already is) + shaded tree sides
        a_sh = V["shadow_a"] * np.clip(M["tsh"] - M["bn"], 0, 1) * g
        a_tc = V["tree_shade_a"] * tr * np.clip(1 - s, 0, 1) ** su["shade_pow"]
        a_c = np.clip(a_sh + a_tc, 0, 1)[..., None]
        out = dst * (1 - a_c + a_c * cool)
        # warm normal blend: sunny tree sides (like walls), lit bare ground (fields), a trace on lit grass
        a_tw = V["tree_warm_a"] * tr * s ** su["face_pow"] * (1 - M["tsh"]) * dk
        a_gw = (V["ground_warm_a"] * (1 - gr) + V["green_warm_a"] * gr) * g * M["lit"] * dk
        a_w = np.clip(a_tw + a_gw, 0, 1)[..., None]
        out = out * (1 - a_w) + warm * a_w
        # rim of light on sun-facing silhouettes (the centre's sunny facades: a few px brighter + orange)
        ar = (V["rim_a"] * M["rim"] * (1 - M["tsh"]) * np.where(tr, c["tree_rim_k"], 1.0))[..., None]
        sp = lt.hx(c["rim_hex"]) / 255 * ar
        out = sp + out * (1 - sp)
        out = self.sheen(out, M, V)
        return dst + (np.clip(out, 0, 1) - dst) * Fa

    def apply(self, dst: np.ndarray, M: dict[str, Any], V: dict[str, Any]) -> np.ndarray:
        """One strength set over a window (straight rgb 0..1). kind light (S1/S2): per-px sunset light in Oklab like the
        centre's (gold on lit ground, sunny tree sides + drawn highlights; deep cool shade on tree shadows, shaded tree
        sides + drawn dark parts), rim (screen), runways = dark wet asphalt + a pale-gold glint towards the sun, lakes +
        streams = darker body + strong sheen. kind grade (S3): one warm evening grade by brightness (no detail effects)."""
        c = self.c
        f = np.clip(M["adist"] / max(float(V.get("fade_px", c["anchor_fade_px"])), 1.0), 0, 1)
        F = f * f * (3 - 2 * f)
        Fa = F[..., None] if isinstance(F, np.ndarray) else F
        if V["kind"] == "centre":
            return self.apply_centre(dst, M, V, Fa)
        lab = rgb_oklab(dst)
        L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
        if V["kind"] == "grade":
            t = np.clip((L - V["lo"]) / (V["hi"] - V["lo"]), 0, 1)
            hi = t * t * (3 - 2 * t)
            sh = 1 - hi
            L2 = L * (1 - V["shadow_k"] * sh) + V["hi_dL"] * hi * (1 - L)
            A2 = A + V["warm_da"] + V["hi_da"] * hi - V["shadow_da"] * sh
            B2 = B + V["warm_db"] + V["hi_db"] * hi - V["shadow_db"] * sh
            out = oklab_rgb(np.stack([L2, A2, B2], -1))
            return dst + (out - dst) * Fa
        g, tr = M["ground"], M["tree"]
        for grp in ("water", "runway"):   # lakes + runways get their own light below (no golden wash on asphalt)
            if grp in M:
                g = g & ~M[grp][0]
        hpn = np.clip(M["hp"] / float(c["tex_scale"]), -1, 1)
        own: Any = 1.0   # px of a lake / runway: only their own light (no drawn texture light)
        for grp in ("water", "runway"):
            if grp in M:
                own = own * (1 - M[grp][0])
        wl = (V["ground_lit"] * g * M["lit"] + V["tree_lit"] * tr * M["s_tree"] * (1 - M["tsh"]) + V["tex"] * np.clip(hpn, 0, 1) * own)
        ws = (V["ground_shadow"] * g * np.clip(M["tsh"], 0, 1) + V["tree_shade"] * tr * (1 - M["s_tree"]) + V["tex"] * np.clip(-hpn, 0, 1) * own)
        wl, ws = np.clip(wl, 0, 1.5), np.clip(ws, 0, 1.5)
        L2 = L * (1 - V["shadow_k"] * np.clip(ws, 0, 1)) + V["lit_dL"] * wl * (1 - L)
        gr = np.clip(-A / float(c["green_a"]), 0, 1)   # greens: less yellow, more red (gold, not lemon)
        A2 = A + V["lit_da"] * wl * (1 + c["green_da_k"] * gr) - V["shadow_da"] * ws
        B2 = B + V["lit_db"] * wl * (1 - c["green_db_k"] * gr) - V["shadow_db"] * ws
        out = oklab_rgb(np.stack([L2, A2, B2], -1))
        ar = (V["rim_a"] * M["rim"] * (1 - M["tsh"]) * np.where(tr, c["tree_rim_k"], 1.0))[..., None]
        sp = self.calc.light.hx(c["rim_hex"]) / 255 * ar
        out = sp + out * (1 - sp)
        out = self.sheen(out, M, V)
        return dst + (np.clip(out, 0, 1) - dst) * Fa


def sl_core(e: tuple[int, int, int, int], core: tuple[int, int, int, int]) -> tuple[slice, slice]:
    return slice(core[1] - e[1], core[3] - e[1]), slice(core[0] - e[0], core[2] - e[0])


def calc_layer_px(L: tuple[np.ndarray, int, tuple[int, int]], x0: int, y0: int, x1: int, y1: int) -> tuple[np.ndarray, np.ndarray]:
    """A Calc layer over the core x0..x1, y0..y1: straight rgb + alpha (float 0..1), nearest from its 1/scale px."""
    im, s, (ox, oy) = L
    a, b = (y0 - oy) // s, -(-(y1 - oy) // s)
    c, e = (x0 - ox) // s, -(-(x1 - ox) // s)
    px = np.asarray(im[a:b, c:e], np.float32) / 255
    if s > 1:
        px = px.repeat(s, 0).repeat(s, 1)
    oy2, ox2 = y0 - oy - a * s, x0 - ox - c * s
    px = px[oy2:oy2 + y1 - y0, ox2:ox2 + x1 - x0]
    out = np.zeros((y1 - y0, x1 - x0, 4), np.float32)
    out[:px.shape[0], :px.shape[1]] = px
    return out[..., :3], out[..., 3:4]


def city_band(u: np.ndarray, wa: dict[str, Any], ramp: float) -> np.ndarray:
    """#32 river sheen band over the whole city, u in the centre's units (0..1 = its river, 1 = its sun-side end): inside
    that span exactly the centre's gaussian lobe; towards the sun beyond it (west) it rises from the centre's edge value to
    full over `ramp` and stays full (the side facing the sun is never darker than the centre); away from the sun (east)
    the lobe's own fall-off continues."""
    t = 1 - u   # 0 = the centre's sun-side end, < 0 further towards the sun
    g = np.exp(-((t - wa["center"]) / wa["width"]) ** 2)
    g0 = math.exp(-(wa["center"] / wa["width"]) ** 2)
    s = np.clip(-t / max(ramp, 1e-6), 0, 1)
    s = s * s * (3 - 2 * s)
    return np.where(t < 0, g0 + (1 - g0) * s, g).astype(np.float32)


def city_ref(cfg: dict[str, Any], outd: Path) -> dict[str, float] | None:
    """#32: the anchor's (centre's) river span along the sun's screen direction, in global water px (= 15_light.sun2_layers'
    u range of the centre, which its baked layer uses): cached in out/sunset/city_ref.json (key = its inputs)."""
    TS, lc = cfg["sunset_button"], cfg["light"]
    sh = TS.get("city_sheen") or {}
    a = sh.get("ref")
    if not a:
        return None
    style = TS.get("style") or cfg["deploy"]["styles"][0]
    fm = importlib.import_module("20_city").find_meta(cfg, a, style)
    if not fm:
        raise SystemExit(f"city_sheen.ref {a}: no {style} mosaic")
    meta = fm[1]
    lj = path(cfg, "tiles") / f"{a}_life" / "life.json"
    su = lc["golden"][lc["sunset"]["base"]]["sun2"]
    key = hashlib.sha1(json.dumps([meta["origin_px"], meta["size_px"], su["azimuth_deg"], su["elevation_deg"], lc["water_scale"],
                                   cfg["life"]["mask"], lj.stat().st_mtime_ns if lj.exists() else 0], sort_keys=True, default=str).encode()).hexdigest()[:12]
    cp = outd / "city_ref.json"
    if cp.exists():
        c = json.loads(cp.read_text("utf-8"))
        if c.get("key") == key:
            return {"u0": c["u0"], "u1": c["u1"], "ramp": float(sh.get("ramp", 0.15))}
    tmp = outd / "tmp" / f"ref_{a}"
    tmp.mkdir(parents=True, exist_ok=True)
    calc = Calc(cfg, a, meta, tmp)
    sx, sy = calc.sun_dir()
    nr, ws = math.hypot(sx, sy), lc["water_scale"]
    W, H = meta["size_px"]
    wm = calc.water.mask(0, 0, W, H)   # 15_light: the whole mosaic at once, on = any river px in a water_scale block
    h2, w2 = H - H % ws, W - W % ws
    on = wm[:h2, :w2].reshape(h2 // ws, ws, w2 // ws, ws).any(axis=(1, 3))
    yy, xx = np.nonzero(on)
    if not len(xx):
        raise SystemExit(f"city_sheen.ref {a}: no river")
    u = (xx.astype(np.float64) * sx + yy.astype(np.float64) * sy) / nr
    off = (meta["origin_px"][0] * sx + meta["origin_px"][1] * sy) / (ws * nr)
    c = {"key": key, "ref": a, "u0": float(u.min() + off), "u1": float(u.max() + off)}
    outd.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(c, indent=1), "utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"city sheen ref {a}: u {c['u0']:.1f} .. {c['u1']:.1f} (global water px)")
    return {"u0": c["u0"], "u1": c["u1"], "ramp": float(sh.get("ramp", 0.15))}


# --- city mode: one sunset mosaic per district ---------------------------------------------------------------------
def land_sets(cfg: dict[str, Any], variants: list[str] | None, out_root: Path | None) -> list[tuple[str, dict[str, float] | None, Path]]:
    """#32 strength sets of the land light: (name, params, output folder). Normal run = the configured variant into
    out/sunset; --variants A,B,C --out D = one sunset mosaic per set in D/<set>/ (previews, one pass for all)."""
    L = cfg["sunset_button"].get("land") or {}
    if variants:
        if out_root is None:
            raise SystemExit("--variants needs --out (never overwrite the real sunset mosaics)")
        return [(v, L["variants"][v], out_root / v) for v in variants]
    od = out_root or path(cfg, "sunset")
    if not L.get("enabled"):
        return [("", None, od)]
    return [(L["variant"], L["variants"][L["variant"]], od)]


def sunset_mosaic(cfg: dict[str, Any], d: str, force: bool, calc: bool, variants: list[str] | None = None,
                  out_root: Path | None = None) -> int:
    TS, lc = cfg["sunset_button"], cfg["light"]
    style = TS.get("style") or cfg["deploy"]["styles"][0]
    fm = importlib.import_module("20_city").find_meta(cfg, d, style)
    if not fm:
        print(f"{d}: no {style} mosaic, skipped")
        return 0
    tif, meta = fm
    W, H = meta["size_px"]
    lb = path(cfg, "tiles") / f"{d}_light"
    lj = lb / "light.json"
    data = json.loads(lj.read_text("utf-8")) if lj.exists() else None
    if data and data.get("size") != meta["size_px"]:
        data = None   # made for another crop
    sh = TS.get("city_sheen") or {}
    # #32: only the anchor keeps its own 15_light layers (its own band = the reference); every other district is computed
    # with the city band (its 15_light band was measured on its own river: glow, gap, glow along the Main)
    own = sh.get("ref") in (None, d)
    use = bool(data and data.get("sunset")) and not calc and own
    ref = None if own else city_ref(cfg, path(cfg, "sunset"))
    sets = land_sets(cfg, variants, out_root)
    if use or own:   # the anchor keeps its look exactly: no land light
        sets = [("", None, od) for _, _, od in sets]
    S0 = lc["sunset"]
    b = S0["base"]
    S = data["sunset"] if use else {k: x for k, x in S0.items() if k not in ("states", "base", "shadow_store_scale")} | {
        "cool": "ss_cool", "shadows": [f"ss_shadow_{n}" for n in S0["states"]], "warm": f"sun_warm_{b}", "water": f"water_{b}"}
    st = timeline_at(S["timeline"], TS["at_min"])
    al = layer_alphas(S, st)
    su = lc["golden"][b]["sun2"]
    blends = {S["cool"]: "multiply", **{n: "multiply" for n in S["shadows"]}, S["warm"]: su["warm_blend"], S["water"]: su["water"]["blend"]}
    if use:
        blends = {n: data["layers"][n].get("blend", "normal") for n in blends if n in data["layers"]}
    tower = f"towers_{TS['towers']}"
    tw = data["layers"].get(tower) if data else None   # baked live tower overlay (light.js fades its own copy out)
    order = ([(tower, 1.0)] if tw else []) + [(n, al[n]) for n in [S["cool"], *S["shadows"], S["warm"], S["water"]] if n in blends]
    order = [(n, a) for n, a in order if a >= 0.004]
    name = f"{d}_sunset{'calc' if calc else ''}"
    keyd = [style, TS["at_min"], TS["towers"], S0, su, lc["water_scale"], lc["style"], order, use, cfg["tiles"], meta.get("cover_px"),
            None if use else [cfg["life"]["mask"], cfg["life"]["deck"], cfg["life"]["river"], TS["window_px"], TS["margin_px"]], ref]
    land_on = any(V for _, V, _ in sets)
    if land_on:   # the land light's own settings (the key of a district without it stays as it was)
        keyd.append({k: v for k, v in TS["land"].items() if k not in ("variants", "variant")})
    srcs = [tif, tif.with_suffix(".json")] + ([lj] + [lb / data["layers"][n]["file"] for n, _ in order] if use else [lj] if tw else [])
    if not use:
        srcs += calc_inputs(cfg, d, meta)
    outs = []
    for v, V, od in sets:
        key = hashlib.sha1(json.dumps(keyd + ([V] if V else []), sort_keys=True, default=str).encode()).hexdigest()[:12]
        ot, oj = od / f"{name}.tif", od / f"{name}.json"
        if ot.exists() and oj.exists() and not force and json.loads(oj.read_text("utf-8")).get("sunset", {}).get("key") == key \
                and ot.stat().st_mtime > max(p.stat().st_mtime for p in srcs if p.exists()):
            print(f"{ot}: up to date (--force to redo)")
            continue
        outs.append({"set": v, "V": V, "outd": od, "tif": ot, "js": oj, "key": key})
    if not outs:
        return 0
    outd = outs[0]["outd"]
    outd.mkdir(parents=True, exist_ok=True)
    lock = outd / f"{name}.lock"   # two runs of one district (parallel lanes): the second one skips
    if lock.exists() and time.time() - lock.stat().st_mtime < 6 * 3600:
        print(f"{d}: another run is busy ({lock}), skipped")
        return 0
    lock.write_text(str(time.time()))
    try:
        tmp = Path(QA["tmp"]) / name if QA.get("tmp") else outd / "tmp" / name
        return _sunset_mosaic(cfg, d, meta, tif, data, use, S, st, al, order, blends, tower, name, outs, tmp, TS, ref)
    finally:
        lock.unlink(missing_ok=True)


def _sunset_mosaic(cfg: dict[str, Any], d: str, meta: dict[str, Any], tif: Path, data: dict[str, Any] | None, use: bool,
                   S: dict[str, Any], st: dict[str, float], al: dict[str, float], order: list[tuple[str, float]],
                   blends: dict[str, str], tower: str, name: str, outs: list[dict[str, Any]], tmp: Path, TS: dict[str, Any],
                   ref: dict[str, float] | None = None) -> int:
    W, H = meta["size_px"]
    lb = path(cfg, "tiles") / f"{d}_light"
    if not use:
        tmp.mkdir(parents=True, exist_ok=True)
    land = any(o["V"] for o in outs)
    print(f"{d}: {W}x{H} px, {'15_light layers' if use else 'layers computed here'}; sunset at {TS['at_min']} min: "
          + ", ".join(f"{k} {v:.2f}" for k, v in st.items()))
    print("  layers: " + ", ".join(f"{n} x{a:.2f} ({blends.get(n, 'normal')})" for n, a in order)
          + (f"; land light: {', '.join(o['set'] for o in outs)}" if land else ""))
    mos = pyvips.Image.new_from_file(str(tif), access="random")
    nb = mos.bands
    dk = S["dusk"]
    dc = np.array([int(dk["hex"][i:i + 2], 16) / 255 for i in (1, 3, 5)], np.float32)
    da = dk["a"] * st["dusk"]
    for o in outs:
        o["outd"].mkdir(parents=True, exist_ok=True)
        o["raw"] = o["outd"] / f"{name}.raw"
        o["raw"].unlink(missing_ok=True)   # left over by an earlier run (vips held it open)
        o["res"] = np.memmap(o["raw"], np.uint8, "w+", shape=(H, W, nb))
    ims = {n: pyvips.Image.new_from_file(str(lb / data["layers"][n]["file"]), access="random")
           for n, _ in order if data and n in data["layers"] and (use or n == tower)}
    t0 = time.time()
    if use:
        step = int(TS.get("strip_px", 512))
        for y0 in range(0, H, step):
            y1 = min(H, y0 + step)
            m, dst = base_px(mos, 0, y0, W, y1)
            for n, la in order:
                got = strip_of(ims[n], data["layers"][n], y0, y1, W)
                if got is None:
                    continue
                c, a = got
                bl = data["layers"][n].get("blend", "normal")
                if bl == "soft-light":
                    bl, la = "normal", la * 0.5
                dst = blend_into(dst, c, a * la, bl)
            for o in outs:
                o["res"][y0:y1] = finish(dst, m, nb, dc, da)
            print(f"  rows {y0}-{y1} of {H}", end="\r", flush=True)
    else:
        calc_obj = Calc(cfg, d, meta, tmp, ref, land=land)   # (life.json / OSM of the water: inputs via calc_inputs)
        if calc_obj.land:
            calc_obj.land.mos = mos   # the colour picture: drawn light + shade (texture)
        sh = max(st["shade"], 1e-6)
        calc_obj.sw = {n: al[f"ss_shadow_{n}"] / sh for n in S0_states(cfg)}   # cross-fade weights of the shadow states
        calc_obj.prepare()
        wins = calc_obj.windows()
        if QA["near"]:   # QA: only the windows near one city px (the rest stays empty)
            gx, gy, r = QA["near"]
            ox, oy = meta["origin_px"]
            wins = [w for w in wins if w[0] - r < gx - ox < w[2] + r and w[1] - r < gy - oy < w[3] + r]
        for i, (x0, y0, x1, y1) in enumerate(wins):
            Ls = calc_obj.layers(x0, y0, x1, y1)
            M = Ls.pop("_land", None)
            m, dst = base_px(mos, x0, y0, x1, y1)
            for n, la in order:
                if n == tower:
                    got = strip_of(ims[n], data["layers"][n], y0, y1, x1 - x0, x0)
                    if got is None:
                        continue
                    c, a = got
                else:
                    c, a = calc_layer_px(Ls[n], x0, y0, x1, y1)
                bl = blends.get(n, "normal")
                if bl == "soft-light":
                    bl, la = "normal", la * 0.5
                dst = blend_into(dst, c, a * la, bl)
            for o in outs:
                dv = calc_obj.land.apply(dst.copy(), M, o["V"]) if (M is not None and o["V"]) else dst
                o["res"][y0:y1, x0:x1] = finish(dv, m, nb, dc, da)
            del Ls, M
            print(f"  window {i + 1}/{len(wins)} ({time.time() - t0:.0f} s)", end="\r", flush=True)
    print()
    t = cfg["stitch"]["tiff"]
    for o in outs:
        o["res"].flush()
        del o["res"]
        img = pyvips.Image.rawload(str(o["raw"]), W, H, nb)
        if nb >= 3:
            img = img.copy(interpretation="srgb")
        part = o["tif"].with_suffix(".tmp.tif")
        img.tiffsave(str(part), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
        del img
        part.replace(o["tif"])
        pyvips.cache_set_max(0)   # vips keeps the raw file open while cached
        try:
            o["raw"].unlink(missing_ok=True)
        except PermissionError:
            print(f"  (could not delete {o['raw']} yet: next run does)")
        m2 = {k: meta[k] for k in ("squares", "origin_px", "size_px") if k in meta}
        m2["style"] = "sunset"
        if meta.get("cover_px"):
            m2["cover_px"] = meta["cover_px"]
        m2["sunset"] = {"key": o["key"], "at_min": TS["at_min"], "state": st, "layers": order, "from": "15_light" if use else "computed",
                        "band": "city" if ref else "own", "land": o["set"] or None}
        o["js"].write_text(json.dumps(m2, indent=1), "utf-8")
        print(f"{o['tif']}: {o['tif'].stat().st_size / 1e6:.0f} MB")
    if not QA["keep_tmp"]:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{d}: {time.time() - t0:.0f} s")
    return 0


def S0_states(cfg: dict[str, Any]) -> list[str]:
    return list(cfg["light"]["sunset"]["states"])


def calc_inputs(cfg: dict[str, Any], d: str, meta: dict[str, Any]) -> list[Path]:
    """Files the computed path reads (freshness check without building anything)."""
    lc = cfg["light"]
    out = [path(cfg, "mosaic") / f"{d}_{lc['style']}.tif", path(cfg, "tiles") / f"{d}_life" / "life.json"]
    out += [path(cfg, "render") / f"{s}.exr" for s in meta["squares"]]
    return [p for p in out if p.exists()]


# --- single-district pyramid (the old one-district site) ------------------------------------------------------------
def pyramid(cfg: dict[str, Any], d: str, force: bool) -> int:
    T = cfg["tiles"]
    TS = cfg["sunset_button"]
    style = TS.get("style") or cfg["deploy"]["styles"][0]
    tif = path(cfg, "mosaic") / f"{d}_{style}.tif"
    lb = path(cfg, "tiles") / f"{d}_light"
    lj = lb / "light.json"
    if not tif.exists() or not lj.exists():
        print(f"missing {tif} or {lj} (05_stitch / 15_light first)")
        return 1
    data = json.loads(lj.read_text(encoding="utf-8"))
    S, lay = data["sunset"], data["layers"]
    st = timeline_at(S["timeline"], TS["at_min"])
    al = layer_alphas(S, st)
    tower = f"towers_{TS['towers']}"
    # draw order = the viewer's: tower overlay (light.js, z 11), then sunset base (z 11.5): cool, shadows, warm, water
    order = [(tower, 1.0)] + [(n, al[n]) for n in [S["cool"], *S["shadows"], S["warm"], S["water"]]]
    order = [(n, a) for n, a in order if n in lay and a >= 0.004]
    out = path(cfg, "tiles") / f"{d}_sunset"
    name = f"{d}_sunset"
    dzi = out / f"{name}.dzi"
    key = hashlib.sha1(json.dumps([style, TS, S["dusk"], order, T]).encode()).hexdigest()[:12]
    srcs = [tif, lj] + [lb / lay[n]["file"] for n, _ in order]
    stamp = out / "sunset.json"
    if (dzi.exists() and stamp.exists() and not force and json.loads(stamp.read_text())["key"] == key
            and dzi.stat().st_mtime > max(p.stat().st_mtime for p in srcs)):
        print(f"{dzi}: up to date (--force to redo)")
        return 0
    print(f"sunset at {TS['at_min']} min vs sunset: " + ", ".join(f"{k} {v:.2f}" for k, v in st.items()))
    print("  layers: " + ", ".join(f"{n} x{a:.2f} ({lay[n].get('blend', 'normal')})" for n, a in order))

    mos = pyvips.Image.new_from_file(str(tif), access="random")
    W, H, nb = mos.width, mos.height, mos.bands
    ims = {n: pyvips.Image.new_from_file(str(lb / lay[n]["file"]), access="random") for n, _ in order}
    dk = S["dusk"]
    dc = np.array([int(dk["hex"][i:i + 2], 16) / 255 for i in (1, 3, 5)], np.float32)
    da = dk["a"] * st["dusk"]
    res = np.zeros((H, W, nb), np.uint8)
    step = int(TS.get("strip_px", 512))
    for y0 in range(0, H, step):
        y1 = min(H, y0 + step)
        m, dst = base_px(mos, 0, y0, W, y1)
        for n, la in order:
            got = strip_of(ims[n], lay[n], y0, y1, W)
            if got is None:
                continue
            c, a = got
            blend = lay[n].get("blend", "normal")
            if blend == "soft-light":   # viewer: half-strength normal blend (web/light.js drawMap)
                blend, la = "normal", la * 0.5
            dst = blend_into(dst, c, a * la, blend)
        res[y0:y1] = finish(dst, m, nb, dc, da)
        print(f"  rows {y0}-{y1} of {H}", end="\r", flush=True)
    print()
    if out.exists():
        shutil.rmtree(out)   # dzsave does not remove stale tiles
    out.mkdir(parents=True)
    img = pyvips.Image.new_from_memory(res.tobytes(), W, H, nb, "uchar")
    if nb == 4:
        img = img.copy(interpretation="srgb")
    img.dzsave(str(out / name), tile_size=T["tile_size"], overlap=T["overlap_px"], layout="dz",
               suffix=f".{T['format']}[Q={T['quality']}]")
    stamp.write_text(json.dumps({"key": key, "at_min": TS["at_min"], "state": st, "layers": order}, indent=1))
    n = sum(1 for _ in (out / f"{name}_files").rglob(f"*.{T['format']}"))
    mb = sum(p.stat().st_size for p in out.rglob("*") if p.is_file()) / 1e6
    print(f"{dzi}: {n} tiles, {mb:.0f} MB")
    return 0


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--mosaic", action="store_true", help="city: out/sunset/<d>_sunset.tif for 20_city.py --look sunset")
    ap.add_argument("--calc", action="store_true", help="--mosaic: compute the layers even where 15_light has them (QA, <d>_sunsetcalc)")
    ap.add_argument("--variants", help="--mosaic: #32 land light strength sets (e.g. A,B,C) in one pass, each into --out/<set>/")
    ap.add_argument("--out", help="--mosaic: write the sunset mosaics here instead of out/sunset (previews)")
    ap.add_argument("--keep-tmp", action="store_true", help="QA: keep the window caches (a re-run skips the render reads)")
    ap.add_argument("--tmp", help="QA: window cache folder (reuse another run's --keep-tmp caches)")
    ap.add_argument("--near", help="QA: x,y,r = only the windows within r px of city px x,y")
    args = ap.parse_args()
    QA["keep_tmp"] = args.keep_tmp
    QA["tmp"] = args.tmp
    QA["near"] = tuple(int(v) for v in args.near.split(",")) if args.near else None
    if not args.district:
        print("20_sunset needs --district")
        return 1
    cfg = load_config()
    if not args.mosaic:
        return pyramid(cfg, args.district, args.force)
    ds = [args.district]
    if args.district == "all":   # the districts the colour city has merged (others would only cost time), config order
        c = cfg["city"]
        sp = path(cfg, "mosaic").parent / "city" / f"{c['name']}_{c['style']}" / "state.json"
        have = json.loads(sp.read_text("utf-8"))["districts"] if sp.exists() else None
        ds = [d for d in c["districts"] if have is None or d in have]
    bad = 0
    for d in ds:
        bad += sunset_mosaic(cfg, d, args.force, args.calc, args.variants.split(",") if args.variants else None,
                             Path(args.out) if args.out else None)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
