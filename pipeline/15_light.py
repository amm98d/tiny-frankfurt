"""Tower + golden-hour light layers for the viewer (#26 mockup): out/tiles/<d>_light/.

From our render passes (out/render/<id>.exr: building ids, normals, light, depth) stitched to MOSAIC px (same crop
as 05_stitch / 09_life) this finds the tall towers (building top > light.tower_min_m) and repaints their pixels of
the live style (light.style, AIC3) as RGBA overlays the viewer draws on top of the map (web/light.js):
  towers_<v>.png   per tower variant (light.towers.<v>): sunlit faces / shade faces / sunlit rim / glass streaks /
                   Commerzbank sky gardens + crown
  golden_<v>.png   per golden variant (light.golden.<v>): gold on sunlit tower glass (semi-transparent, so it sits
                   on any tower variant) ...
  water_<v>.png    ... + gold on the river (1/water_scale res; water = life.json polygons minus the life masks)
  sun_*_sun2.png   ?golden=sun2: one low sun, per-surface warm/cool relight, soft long shadows, smooth river sheen
                   (water_sun2.png); spr_*_sun2_<key>.png = the same light on the hand-made sprites (16_towers)
  ss_*.png         ?sunset=1 (living sun2): walls/roofs cool + one shadow layer per sun state (light.sunset)
  towers_mix.png   ?towers=mix: variant c minus the towers a sprite replaces (and every px under the sprite)
  light.json       bboxes of these images, aviation-light points (tower tops), twinkle points (water + glass),
                   the runtime settings (grade, sizes, blink) for web/light.js
Needs 09_life (life.json + masks) and 10_poi (tower names). --qa writes out/qa/towers_golden/bake_<v>.png crops.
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
from PIL import Image, ImageDraw

from common import ROOT, base_args, load_config, m_per_px, path, render_frame, resolve_squares, view_axes
from shader_style import ROOF, WALL, building_id_image, light_levels, load_passes, neighbour, oklab, oklab_to_rgb8, world_pos

Image.MAX_IMAGE_PIXELS = None
life = importlib.import_module("09_life")   # height_map: Google surface height per mosaic px


# --- render passes -> mosaic px ---------------------------------------------------------------------------------
def occupied_blocks(f: Path, b: int) -> dict[str, Any]:
    """Blocks (b x b image px) with any visible px -> {"size": b, "on": [[bx, by], ...]}: the viewer uploads only these
    as textures (a city-wide tower overlay is mostly transparent: 260 MB of GPU memory for the full box on centre)."""
    a = np.asarray(Image.open(f).convert("RGBA"))[..., 3] > 0
    h, w = a.shape
    ny, nx = -(-h // b), -(-w // b)
    p = np.zeros((ny * b, nx * b), bool)
    p[:h, :w] = a
    on = p.reshape(ny, b, nx, b).any(axis=(1, 3))
    return {"size": b, "on": [[int(x), int(y)] for y, x in zip(*np.nonzero(on))]}


def per_view_files(out_dir: Path, L: dict[str, Any], V: dict[str, Any], force: bool = False) -> None:
    """#27 per-view GPU memory (DECISIONS T38): the viewer never uploads a whole layer. Writes next to <stem>.png:
    <stem>_b/<bx>_<by>.png = the occupied block_px blocks (full res, fetched only while visible + zoomed in),
    <stem>_lo.png = the layer at 1 / lo_factor (premultiplied box filter, like the viewer's old smooth mips; drawn
    zoomed out) and L["view"] = {cell, cells, lo, lo_f, dir}: cells = cell x cell image px squares with visible px (the
    viewer packs only those into small atlas pages). Idempotent: skips files newer than the layer PNG."""
    src = out_dir / L["file"]
    stem, b, c, f = src.stem, L["blocks"]["size"], V["cell_px"], V["lo_factor"]
    bdir, lo_f = out_dir / f"{stem}_b", out_dir / f"{stem}_lo.png"
    im = None
    if force or not lo_f.exists() or lo_f.stat().st_mtime < src.stat().st_mtime or not bdir.exists():
        im = np.asarray(Image.open(src).convert("RGBA"))
        h, w = im.shape[:2]
        bdir.mkdir(exist_ok=True)
        for old in bdir.glob("*.png"):
            old.unlink()
        for bx, by in L["blocks"]["on"]:
            Image.fromarray(im[by * b:min(h, (by + 1) * b), bx * b:min(w, (bx + 1) * b)], "RGBA").save(bdir / f"{bx}_{by}.png", optimize=True)
        # premultiplied box mean over f x f (edge cells: the px that exist), back to straight alpha
        a = im.astype(np.float32)
        a[..., :3] *= a[..., 3:4] / 255
        H, W = -(-h // f) * f, -(-w // f) * f
        pad = np.zeros((H, W, 4), np.float32); pad[:h, :w] = a
        cnt = np.zeros((H, W), np.float32); cnt[:h, :w] = 1
        m = pad.reshape(H // f, f, W // f, f, 4).sum(axis=(1, 3)) / np.maximum(1, cnt.reshape(H // f, f, W // f, f).sum(axis=(1, 3)))[..., None]
        rgb = np.where(m[..., 3:4] > 0, m[..., :3] * 255 / np.maximum(m[..., 3:4], 1e-6), 0)
        Image.fromarray(np.clip(np.round(np.concatenate([rgb, m[..., 3:4]], -1)), 0, 255).astype(np.uint8), "RGBA").save(lo_f, optimize=True)
    if im is None and L.get("view", {}).get("cell") == c and "cells" in L["view"]:
        return
    if im is None:
        im = np.asarray(Image.open(src).convert("RGBA"))
    L["view"] = {"cell": c, "cells": occupied_blocks_a(im[..., 3] > 0, c), "lo": lo_f.name, "lo_f": f, "dir": bdir.name}


def occupied_blocks_a(a: np.ndarray, b: int) -> list[list[int]]:
    h, w = a.shape
    ny, nx = -(-h // b), -(-w // b)
    p = np.zeros((ny * b, nx * b), bool)
    p[:h, :w] = a
    on = p.reshape(ny, b, nx, b).any(axis=(1, 3))
    return [[int(x), int(y)] for y, x in zip(*np.nonzero(on))]


def cut_parts(out_dir: Path, data: dict[str, Any], lc: dict[str, Any], district: str) -> bool:
    """#feedback 2026-12-22: take known bogus tower parts out of finished tower / golden overlays (config light.cut).
    Each point (mosaic px) picks the overlay blob under it (alpha > 0, gaps up to gap_px bridged, within radius_px) and
    clears it, so the map below shows. For overlays baked before google_agree (T33) whose render passes are gone; a full
    15_light run drops these parts itself and then finds nothing to cut. Twinkles on the cut px go too. True = changed."""
    c = lc.get("cut") or {}
    pts, r, gap = (c.get("parts") or {}).get(district) or [], c.get("radius_px", 0), c.get("gap_px", 0)
    changed = False
    for n, L in data["layers"].items():
        if not n.startswith(("towers_", "golden_")) or L.get("scale", 1) != 1:
            continue
        f = out_dir / L["file"]
        im = np.asarray(Image.open(f).convert("RGBA")).copy()
        bx, by = L["box"][:2]
        h, w = im.shape[:2]
        hit = False
        for px, py in pts:
            x, y = px - bx, py - by
            x0, y0, x1, y1 = max(0, x - r), max(0, y - r), min(w, x + r + 1), min(h, y + r + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            a = im[y0:y1, x0:x1, 3] > 0
            reach = morph(a, gap, True)   # bridge small gaps between pieces of the same blob
            seed = np.zeros_like(a)
            sx, sy = x - x0, y - y0
            seed[max(0, sy - gap - 1):sy + gap + 2, max(0, sx - gap - 1):sx + gap + 2] = True
            seed &= reach
            while True:   # flood fill inside reach
                grown = morph(seed, 1, True) & reach
                if grown.sum() == seed.sum():
                    break
                seed = grown
            blob = seed & a
            if blob.any():
                im[y0:y1, x0:x1][blob] = 0
                hit = True
                print(f"  {n}: cut {int(blob.sum())} px at {px},{py}")
                tw = data["twinkles"].get(n[len("golden_"):]) if n.startswith("golden_") else None
                if tw:   # flat x, y, kind triplets
                    keep = [i for i in range(0, len(tw), 3) if not (0 <= tw[i] - bx - x0 < blob.shape[1] and 0 <= tw[i + 1] - by - y0 < blob.shape[0]
                                                                    and blob[tw[i + 1] - by - y0, tw[i] - bx - x0])]
                    data["twinkles"][n[len("golden_"):]] = [v for i in keep for v in tw[i:i + 3]]
        if hit:
            Image.fromarray(im, "RGBA").save(f, optimize=True)
            if L.get("blocks"):
                L["blocks"] = occupied_blocks(f, lc["block_px"])
            changed = True
    return changed


def relight_parts(out_dir: Path, data: dict[str, Any], lc: dict[str, Any], district: str, mosaic: Path) -> None:
    """T77: the sunset base layers (sun_warm_<base>, ss_cool) hold the light of a bogus part too: its faces hide the real
    houses in the render. Inside its outline (config light.cut.sunset: outline, mosaic px) they are cleared and lit again
    by hand: faces = [kind, polygon] on what the map shows there, kind lit (wall / roof side to the sun), half (other roof
    sides), shade (walls away from it). Same steps + ink fade as sun2_layers, so it sits next to real houses."""
    R = ((lc.get("cut") or {}).get("sunset") or {}).get(district)
    if not R or not data.get("sunset"):
        return
    ox, oy = min(p[0] for p in R["outline"]), min(p[1] for p in R["outline"])
    w, h = max(p[0] for p in R["outline"]) + 1 - ox, max(p[1] for p in R["outline"]) + 1 - oy

    def poly(pts: list[list[float]]) -> np.ndarray:
        im = Image.new("1", (w, h), 0)
        ImageDraw.Draw(im).polygon([(x - ox, y - oy) for x, y in pts], fill=1)
        return np.asarray(im, bool)
    inside = poly(R["outline"])
    su = lc["golden"][lc["sunset"]["base"]]["sun2"]
    mos = np.asarray(Image.open(mosaic).convert("RGB").crop((ox, oy, ox + w, oy + h)))
    dk = np.clip((oklab(mos)[..., 0] - su["dark_l"][0]) / (su["dark_l"][1] - su["dark_l"][0]), 0, 1)
    a = {k: np.zeros((h, w), np.float32) for k in ("warm", "cool")}
    for kind, pts in R["faces"]:
        m = poly(pts) & inside
        for k in a:
            a[k][m] = R["alpha"][kind][k]
    a["warm"] *= dk
    for k in a:
        L = data["layers"][data["sunset"][k]]
        f = out_dir / L["file"]
        im = np.asarray(Image.open(f).convert("RGBA")).copy()
        v = im[oy - L["box"][1]:oy - L["box"][1] + h, ox - L["box"][0]:ox - L["box"][0] + w]
        new = flat_layer(a[k], su["cool_hex" if k == "cool" else "warm_hex"], su["levels"])
        if (v[inside] != new[inside]).any():
            v[inside] = new[inside]
            f.unlink()   # may be hard-linked: never write through the link
            Image.fromarray(im, "RGBA").save(f, optimize=True)
            print(f"  {L['file']}: {int(inside.sum())} px lit again ({len(R['faces'])} faces)")


def view_pass(out_dir: Path, data: dict[str, Any], lc: dict[str, Any], force: bool = False) -> bool:
    """per_view_files for the layers light.js draws per view (config light.view.layers prefixes). True = light.json changed."""
    V, before = lc["view"], json.dumps(data["layers"], sort_keys=True)
    for n, L in data["layers"].items():
        if L.get("blocks") and any(n.startswith(p) for p in V["layers"]):
            per_view_files(out_dir, L, V, force)
    return json.dumps(data["layers"], sort_keys=True) != before


def stitch(cfg: dict[str, Any], squares: list[str], origin: list[int], size: list[int], cache: Path, land: bool = False) -> dict[str, np.ndarray]:
    """Per mosaic px (wall + roof px only, window centre wins like 09_life.height_map): building index g (-1 none),
    mat, world z (m), sun share s (0 shade .. 1 full sun), normal xyz, facade coordinate u (m along the wall).
    land (#32 sunset on open land): also every px's class lm, world lx / ly / lz (grid-origin m) and sun share ls."""
    srcs = [path(cfg, "render") / f"{s}.exr" for s in squares]
    key = hashlib.sha1(json.dumps([origin, size, [str(p) for p in srcs], [p.stat().st_mtime for p in srcs if p.exists()], land]).encode()).hexdigest()[:12]
    if cache.exists():
        z = np.load(cache, allow_pickle=False)
        if str(z["key"]) == key:
            return {k: z[k] for k in z.files}
    W, H = size
    out = {"g": np.full((H, W), -1, np.int32), "mat": np.zeros((H, W), np.int8), "z": np.zeros((H, W), np.float32),
           "s": np.zeros((H, W), np.float16), "n": np.zeros((H, W, 3), np.float16), "u": np.zeros((H, W), np.float32)}
    best = np.full((H, W), -1.0, np.float32)
    if land:
        out |= {"lm": np.zeros((H, W), np.int8), "lx": np.full((H, W), np.nan, np.float32), "ly": np.full((H, W), np.nan, np.float32),
                "lz": np.full((H, W), np.nan, np.float32), "ls": np.zeros((H, W), np.float16)}
        best_l = np.full((H, W), -1.0, np.float32)
    gids: dict[str, int] = {}
    amb, sun = light_levels(cfg["render"])
    for s, src in zip(squares, srcs):
        if not src.exists():
            print(f"  {s}: no render EXR")
            continue
        f = render_frame(cfg, s)
        x0, y0, w, h = f["px_window"]
        p = load_passes(src)
        if land:   # every px with depth, window centre wins (row chunks: world_pos is float64)
            ax0, ay0 = x0 - origin[0], y0 - origin[1]
            sx0, sy0, sx1, sy1 = max(0, ax0), max(0, ay0), min(W, ax0 + w), min(H, ay0 + h)
            for r0 in range(sy0, sy1, 512):
                r1 = min(sy1, r0 + 512)
                ys, xs = np.mgrid[r0 - ay0:r1 - ay0, sx0 - ax0:sx1 - ax0]
                ys, xs = ys.ravel(), xs.ravel()
                k = p["depth"][ys, xs] < 1e6
                ys, xs = ys[k], xs[k]
                ty, tx = ys + ay0, xs + ax0
                wt = np.minimum(np.minimum(xs, w - 1 - xs), np.minimum(ys, h - 1 - ys)).astype(np.float32)
                take = wt > best_l[ty, tx]
                ys, xs, ty, tx, wt = ys[take], xs[take], ty[take], tx[take], wt[take]
                P = world_pos(p["depth"], ys, xs, f, cfg)
                best_l[ty, tx] = wt
                out["lm"][ty, tx] = p["mat"][ys, xs]
                out["lx"][ty, tx], out["ly"][ty, tx], out["lz"][ty, tx] = P[:, 0], P[:, 1], P[:, 2]
                out["ls"][ty, tx] = np.clip((p["light"][ys, xs] - amb) / sun, 0, 1.5)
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


def find_towers(A: dict[str, np.ndarray], lc: dict[str, Any], poi: list[dict[str, Any]],
                hm: np.ndarray | None = None) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Tower px = wall/roof px of LoD2 parts whose top is above tower_min_m (opened by open_px: drops stray px).
    hm (Google surface height per px, 09_life.height_map): a part is skipped when the Google mesh - what the live style
    is drawn from - is not that high on most of its px (light.google_agree; #27 hotfix: a 113 m LoD2 part over a church
    in Westend was repainted as a glass tower over the church + trees -> a see-through "ghost" tower).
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
        if hm is not None:
            ga = lc["google_agree"]
            share = float(np.mean(hm[py, px] > A["z"][py, px] - ga["tol_m"]))
            if share < ga["min_share"]:
                print(f"  part {gs[a]} ({b - a} px at {int(np.median(px))},{int(py.min())}): Google agrees on {share:.0%} only, skipped")
                continue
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
    x0, y0, x1, y1 = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) if len(xs) else (0, 0, 1, 1)   # #24: no river -> 1 px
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


# --- golden sun2 (?golden=sun2): one low sun, per-surface relight, river sheen; no glints ---------------------------
def box_blur(a: np.ndarray, r: int) -> np.ndarray:
    """Separable box blur (radius r px, edges clamped), float32."""
    a = a.astype(np.float32)
    if r <= 0:
        return a
    for ax in (0, 1):
        p = np.pad(a, [(r + 1, r) if i == ax else (0, 0) for i in range(2)], mode="edge")
        c = np.cumsum(p, axis=ax, dtype=np.float64)
        n = a.shape[ax]
        hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax)
        lo = np.take(c, np.arange(0, n), axis=ax)
        a = ((hi - lo) / (2 * r + 1)).astype(np.float32)
    return a


def shadow_soft(A: dict[str, np.ndarray], zlo: np.ndarray, su: dict[str, Any], cfg: dict[str, Any],
                az_deg: float, el_deg: float) -> tuple[np.ndarray, np.ndarray]:
    """Ground shadow at one sun (as shadow_masks) + t = 0 at the caster .. 1 after shadow_fade_m of height along
    the shadow (soft fade to the tip). Returns (mask, t) at full res."""
    right, up, _ = (np.array(a) for a in view_axes(cfg))
    m = m_per_px(cfg)
    sc = su["shadow_scale"]
    a = math.radians(az_deg)
    d = -np.array([math.sin(a), math.cos(a), 0.0]) / math.tan(math.radians(el_deg))
    w = np.array([d @ right / m, -(d @ up) / m])
    down = up[2] / m
    H, W = A["g"].shape
    ys, xs = np.nonzero(A["mat"] == ROOF)
    k = (ys % sc == 0) & (xs % sc == 0)
    ys, xs = ys[k], xs[k]
    h = np.minimum(A["z"][ys, xs] - zlo[A["g"][ys, xs]], su["shadow_max_m"]).astype(np.float32)
    k = h > su["shadow_min_m"]
    ys, xs, h = ys[k], xs[k], h[k]
    gy, gx = ys + h * down, xs.astype(np.float32)
    hs, ws = (H + sc - 1) // sc, (W + sc - 1) // sc
    tm = np.full(hs * ws, 2.0, np.float32)
    n = np.ceil(h * np.hypot(*w) / sc).astype(np.int32) + 1
    for c0 in range(0, len(h), 200_000):
        sl = slice(c0, c0 + 200_000)
        rep = np.repeat(np.arange(len(h[sl])), n[sl])
        t = (np.arange(len(rep)) - np.repeat(np.cumsum(n[sl]) - n[sl], n[sl])) / np.maximum(np.repeat(n[sl] - 1, n[sl]), 1)
        hh = h[sl][rep] * t
        px = ((gx[sl][rep] + hh * w[0]) / sc).astype(np.int32)
        py = ((gy[sl][rep] + hh * w[1]) / sc).astype(np.int32)
        ok = (px >= 0) & (px < ws) & (py >= 0) & (py < hs)
        np.minimum.at(tm, py[ok] * ws + px[ok], np.clip(hh[ok] / su["shadow_fade_m"], 0, 1).astype(np.float32))
    tm = tm.reshape(hs, ws)
    mk = tm <= 1
    closed = morph(morph(mk, 1, True), 1, False)   # close pin holes between samples
    p = np.pad(np.where(mk, tm, 2.0), 1, constant_values=2.0)
    nb = np.minimum.reduce([p[1 + dy:hs + 1 + dy, 1 + dx:ws + 1 + dx] for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
    tm = np.where(mk, tm, np.minimum(nb, 1))

    def full(x: np.ndarray) -> np.ndarray:
        return np.repeat(np.repeat(x, sc, 0), sc, 1)[:H, :W]
    return full(closed), full(tm)


def flat_layer(a: np.ndarray, hexc: str, levels: int) -> np.ndarray:
    """Alpha map -> flat-colour RGBA (alpha quantised to `levels` steps: small PNGs)."""
    q = np.round(np.clip(a, 0, 1) * levels) / levels
    im = np.zeros((*a.shape, 4), np.uint8)
    im[..., :3] = hx(hexc).astype(np.uint8)
    im[..., 3] = np.round(q * 255).astype(np.uint8)
    im[q == 0] = 0
    return im


def surface_light(A: dict[str, np.ndarray], mos: np.ndarray, su: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """sun2 per-surface light (no ground): warm + cool alpha on walls (by facing the sun) and roofs (by tilt).
    Returns (warm, cool, render sun share, sun direction)."""
    g, mat = A["g"], A["mat"]
    bld = g >= 0
    wall, roof = bld & (mat == WALL), bld & (mat == ROOF)
    n = A["n"].astype(np.float32)
    s = np.clip(A["s"].astype(np.float32), 0, 1)
    az, el = math.radians(su["azimuth_deg"]), math.radians(su["elevation_deg"])
    sd = np.array([math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el)], np.float32)
    hn = np.maximum(np.hypot(n[..., 0], n[..., 1]), 1e-3)
    fdot = (n[..., 0] * math.sin(az) + n[..., 1] * math.cos(az)) / hn   # walls: -1 away .. 1 square to the sun
    lit = np.clip(fdot, 0, 1) ** su["face_pow"] * s
    lab = oklab(mos)
    dark = np.clip((lab[..., 0] - su["dark_l"][0]) / (su["dark_l"][1] - su["dark_l"][0]), 0, 1)   # dark glass: no brown
    warm = np.zeros(g.shape, np.float32)
    cool = np.zeros(g.shape, np.float32)
    warm[wall] = su["wall_a"] * lit[wall] * dark[wall]
    cool[wall] = su["shade_a"] * np.clip(1 - lit[wall], 0, 1) ** su["shade_pow"]
    rd = n[roof] @ sd - math.sin(el)
    warm[roof] = su["roof_a"] * np.clip(rd / su["roof_full"], 0, 1) * s[roof] * dark[roof]
    cool[roof] = su["roof_cool_a"] * np.clip(-rd / su["roof_full"], 0, 1)
    return warm, cool, s, sd


def sun2_layers(A: dict[str, np.ndarray], mos: np.ndarray, wm: np.ndarray, v: dict[str, Any], lc: dict[str, Any],
                cfg: dict[str, Any]) -> dict[str, Any]:
    """One low sun in the WSW, lit per surface like a game relight, as flat-colour RGBA layers (only alpha varies):
      warm (soft-light): walls by how square they face the sun x render sun share; roofs by tilt towards the sun
                         (lambert at the low sun minus a flat roof's: flat roofs stay neutral, no global tint)
      cool (multiply):   walls facing away / in shade, roofs tilted away, long soft ground shadows (fade to the
                         tip), river in shadow darker + cooler
      water (screen, 1/water_scale res): smooth gold sheen band on the river stretch towards the sun (the sun's
                         screen direction; brightest mid-stream, orange to pale gold), the rest a little warmer.
    No glints, no twinkles, no noise."""
    su = v["sun2"]
    g = A["g"]
    bld = g >= 0
    warm, cool, _, sd = surface_light(A, mos, su)
    zlo = np.full(int(g.max()) + 1, 1e9, np.float32)
    np.minimum.at(zlo, g[bld], A["z"][bld])
    r = cfg["render"]
    old, _ = shadow_soft(A, zlo, su, cfg, r["sun_azimuth_deg"], r["sun_elevation_deg"])
    new, t = shadow_soft(A, zlo, su, cfg, su["azimuth_deg"], su["elevation_deg"])
    ground = ~morph(bld, su["ground_gap_px"], True)
    sh = np.where(old, su["shadow_old_a"], 0.0) + np.where(new & ~old, su["shadow_new_a"] * (1 - su["shadow_fade"] * t), 0.0)
    sh = box_blur(sh, su["shadow_blur_px"])   # soft, painterly edges
    wa = su["water"]
    wsh = box_blur((new | old).astype(np.float32), su["shadow_blur_px"]) * wm
    gnd = ground & ~wm
    cool[gnd] = np.maximum(cool[gnd], sh[gnd])
    cool[wm] = wa["shadow_a"] * wsh[wm]
    out: dict[str, Any] = {"warm": flat_layer(warm, su["warm_hex"], su["levels"]), "cool": flat_layer(cool, su["cool_hex"], su["levels"])}
    # water sheen at 1/water_scale: u = position along the sun's screen direction over the river (1 = sun side)
    sc = lc["water_scale"]
    H, W = wm.shape

    def small(x: np.ndarray) -> np.ndarray:
        return x[:H - H % sc, :W - W % sc].reshape(H // sc, sc, W // sc, sc).mean(axis=(1, 3))
    wsm, shs = small(wm.astype(np.float32)), small(wsh)
    right, up, _ = (np.array(x) for x in view_axes(cfg))
    sx, sy = float(sd @ right), -float(sd @ up)   # sun direction on screen (x right, y down)
    nr = math.hypot(sx, sy)
    yy, xx = np.mgrid[0:wsm.shape[0], 0:wsm.shape[1]].astype(np.float32)
    u = (xx * sx + yy * sy) / nr
    on = wsm > 0
    if on.any():   # #24: a district without river water (north) has no sheen (a = 0 below via wsm)
        u = (u - u[on].min()) / max(float(u[on].max() - u[on].min()), 1e-3)
    band = np.exp(-(((1 - u) - wa["center"]) / wa["width"]) ** 2)   # smooth lobe along the river towards the sun
    mid = np.clip((box_blur(box_blur(wsm, wa["bank_px"] // sc // 2), wa["bank_px"] // sc // 2) - wa["bank_lo"]) / (1 - wa["bank_lo"]), 0, 1)   # 0 bank .. 1 mid-stream
    lit_w = 1 - np.clip(shs, 0, 1)
    sheen = band * (wa["edge_min"] + (1 - wa["edge_min"]) * mid ** wa["mid_pow"]) * lit_w
    sa = wa["peak_a"] * sheen ** wa["gamma"]
    a = np.maximum(wa["base_a"] * lit_w, sa) * wsm
    # colour: warm base tint -> orange edge of the sheen -> pale gold core
    t1 = np.clip(sa / max(wa["base_a"] * 3, 1e-3), 0, 1)[..., None]
    t2 = np.clip(sheen / wa["core_at"], 0, 1)[..., None] ** 2
    rgb = (hx(wa["base_hex"]) * (1 - t1) + hx(wa["edge_hex"]) * t1) * (1 - t2) + hx(wa["core_hex"]) * t2
    q = np.round(np.clip(a, 0, 1) * wa["levels"]) / wa["levels"]
    ys, xs = np.nonzero(q > 0)
    x0, y0, x1, y1 = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) if len(xs) else (0, 0, 1, 1)   # #24: no river -> 1 px, clear
    im = np.zeros((*wsm.shape, 4), np.uint8)
    im[..., :3] = np.clip(rgb + 0.5, 0, 255).astype(np.uint8)
    im[..., 3] = np.round(q * 255).astype(np.uint8)
    im[q == 0] = 0
    out["water"] = im[y0:y1, x0:x1]
    out["water_box"] = [int(x0 * sc), int(y0 * sc), int(x1 * sc), int(y1 * sc)]
    print(f"  sun2: warm {np.mean(out['warm'][..., 3] > 0):.1%} px, cool {np.mean(out['cool'][..., 3] > 0):.1%} px, "
          f"new shadow {np.mean(ground & new & ~old):.1%}, sheen max {sheen.max():.2f}, no glints")
    return out


def sunset_layers(A: dict[str, np.ndarray], mos: np.ndarray, wm: np.ndarray, lc: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """?sunset=1 (living sun2): the sun2 cool layer split in two so the shadows can move:
      cool:        walls + roofs only (same at every sun height)
      shadow_<s>:  ground + river shadows per sun state (light.sunset.states: same azimuth, lower sun = longer
                   shadows), cropped to their box. The viewer cross-fades the states by sun progress.
    Warm, river sheen and sprite light are the base variant's (sun2) layers. Returns {name: (rgba, box)}."""
    S = lc["sunset"]
    su = lc["golden"][S["base"]]["sun2"]
    g = A["g"]
    bld = g >= 0
    _, cool, _, _ = surface_light(A, mos, su)
    out: dict[str, Any] = {"cool": flat_layer(cool, su["cool_hex"], su["levels"])}
    zlo = np.full(int(g.max()) + 1, 1e9, np.float32)
    np.minimum.at(zlo, g[bld], A["z"][bld])
    r = cfg["render"]
    old, _ = shadow_soft(A, zlo, su, cfg, r["sun_azimuth_deg"], r["sun_elevation_deg"])
    ground = ~morph(bld, su["ground_gap_px"], True)
    gnd = ground & ~wm
    for name, st in S["states"].items():
        s2 = {**su, **st}
        new, t = shadow_soft(A, zlo, s2, cfg, s2["azimuth_deg"], s2["elevation_deg"])
        sh = np.where(old, su["shadow_old_a"], 0.0) + np.where(new & ~old, su["shadow_new_a"] * (1 - su["shadow_fade"] * t), 0.0)
        sh = box_blur(sh, su["shadow_blur_px"])
        a = np.zeros(g.shape, np.float32)
        a[gnd] = sh[gnd]
        a[wm] = su["water"]["shadow_a"] * (box_blur((new | old).astype(np.float32), su["shadow_blur_px"]) * wm)[wm]
        k = S["shadow_store_scale"]   # smooth shadows: stored at 1/k res (block mean), drawn nearest
        H, W = a.shape
        a = np.pad(a, ((0, -H % k), (0, -W % k))).reshape((H + -H % k) // k, k, (W + -W % k) // k, k).mean(axis=(1, 3))
        im = flat_layer(a, su["cool_hex"], su["levels"])
        ys, xs = np.nonzero(im[..., 3])
        bx = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1] if len(xs) else [0, 0, 1, 1]
        out[f"shadow_{name}"] = (im[bx[1]:bx[3], bx[0]:bx[2]], [c * k for c in bx])
        print(f"  sunset {name}: el {s2['elevation_deg']} deg, shadow {np.mean(new & ~old & ground):.1%} px")
    return out


def sprite_sun2(cfg: dict[str, Any], tdir: Path, keys: list[str], s2: dict[str, Any], su: dict[str, Any]) -> dict[str, Any]:
    """sun2 light on the hand-made sprites (?towers=mix): sprite px are flat tones [lit, mid, shade] of
    tower_sprites.materials (drawn with the render sun = sun2 azimuth) -> warm / cool alpha per tone level.
    Ground-patch px (refilled old tower) take the full-map layers' alpha. Returns per key: warm, cool RGBA + box."""
    tj = tdir / "towers.json"
    if not tj.exists():
        return {}
    td = json.loads(tj.read_text("utf-8"))
    pal, lvl = [], []
    for m in cfg["tower_sprites"]["materials"].values():
        for i, tones in enumerate(m["tones"]):
            for h in tones:
                pal.append(hx(h))
                lvl.append(i)
    pal.append(hx(cfg["tower_sprites"]["outline"]["hex"]))   # outline: level 3 (alpha = 4th entry, usually 0)
    lvl.append(3)
    for vc in cfg["tower_sprites"].get("variants", {}).values():   # sprite variants (mix2): their tones, streak + rim (lit), outline
        for m in vc.get("materials", {}).values():
            for i, tones in enumerate(m.get("tones", [])):
                pal += [hx(h) for h in tones]
                lvl += [i] * len(tones)
            if m.get("streak"):
                pal.append(hx(m["streak"]["hex"])); lvl.append(0)
        if vc.get("rim"):
            pal.append(hx(vc["rim"]["hex"])); lvl.append(0)
        if vc.get("outline"):
            pal.append(hx(vc["outline"]["hex"])); lvl.append(3)
    pal_a, lvl_a = np.array(pal, np.float32), np.array(lvl)
    sp = su["sprite"]
    out: dict[str, Any] = {}
    for L in td["layers"]:
        key = Path(L["file"]).stem
        if key not in keys:
            continue
        im = np.asarray(Image.open(tdir / L["file"]).convert("RGBA"))
        x0, y0, x1, y1 = L["box"]
        on = im[..., 3] > 0
        d = np.linalg.norm(im[..., None, :3].astype(np.float32) - pal_a, axis=-1)
        level = lvl_a[d.argmin(-1)]
        surf = on & (d.min(-1) <= sp["match_max"])
        patch = on & ~surf
        res: dict[str, Any] = {"box": L["box"], "on": on}
        for part in ("warm", "cool"):
            a = np.zeros(on.shape, np.float32)
            a[surf] = np.array(sp[part], np.float32)[level[surf]]
            a[patch] = s2[part][y0:y1, x0:x1, 3][patch] / 255.0
            res[part] = flat_layer(a, su[f"{part}_hex"], su["levels"])
        print(f"  sun2 sprite {key}: {int(surf.sum())} surface px, {int(patch.sum())} patch px")
        out[key] = res
    return out


def soft_light(b: np.ndarray, s: np.ndarray) -> np.ndarray:
    d = np.where(b <= 0.25, ((16 * b - 12) * b + 4) * b, np.sqrt(b))
    return np.where(s <= 0.5, b - (1 - 2 * s) * b * (1 - b), b + (2 * s - 1) * (d - b))


def composite(base: np.ndarray, im: np.ndarray, blend: str) -> np.ndarray:
    """numpy copy of the canvas blend (QA bakes): base RGB uint8, im RGBA uint8."""
    b, c, a = base / 255.0, im[..., :3] / 255.0, im[..., 3:] / 255.0
    r = (b * c if blend == "multiply" else soft_light(b, c) if blend == "soft-light" else 1 - (1 - b) * (1 - c)
         if blend == "screen" else c)
    return np.clip((b * (1 - a) + r * a) * 255 + 0.5, 0, 255).astype(np.uint8)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--qa", action="store_true", help="also write tower crops to out/qa/towers_golden/")
    ap.add_argument("--view-only", action="store_true", help="#27: only the per-view files of an existing light.json (no render passes)")
    args = ap.parse_args()
    if not args.district:
        print("15_light needs --district")
        return 1
    cfg = load_config()
    lc = cfg["light"]
    tiles = path(cfg, "tiles")
    out_dir = tiles / f"{args.district}_light"
    out_json = out_dir / "light.json"
    if args.view_only:   # no mosaic / render passes needed (feedback 2026-12-22: those are gone for the old areas)
        data = json.loads(out_json.read_text("utf-8"))
        relight_parts(out_dir, data, lc, args.district, path(cfg, "mosaic") / f"{args.district}_{cfg['city']['style']}.tif")
        if cut_parts(out_dir, data, lc, args.district) | view_pass(out_dir, data, lc, args.force):
            out_json.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), "utf-8")
        print(f"{out_json}: per-view files up to date")
        return 0
    meta_f = path(cfg, "mosaic") / f"{args.district}_{lc['style']}.json"
    meta = json.loads(meta_f.read_text("utf-8"))
    origin, size, squares = meta["origin_px"], meta["size_px"], meta["squares"]
    life_dir = tiles / f"{args.district}_life"
    poi_f = tiles / f"{args.district}_ui" / "poi.json"
    key = hashlib.sha1(json.dumps([lc, origin, size, squares, cfg["seed"], cfg["tower_sprites"]["materials"],
                                 cfg["tower_sprites"].get("variants")], sort_keys=True).encode()).hexdigest()[:12]
    srcs = [Path(__file__), meta_f, life_dir / "life.json", poi_f, tiles / f"{args.district}_towers" / "towers.json",
            *(path(cfg, "render") / f"{s}.exr" for s in squares), *(ROOT / "out" / "google" / f"{s}_depth.exr" for s in squares)]
    newest = max(p.stat().st_mtime for p in srcs if p.exists())
    if (out_json.exists() and not args.force and not args.qa and out_json.stat().st_mtime > newest
            and json.loads(out_json.read_text("utf-8")).get("key") == key):
        data = json.loads(out_json.read_text("utf-8"))
        if cut_parts(out_dir, data, lc, args.district) | view_pass(out_dir, data, lc):   # #27: per-view files only (cheap; no render passes)
            out_json.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), "utf-8")
            print(f"  {out_json}: per-view files written")
        print(f"skip {out_json} (up to date)")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    seed = cfg["seed"]
    A = stitch(cfg, squares, origin, size, path(cfg, "mosaic") / f"{args.district}_light_aov.npz")
    poi = json.loads(poi_f.read_text("utf-8"))["labels"]
    hm, _ = life.height_map(cfg, squares, origin, size)
    towers, tid = find_towers(A, lc, poi, hm)
    del hm
    print(f"  {len(towers)} towers: {', '.join(t['name'] for t in towers if not t['name'].startswith('part'))}")
    mos = np.asarray(Image.open(path(cfg, "mosaic") / f"{args.district}_{lc['style']}.tif").convert("RGB"))
    tw = Tw(A, tid, towers, mos, lc)
    suns = {name: sun_layers(A, mos, v, lc, cfg, seed) for name, v in lc["golden"].items() if v.get("sun")}
    wm = water_mask(life_dir, size)
    suns2 = {name: sun2_layers(A, mos, wm, v, lc, cfg) for name, v in lc["golden"].items() if v.get("sun2")}
    sunset = sunset_layers(A, mos, wm, lc, cfg) if lc.get("sunset") else None
    del A
    tdir = tiles / f"{args.district}_towers"   # hand-made sprites (16_towers) for ?towers=mix
    sprites = json.loads((tdir / "towers.json").read_text("utf-8"))["layers"] if (tdir / "towers.json").exists() else []
    box = [int(tw.xs.min()), int(tw.ys.min()), int(tw.xs.max()) + 1, int(tw.ys.max()) + 1] if len(tw.xs) else [0, 0, 1, 1]   # #24: no towers
    data: dict[str, Any] = {"v": 1, "key": key, "district": args.district, "style": lc["style"], "size": size, "layers": {},
                            "twinkles": {}, "towers_cfg": {}, "golden_cfg": {}, "light": lc["lights"], "twinkle": lc["twinkle"]}
    lights = [[t["top"][0], t["top"][1] + 1, t["name"]] for t in towers if t["z"] > lc["lights"]["min_m"]]
    for name, v in lc["towers"].items():
        f = f"towers_{name}.png"
        if v.get("base"):   # mix: another variant's look, minus the towers a sprite replaces (and every px under a sprite)
            rgba = tower_overlay(tw, towers, {**lc["towers"][v["base"]], **{k: x for k, x in v.items() if k not in ("base", "skip", "sprites")}}, lc, seed)
            rgba[np.isin(tw.t, [i for i, t in enumerate(towers) if t["name"] in v["skip"]]), 3] = 0
            img = to_image(tw, rgba, box)
            a = np.asarray(img).copy()
            for L in sprites:
                if Path(L["file"]).stem not in v["sprites"]:
                    continue
                sa = np.asarray(Image.open(tdir / L["file"]).convert("RGBA"))[..., 3] > 0
                sx0, sy0 = L["box"][0] - box[0], L["box"][1] - box[1]
                ys, xs = np.nonzero(sa)
                ys, xs = ys + sy0, xs + sx0
                k = (ys >= 0) & (xs >= 0) & (ys < a.shape[0]) & (xs < a.shape[1])
                a[ys[k], xs[k]] = 0
            img = Image.fromarray(a, "RGBA")
        else:
            img = to_image(tw, tower_overlay(tw, towers, v, lc, seed), box)
        img.save(out_dir / f, optimize=True)
        data["layers"][f"towers_{name}"] = {"file": f, "box": box, "scale": 1}
        data["towers_cfg"][name] = {"label": v["label"], "lights": v["lights"], "glow": bool(v.get("lights_glow")),
                                    "sprites": v.get("sprites", [])}
        if v.get("skip"):   # own aviation lights (the sprite brings its own mast light)
            data["towers_cfg"][name]["pts"] = [l[:2] for l in lights if l[2] not in v["skip"]]
    rng = np.random.default_rng(seed)
    for name, v in lc["golden"].items():
        if name in suns2:   # sun2: cool (multiply) + warm (soft-light) full map, smooth river sheen; no twinkles
            S2, su = suns2[name], v["sun2"]
            for part in ("cool", "warm"):
                f = f"sun_{part}_{name}.png"
                Image.fromarray(S2[part], "RGBA").save(out_dir / f, optimize=True)
                data["layers"][f"sun_{part}_{name}"] = {"file": f, "box": [0, 0, size[0], size[1]], "scale": 1, "blend": su[f"{part}_blend"]}
            fw = f"water_{name}.png"
            Image.fromarray(S2["water"], "RGBA").save(out_dir / fw, optimize=True)
            data["layers"][f"water_{name}"] = {"file": fw, "box": S2["water_box"], "scale": lc["water_scale"], "blend": su["water"]["blend"]}
            # the same light on the sprites (drawn after them, only with a sprite variant)
            keys = sorted({k for t in lc["towers"].values() for k in t.get("sprites", [])})
            for key, R in sprite_sun2(cfg, tdir, keys, S2, su).items():
                for part in ("cool", "warm"):
                    f = f"spr_{part}_{name}_{key}.png"
                    Image.fromarray(R[part], "RGBA").save(out_dir / f, optimize=True)
                    data["layers"][f"spr_{part}_{name}_{key}"] = {"file": f, "box": R["box"], "scale": 1, "blend": su[f"{part}_blend"],
                                                                 "sprite": key}
            data["twinkles"][name] = []
            data["golden_cfg"][name] = {"label": v["label"], "grade": None, "haze": None}
            continue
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
    if sunset:   # ?sunset=1: own cool (walls + roofs) + shadow states; warm / sheen / sprite light from the base variant
        S = lc["sunset"]
        Image.fromarray(sunset["cool"], "RGBA").save(out_dir / "ss_cool.png", optimize=True)
        data["layers"]["ss_cool"] = {"file": "ss_cool.png", "box": [0, 0, size[0], size[1]], "scale": 1, "blend": "multiply"}
        for name in S["states"]:
            im, sbox = sunset[f"shadow_{name}"]
            Image.fromarray(im, "RGBA").save(out_dir / f"ss_shadow_{name}.png", optimize=True)
            data["layers"][f"ss_shadow_{name}"] = {"file": f"ss_shadow_{name}.png", "box": sbox, "scale": S["shadow_store_scale"], "blend": "multiply"}
        b = S["base"]
        data["sunset"] = {k: x for k, x in S.items() if k not in ("states", "base", "shadow_store_scale")} | {
            "cool": "ss_cool", "shadows": [f"ss_shadow_{n}" for n in S["states"]], "warm": f"sun_warm_{b}", "water": f"water_{b}",
            "spr_cool": [k for k in data["layers"] if k.startswith(f"spr_cool_{b}_")],
            "spr_warm": [k for k in data["layers"] if k.startswith(f"spr_warm_{b}_")]}
    data["lights"] = [l[:2] for l in lights]
    data["towers"] = [{k: t[k] for k in ("name", "z", "top")} for t in towers if not t["name"].startswith("part")]
    cut_parts(out_dir, data, lc, args.district)
    for L in data["layers"].values():   # hotfix 2026-11-13: GPU memory scales with what is drawn, not with the box
        L["blocks"] = occupied_blocks(out_dir / L["file"], lc["block_px"])
    view_pass(out_dir, data, lc, force=True)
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
            if name in suns or name in suns2:   # sun: whole map (half size) + the tower box at full res
                rgb = mos
                for part in ("cool", "warm"):
                    L = data["layers"][f"sun_{part}_{name}"]
                    rgb = composite(rgb, np.asarray(Image.open(out_dir / L["file"])), L["blend"])
                if name in suns2:   # + the river sheen (upscaled, nearest)
                    L = data["layers"][f"water_{name}"]
                    wx0, wy0, wx1, wy1 = L["box"]
                    wi = np.asarray(Image.open(out_dir / L["file"]).resize((wx1 - wx0, wy1 - wy0), Image.NEAREST))
                    rgb = rgb.copy()
                    rgb[wy0:wy1, wx0:wx1] = composite(rgb[wy0:wy1, wx0:wx1], wi, L["blend"])
                Image.fromarray(rgb[y0:y1, x0:x1]).save(qa / f"bake_golden_{name}.png")
                Image.fromarray(rgb).reduce(2).save(qa / f"bake_golden_{name}_map.png")
                continue
            Image.alpha_composite(base, Image.open(out_dir / f"golden_{name}.png")).save(qa / f"bake_golden_{name}.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
