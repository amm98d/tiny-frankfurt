"""Tower + golden-hour light layers for the viewer (#26 mockup): out/tiles/<d>_light/.

From our render passes (out/render/<id>.exr: building ids, normals, light, depth) stitched to MOSAIC px (same crop
as 05_stitch / 09_life) this finds the tall towers (building top > light.tower_min_m) and repaints their pixels of
the live style (light.style, AIC3) as RGBA overlays the viewer draws on top of the map (web/light.js):
  towers_<v>.png   per tower variant (light.towers.<v>): sunlit faces / shade faces / sunlit rim / glass streaks /
                   Commerzbank sky gardens + crown
  golden_<v>.png   per golden variant (light.golden.<v>): gold on sunlit tower glass (semi-transparent, so it sits
                   on any tower variant) ...
  water_<v>.png    ... + gold on the river (1/water_scale res; water = life.json polygons minus the life masks)
  light.json       bboxes of these images, aviation-light points (tower tops), twinkle points (water + glass),
                   the runtime settings (grade, sizes, blink) for web/light.js
Needs 09_life (life.json + masks) and 10_poi (tower names). --qa writes out/qa/towers_golden/bake_<v>.png crops.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from common import base_args, load_config, m_per_px, path, render_frame, resolve_squares, view_axes
from shader_style import ROOF, WALL, building_id_image, light_levels, load_passes, neighbour, oklab, oklab_to_rgb8, world_pos

Image.MAX_IMAGE_PIXELS = None


# --- render passes -> mosaic px ---------------------------------------------------------------------------------
def stitch(cfg: dict[str, Any], squares: list[str], origin: list[int], size: list[int], cache: Path) -> dict[str, np.ndarray]:
    """Per mosaic px (wall + roof px only, window centre wins like 09_life.height_map): building index g (-1 none),
    mat, world z (m), sun share s (0 shade .. 1 full sun), normal xyz, facade coordinate u (m along the wall)."""
    srcs = [path(cfg, "render") / f"{s}.exr" for s in squares]
    key = hashlib.sha1(json.dumps([origin, size, [str(p) for p in srcs], [p.stat().st_mtime for p in srcs if p.exists()]]).encode()).hexdigest()[:12]
    if cache.exists():
        z = np.load(cache, allow_pickle=False)
        if str(z["key"]) == key:
            return {k: z[k] for k in z.files}
    W, H = size
    out = {"g": np.full((H, W), -1, np.int32), "mat": np.zeros((H, W), np.int8), "z": np.zeros((H, W), np.float32),
           "s": np.zeros((H, W), np.float16), "n": np.zeros((H, W, 3), np.float16), "u": np.zeros((H, W), np.float32)}
    best = np.full((H, W), -1.0, np.float32)
    gids: dict[str, int] = {}
    amb, sun = light_levels(cfg["render"])
    for s, src in zip(squares, srcs):
        if not src.exists():
            print(f"  {s}: no render EXR")
            continue
        f = render_frame(cfg, s)
        x0, y0, w, h = f["px_window"]
        p = load_passes(src)
        bi = building_id_image(p, fill=0)   # exact ids only: blended edge px can take a far-off id ...
        same = sum((neighbour(bi, dy, dx) == bi).astype(np.int8) for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)))
        bi = np.where(same >= 2, bi, 0)     # ... and a blend can hit another id exactly: keep ids a neighbour shares
        m = ((p["mat"] == WALL) | (p["mat"] == ROOF)) & (bi > 0)
        ax0, ay0 = x0 - origin[0], y0 - origin[1]
        ys, xs = np.nonzero(m)
        ty, tx = ys + ay0, xs + ax0
        k = (tx >= 0) & (tx < W) & (ty >= 0) & (ty < H)
        ys, xs, ty, tx = ys[k], xs[k], ty[k], tx[k]
        wt = np.minimum(np.minimum(xs, w - 1 - xs), np.minimum(ys, h - 1 - ys)).astype(np.float32)
        take = wt > best[ty, tx]
        ys, xs, ty, tx, wt = ys[take], xs[take], ty[take], tx[take], wt[take]
        P = world_pos(p["depth"], ys, xs, f, cfg)
        nrm = p["normal"][ys, xs]
        txy = np.stack([-nrm[:, 1], nrm[:, 0]], -1)
        txy /= np.maximum(np.linalg.norm(txy, axis=1, keepdims=True), 1e-6)
        table = p["bid_gids"]
        gi = np.array([gids.setdefault(str(table[i]), len(gids)) for i in range(len(table))], np.int32)
        best[ty, tx] = wt
        out["g"][ty, tx] = gi[bi[ys, xs]]
        out["mat"][ty, tx] = p["mat"][ys, xs]
        out["z"][ty, tx] = P[:, 2]
        out["s"][ty, tx] = np.clip((p["light"][ys, xs] - amb) / sun, 0, 1.5)
        out["n"][ty, tx] = nrm
        out["u"][ty, tx] = P[:, 0] * txy[:, 0] + P[:, 1] * txy[:, 1]
        print(f"  {s}: {take.sum()} px")
    out["gids"] = np.array(sorted(gids, key=gids.get))
    out["key"] = np.array(key)
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez(cache, **out)
    return out


def morph(m: np.ndarray, n: int, grow: bool) -> np.ndarray:
    for _ in range(n):
        p = np.pad(m, 1, constant_values=not grow)
        nb = [p[1:-1, 1:-1], p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]]
        m = np.logical_or.reduce(nb) if grow else np.logical_and.reduce(nb)
    return m


def find_towers(A: dict[str, np.ndarray], lc: dict[str, Any], poi: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Tower px = wall/roof px of LoD2 parts whose top is above tower_min_m (opened by open_px: drops stray px).
    Parts are grouped into towers by the nearest tall landmark label (poi.json, within name_max_px of the part's
    top), else one tower per part. Returns the towers (top px, box, name) and a tower index per px (-1 none)."""
    g = A["g"]
    ok = g >= 0
    zmax = np.full(int(g.max()) + 1, -1e9, np.float32)
    np.maximum.at(zmax, g[ok], A["z"][ok])
    tall = ok & (zmax[np.maximum(g, 0)] > lc["tower_min_m"])
    tall = morph(morph(tall, lc["open_px"], False), lc["open_px"], True) & tall
    labels = [l for l in poi if l.get("z", 0) > lc["tower_min_m"]]
    ys, xs = np.nonzero(tall)
    gs = g[ys, xs]
    order = np.argsort(gs, kind="stable")
    ys, xs, gs = ys[order], xs[order], gs[order]
    cuts = np.flatnonzero(np.diff(gs)) + 1
    groups: dict[str, list[np.ndarray]] = {}
    for a, b in zip(np.r_[0, cuts], np.r_[cuts, len(gs)]):
        if b - a < lc["part_min_px"]:
            continue
        py, px = ys[a:b], xs[a:b]
        top = (float(np.median(px)), float(py.min()))
        name, best = f"part {gs[a]}", 1e9
        for l in labels:
            d = float(np.hypot(l["x"] - top[0], l["y"] - top[1]))
            inside = px.min() - 10 <= l["x"] <= px.max() + 10 and 0 <= top[1] - l["y"] <= lc["name_above_px"]
            if (d < lc["name_max_px"] or inside) and d < best:
                name, best = l["n"], d
        groups.setdefault(name, []).append(np.arange(a, b))
    tid = np.full(g.shape, -1, np.int16)
    towers = []
    for name, idx in groups.items():
        k = np.concatenate(idx)
        py, px = ys[k], xs[k]
        if len(k) < lc["tower_min_px"]:
            continue
        i = int(np.argmin(py))
        tid[py, px] = len(towers)
        towers.append({"name": name, "z": round(float(A["z"][py, px].max()), 1), "top": [int(px[i]), int(py[i])],
                       "box": [int(px.min()), int(py.min()), int(px.max()) + 1, int(py.max()) + 1], "px": int(len(k))})
    return towers, tid


# --- overlays ----------------------------------------------------------------------------------------------------
def hx(h: str) -> np.ndarray:
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], np.float32)


def h01(a: np.ndarray, seed: int) -> np.ndarray:
    """Cheap integer hash -> [0, 1)."""
    x = (a.astype(np.int64) * 374761393 + seed * 668265263) & 0xFFFFFFFF
    x = ((x ^ (x >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((x ^ (x >> 16)) & 0xFFFF) / 65536.0


class Tw:
    """Tower px features (flat arrays over the tower px)."""

    def __init__(self, A: dict[str, np.ndarray], tid: np.ndarray, towers: list[dict[str, Any]], mos: np.ndarray, lc: dict[str, Any]) -> None:
        self.ys, self.xs = np.nonzero(tid >= 0)
        ys, xs = self.ys, self.xs
        self.t = tid[ys, xs].astype(np.int32)
        self.wall = A["mat"][ys, xs] == WALL
        self.s = A["s"][ys, xs].astype(np.float32)
        self.z = A["z"][ys, xs]
        self.u = A["u"][ys, xs]
        n = A["n"][ys, xs].astype(np.float32)
        self.az = np.degrees(np.arctan2(n[:, 0], n[:, 1])) % 360   # facade normal azimuth (0 = north)
        self.lit = self.wall & (self.s > lc["lit_s"])
        self.shade = self.wall & (self.s < lc["shade_s"])
        self.lab = oklab(mos[ys, xs])
        ztop = np.array([t["z"] for t in towers], np.float32)
        zlo = np.full(len(towers), 1e9, np.float32)
        np.minimum.at(zlo, self.t, self.z)
        self.zr = np.clip((self.z - zlo[self.t]) / np.maximum(ztop[self.t] - zlo[self.t], 1), 0, 1)   # 0 bottom .. 1 top
        self.ztop = ztop[self.t]
        self.litm = np.zeros(tid.shape, bool)
        self.litm[ys[self.lit], xs[self.lit]] = True

    def rim(self, r: int) -> np.ndarray:
        """Sunlit wall px within r px of anything else (shade face, roof, sky, other building): corners + silhouette."""
        inner = morph(self.litm, r, False)
        return self.litm[self.ys, self.xs] & ~inner[self.ys, self.xs]


def commerz_parts(tw: Tw, towers: list[dict[str, Any]], lc: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Commerzbank: sky-garden px (4-storey bands, a different floor set on each of its 3 facades) + crown px."""
    cz = lc["commerzbank"]
    ids = [i for i, t in enumerate(towers) if t["name"] == cz["name"]]
    on = np.isin(tw.t, ids) & tw.wall
    garden = np.zeros(len(tw.t), bool)
    crown = np.zeros(len(tw.t), bool)
    if on.any():
        face = np.floor(((tw.az - tw.az[on].min()) % 360) / 120).astype(int) % 3
        floor = (tw.z - np.percentile(tw.z[on], 1)) / cz["storey_m"]
        for f, starts in enumerate(cz["gardens"]):
            for s0 in starts:
                garden |= on & (face == f) & (floor >= s0) & (floor < s0 + cz["garden_floors"])
        crown = on & (tw.z > tw.ztop - cz["crown_m"])
    return garden, crown


def tower_overlay(tw: Tw, towers: list[dict[str, Any]], v: dict[str, Any], lc: dict[str, Any], seed: int) -> np.ndarray:
    """RGBA (n, 4) for tower px: repainted colour (opaque) where it changes."""
    lab = tw.lab.copy()
    dl = np.zeros(len(lab), np.float32)
    db = np.zeros(len(lab), np.float32)
    if v.get("dark_lift"):
        d = v["dark_lift"]
        dk = tw.wall & (lab[:, 0] < d["below_l"])
        L = lab[dk, 0]
        dl[dk] += d["lo"] + L * (d["below_l"] - d["lo"]) / d["below_l"] - L
        db[dk] += d["b"]
    dl[tw.lit] += v["lit_l"]
    db[tw.lit] += v["lit_b"]
    dl[tw.shade] += v["shade_l"]
    db[tw.shade] += v["shade_b"]
    dl[~tw.wall] += v["roof_l"]
    if v.get("streaks"):
        st = v["streaks"]
        q = tw.u / st["period_m"]
        k = np.floor(q).astype(np.int64) + tw.t * 7919
        inb = (q - np.floor(q)) < st["width_m"] / st["period_m"]
        a, b = st["len"]
        ln = a + (b - a) * h01(k, seed + 1)
        z0 = h01(k, seed) * (1 - ln)
        on = tw.lit & inb & (tw.zr >= z0) & (tw.zr <= z0 + ln)
        fade = 1 - np.abs((tw.zr - z0) / np.maximum(ln, 1e-3) * 2 - 1)   # brightest mid-streak
        dl[on] += st["l"] * (0.4 + 0.6 * fade[on])
    rim = tw.rim(v["rim_px"]) if v["rim_px"] else np.zeros(len(lab), bool)
    dl[rim] = np.maximum(dl[rim], v["rim_l"])
    lab[:, 0] = np.clip(lab[:, 0] + dl, 0, 1)
    lab[:, 2] += db
    rgb = oklab_to_rgb8(np.clip(lab, [0, -0.4, -0.4], [1, 0.4, 0.4])).reshape(-1, 3).astype(np.float32)
    garden, crown = commerz_parts(tw, towers, lc)
    cz = lc["commerzbank"]
    if v["gardens"]:
        g = garden
        rgb[g] = rgb[g] * (1 - v["gardens"]) + hx(cz["garden_hex"]) * v["gardens"] * (0.7 + 0.3 * tw.s[g, None].clip(0, 1))
    if v["crown"]:
        c = crown
        rgb[c] = rgb[c] * (1 - v["crown"]) + hx(cz["crown_hex"]) * v["crown"] * (0.75 + 0.25 * tw.s[c, None].clip(0, 1))
    out = np.zeros((len(lab), 4), np.uint8)
    out[:, :3] = np.clip(rgb, 0, 255)
    changed = (np.abs(dl) > 1e-4) | (np.abs(db) > 1e-4) | (garden & (v["gardens"] > 0)) | (crown & (v["crown"] > 0))
    out[changed, 3] = 255
    return out


def golden_overlay(tw: Tw, v: dict[str, Any], lc: dict[str, Any], seed: int) -> np.ndarray:
    """RGBA (n, 4) gold on tower glass: sunlit faces (more higher up), rim, lit-window dots; violet on shade faces."""
    G = lc["gold_hex"]
    n = len(tw.t)
    rgb = np.zeros((n, 3), np.float32)
    a = np.zeros(n, np.float32)
    rgb[tw.lit] = hx(G["lit"])
    a[tw.lit] = v["lit_a"] * (0.6 + 0.4 * tw.zr[tw.lit])
    rgb[tw.shade] = hx(G["shade"])
    a[tw.shade] = v["shade_a"]
    rim = tw.rim(3)
    rgb[rim] = hx(G["hi"])
    a[rim] = v["rim_a"]
    st = lc["commerzbank"]["storey_m"]
    cell = np.floor(tw.u / 2.5).astype(np.int64) * 1009 + np.floor(tw.z / st).astype(np.int64) * 7 + tw.t * 104729
    row = (tw.z / st - np.floor(tw.z / st)) < 0.35
    win = tw.wall & row & (h01(cell, seed + 5) < v["window_share"])
    rgb[win] = hx(G["hi"])
    a[win] = v["window_a"]
    out = np.zeros((n, 4), np.uint8)
    out[:, :3] = rgb
    out[:, 3] = np.clip(a * 255, 0, 255)
    return out


def to_image(tw: Tw, rgba: np.ndarray, box: list[int]) -> Image.Image:
    x0, y0, x1, y1 = box
    im = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
    im[tw.ys - y0, tw.xs - x0] = rgba
    return Image.fromarray(im, "RGBA")


# --- water -------------------------------------------------------------------------------------------------------
def water_mask(life_dir: Path, size: list[int]) -> np.ndarray:
    """River px seen from above: life.json water polygons minus the occlusion mask and bridge decks."""
    d = json.loads((life_dir / "life.json").read_text("utf-8"))
    W, H = size
    im = Image.new("1", (W, H), 0)
    dr = ImageDraw.Draw(im)
    for r in d["water"]:
        a = np.array(r, float).reshape(-1, 2)
        dr.polygon([(x - 0.5, y - 0.5) for x, y in a], fill=1)
    m = np.asarray(im, bool).copy()
    for key, pre in (("mask", "mask"), ("decks", "deck")):
        cp = d[key]["chunk"]
        for cx, cy in d[key]["chunks"]:
            ch = np.asarray(Image.open(life_dir / f"{pre}_{cx}_{cy}.png").convert("RGBA"))[:, :, 3] > 0
            m[cy * cp:cy * cp + ch.shape[0], cx * cp:cx * cp + ch.shape[1]] &= ~ch
    return m


def water_overlay(wm: np.ndarray, v: dict[str, Any], lc: dict[str, Any], seed: int) -> tuple[Image.Image, list[int], np.ndarray]:
    """Gold tint + horizontal sparkle dashes on the river at 1/water_scale res. Returns image, box (map px), dash mask."""
    sc = lc["water_scale"]
    H, W = wm.shape
    small = wm[:H - H % sc, :W - W % sc].reshape(H // sc, sc, W // sc, sc).all(axis=(1, 3))
    ys, xs = np.nonzero(small)
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    sm = small[y0:y1, x0:x1]
    h, w = sm.shape
    rng = np.random.default_rng(seed)
    dash = np.zeros_like(sm)
    n = int(sm.sum() * v["dash_share"] / np.mean(lc["dash_len_px"]))
    cy, cx = rng.integers(0, h, n), rng.integers(0, w, n)
    ln = rng.integers(lc["dash_len_px"][0], lc["dash_len_px"][1] + 1, n)
    for y, x, l in zip(cy, cx, ln):
        if sm[y, x]:
            dash[y, x:x + l] = True
    dash &= sm
    G = lc["gold_hex"]
    im = np.zeros((h, w, 4), np.uint8)
    im[sm, :3] = hx(G["water"])
    im[sm, 3] = int(v["water_a"] * 255)
    im[dash, :3] = hx(G["dash"])
    im[dash, 3] = int(v["dash_a"] * 255)
    return Image.fromarray(im, "RGBA"), [int(x0 * sc), int(y0 * sc), int(x1 * sc), int(y1 * sc)], dash


# --- golden sun (?golden=sun): warm sun-facing walls, cool shade, longer shadows -----------------------------------
def shadow_masks(A: dict[str, np.ndarray], zlo: np.ndarray, su: dict[str, Any], cfg: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Ground shadow of the buildings in screen px at the render sun (baked in the map) and at the golden sun.
    Each roof px (height h above its building's lowest px) casts the segment ground-below -> shadow tip; segments are
    splatted on a 1/scale grid. Returns (old, new) bool masks at full res."""
    right, up, _ = (np.array(a) for a in view_axes(cfg))
    m = m_per_px(cfg)
    sc = su["shadow_scale"]

    def tip(az: float, el: float) -> np.ndarray:   # screen px per m of height: ground-below -> shadow point
        a = math.radians(az)
        d = -np.array([math.sin(a), math.cos(a), 0.0]) / math.tan(math.radians(el))
        return np.array([d @ right / m, -(d @ up) / m])
    r = cfg["render"]
    w_old, w_new = tip(r["sun_azimuth_deg"], r["sun_elevation_deg"]), tip(su["azimuth_deg"], su["elevation_deg"])
    down = up[2] / m   # screen px down per m from a px to the ground below it
    H, W = A["g"].shape
    ys, xs = np.nonzero(A["mat"] == ROOF)
    k = (ys % sc == 0) & (xs % sc == 0)
    ys, xs = ys[k], xs[k]
    h = np.minimum(A["z"][ys, xs] - zlo[A["g"][ys, xs]], su["shadow_max_m"]).astype(np.float32)
    k = h > su["shadow_min_m"]
    ys, xs, h = ys[k], xs[k], h[k]
    gy, gx = ys + h * down, xs.astype(np.float32)
    hs, ws = (H + sc - 1) // sc, (W + sc - 1) // sc
    out = []
    for w in (w_old, w_new):
        mk = np.zeros((hs, ws), bool)
        n = np.ceil(h * np.hypot(*w) / sc).astype(np.int32) + 1   # samples per segment (<= 1 cell apart)
        for c0 in range(0, len(h), 200_000):
            sl = slice(c0, c0 + 200_000)
            rep = np.repeat(np.arange(len(h[sl])), n[sl])
            t = (np.arange(len(rep)) - np.repeat(np.cumsum(n[sl]) - n[sl], n[sl])) / np.maximum(np.repeat(n[sl] - 1, n[sl]), 1)
            hh = h[sl][rep] * t
            px = ((gx[sl][rep] + hh * w[0]) / sc).astype(np.int32)
            py = ((gy[sl][rep] + hh * w[1]) / sc).astype(np.int32)
            ok = (px >= 0) & (px < ws) & (py >= 0) & (py < hs)
            mk[py[ok], px[ok]] = True
        mk = morph(morph(mk, 1, True), 1, False)   # close pin holes between samples
        out.append(np.repeat(np.repeat(mk, sc, 0), sc, 1)[:H, :W])
    return out[0], out[1]


def sun_layers(A: dict[str, np.ndarray], mos: np.ndarray, v: dict[str, Any], lc: dict[str, Any], cfg: dict[str, Any],
               seed: int) -> tuple[np.ndarray, np.ndarray, list[list[int]]]:
    """Golden sun as two flat-colour RGBA images (full map): warm (soft-light, lit walls facing the low sun + a little
    on sun-facing roofs) and cool (multiply: shade walls, deeper baked shadows, longer new shadows on the ground).
    Alpha is quantised (small PNGs). Also glint points on sunlit glass."""
    su = v["sun"]
    g, mat = A["g"], A["mat"]
    bld = g >= 0
    wall, roof = bld & (mat == WALL), bld & (mat == ROOF)
    n = A["n"].astype(np.float32)
    s = np.clip(A["s"].astype(np.float32), 0, 1)
    az, el = math.radians(su["azimuth_deg"]), math.radians(su["elevation_deg"])
    sd = np.array([math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el)], np.float32)
    hn = np.hypot(n[..., 0], n[..., 1])
    face = np.clip((n[..., 0] * math.sin(az) + n[..., 1] * math.cos(az)) / np.maximum(hn, 1e-3), 0, 1) ** su["face_pow"]
    warm = np.zeros(g.shape, np.float32)
    warm[wall] = su["wall_a"] * face[wall] * s[wall]
    pitch = roof & (n[..., 2] < su["roof_nz_max"])   # flat roofs stay neutral (a warm cast over the whole map)
    warm[pitch] = su["roof_a"] * np.clip(n[pitch] @ sd, 0, 1) * s[pitch]
    lab = oklab(mos)
    warm *= np.clip((lab[..., 0] - su["dark_l"][0]) / (su["dark_l"][1] - su["dark_l"][0]), 0, 1)   # dark glass: no brown
    cool = np.zeros(g.shape, np.float32)
    cool[wall] = su["shade_a"] * (1 - face[wall] * s[wall])
    zlo = np.full(int(g.max()) + 1, 1e9, np.float32)
    np.minimum.at(zlo, g[bld], A["z"][bld])
    old, new = shadow_masks(A, zlo, su, cfg)
    ground = ~morph(bld, su["ground_gap_px"], True)
    cool[ground & old] = su["shadow_old_a"]
    cool[ground & new & ~old] = su["shadow_new_a"]
    lv = su["levels"]
    out = []
    for a, h in ((warm, su["warm_hex"]), (cool, su["cool_hex"])):
        q = np.round(np.clip(a, 0, 1) * lv) / lv
        im = np.zeros((*g.shape, 4), np.uint8)
        im[..., :3] = hx(h).astype(np.uint8)
        im[..., 3] = np.round(q * 255).astype(np.uint8)
        im[q == 0] = 0
        out.append(im)
    # glints: dark glass px on strongly lit walls, at most one per cell, a hash picks per_mpx of the map
    gl = su["glints"]
    cand = wall & (face * s > gl["lit_min"]) & (lab[..., 0] < gl["l_max"]) & (lab[..., 2] < gl["b_max"])
    ys, xs = np.nonzero(cand)
    cell = (ys // gl["cell_px"]).astype(np.int64) * 100003 + xs // gl["cell_px"]
    _, first = np.unique(cell, return_index=True)
    rng = np.random.default_rng(seed + 7)
    pick = rng.choice(first, min(len(first), int(g.size / 1e6 * gl["per_mpx"])), replace=False)
    pts = [[int(xs[i]), int(ys[i]), 1] for i in pick]
    print(f"  sun: warm {np.mean(out[0][..., 3] > 0):.1%} px, cool {np.mean(out[1][..., 3] > 0):.1%} px, "
          f"new shadow {np.mean(ground & new & ~old):.1%}, {len(pts)} glints of {len(first)} cells")
    return out[0], out[1], pts


def soft_light(b: np.ndarray, s: np.ndarray) -> np.ndarray:
    d = np.where(b <= 0.25, ((16 * b - 12) * b + 4) * b, np.sqrt(b))
    return np.where(s <= 0.5, b - (1 - 2 * s) * b * (1 - b), b + (2 * s - 1) * (d - b))


def composite(base: np.ndarray, im: np.ndarray, blend: str) -> np.ndarray:
    """numpy copy of the canvas blend (QA bakes): base RGB uint8, im RGBA uint8."""
    b, c, a = base / 255.0, im[..., :3] / 255.0, im[..., 3:] / 255.0
    r = b * c if blend == "multiply" else soft_light(b, c) if blend == "soft-light" else c
    return np.clip((b * (1 - a) + r * a) * 255 + 0.5, 0, 255).astype(np.uint8)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="also write tower crops to out/qa/towers_golden/")
    args = ap.parse_args()
    if not args.district:
        print("15_light needs --district")
        return 1
    cfg = load_config()
    lc = cfg["light"]
    meta_f = path(cfg, "mosaic") / f"{args.district}_{lc['style']}.json"
    meta = json.loads(meta_f.read_text("utf-8"))
    origin, size, squares = meta["origin_px"], meta["size_px"], meta["squares"]
    tiles = path(cfg, "tiles")
    out_dir = tiles / f"{args.district}_light"
    life_dir = tiles / f"{args.district}_life"
    poi_f = tiles / f"{args.district}_ui" / "poi.json"
    key = hashlib.sha1(json.dumps([lc, origin, size, squares, cfg["seed"]], sort_keys=True).encode()).hexdigest()[:12]
    out_json = out_dir / "light.json"
    srcs = [Path(__file__), meta_f, life_dir / "life.json", poi_f, *(path(cfg, "render") / f"{s}.exr" for s in squares)]
    newest = max(p.stat().st_mtime for p in srcs if p.exists())
    if (out_json.exists() and not args.force and not args.qa and out_json.stat().st_mtime > newest
            and json.loads(out_json.read_text("utf-8")).get("key") == key):
        print(f"skip {out_json} (up to date)")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    seed = cfg["seed"]
    A = stitch(cfg, squares, origin, size, path(cfg, "mosaic") / f"{args.district}_light_aov.npz")
    poi = json.loads(poi_f.read_text("utf-8"))["labels"]
    towers, tid = find_towers(A, lc, poi)
    print(f"  {len(towers)} towers: {', '.join(t['name'] for t in towers if not t['name'].startswith('part'))}")
    mos = np.asarray(Image.open(path(cfg, "mosaic") / f"{args.district}_{lc['style']}.tif").convert("RGB"))
    tw = Tw(A, tid, towers, mos, lc)
    suns = {name: sun_layers(A, mos, v, lc, cfg, seed) for name, v in lc["golden"].items() if v.get("sun")}
    del A
    box = [int(tw.xs.min()), int(tw.ys.min()), int(tw.xs.max()) + 1, int(tw.ys.max()) + 1]
    data: dict[str, Any] = {"v": 1, "key": key, "district": args.district, "style": lc["style"], "size": size, "layers": {},
                            "twinkles": {}, "towers_cfg": {}, "golden_cfg": {}, "light": lc["lights"], "twinkle": lc["twinkle"]}
    for name, v in lc["towers"].items():
        f = f"towers_{name}.png"
        to_image(tw, tower_overlay(tw, towers, v, lc, seed), box).save(out_dir / f, optimize=True)
        data["layers"][f"towers_{name}"] = {"file": f, "box": box, "scale": 1}
        data["towers_cfg"][name] = {"label": v["label"], "lights": v["lights"], "glow": bool(v.get("lights_glow"))}
    wm = water_mask(life_dir, size)
    rng = np.random.default_rng(seed)
    for name, v in lc["golden"].items():
        if name in suns:   # sun: full-map flat-colour layers with their own canvas blend (cool first, then warm)
            for part, im, blend in (("cool", suns[name][1], v["sun"]["cool_blend"]), ("warm", suns[name][0], v["sun"]["warm_blend"])):
                f = f"sun_{part}_{name}.png"
                Image.fromarray(im, "RGBA").save(out_dir / f, optimize=True)
                data["layers"][f"sun_{part}_{name}"] = {"file": f, "box": [0, 0, size[0], size[1]], "scale": 1, "blend": blend}
        else:
            f = f"golden_{name}.png"
            to_image(tw, golden_overlay(tw, v, lc, seed), box).save(out_dir / f, optimize=True)
            data["layers"][f"golden_{name}"] = {"file": f, "box": box, "scale": 1}
        wim, wbox, dash = water_overlay(wm, v, lc, seed)
        fw = f"water_{name}.png"
        wim.save(out_dir / fw, optimize=True)
        data["layers"][f"water_{name}"] = {"file": fw, "box": wbox, "scale": lc["water_scale"]}
        # twinkles (flat x, y, kind): on the water dashes (kind 0) + sunlit glass rim px (kind 1)
        n = int(wm.sum() / 1e6 * v["twinkle_per_mpx"])
        dy, dx = np.nonzero(dash)
        pick = rng.choice(len(dy), min(n, len(dy)), replace=False)
        sc = lc["water_scale"]
        pts = [[int(wbox[0] + dx[i] * sc + 1), int(wbox[1] + dy[i] * sc), 0] for i in pick]
        if v["glass_twinkles"]:
            rim = np.nonzero(tw.rim(3))[0]
            pts += [[int(tw.xs[i]), int(tw.ys[i]), 1] for i in rng.choice(rim, min(v["glass_twinkles"], len(rim)), replace=False)]
        if name in suns:
            pts += suns[name][2]
        data["twinkles"][name] = [c for p in pts for c in p]
        data["golden_cfg"][name] = {"label": v["label"], "grade": v.get("grade"), "haze": v.get("haze")}
    data["lights"] = [[t["top"][0], t["top"][1] + 1] for t in towers if t["z"] > lc["lights"]["min_m"]]
    data["towers"] = [{k: t[k] for k in ("name", "z", "top")} for t in towers if not t["name"].startswith("part")]
    out_json.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), "utf-8")
    tot = sum(p.stat().st_size for p in out_dir.iterdir())
    print(f"  wrote {out_dir} ({tot / 1024:.0f} KB), {len(data['lights'])} aviation lights")
    if args.qa:
        qa = path(cfg, "qa") / "towers_golden"
        qa.mkdir(parents=True, exist_ok=True)
        x0, y0, x1, y1 = box
        base = Image.fromarray(mos[y0:y1, x0:x1]).convert("RGBA")
        for name in lc["towers"]:
            Image.alpha_composite(base, Image.open(out_dir / f"towers_{name}.png")).save(qa / f"bake_towers_{name}.png")
        for name in lc["golden"]:
            if name in suns:   # sun: whole map (half size) + the tower box at full res
                rgb = mos
                for part in ("cool", "warm"):
                    L = data["layers"][f"sun_{part}_{name}"]
                    rgb = composite(rgb, np.asarray(Image.open(out_dir / L["file"])), L["blend"])
                Image.fromarray(rgb[y0:y1, x0:x1]).save(qa / f"bake_golden_{name}.png")
                Image.fromarray(rgb).reduce(2).save(qa / f"bake_golden_{name}_map.png")
                continue
            Image.alpha_composite(base, Image.open(out_dir / f"golden_{name}.png")).save(qa / f"bake_golden_{name}.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
