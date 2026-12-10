"""Pixel-art look from Blender render passes (T30). Pure numpy + PIL, no Blender.

Input: the multi-part EXR from blender/render_square.py (albedo, diffuse light, normal, depth,
surface class AOV). Output: styled sRGB image. Every step is per pixel or a small fixed window,
and pixel blocks are aligned to the GLOBAL image grid, so overlapping squares get identical pixels
(seams stay invisible). Variant settings live in config style.variants.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import OpenEXR
from PIL import Image, ImageFilter

from common import ROOT, data_root, view_axes

GROUND, ROOF, WALL, TREE, ROOFOBJ, STREET = 1, 2, 3, 4, 5, 6  # MAT_INDEX in blender/render_square.py (ROOFOBJ: AOV ro, STREET: AOV so)
LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
Passes = dict[str, np.ndarray]


def load_passes(exr: Path) -> Passes:
    """albedo (H,W,3) linear, light (H,W) linear lum, normal (H,W,3) world, depth (H,W) m, mat (H,W) int."""
    ch: dict[str, np.ndarray] = {}
    with OpenEXR.File(str(exr), separate_channels=True) as f:
        for part in f.parts:  # Blender 5 writes one part per pass
            for k, v in part.channels.items():
                ch[k.split(".", 1)[1]] = v.pixels.astype(np.float32)

    def rgb(name: str, keys: str = "RGB") -> np.ndarray:
        return np.stack([ch[f"{name}.{c}"] for c in keys], -1)

    out = {
        "albedo": rgb("Diffuse Color"),
        "light": rgb("Diffuse Direct") @ LUMA,
        "normal": rgb("Normal", "XYZ"),
        "depth": ch["Depth.Z"],
        "mat": np.rint(ch["mat.X"]).astype(np.int8),
    }
    for name in ("fh", "ft", "fk", "fs"):  # T33 + T38 facade AOVs (wall pixels only), missing in older EXRs
        if f"{name}.X" in ch:
            out[name] = ch[f"{name}.X"]
    if "ro.X" in ch:  # T37 rooftop objects: mat = roof + ro = 1 (class ROOFOBJ set in stylize)
        out["ro"] = ch["ro.X"]
    if "so.X" in ch:  # T39 street objects: mat = ground + so = 1 (class STREET set in stylize)
        out["so"] = ch["so.X"]
    if "bh.X" in ch:  # T56 building id = bh * 1024 + bl (walls + roofs), gid table next to the EXR
        out["bid"] = ch["bh.X"] * 1024 + ch["bl.X"]
        f = exr.with_name(exr.stem + "_bid.json")
        if f.exists():
            out["bid_gids"] = np.array(json.loads(f.read_text("utf-8")))
    return out


# --- T56: real per-building colours (Google 3D Tiles, pipeline/google_colours.py) --------------------


def building_id_image(p: Passes, fill: int = 2) -> np.ndarray:
    """Per-pixel building id (int, 0 = none). Anti-aliased (non-integer) wall/roof pixels take the neighbour id
    nearest their blended value = the building covering most of the pixel (T57: same answer in every square,
    whatever the per-square id numbering -> no colour seams)."""
    f = p["bid"]
    ids = np.rint(f).astype(np.int64)
    exact = np.abs(f - ids) < 0.01
    out = np.where(exact, ids, 0)
    bld = (p["mat"] == ROOF) | (p["mat"] == WALL)
    for _ in range(fill):
        hole = bld & (out == 0)
        if not hole.any():
            break
        best = np.zeros_like(out)
        dist = np.full(f.shape, np.inf, np.float32)
        for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            nb = neighbour(out, dy, dx)
            d = np.where(nb > 0, np.abs(nb - f), np.inf)
            take = d < dist
            best, dist = np.where(take, nb, best), np.where(take, d, dist)
        out = np.where(hole, best, out)
    return out


def google_grade(lab: np.ndarray, sh: dict[str, Any], part: str) -> np.ndarray:
    """Per-building Oklab colour transform (n, 3) for one part. G (google_colour.shader): L gain/add, ab shift,
    chroma gain + floor. GP (google_colour.vivid, T57) adds: cool/lavender hues at low chroma damped towards grey,
    mauve hues rotated towards brick red, L contrast around a pivot, soft chroma lift for tinted colours + cap."""
    lab = lab.astype(np.float64).copy()
    tp = sh[part]
    c = np.hypot(lab[:, 1], lab[:, 2])
    h = np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360
    if "cool" in sh:  # left-over sky cast: cool hues with little chroma -> greyer (real slate keeps some blue)
        co = sh["cool"]
        m = (h >= co["hue"][0]) & (h <= co["hue"][1])
        k = np.where(m, co["damp"] * np.clip(1 - c / co["c_max"], 0, 1), 0)
        c = np.where(m, np.minimum(c * (1 - k), co["c_cap"]), c)
    if "magenta" in sh:  # blue haze on red tile reads mauve: rotate towards the warm target hue
        mg = sh["magenta"]
        m = (h >= mg["hue"][0]) & (h <= mg["hue"][1])
        d = ((mg["to"] - h + 180) % 360) - 180
        h = np.where(m, h + d * mg["strength"], h)
    lab[:, 1], lab[:, 2] = c * np.cos(np.radians(h)), c * np.sin(np.radians(h))
    cool = np.zeros(len(lab), bool) if "cool" not in sh else (h >= sh["cool"]["hue"][0]) & (h <= sh["cool"]["hue"][1])
    cool = cool[:, None]
    if "l_contrast" in tp:
        lab[:, 0] = tp["l_pivot"] + (lab[:, 0] - tp["l_pivot"]) * tp["l_contrast"]
    lab[:, 0] = lab[:, 0] * tp["l_gain"] + tp["l_add"]
    if "l_range" in tp:  # contrast must not turn dark sandstone black or flat roofs white
        lab[:, 0] = np.clip(lab[:, 0], *tp["l_range"])
    lab[:, 1:] += np.array(tp["ab_shift"])  # white balance: Google haze / sky cast
    c = np.linalg.norm(lab[:, 1:], axis=1, keepdims=True)
    c2 = np.maximum(c * tp["chroma_gain"], tp["chroma_min"]) if "chroma_min" in tp else c * tp["chroma_gain"]
    if "chroma_add" in tp:  # tinted colours get a lift, near-grey ones (slate, concrete) stay grey
        lo, hi = tp["chroma_c"]
        s = np.clip((c - lo) / (hi - lo), 0, 1)
        c2 = c2 + np.where(cool, 0, tp["chroma_add"]) * s * s * (3 - 2 * s)
    if "chroma_max" in tp:
        c2 = np.minimum(c2, np.where(cool, sh["cool"]["c_cap"], tp["chroma_max"]))
    lab[:, 1:] *= np.where(c > 1e-6, c2 / np.maximum(c, 1e-6), 1.0)
    lab[:, 0] = np.clip(lab[:, 0], 0, 1)
    return lab


def google_table(gc: dict[str, Any], square: str, wb: float) -> dict[str, dict[str, np.ndarray]] | None:
    """gid -> {part: Oklab}. Merged over all squares (T57, google_colour.merge file) if it exists, else this square's own <square>_colours.json (T56). wb = share of the per-square cast removed (merged only)."""
    d = data_root() / gc["dir"]
    mf = d / gc["merge"]["file"] if gc.get("merge", {}).get("enabled") else None
    if mf and mf.exists():
        out = {}  # also used by squares without own Google image: buildings reaching in from a neighbour
        for g, e in json.loads(mf.read_text("utf-8"))["buildings"].items():
            r = {}
            for part in ("wall", "roof"):
                if part in e:
                    raw = np.array(e[part])
                    r[part] = raw + wb * (np.array(e[f"{part}_wb"]) - raw)
            out[g] = r
        return out
    f = d / f"{square}_colours.json"
    if not f.exists():
        return None
    return {g: {part: lab_hex([e[part]])[0] for part in ("wall", "roof") if e.get(part)}
            for g, e in json.loads(f.read_text("utf-8"))["buildings"].items()}


def google_override(p: Passes, frame: dict[str, Any], cfg: dict[str, Any], mode: Any = True) -> dict[str, np.ndarray]:
    """T56 variant G / T57 GP: per-pixel Oklab colour (NaN = keep invented) for walls ('gwall') and roofs ('groof').

    Colours per building gid (google_table: merged over squares, or this square's file), then google_grade with
    google_colour.shader (G) or google_colour.vivid (mode "vivid", GP), optional pull to the nearest invented wall
    colour, quantized to an Oklab grid (few distinct colours, pixel-art). Missing file / ids -> {} (= plain B).
    """
    gc = cfg["google_colour"]
    sh = gc["vivid"] if mode == "vivid" else gc["shader"]
    table = google_table(gc, frame["square"], sh.get("wb", 0.0)) if "bid" in p and "bid_gids" in p else None
    if table is None:
        print(f"google colours: no colours for {frame['square']} or no building id pass, G = B here")
        return {}
    gids = p["bid_gids"]
    ids = np.clip(building_id_image(p), 0, len(gids) - 1)
    out: dict[str, np.ndarray] = {}
    wall_lab = lab_hex(wall_hexes(cfg)) if cfg.get("facades", {}).get("enabled") else None
    for part, key, cls in (("wall", "gwall", WALL), ("roof", "groof", ROOF)):
        if not sh[f"{part}s"]:
            continue
        lut = np.full((len(gids), 3), np.nan, np.float32)
        have = [(i, table[g][part]) for i, g in enumerate(gids) if g in table and part in table[g]]
        if not have:
            continue
        idx = np.array([i for i, _ in have])
        lab = google_grade(np.array([v for _, v in have]), sh, part)
        if part == "wall" and wall_lab is not None and sh["wall_pull"] > 0:
            near = wall_lab[((lab[:, None] - wall_lab[None]) ** 2).sum(-1).argmin(1)]
            lab = lab * (1 - sh["wall_pull"]) + near * sh["wall_pull"]
        lab[:, 0] = np.clip(np.round(lab[:, 0] / sh["l_step"]) * sh["l_step"], 0, 1)
        lab[:, 1:] = np.round(lab[:, 1:] / sh["ab_step"]) * sh["ab_step"]
        lut[idx] = lab
        img = lut[ids]
        img[p["mat"] != cls] = np.nan
        if part == "wall" and not sh["towers"] and "fk" in p:  # glass towers: Google colour = sky reflection, keep ours
            tw = np.array([st["tower"] is not None for st in style_table(cfg)] + [False])
            k = np.rint(p["fk"]).astype(np.int64) - 1
            img[tw[np.where((k >= 0) & (k < len(tw) - 1), k, -1)]] = np.nan
        out[key] = img
    return out


def srgb(c: np.ndarray) -> np.ndarray:
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def hex_rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


# --- pixelate (global grid) -----------------------------------------------------------------


def block_pad(frame: dict[str, Any], shape: tuple[int, int], f: int) -> tuple[int, int, int, int]:
    """Padding (top, left, bottom, right) so blocks of f px sit on the global grid (multiples of f)."""
    x0, y0, _, _ = frame["px_window"]
    h, w = shape
    top, left = y0 % f, x0 % f
    return top, left, (-(top + h)) % f, (-(left + w)) % f


def downsample(p: Passes, frame: dict[str, Any], f: int) -> Passes:
    if f == 1:
        return p
    t, l, b, r = block_pad(frame, p["depth"].shape, f)

    def blocks(a: np.ndarray) -> np.ndarray:
        pad = [(t, b), (l, r)] + [(0, 0)] * (a.ndim - 2)
        a = np.pad(a, pad, mode="edge")
        h, w = a.shape[0] // f, a.shape[1] // f
        return a.reshape(h, f, w, f, *a.shape[2:]).swapaxes(1, 2).reshape(h, w, f * f, *a.shape[2:])

    out = {k: blocks(p[k]).mean(2) for k in ("albedo", "light", "depth", "normal")}
    out["normal"] /= np.maximum(np.linalg.norm(out["normal"], axis=-1, keepdims=True), 1e-6)
    m = blocks(p["mat"])
    counts = np.stack([(m == c).sum(2) for c in (GROUND, ROOF, WALL, TREE, ROOFOBJ, STREET)], -1)
    out["mat"] = (counts.argmax(-1) + 1).astype(np.int8)  # majority class per block
    return out


def upsample(img: np.ndarray, frame: dict[str, Any], shape: tuple[int, int], f: int) -> np.ndarray:
    if f == 1:
        return img
    t, l, _, _ = block_pad(frame, shape, f)
    big = img.repeat(f, 0).repeat(f, 1)
    return big[t : t + shape[0], l : l + shape[1]]


# --- shading --------------------------------------------------------------------------------


def light_levels(render: dict[str, Any]) -> tuple[float, float]:
    """(ambient, sun on flat ground) in the diffuse-light pass, from render config.

    EEVEE: world light = strength * luminance(world colour); sun on a surface = strength * cos / pi.
    Checked on x21_y16: shadowed ground 0.507, lit ground 1.407 (= 0.507 + 0.900).
    """
    amb = render["world_strength"] * float(np.array(render["world_rgb"], np.float32) @ LUMA)
    sun = render["sun_strength"] * math.sin(math.radians(render["sun_elevation_deg"])) / math.pi
    return amb, sun


def adjust(albedo_lin: np.ndarray, v: dict[str, Any]) -> np.ndarray:
    """White balance / saturation / contrast / brightness on the photo albedo, in sRGB; returns linear."""
    c = srgb(albedo_lin) * np.array(v["photo_gain"], np.float32)  # white balance: DOP20 is hazy blue
    grey = (c @ LUMA)[..., None]
    c = grey + (c - grey) * v["saturation"]
    c = (c - 0.5) * v["contrast"] + 0.5
    return linear(np.clip(c * v["brightness"], 0, 1))


def snap_roofs(albedo_lin: np.ndarray, mat: np.ndarray, roof_hex: list[str]) -> np.ndarray:
    """Replace each roof colour by the nearest of a few stylized roof colours (sRGB distance)."""
    if not roof_hex:
        return albedo_lin
    pal = np.array([hex_rgb(h) for h in roof_hex], np.float32) / 255
    roof = mat == ROOF
    c = srgb(albedo_lin[roof])
    idx = ((c[:, None, :] - pal[None]) ** 2).sum(-1).argmin(1)
    out = albedo_lin.copy()
    out[roof] = linear(pal[idx])
    return out


def shade(p: Passes, v: dict[str, Any], render: dict[str, Any]) -> np.ndarray:
    """Toon-shaded colour, linear RGB."""
    amb, sun = light_levels(render)
    s = np.clip((p["light"] - amb) / sun, 0, v["light_max"])  # 0 = shadow, 1 = sunlit flat ground
    if v["bands"]:
        s = np.round(s * v["bands"]) / v["bands"]
    lit = v["ambient"] + (1 - v["ambient"]) * s
    shadow = np.clip(1 - s, 0, 1)[..., None]
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * shadow  # shadow colour
    if v.get("ground"):  # T34: photo colours already done by vivid_albedo()
        alb = p["albedo"]
    else:
        own = (WALL, TREE, ROOFOBJ, STREET, GROUND) if v.get("osm_ground") else (WALL, TREE, ROOFOBJ, STREET)  # T36: OSM ground keeps its config colours
        keep = np.isin(p["mat"], own)[..., None]  # walls + trees keep their config colour, only photo colours are boosted
        alb = snap_roofs(np.where(keep, p["albedo"], adjust(p["albedo"], v)), p["mat"], v["roof_palette"])
    return alb * lit[..., None] * tint


# --- T34: vivid ground (lawn / street / water) + roofs -------------------------------------


def box_mean(a: np.ndarray, mask: np.ndarray, r: int) -> np.ndarray:
    """Mean of a (H,W,C) over the (2r+1)^2 window, only over mask pixels (integral image)."""
    if r <= 0:
        return a
    w = mask.astype(np.float64)[..., None]

    def boxsum(x: np.ndarray) -> np.ndarray:
        c = np.pad(x, ((r + 1, r), (r + 1, r), (0, 0))).cumsum(0).cumsum(1)
        k = 2 * r + 1
        return c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]

    return (boxsum(a.astype(np.float64) * w) / np.maximum(boxsum(w), 1e-9)).astype(np.float32)


def in_polygons(xy: np.ndarray, polys: list[np.ndarray]) -> np.ndarray:
    """Even-odd point-in-polygon for (N,2) points; any polygon counts."""
    inside = np.zeros(len(xy), bool)
    x, y = xy[:, 0], xy[:, 1]
    for poly in polys:
        hit = np.zeros(len(xy), bool)
        for (x1, y1), (x2, y2) in zip(poly, np.roll(poly, -1, 0)):
            cross = (y1 > y) != (y2 > y)
            xc = x1 + (y - y1) * (x2 - x1) / ((y2 - y1) if y2 != y1 else 1e-12)
            hit ^= cross & (x < xc)
        inside |= hit
    return inside


def water_zone(p: Passes, ground: np.ndarray, frame: dict[str, Any], cfg: dict[str, Any]) -> np.ndarray:
    """Ground pixels inside a config water zone (polygons in EPSG:25832, world pos from depth)."""
    zones = cfg.get("water", {}).get("zones", {})
    out = np.zeros(ground.shape, bool)
    if not zones:
        return out
    ys, xs = np.nonzero(ground)
    g = cfg["grid"]
    xy = world_pos(p["depth"], ys, xs, frame, cfg)[:, :2] + (g["origin_x"], g["origin_y"])
    out[ys, xs] = in_polygons(xy, [np.array(z, np.float64) for z in zones.values()])
    return out


def lab_of(rgb01: np.ndarray) -> np.ndarray:
    return oklab(rgb01 * 255)


def lab_to_lin(lab: np.ndarray) -> np.ndarray:
    return linear(oklab_to_rgb8(lab).astype(np.float32) / 255)


def vivid_albedo(p: Passes, frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> np.ndarray:
    """T34 photo colours (linear albedo): ground split into water / lawn / street, each remapped in Oklab
    to a fixed target colour (lightness keeps a bit of the photo: L = target + (L - ref) * keep);
    roofs get their own white balance + saturation. Walls + trees unchanged.

    Classes come from the photo blurred over ground pixels only (no speckle); water also needs the config
    zone. Fixed numbers only (no per-image stats), so every square gives the same colours.
    """
    gv, alb = v["ground"], p["albedo"].copy()
    ground = p["mat"] == GROUND
    raw = srgb(p["albedo"])
    c = raw * np.array(gv["photo_gain"], np.float32)
    blur = box_mean(raw, ground, gv["blur_px"])  # classes from the raw photo (gain would make greys look green)
    lum = blur @ LUMA
    exg = (2 * blur[..., 1] - blur[..., 0] - blur[..., 2]) / np.maximum(blur.sum(-1), 1e-3)
    wv = gv["water"]
    blue = blur[..., 2] - blur[..., 0]  # DOP20 water: blue-grey (b > r), lawn: b ~ r
    water = water_zone(p, ground, frame, cfg) & (lum < wv["lum_max"]) & (exg < wv["exg_max"]) & (blue > wv["blue_min"])
    lc = gv["canopy"]
    l1 = (raw @ LUMA)[..., None]
    var = box_mean(l1**2, ground, lc["std_px"])[..., 0] - box_mean(l1, ground, lc["std_px"])[..., 0] ** 2
    green = ground & ~water & (exg > gv["lawn"]["exg_min"])
    canopy = green & ((lum < lc["lum_max"]) | (var > lc["std_min"] ** 2))  # dark or rough green = photo tree tops
    lawn = green & ~canopy
    street = ground & ~water & ~green
    mix = np.clip(c * gv["smooth"] + box_mean(c, ground, gv["blur_px"]) * (1 - gv["smooth"]), 0, 1)  # smooth = share of sharp photo kept
    if lc["fill_px"]:  # paint photo canopy over with the lawn or paving around it (whichever is more)
        r = lc["fill_px"]
        wl = box_mean(lawn[..., None].astype(np.float32), ground, r)[..., 0]
        ws = box_mean(street[..., None].astype(np.float32), ground, r)[..., 0]
        fill = canopy & (wl + ws >= lc["min_around"])  # else (big park canopy): stays lawn
        to_street = fill & (ws > wl * lc["street_bias"])
        to_lawn = fill & ~to_street
        mix[to_street] = box_mean(c, street, r)[to_street]
        mix[to_lawn] = box_mean(c, lawn, r)[to_lawn]
        street |= to_street
    lawn = green & ~street
    src = lab_of(mix)

    def remap(mask: np.ndarray, t: dict[str, Any]) -> None:
        """L = target + (L - l_ref) * l_keep; a,b = target + photo a,b * chroma_keep."""
        lab = src[mask]
        tgt = lab_of(np.array(hex_rgb(t["hex"]), np.float32) / 255)
        lab[:, 0] = tgt[0] + (lab[:, 0] - t["l_ref"]) * t["l_keep"]
        lab[:, 1:] = tgt[1:] + lab[:, 1:] * t["chroma_keep"]
        alb[mask] = lab_to_lin(lab)

    remap(water, wv)
    remap(lawn, gv["lawn"])
    remap(street, gv["street"])
    alb[p["mat"] == ROOF] = roof_colours(p["albedo"][p["mat"] == ROOF], v["roofs"])
    return alb


def roof_colours(albedo_lin: np.ndarray, rv: dict[str, Any]) -> np.ndarray:
    """T34 roofs: photo median colour, chroma boosted (blue-grey slate much less: DOP20 haze, else navy
    roofs), + warm tint and lightness contrast around l_ref, in Oklab."""
    lab = lab_of(np.clip(srgb(albedo_lin) * np.array(rv["photo_gain"], np.float32), 0, 1))
    h = np.arctan2(lab[:, 2], lab[:, 1])
    blue = (0.5 + 0.5 * np.cos(h - math.radians(rv["blue_hue_deg"]))) ** 2  # 1 = blue hue, ~0 = warm / green
    lab[:, 1:] *= (rv["chroma"] + (rv["chroma_blue"] - rv["chroma"]) * blue)[:, None]
    lab[:, 1:] += np.array(rv["tint_ab"], np.float32)
    lab[:, 0] = rv["l_ref"] + (lab[:, 0] - rv["l_ref"]) * rv["l_contrast"] + rv["l_add"]
    return lab_to_lin(lab)


# --- T36: OSM ground -----------------------------------------------------------------------


def osm_ground_ids(frame: dict[str, Any], cfg: dict[str, Any], shape: tuple[int, int]) -> np.ndarray | None:
    """Class ids (into config osm_ground.classes) per render pixel, from 02's ground_osm.png; None if missing."""
    d = data_root() / cfg["paths"]["scene"] / frame["square"]   # #24: data checkout (TF_DATA_ROOT), not this worktree
    if not cfg.get("osm_ground", {}).get("enabled") or not (d / "ground_osm.json").exists():
        return None
    info = __import__("json").loads((d / "ground_osm.json").read_text("utf-8"))
    names = list(cfg["osm_ground"]["classes"])
    if info["px_window"] != list(frame["px_window"]) or info["classes"] != names:
        raise RuntimeError(f"{d / 'ground_osm.png'} is stale (window or class list changed): run 02_prepare_scene.py --osm-only")
    ids = np.asarray(Image.open(d / "ground_osm.png"))
    if ids.shape != shape:
        raise RuntimeError(f"{d / 'ground_osm.png'} size {ids.shape} != render {shape}")
    return ids


def osm_hexes(cfg: dict[str, Any]) -> list[str]:
    return list(cfg["osm_ground"]["classes"].values())


def osm_albedo(p: Passes, ids: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """Ground pixels get their OSM class colour (linear), everything else unchanged."""
    lut = linear(np.array([hex_rgb(h) for h in osm_hexes(cfg)], np.float32) / 255)
    alb = p["albedo"].copy()
    g = p["mat"] == GROUND
    alb[g] = lut[ids[g]]
    return alb


# --- outlines -------------------------------------------------------------------------------


def outline_mask(p: Passes, o: dict[str, Any]) -> np.ndarray:
    """1-px geometry edges: depth jumps, normal creases, surface-class changes. Drawn on the near / building side."""
    z, n, m = p["depth"], p["normal"], p["mat"]
    zp = np.pad(z, 1, mode="edge")
    # Laplacian: ~0 on any plane (ortho), large where a nearer object meets a farther one.
    lap = zp[:-2, 1:-1] + zp[2:, 1:-1] + zp[1:-1, :-2] + zp[1:-1, 2:] - 4 * z
    edge = lap > o["depth_m"]
    np_ = np.pad(n, ((1, 1), (1, 1), (0, 0)), mode="edge")
    mp = np.pad(m, 1, mode="edge")
    cos_t = math.cos(math.radians(o["normal_deg"]))
    for dy, dx in ((0, 1), (1, 0)):  # right + down neighbour: crease line on this pixel
        nb = np_[1 + dy : 1 + dy + n.shape[0], 1 + dx : 1 + dx + n.shape[1]]
        edge |= ((n * nb).sum(-1) < cos_t) & (m != GROUND)
    if o["material"]:
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = mp[1 + dy : 1 + dy + m.shape[0], 1 + dx : 1 + dx + m.shape[1]]
            edge |= m > nb  # building side of ground/building, wall side of roof/wall
    return edge


# --- palette --------------------------------------------------------------------------------


def oklab(rgb8: np.ndarray) -> np.ndarray:
    lin = linear(rgb8.astype(np.float32) / 255)
    lms = lin @ np.array([[0.4122, 0.2119, 0.0883], [0.5363, 0.6807, 0.2817], [0.0514, 0.1074, 0.6300]], np.float32)
    lms = np.cbrt(lms)
    return lms @ np.array([[0.2105, 1.9780, 0.0259], [0.7936, -2.4286, 0.7828], [-0.0041, 0.4506, -0.8087]], np.float32)


def oklab_to_rgb8(lab: np.ndarray) -> np.ndarray:
    lms = lab @ np.array([[1.0, 1.0, 1.0], [0.3963, -0.1056, -0.0895], [0.2158, -0.0639, -1.2915]], np.float32)
    lin = (lms**3) @ np.array([[4.0767, -1.2685, -0.0042], [-3.3077, 2.6098, -0.7034], [0.2310, -0.3413, 1.7076]], np.float32)
    return (srgb(lin) * 255 + 0.5).astype(np.uint8)


def display_colours(hexes: list[str], v: dict[str, Any]) -> list[int]:
    """Palette colours as drawn: matched against the photo-like originals, drawn with boosted chroma/lightness.

    This is what makes a dull photo palette look bright and clean, and it is still one fixed palette.
    """
    lab = oklab(np.array([hex_rgb(h) for h in hexes]))
    lab[:, 0] = np.clip(lab[:, 0] * v["palette_light"], 0, 1)
    c = np.linalg.norm(lab[:, 1:], axis=1, keepdims=True)
    t = np.clip((c - v["palette_neutral_c"]) / v["palette_neutral_c"], 0, 1)  # 0 = near-grey, 1 = coloured
    lab[:, 1:] *= t * v["palette_chroma"] + (1 - t) * v["palette_neutral_k"]  # clean greys, vivid colours
    return oklab_to_rgb8(lab).reshape(-1).tolist()


@lru_cache(maxsize=8)
def palette_lut(hexes: tuple[str, ...], chroma_w: float, bits: int) -> np.ndarray:
    """Nearest palette index for every RGB cell of a (2^bits)^3 grid, distance in Oklab with chroma weighted.

    Fixed per palette, so the mapping is the same in every square. Chroma weight keeps dull photo
    greens/blues from all falling onto the greys.
    """
    n = 1 << bits
    g = (np.arange(n) * 255 / (n - 1)).round()
    grid = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)
    w = np.array([1, chroma_w, chroma_w], np.float32)
    x, pal = oklab(grid) * w, oklab(np.array([hex_rgb(h) for h in hexes])) * w
    return ((x[:, None] - pal[None]) ** 2).sum(-1).argmin(1).astype(np.uint8)


def palette_index(rgb: np.ndarray, hexes: list[str], st: dict[str, Any]) -> np.ndarray:
    """Nearest palette index per pixel (any leading shape), no dithering."""
    bits = st["lut_bits"]
    lut = palette_lut(tuple(hexes), st["palette_chroma_weight"], bits)
    i = (rgb.astype(np.uint32) * ((1 << bits) - 1) + 127) // 255
    return lut[(i[..., 0] << (2 * bits)) | (i[..., 1] << bits) | i[..., 2]]


def to_palette(rgb: np.ndarray, hexes: list[str], st: dict[str, Any], show: list[int]) -> Image.Image:
    """Nearest palette colour per pixel, no dithering ('P' image, so ModeFilter works on indices)."""
    img = Image.fromarray(palette_index(rgb, hexes, st), "P")
    img.putpalette(show)
    return img


def to_hex(rgb8: np.ndarray) -> list[str]:
    return ["#%02x%02x%02x" % tuple(int(x) for x in c) for c in np.reshape(rgb8, (-1, 3))]


def band_levels(v: dict[str, Any]) -> np.ndarray:
    """Light levels s (0 = shadow, 1 = sunlit ground) a class palette is made for."""
    return np.unique(np.round(np.linspace(0, v["light_max"], 64) * v["bands"]) / v["bands"]) if v["bands"] else np.linspace(0, v["light_max"], 6)


def class_palette(hexes: list[str], v: dict[str, Any], tv: dict[str, Any]) -> tuple[list[str], np.ndarray, np.ndarray]:
    """Own colours for one surface class (trees T32, walls T33): every albedo at every toon band.

    Returns (match colours = exactly what shade() makes, shown colours = tv light/chroma in Oklab,
    outline colours = shown x tv.outline_darken). Fixed per config, so the same in every square.
    """
    alb = linear(np.array([hex_rgb(h) for h in hexes], np.float32) / 255)
    s = band_levels(v)
    lit = v["ambient"] + (1 - v["ambient"]) * s
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * np.clip(1 - s, 0, 1)[:, None]
    match = (srgb(alb[:, None] * (lit[:, None] * tint)[None]) * 255 + 0.5).astype(np.uint8).reshape(-1, 3)
    lab = oklab(match)
    lab[:, 0] = np.clip(lab[:, 0] * tv["light"], 0, 1)
    lab[:, 1:] *= tv["chroma"]
    if tv.get("hue_deg"):  # T34: turn hue (e.g. lime -> deeper green)
        a = math.radians(tv["hue_deg"])
        lab[:, 1:] = lab[:, 1:] @ np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]], np.float32)
    shown = oklab_to_rgb8(lab)
    return to_hex(match), shown, (shown * tv["outline_darken"]).astype(np.uint8)


def tree_hexes(cfg: dict[str, Any]) -> list[str]:
    m = cfg["trees"]["mesh"]
    return [*m["crown_hex"], m["trunk_hex"]]


def facade_hexes(cfg: dict[str, Any]) -> list[str]:
    fc = cfg["facades"]
    church = fc["styles"]["church"]["wall_hex"][0]  # T33 palette (T38 redraws walls outside it, facade_detail)
    return [*fc["wall_hex"], *fc["tower"]["wall_hex"], church, *fc["glass_hex"], fc["shop_hex"], *fc["tower"]["glass_hex"]]


# --- facades (T33) --------------------------------------------------------------------------


def hex_lin(h: str) -> np.ndarray:
    return linear(np.array(hex_rgb(h), np.float32) / 255)


def dilate(mask: np.ndarray, r: int) -> np.ndarray:
    """Square dilation by r px (r = 0: unchanged)."""
    if r <= 0:
        return mask
    pad = np.pad(mask, r)
    out = np.zeros_like(mask)
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out |= pad[dy : dy + mask.shape[0], dx : dx + mask.shape[1]]
    return out


def world_pos(depth: np.ndarray, ys: np.ndarray, xs: np.ndarray, frame: dict[str, Any], cfg: dict[str, Any]) -> np.ndarray:
    """World position (grid-origin coords, float64) of pixel centres from the ortho depth pass (float32 EXR).

    Image plane through the grid origin: u = (gx + 0.5) * m, v = -(gy + 0.5) * m (common.render_frame);
    depth = distance along the view axis from the camera, so P . back = C . back - depth.
    """
    right, up, back = (np.array(a) for a in view_axes(cfg))
    m = frame["m_per_px"]
    x0, y0 = frame["px_window"][:2]
    g = cfg["grid"]
    cam = np.array(frame["camera_location"]) - (g["origin_x"], g["origin_y"], 0.0)
    u, v = (xs + x0 + 0.5) * m, -(ys + y0 + 0.5) * m
    s = cam @ back - depth[ys, xs].astype(np.float64)
    return u[:, None] * right + v[:, None] * up + s[:, None] * back


def facades(p: Passes, frame: dict[str, Any], cfg: dict[str, Any], edge: np.ndarray) -> np.ndarray:
    """Wall albedo with windows (linear). Needs the 'fh' + 'ft' AOVs; edge = outline mask (full res).

    Punched windows: one per storey row x column cell along the wall (u = world xy . wall tangent in grid
    coords, so the pattern is the same in every square). Each window = W x H px rectangle around the
    projected centre of its cell; drawn only if all its in-image pixels are wall pixels (off outlines by
    edge_gap_px) that claim the same window -> crisp, never cut by eaves, corners or trees.
    Towers: glass bands per storey (curtain wall), spandrel keeps the wall colour.
    """
    fc, alb = cfg["facades"], p["albedo"].copy()
    m = frame["m_per_px"]
    x0, y0 = frame["px_window"][:2]
    hgt, tower = p["fh"], np.rint(p["ft"]).astype(np.int64)  # tower = glass index + 1, 0 = none
    n2 = p["normal"][..., :2]
    nl = np.linalg.norm(n2, axis=-1)
    wall = (p["mat"] == WALL) & (hgt >= fc["min_building_m"]) & (nl > 0.9)  # vertical wall faces only
    ys, xs = np.nonzero(wall)
    P = world_pos(p["depth"], ys, xs, frame, cfg)
    n = n2[ys, xs].astype(np.float64) / nl[ys, xs, None]
    t = np.stack([-n[:, 1], n[:, 0]], -1)  # horizontal wall tangent
    u, d, z = (P[:, :2] * t).sum(-1), (P[:, :2] * n).sum(-1), P[:, 2]
    hb, ti = hgt[ys, xs], tower[ys, xs]
    tw = ti > 0

    # towers: glass bands; glass colour per building (index from Blender)
    tc = fc["tower"]
    tg = np.array([hex_lin(h) for h in tc["glass_hex"]])
    band = tw & (np.mod(z, tc["storey_m"]) >= tc["spandrel_m"])
    alb[ys[band], xs[band]] = tg[np.clip(ti[band] - 1, 0, len(tg) - 1)]

    # punched windows: per-pixel window params (shopfront on the ground floor of big enough buildings)
    w, s = fc["window"], fc["shop"]
    gf, sh = fc["ground_floor_m"], fc["storey_m"]
    shop = (z < gf) & (hb >= s["min_building_m"])
    base = np.where(z < gf, 0.0, gf + np.floor((z - gf) / sh) * sh)

    def pick(k: str) -> np.ndarray:
        return np.where(shop, s[k], w[k])

    wm, hm, sill, sp = pick("width_m"), pick("height_m"), pick("sill_m"), pick("spacing_m")
    uc = (np.floor(u / sp) + 0.5) * sp  # cell centre along the wall
    zc = base + sill + hm / 2
    right, up, _ = (np.array(a) for a in view_axes(cfg))
    c = t * uc[:, None] + n * d[:, None]  # window centre (xy) on the wall plane
    cx = (c @ right[:2]) / m  # global px (common.render_frame)
    cy = -(c @ up[:2] + zc * up[2]) / m
    W = np.rint(wm * np.abs(t @ right[:2]) / m).astype(np.int64)
    H = np.rint(hm * up[2] / m).astype(np.int64)
    sx, sy = np.floor(cx - W / 2 + 0.5).astype(np.int64), np.floor(cy - H / 2 + 0.5).astype(np.int64)
    gx, gy = xs + x0, ys + y0
    near = dilate(edge | ~wall, fc["edge_gap_px"])
    ok = ~tw & (W >= fc["min_px"][0]) & (H >= fc["min_px"][1]) & ~near[ys, xs]
    ok &= (gx >= sx) & (gx < sx + W) & (gy >= sy) & (gy < sy + H)
    # draw a window only if all its in-image pixels claim it (border windows: same answer in both squares)
    hh, ww = wall.shape
    area = (np.minimum(sx + W, x0 + ww) - np.maximum(sx, x0)) * (np.minimum(sy + H, y0 + hh) - np.maximum(sy, y0))
    key = (sx[ok] * 1_000_003 + sy[ok]) * 4096 + W[ok] * 64 + H[ok]
    _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
    sel = np.flatnonzero(ok)[cnt[inv] == area[ok]]
    glass = np.array([hex_lin(h) for h in fc["glass_hex"]])
    light = (sx[sel] * 73856093 ^ sy[sel] * 19349663) % 1000 < fc["glass_light_share"] * 1000
    col = glass[np.where(light, len(glass) - 1, 0)]
    col[shop[sel]] = hex_lin(fc["shop_hex"])
    alb[ys[sel], xs[sel]] = col
    return alb


# --- facade detail (T38) ----------------------------------------------------------------------


def style_table(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Facade styles in config order (AOV fk = index + 1), each merged over facades.style_defaults."""
    fc = cfg["facades"]
    return [{**fc["style_defaults"], **st} for st in fc["styles"].values()]


def bhash(seed: np.ndarray, salt: int) -> np.ndarray:
    """Small integer hash (int64, 0..2^32) of int arrays + a salt: every per-building / per-cell choice (no RNG)."""
    x = (np.asarray(seed).astype(np.int64).astype(np.uint64) * np.uint64(2654435761) + np.uint64(salt * 40503 + 12345)) & np.uint64(0xFFFFFFFF)
    x ^= x >> np.uint64(15)
    x = (x * np.uint64(2246822519)) & np.uint64(0xFFFFFFFF)
    return (x ^ (x >> np.uint64(13))).astype(np.int64)


def pick(h: np.ndarray, n: int) -> np.ndarray:
    return h % n


def chance(h: np.ndarray, share: float) -> np.ndarray:
    return h % 1000 < round(share * 1000)


def facade_tables(cfg: dict[str, Any]) -> dict[str, np.ndarray]:
    """Per (style, seed) building choices, shape (n_styles, 1024): window size / spacing + yes/no features."""
    seeds = np.arange(1024)
    dt = cfg["facades"]["detail"]
    out: dict[str, list[np.ndarray]] = {}
    lists = {"wm": ("width_m", 1), "hm": ("height_m", 2), "sp": ("spacing_m", 3)}
    shares = ["arch", "pointed", "sill", "shutters", "pairs", "bays", "balcony", "ribbon", "lines", "shop", "plinth", "cornice"]
    for st in style_table(cfg):
        for key, (name, salt) in lists.items():
            vals = np.array(st["window"][name], np.float64)
            out.setdefault(key, []).append(vals[pick(bhash(seeds, salt), len(vals))])
        for i, key in enumerate(shares):
            out.setdefault(key, []).append(chance(bhash(seeds, 10 + i), st[key]))
        for key, salt in (("bay_every", 30), ("balcony_every", 31)):
            vals = np.array(st[key], np.int64)
            out.setdefault(key, []).append(vals[pick(bhash(seeds, salt), len(vals))])
        out.setdefault("col_off", []).append(pick(bhash(seeds, 32), 997))
        out.setdefault("shutter", []).append(pick(bhash(seeds, 33), len(dt["shutter_hex"])))
        out.setdefault("rail", []).append(pick(bhash(seeds, 34), len(dt["rail_hex"])))
    return {k: np.stack(v) for k, v in out.items()}


def wall_hexes(cfg: dict[str, Any]) -> list[str]:
    """Every base wall colour Blender can write (global, tower, style lists) -> AA pixels snap back to one."""
    fc = cfg["facades"]
    hx = [*fc["wall_hex"], *fc["tower"]["wall_hex"]]
    for st in style_table(cfg):
        hx += st["wall_hex"] or []
        if st["tower"] and "wall_hex" in st["tower"]:
            hx.append(st["tower"]["wall_hex"])
    return list(dict.fromkeys(hx))


def lab_hex(hexes: list[str]) -> np.ndarray:
    return lab_of(np.array([hex_rgb(h) for h in hexes], np.float32) / 255)


def crossing(val: np.ndarray, g: np.ndarray | float, period: np.ndarray | float, offset: np.ndarray | float = 0.0) -> np.ndarray:
    """Pixel spans val +- g/2: true where that range holds offset + a multiple of period -> 1-px lines."""
    return np.floor((val - offset + g / 2) / period) != np.floor((val - offset - g / 2) / period)


def claimed(gx: np.ndarray, gy: np.ndarray, ex: np.ndarray, ey: np.ndarray, ew: np.ndarray, eh: np.ndarray,
            ok: np.ndarray, frame: dict[str, Any], shape: tuple[int, int], kind: np.ndarray) -> np.ndarray:
    """Pixels whose element rectangle (ex, ey, ew, eh global px) is claimed by ALL its in-image pixels (T33 rule):
    never cut by eaves, corners or trees, and the same answer in every square's overlap."""
    x0, y0 = frame["px_window"][:2]
    h, w = shape
    ok = ok & (gx >= ex) & (gx < ex + ew) & (gy >= ey) & (gy < ey + eh)
    area = (np.minimum(ex + ew, x0 + w) - np.maximum(ex, x0)) * (np.minimum(ey + eh, y0 + h) - np.maximum(ey, y0))
    key = ((ex[ok] * 1_000_003 + ey[ok]) * 4096 + ew[ok] * 64 + eh[ok]) * 8 + kind[ok]
    out = np.zeros(len(gx), bool)
    if len(key):
        _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
        out[np.flatnonzero(ok)[cnt[inv] == area[ok]]] = True
    return out


def top_cut(lx: np.ndarray, ly: np.ndarray, w: np.ndarray, top: np.ndarray) -> np.ndarray:
    """Pixels of a window rectangle left as wall by its top shape: 1 = round (top corners), 2 = pointed."""
    hw = (w - 1) / 2
    rnd = (top == 1) & (ly == 0) & (np.abs(lx - hw) > hw - 0.5) & (w >= 3)
    return np.where(top == 2, np.abs(lx - hw) > ly + 0.5, rnd)


def facade_detail(rgb: np.ndarray, p: Passes, frame: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any],
                  fd: dict[str, Any], edge: np.ndarray) -> np.ndarray:
    """T38: wall pixels drawn from scratch (outside the palette, full res), all from per-pixel world data.

    Base = nearest config wall colour to the Blender albedo. On walls of buildings >= min_building_m, by style
    (AOV fk) and per-building choices (AOV fs seed -> facade_tables): plinth, storey lines, a 2-row cornice under
    eaves / gables (image space), punched windows (sizes, pairs, round or pointed tops, sills, shutters, stair
    bays at half-landings, balconies = door + railing + slab + shadow), ribbon windows, shops / arcades, church
    tiers, half-timbering, steel lattice, tower glass + mullions. Every window is a fixed pixel rectangle around
    its projected world centre, drawn only if all its pixels claim it (crisp, seam-safe). Then toon bands like
    shade() and fd light / chroma / outline_darken.
    """
    fc, dt = cfg["facades"], cfg["facades"]["detail"]
    wall = p["mat"] == WALL
    ys, xs = np.nonzero(wall)
    if not len(ys):
        return rgb
    shape = wall.shape
    m = frame["m_per_px"]
    x0, y0 = frame["px_window"][:2]
    right, up, _ = (np.array(a) for a in view_axes(cfg))

    # base colour: nearest config wall colour (anti-aliased pixels snap back)
    hx = wall_hexes(cfg)
    cand = linear(np.array([hex_rgb(h) for h in hx], np.float32) / 255)
    bi = ((p["albedo"][ys, xs, None, :] - cand[None]) ** 2).sum(-1).argmin(1)
    col = lab_hex(hx)[bi].astype(np.float32)
    if "gwall" in p:  # T56 variant G: real per-building colour where google_colours.py found one
        g = p["gwall"][ys, xs]
        ok = ~np.isnan(g[:, 0])
        col[ok] = g[ok]

    sts = style_table(cfg)
    T = facade_tables(cfg)
    n2 = p["normal"][ys, xs, :2]
    nl = np.linalg.norm(n2, axis=-1)
    k = np.rint(p["fk"][ys, xs]).astype(np.int64) - 1
    sd = np.clip(np.rint(p["fs"][ys, xs]).astype(np.int64), 0, 1023)
    hb = p["fh"][ys, xs]
    D = np.flatnonzero((k >= 0) & (k < len(sts)) & (hb >= fc["min_building_m"]) & (nl > 0.9))
    k, sd, hb = k[D], sd[D], hb[D]
    dy, dx = ys[D], xs[D]
    gx, gy = dx + x0, dy + y0
    P = world_pos(p["depth"], dy, dx, frame, cfg)
    n = n2[D].astype(np.float64) / nl[D, None]
    t = np.stack([-n[:, 1], n[:, 0]], -1)  # horizontal wall tangent
    u, dd, z = (P[:, :2] * t).sum(-1), (P[:, :2] * n).sum(-1), P[:, 2]
    tr = np.maximum(np.abs(t @ right[:2]), 1e-3)  # wall foreshortening: 1 m along the wall = tr / m px
    gu = m / tr  # metres along the wall per px (image x)
    gz = m / up[2]  # metres of height per px (image y)
    gzl = np.maximum(gz, np.abs(t @ up[:2]) / up[2] * gu)  # z span of one pixel on a slanted z-line
    near = dilate(edge | ~wall, fc["edge_gap_px"])[dy, dx]
    c = col[D]
    base = c.copy()

    def tab(name: str) -> np.ndarray:
        return T[name][k, sd]

    def per_style(key: str, default: Any = 0.0) -> np.ndarray:
        return np.array([st[key] if st[key] is not None else default for st in sts])[k]

    def lighten(idx: np.ndarray, dl: float) -> None:
        c[idx] = base[idx]
        c[idx, 0] += dl

    kinds = {key: np.array([st[key] is not None for st in sts])[k] for key in ("tiers", "fachwerk", "truss", "tower")}
    storeys = ~(kinds["tiers"] | kinds["fachwerk"] | kinds["truss"] | kinds["tower"])
    gf, sh = fc["ground_floor_m"], fc["storey_m"]
    glass = lab_hex(fc["glass_hex"])

    # plinth, storey lines, string courses (world z -> slanted 1-px lines)
    lighten(np.flatnonzero(tab("plinth") & (z < dt["plinth_m"])), dt["plinth_dl"])
    lines = tab("lines") & storeys & (z >= gf - gz) & crossing(z, gzl, sh, gf) & (tr > 0.3)
    lighten(np.flatnonzero(lines), dt["line_dl"])
    bands = per_style("bands_m")
    lighten(np.flatnonzero((bands > 0) & crossing(z, gzl, np.where(bands > 0, bands, 1.0)) & (z > 1)), dt["line_dl"])

    # cornice: the two wall rows under an eave / gable outline (roof right above at the same depth)
    mat, dep = p["mat"], p["depth"]
    up1 = neighbour(mat, -1, 0)
    up2 = neighbour(up1, -1, 0)
    mdz = dt["cornice_max_dz_m"]
    top = wall & ~edge & (((up1 == ROOF) & (np.abs(neighbour(dep, -1, 0) - dep) < mdz))
                          | (neighbour(edge, -1, 0) & (up1 == WALL) & (up2 == ROOF) & (np.abs(neighbour(neighbour(dep, -1, 0), -1, 0) - dep) < mdz)))
    row2 = wall & ~edge & neighbour(top, -1, 0) & ~top
    corn = tab("cornice")
    lighten(np.flatnonzero(corn & top[dy, dx]), dt["cornice_dl"][0])
    lighten(np.flatnonzero(corn & row2[dy, dx]), dt["cornice_dl"][1])

    # --- punched windows (storey styles) ---
    w_, s_ = fc["window"], fc["shop"]
    upper = z >= gf
    shop = ~upper & tab("shop") & (hb >= s_["min_building_m"])
    wm, hm, sp = tab("wm"), tab("hm"), tab("sp")
    sill = np.full(len(D), float(w_["sill_m"]))
    wm, hm, sp, sill = (np.where(shop, s_[q], a) for q, a in (("width_m", wm), ("height_m", hm), ("spacing_m", sp), ("sill_m", sill)))
    flo = np.where(upper, gf + np.floor((z - gf) / sh) * sh, 0.0)
    pairs = tab("pairs") & ~shop
    cell = np.where(pairs, 2 * sp, sp)
    ci2 = np.floor(u / cell)
    half = (u - ci2 * cell) >= sp
    uc = np.where(pairs, ci2 * cell + sp + np.where(half, 1, -1) * (dt["pair_gap_m"] / 2 + wm / 2), (ci2 + 0.5) * cell)
    ci = np.where(pairs, ci2 * 2 + half, ci2).astype(np.int64) + tab("col_off")
    stair = upper & tab("bays") & (ci % tab("bay_every") == 0) & ~pairs & (z >= gf + sh / 2)
    wm = np.where(stair, dt["stair"]["width_m"], wm)
    hm = np.where(stair, dt["stair"]["height_m"], hm)
    flo = np.where(stair, gf + sh / 2 + np.floor((z - gf - sh / 2) / sh) * sh, flo)
    bal = upper & tab("balcony") & ~stair & (ci % tab("balcony_every") == 0)
    zlo = np.where(bal, flo + dt["door_sill_m"], flo + sill)
    zhi = flo + sill + hm
    cxy = t * uc[:, None] + n * dd[:, None]
    cx = (cxy @ right[:2]) / m
    cy = -(cxy @ up[:2] + (zlo + zhi) / 2 * up[2]) / m
    Wc = np.rint(wm * tr / m).astype(np.int64)
    Hc = np.rint((zhi - zlo) * up[2] / m).astype(np.int64)
    sx = np.floor(cx - Wc / 2 + 0.5).astype(np.int64)
    sy = np.floor(cy - Hc / 2 + 0.5).astype(np.int64)
    shut = tab("shutters") & upper & ~bal & ~stair
    sil = tab("sill") & ~shop & ~bal
    pl = np.where(shut | bal, 1, 0)
    pb = np.where(bal, 2, np.where(sil, 1, 0))
    ribbon = tab("ribbon") & upper
    ok = (storeys & ~ribbon | kinds["fachwerk"] & shop) & (Wc >= fc["min_px"][0]) & (Hc >= fc["min_px"][1]) & ~near
    kind = np.where(shop, 1, np.where(bal, 2, np.where(stair, 3, 0)))
    sel = np.flatnonzero(claimed(gx, gy, sx - pl, sy, Wc + 2 * pl, Hc + pb, ok, frame, shape, kind))
    lx, ly, Wv, Hv = gx[sel] - sx[sel], gy[sel] - sy[sel], Wc[sel], Hc[sel]
    inx = (lx >= 0) & (lx < Wv)
    core = inx & (ly >= 0) & (ly < Hv)
    shape_top = np.where(tab("pointed")[sel] & ~shop[sel], 2, np.where(tab("arch")[sel] & ~shop[sel], 1, 0))
    shape_top = np.where(shop[sel] & (per_style("shop_top", "")[sel] == "round"), 1, shape_top)
    gl = core & ~top_cut(lx, ly, Wv, shape_top)
    lightg = chance(bhash(sx[sel] * 7919 + sy[sel], 40), fc["glass_light_share"])
    gcol = np.where(lightg[:, None], glass[-1], glass[0])
    gcol[shop[sel]] = lab_hex([fc["shop_hex"]])[0]
    c[sel[gl]] = gcol[gl]
    lighten(sel[(ly == Hv) & inx & sil[sel]], dt["sill_dl"])
    sm = shut[sel] & ((lx == -1) | (lx == Wv)) & (ly >= 0) & (ly < Hv)
    c[sel[sm]] = lab_hex(dt["shutter_hex"])[tab("shutter")[sel]][sm]
    b = bal[sel]
    rail = b & (ly >= Hv - dt["rail_px"]) & (ly < Hv)
    c[sel[rail]] = lab_hex(dt["rail_hex"])[tab("rail")[sel]][rail]
    lighten(sel[b & (ly == Hv)], dt["slab_dl"])
    lighten(sel[b & (ly == Hv + 1)], dt["shadow_dl"])

    # ribbon windows: glass band per storey, light mullions
    rb = storeys & ribbon & ~near & (z >= flo + sill) & (z < flo + sill + hm) & (tr > 0.3)
    mull = crossing(u, gu, np.maximum(per_style("mullion_m", 1.5), 3 * gu))
    c[rb & ~mull] = glass[0]
    lighten(np.flatnonzero(rb & mull), dt["frame_dl"])

    # --- tiers: big windows at fixed heights (churches; repeat_m stacks them on towers) ---
    tw_, th_, ts_, tz_ = (np.zeros(len(D)) for _ in range(4))
    ttop, tg = np.zeros(len(D), np.int64), np.zeros(len(D), np.int64)
    has = np.zeros(len(D), bool)
    for i, st in enumerate(sts):
        if not st["tiers"]:
            continue
        rep = st["repeat_m"] or 0
        zr = np.mod(z, rep) if rep else z
        for tier in st["tiers"]:
            hit = (k == i) & ~has & (zr >= tier["sill_m"] - 0.5) & (zr < tier["sill_m"] + tier["height_m"] + 0.5)
            has |= hit
            tw_[hit], th_[hit], ts_[hit] = tier["width_m"], tier["height_m"], tier["spacing_m"]
            tz_[hit] = (z - zr)[hit] + tier["sill_m"] + tier["height_m"] / 2
            ttop[hit] = {"round": 1, "pointed": 2}.get(tier.get("top"), 0)
            tg[hit] = st["glass"]
    if has.any():
        # columns on the GLOBAL image grid (not per wall face): works on curved walls (Paulskirche) made of many
        # facets. Size + spacing scale with the wall's foreshortening, bucketed so neighbouring facets agree.
        sc = np.clip(np.round(tr / dt["tier_bucket"]) * dt["tier_bucket"], dt["tier_bucket"], 1.0)
        Wt = np.maximum(np.rint(tw_ * sc / m), fc["min_px"][0]).astype(np.int64)
        spx = np.maximum(np.rint(ts_ * sc / m), Wt + 2).astype(np.int64)
        Ht = np.rint(th_ / gz).astype(np.int64)
        cell = np.floor_divide(gx, spx)
        sx = cell * spx + (spx - Wt) // 2
        sy = np.floor(gy - (tz_ + th_ / 2 - z) / gz + 0.5).astype(np.int64)  # top row of this column (follows the wall slant)
        lx, ly = gx - sx, gy - sy
        ok = has & ~near & (lx >= 0) & (lx < Wt) & (ly >= 0) & (ly < Ht) & (Ht >= fc["min_px"][1])
        key = (((cell * 64 + Wt) * 64 + np.rint(sc / dt["tier_bucket"]).astype(np.int64)) * 100003 + np.rint(tz_ * 10).astype(np.int64))[ok]
        sel = np.flatnonzero(ok)
        if len(sel):
            _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
            hh, ww = shape
            vis = (np.minimum(sx + Wt, x0 + ww) - np.maximum(sx, x0)) * np.minimum(Ht, np.minimum(sy + Ht, y0 + hh) - np.maximum(sy, y0))
            sel = sel[cnt[inv] >= vis[sel]]  # every pixel of the window is wall
            keep = sel[~top_cut(lx[sel], ly[sel], Wt[sel], ttop[sel])]
            c[keep] = glass[np.clip(tg[keep], 0, len(glass) - 1)]

    # --- half-timbering: stone ground floor (+ arcades), plaster per house segment, timber grid + braces ---
    for i, st in enumerate(sts):
        fw = st["fachwerk"]
        if not fw:
            continue
        mi = k == i
        face = np.rint(np.arctan2(n[:, 1], n[:, 0]) / (math.pi / 4)).astype(np.int64)
        hs = sd * 131 + np.floor(u / fw["house_m"]).astype(np.int64) * 7 + face  # one "house" per segment
        plaster = lab_hex(st["wall_hex"])[pick(bhash(hs, 50), len(st["wall_hex"]))]
        timber = lab_hex(fw["timber_hex"])[pick(bhash(hs, 51), len(fw["timber_hex"]))]
        stone = lab_hex(fw["stone_hex"])[pick(bhash(sd, 52), len(fw["stone_hex"]))]
        lo, hi = mi & (z < gf), mi & (z >= gf)
        drawn = np.abs(c - base).sum(-1) > 1e-6  # arcades / cornice already drawn on the ground floor
        c[lo & ~drawn] = stone[lo & ~drawn]
        base[lo] = stone[lo]
        c[hi] = plaster[hi]
        base[hi] = plaster[hi]
        pp = np.maximum(fw["post_m"], fw["min_post_px"] * gu)
        zf = gf + np.floor((z - gf) / sh) * sh
        panel = np.floor(u / pp).astype(np.int64)
        ph = sd * 100003 + panel * 101 + np.floor((z - gf) / sh).astype(np.int64)
        lxp = (u / pp - panel) * pp / gu  # px from the panel's post
        mg = fw["win_margin_px"]
        win = hi & chance(bhash(ph, 53), fw["window"]) & (z > zf + fw["sill_m"]) & (z < zf + fw["head_m"])
        win &= (lxp >= mg) & (lxp <= pp / gu - mg)
        a, bz = u / pp - panel, (z - zf) / sh
        f = np.where(panel % 2 == 0, a - bz, a - (1 - bz))
        brace = hi & ~chance(bhash(ph, 53), fw["window"]) & chance(bhash(ph, 54), fw["brace"])
        brace &= np.abs(f) <= 0.5 * np.maximum(gu / pp, gzl / sh)
        beam = np.zeros(len(D), bool)
        for bm in fw["beams_m"]:
            beam |= crossing(z, gzl, sh, gf + bm)
        line = (brace | hi & (crossing(u, gu, pp) | beam)) & ~near
        c[win & ~near] = glass[0]
        c[line] = timber[line]
        lighten(np.flatnonzero(hi & top[dy, dx]), dt["cornice_dl"][0])

    # --- steel lattice (Eiserner Steg): light X diagonals + posts per panel ---
    for i, st in enumerate(sts):
        if not st["truss"]:
            continue
        pm = np.maximum(st["truss"]["panel_m"], st["truss"]["min_px"] * gu)
        a, bz = u / pm - np.floor(u / pm), z / np.maximum(hb, 1e-3)
        g = 0.5 * np.maximum(gu / pm, gzl / np.maximum(hb, 1e-3))
        x = (k == i) & ~near & ((np.abs(a - bz) <= g) | (np.abs(a - (1 - bz)) <= g) | crossing(u, gu, pm))
        lighten(np.flatnonzero(x), st["truss"]["dl"])

    # --- towers: glass bands per storey (spandrel = wall colour), light mullions ---
    tc = fc["tower"]
    tglass = lab_hex(tc["glass_hex"])
    ftw = np.clip(np.rint(p["ft"][dy, dx]).astype(np.int64) - 1, 0, len(tglass) - 1)
    for i, st in enumerate(sts):
        if st["tower"] is None:
            continue
        tp = {**tc, **st["tower"]}
        band = (k == i) & (np.mod(z, tp["storey_m"]) >= tp["spandrel_m"])
        gcol = np.broadcast_to(lab_hex([tp["glass_hex"]])[0], (len(D), 3)) if isinstance(tp["glass_hex"], str) else tglass[ftw]
        c[band] = gcol[band]
        mm = band & ~near & crossing(u, gu, np.maximum(tp["mullion_m"], 3 * gu)) & (tr > 0.3)
        c[mm] = gcol[mm]
        c[mm, 0] += dt["frame_dl"]

    col[D] = c

    # toon bands (as shade()) + drawn light / chroma, outlines darker
    amb, sun = light_levels(cfg["render"])
    sv = np.clip((p["light"][ys, xs] - amb) / sun, 0, v["light_max"])
    if v["bands"]:
        sv = np.round(sv * v["bands"]) / v["bands"]
    lit = v["ambient"] + (1 - v["ambient"]) * sv
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * np.clip(1 - sv, 0, 1)[:, None]
    out = oklab(srgb(lab_to_lin(col) * (lit[:, None] * tint)) * 255)
    out[:, 0] = np.clip(out[:, 0] * fd["light"], 0, 1)
    out[:, 1:] *= fd["chroma"]
    px = oklab_to_rgb8(out)
    e = edge[ys, xs]
    px[e] = (px[e] * fd["outline_darken"]).astype(np.uint8)
    rgb = rgb.copy()
    rgb[ys, xs] = px
    return rgb


# --- roofs (T37) ----------------------------------------------------------------------------


def roof_object_hexes(cfg: dict[str, Any]) -> list[str]:
    ro = cfg["roofs"]["objects"]
    return [*(h for kd in ro["kinds"].values() for h in kd["hex"]), ro["solar"]["hex"]]


def neighbour(a: np.ndarray, dy: int, dx: int) -> np.ndarray:
    """a shifted so out[y, x] = a[y + dy, x + dx] (edge-padded)."""
    pad = [(1, 1), (1, 1)] + [(0, 0)] * (a.ndim - 2)
    ap = np.pad(a, pad, mode="edge")
    return ap[1 + dy : 1 + dy + a.shape[0], 1 + dx : 1 + dx + a.shape[1]]


def roof_detail(rgb: np.ndarray, p: Passes, frame: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any],
                rd: dict[str, Any], edge: np.ndarray) -> np.ndarray:
    """T37: roof pixels drawn from scratch (outside the palette, full res), all from per-pixel world data.

    Colour = photo median (adjust()) pulled in Oklab to the nearest material look (config roofs.looks),
    + Oklab L offsets: tile/slate course lines on pitched faces (rows of constant world z, 1 px thin,
    analytic per pixel), light ridges/hips (convex creases), light inner rim on flat faces, a few
    skylights on big pitched faces (world cells, drawn only if the whole rectangle fits on the face).
    Then toon bands like shade() and rd light/chroma/outline_darken. Same pixels in every square.
    """
    rc = cfg["roofs"]
    roof = p["mat"] == ROOF
    ys, xs = np.nonzero(roof)
    if not len(ys):
        return rgb
    n = p["normal"][ys, xs].astype(np.float64)
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
    sin_t = np.linalg.norm(n[:, :2], axis=1)
    flat = n[:, 2] >= math.cos(math.radians(rc["flat_deg"]))
    pit = ~flat & (sin_t > 0.05)

    # material look
    lab = lab_of(srgb(adjust(p["albedo"][ys, xs], v)))
    names = list(rc["looks"])
    looks = oklab(np.array([hex_rgb(rc["looks"][k]["hex"]) for k in names]))
    match = oklab(np.array([hex_rgb(rc["looks"][k].get("match", rc["looks"][k]["hex"])) for k in names]))  # T38: photo-like twin
    cw = cfg["style"]["palette_chroma_weight"]
    w = np.array([rc["look_l_weight"], cw, cw], np.float32)
    lm = lab.copy()
    lm[:, 1:] += np.array(rc.get("dehaze_ab", [0.0, 0.0]), np.float32)  # T38: DOP20 haze makes every roof blue-grey
    d = (((lm[:, None] - match[None]) * w) ** 2).sum(-1)
    on = np.array([rc["looks"][k]["use"] for k in names])
    d[np.ix_(flat, on == "pitched")] = np.inf
    d[np.ix_(~flat, on == "flat")] = np.inf
    li = d.argmin(1)
    tgt = looks[li]
    keep = np.array([rc["looks"][k].get("l_keep", rc["l_keep"]) for k in names], np.float32)[li]
    base = lab.copy()
    base[:, 0] = tgt[:, 0] + (lab[:, 0] - tgt[:, 0]) * keep
    base[:, 1:] = tgt[:, 1:] * rc["look_mix"] + lab[:, 1:] * (1 - rc["look_mix"])
    if "groof" in p:  # T56 variant G: real per-building roof colour, a share of the material look kept
        g = p["groof"][ys, xs]
        ok = ~np.isnan(g[:, 0])
        gsh = cfg["google_colour"]["vivid" if v.get("google") == "vivid" else "shader"]
        k = gsh["roof_look_mix"]
        base[ok] = g[ok] * (1 - k) + base[ok] * k
    dl = np.zeros(len(ys), np.float32)

    # pitched: course lines where z / sin(slope) crosses a multiple of row_m inside this pixel
    pc = rc["pitched"]
    P = world_pos(p["depth"], ys, xs, frame, cfg)
    right, up, back = (np.array(a) for a in view_axes(cfg))
    m = frame["m_per_px"]
    nb = n @ back
    nb = np.where(np.abs(nb) < 1e-6, 1e-6, nb)
    sl = np.where(pit, sin_t, 1.0)
    grad = []
    for step in (m * right, -m * up):  # one px right / down on the image plane, projected onto the face
        dz = step[2] - (n @ step) / nb * back[2]
        grad.append(np.abs(dz / sl))
    g = np.maximum(*grad)
    s = P[:, 2] / sl
    r = pc["row_m"]
    course = pit & (r / np.maximum(g, 1e-9) >= pc["min_row_px"]) & (np.floor((s + g / 2) / r) != np.floor((s - g / 2) / r))
    dl[course] += pc["row_dl"]

    # ridges + hips: crease to another roof pixel that bends away (convex) -> light line, not dark outline
    H, W_ = roof.shape
    nimg = np.zeros((H, W_, 3), np.float32)
    nimg[ys, xs] = n
    pimg = np.zeros((H, W_, 3), np.float32)
    pimg[ys, xs] = P - P.mean(0)
    cos_c = math.cos(math.radians(v["outline"]["normal_deg"]))
    ridge = np.zeros(roof.shape, bool)
    for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):
        nq, pq, rq = neighbour(nimg, dy, dx), neighbour(pimg, dy, dx), neighbour(roof, dy, dx)
        crease = rq & ((nimg * nq).sum(-1) < cos_c)
        ridge |= crease & (((nimg - nq) * (pimg - pq)).sum(-1) > 0)
    ridge &= roof & edge
    rid = ridge[ys, xs]
    dl[rid] += pc["ridge_dl"]

    # flat: light inner rim (not around rooftop objects / trees)
    fimg = np.zeros(roof.shape, bool)
    fimg[ys[flat], xs[flat]] = True
    other = (p["mat"] == ROOFOBJ) | (p["mat"] == TREE)
    rim = fimg & ~edge & dilate(edge & ~other | ~fimg & ~other, 1) & ~dilate(other, 1)
    dl[rim[ys, xs]] += rc["flat"]["rim_dl"]

    base[:, 0] += dl
    alb = lab_to_lin(base)

    # pitched skylights: one candidate per world cell (u along the eave, s up the slope), hash-picked
    sk = pc["skylight"]
    if sk["chance"] > 0:
        h = n[:, :2] / np.maximum(sin_t, 1e-9)[:, None]
        t3 = np.c_[-h[:, 1], h[:, 0], np.zeros(len(h))]
        ups = np.c_[-h * n[:, 2:3], sin_t]  # unit vector up the slope
        u = (P * t3).sum(1)
        iu, js = np.floor(u / sk["cell_m"][0]), np.floor(s / sk["cell_m"][1])
        sector = np.rint(np.arctan2(h[:, 1], h[:, 0]) / (math.pi / 4)).astype(np.int64) % 8
        hsh = (iu.astype(np.int64) * 73856093 ^ js.astype(np.int64) * 19349663 ^ sector * 83492791) % 1000
        C = P + t3 * ((iu + 0.5) * sk["cell_m"][0] - u)[:, None] + ups * ((js + 0.5) * sk["cell_m"][1] - s)[:, None]
        cx, cy = C @ right / m, -(C @ up) / m
        Wp = np.rint(sk["size_m"][0] * np.abs(t3 @ right) / m).astype(np.int64)
        Hp = np.rint(sk["size_m"][1] * np.abs(ups @ up) / m).astype(np.int64)
        sx, sy = np.floor(cx - Wp / 2 + 0.5).astype(np.int64), np.floor(cy - Hp / 2 + 0.5).astype(np.int64)
        x0, y0 = frame["px_window"][:2]
        gx, gy = xs + x0, ys + y0
        near = dilate(edge | ~roof, 1)[ys, xs]
        ok = pit & (hsh < sk["chance"] * 1000) & (Wp >= sk["min_px"][0]) & (Hp >= sk["min_px"][1]) & ~near
        ok &= (gx >= sx) & (gx < sx + Wp) & (gy >= sy) & (gy < sy + Hp)
        area = (np.minimum(sx + Wp, x0 + W_) - np.maximum(sx, x0)) * (np.minimum(sy + Hp, y0 + H) - np.maximum(sy, y0))
        key = (sx[ok] * 1_000_003 + sy[ok]) * 4096 + Wp[ok] * 64 + Hp[ok]
        if len(key):
            _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
            sel = np.flatnonzero(ok)[cnt[inv] == area[ok]]
            alb[sel] = hex_lin(sk["hex"])

    # toon bands (as shade()) + drawn light/chroma, outlines darker (ridges stay light)
    amb, sun = light_levels(cfg["render"])
    sv = np.clip((p["light"][ys, xs] - amb) / sun, 0, v["light_max"])
    if v["bands"]:
        sv = np.round(sv * v["bands"]) / v["bands"]
    lit = v["ambient"] + (1 - v["ambient"]) * sv
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * np.clip(1 - sv, 0, 1)[:, None]
    out = oklab(srgb(alb * (lit[:, None] * tint)) * 255)
    out[:, 0] = np.clip(out[:, 0] * rd["light"], 0, 1)
    out[:, 1:] *= rd["chroma"]
    px = oklab_to_rgb8(out)
    e = edge[ys, xs] & ~rid
    px[e] = (px[e] * rd["outline_darken"]).astype(np.uint8)
    rgb = rgb.copy()
    rgb[ys, xs] = px
    return rgb


# --- T39: street objects + sprites -------------------------------------------------------------


def street_hexes(cfg: dict[str, Any]) -> list[str]:
    """Every colour Blender can write on a 3D street object (AA pixels snap back to one of them)."""
    sc = cfg["street"]
    c = sc["cars"]
    hx = [*c["hex"], *c["van"]["hex"], c["glass_hex"], c["wheel_hex"], *sc["shelters"]["roof_hex"], sc["shelters"]["glass_hex"],
          *sc["columns"]["hex"], sc["columns"]["cap_hex"], *sc["parasols"]["hex"], sc["boats"]["glass_hex"]]
    for k in ("tour", "small"):
        b = sc["boats"][k]
        hx += [*b["hull_hex"], b["deck_hex"], b["cabin_hex"]]
    return list(dict.fromkeys(hx))


def toon(light: np.ndarray, v: dict[str, Any], render: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """(light band index into band_levels, linear multiplier (N, 3)) for diffuse-light values, as shade()."""
    amb, sun = light_levels(render)
    s = np.clip((light - amb) / sun, 0, v["light_max"])
    if v["bands"]:
        s = np.round(s * v["bands"]) / v["bands"]
    lit = v["ambient"] + (1 - v["ambient"]) * s
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * np.clip(1 - s, 0, 1)[:, None]
    return np.abs(s[:, None] - band_levels(v)[None]).argmin(1), lit[:, None] * tint


def nearest_colour(rgb8: np.ndarray, cand8: np.ndarray, chroma_w: float, chunk: int = 200_000) -> np.ndarray:
    """Index of the nearest candidate colour (Oklab, chroma weighted) per pixel, no LUT (any number of colours)."""
    w = np.array([1, chroma_w, chroma_w], np.float32)
    c = oklab(cand8) * w
    out = np.empty(len(rgb8), np.int64)
    for i in range(0, len(rgb8), chunk):
        x = oklab(rgb8[i : i + chunk]) * w
        out[i : i + chunk] = ((x[:, None] - c[None]) ** 2).sum(-1).argmin(1)
    return out


def street_detail(rgb: np.ndarray, p: Passes, frame: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any],
                  sd: dict[str, Any]) -> np.ndarray:
    """T39: 3D street objects (class STREET) drawn last, outside the palette: toon-shaded albedo snapped to the
    nearest street colour at its light band (class_palette), drawn with sd light/chroma.

    Tiny objects are mostly anti-aliased rim: rim pixels (so < pure) take the colour index of the nearest pure
    object pixel (up to fill_px away), so cars stay flat colours instead of ground-mixed speckle. Outline only on
    the silhouette (street pixel next to a non-street pixel), drawn as the colour's darker twin (no inner creases).
    """
    sel = p["mat"] == STREET
    ys, xs = np.nonzero(sel)
    if not len(ys):
        return rgb
    sc = cfg["street"]
    match, shown, line = class_palette(street_hexes(cfg), v, sd)
    _, k = toon(p["light"][ys, xs], v, cfg["render"])
    shaded = (srgb(p["albedo"][ys, xs] * k) * 255 + 0.5).astype(np.uint8)
    idx = nearest_colour(shaded, np.array([hex_rgb(h) for h in match], np.uint8), cfg["style"]["palette_chroma_weight"])
    img = np.full(sel.shape, -1, np.int64)
    pure = p["so"][ys, xs] >= sc["so_pure"]
    img[ys[pure], xs[pure]] = idx[pure]
    for _ in range(sc["fill_px"]):  # grow pure colours into the rim, 4-neighbours in fixed order (deterministic)
        todo = sel & (img < 0)
        if not todo.any():
            break
        for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            nb = neighbour(img, dy, dx)
            put = todo & (img < 0) & (nb >= 0)
            img[put] = nb[put]
    got = img[ys, xs]
    idx = np.where(got >= 0, got, idx)
    px = shown[idx]
    e = np.zeros(len(ys), bool)
    for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        e |= ~neighbour(sel, dy, dx)[ys, xs]
    px[e] = line[idx[e]]
    rgb = rgb.copy()
    rgb[ys, xs] = px
    return rgb


def street_sprites(rgb: np.ndarray, p: Passes, frame: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any],
                   sd: dict[str, Any]) -> np.ndarray:
    """T39: 2D street things (lamps, benches, bins, bollards, bike racks, ...) from data/scene/<id>/street.json.

    Each is a few 1-px columns standing on its ground point: stack colours bottom -> top, one px per row (lamps:
    post + head). A pixel is drawn only if the EXR depth there is not nearer than the sprite point (depth_tol):
    buildings, trees and cars in front hide it, like 3D. Colour band from the light at the sprite's ground pixel.
    Positions are global pixels from world coords -> identical in every square.
    """
    f = data_root() / cfg["paths"]["scene"] / frame["square"] / "street.json"
    if not f.exists():
        return rgb
    sc = cfg["street"]
    sp, lc = sc["sprites"], sc["lamps"]
    objs = [o for o in __import__("json").loads(f.read_text("utf-8"))["objects"] if o["k"] == "lamp" or o["k"] in sp]
    if not objs:
        return rgb
    right, up, back = (np.array(a) for a in view_axes(cfg))
    m = frame["m_per_px"]
    x0, y0 = frame["px_window"][:2]
    H, W = p["depth"].shape
    g = cfg["grid"]
    gxy = np.array([g["origin_x"], g["origin_y"]], np.float64)
    cb = (np.array(frame["camera_location"]) - (g["origin_x"], g["origin_y"], 0.0)) @ back
    dz = m / up[2]  # metres of height per screen row
    hexes: dict[str, int] = {}

    def hid(h: str) -> int:
        return hexes.setdefault(h, len(hexes))

    def px(P: np.ndarray) -> tuple[int, int]:
        return int(math.floor(P @ right / m)), int(math.floor(-(P @ up) / m))

    rows: list[tuple[int, int, float, int, int, int]] = []  # gx, gy, expected depth, colour id, base gx, base gy
    for o in objs:
        b = np.array([o["x"], o["y"]], np.float64) - gxy
        if o["k"] == "lamp":
            P = np.array([*b, 0.0])
            bx, by = px(P)
            n = max(3, round(lc["height_m"] / dz))
            arm = np.array([o["ax"], o["ay"], 0.0]) @ right
            hx = [bx] + ([bx + int(np.sign(arm))] if abs(arm) > 0.35 else [])
            for k in range(n + 1):
                Pk = P + np.array([0, 0, k * dz])
                d = cb - Pk @ back
                if k < n - 1:
                    rows.append((bx, by - k, d, hid(lc["post_hex"]), bx, by))
                else:
                    for x in hx:
                        rows.append((x, by - k, d, hid(lc["head_hex"][k - (n - 1)]), bx, by))
            continue
        s = sp[o["k"]]
        a = math.radians(o.get("h", 0.0))
        e = np.array([math.cos(a), math.sin(a), 0.0])
        ln = o.get("len", s["len_m"])
        P0 = np.array([*b, 0.0])
        if ln > 0:
            n = max(2, int(math.ceil(np.linalg.norm([e @ right, e @ up]) * ln / m)) + 1)
            pts = [P0 + e * t for t in np.linspace(-ln / 2, ln / 2, n)]
        else:
            pts = [P0]
        seen: list[tuple[int, int]] = []
        base: list[np.ndarray] = []
        for P in pts:
            q = px(P)
            if q not in seen:
                seen.append(q)
                base.append(P)
        for i, ((bx, by), P) in enumerate(zip(seen, base)):
            stack = s["stack"]
            if i % s["every_px"]:
                if "bike_hex" not in s or (o["seed"] * 31 + i * 7919) % 1000 >= s["bike_share"] * 1000:
                    continue
                stack = [s["stack"][0], s["bike_hex"][(o["seed"] + i) % len(s["bike_hex"])]]
            for k, h in enumerate(stack):
                rows.append((bx, by - k, cb - (P + np.array([0, 0, k * dz])) @ back, hid(h), bx, by))
    a = np.array(rows, np.float64)
    gx, gy, d, ci, bx, by = a[:, 0].astype(int) - x0, a[:, 1].astype(int) - y0, a[:, 2], a[:, 3].astype(int), a[:, 4].astype(int) - x0, a[:, 5].astype(int) - y0
    ok = (gx >= 0) & (gx < W) & (gy >= 0) & (gy < H)
    gx, gy, d, ci, bx, by = gx[ok], gy[ok], d[ok], ci[ok], bx[ok], by[ok]
    vis = p["depth"][gy, gx] >= d - sc["sprite_depth_tol_m"]
    gx, gy, d, ci, bx, by = gx[vis], gy[vis], d[vis], ci[vis], bx[vis], by[vis]
    if not len(gx):
        return rgb
    inb = (bx >= 0) & (bx < W) & (by >= 0) & (by < H)
    lt = p["light"][np.where(inb, by, gy), np.where(inb, bx, gx)]
    band, _ = toon(lt, v, cfg["render"])
    _, shown, _ = class_palette(list(hexes), v, sd)
    col = shown[ci * len(band_levels(v)) + band]
    order = np.argsort(-d, kind="stable")  # far first: nearer sprites win
    rgb = rgb.copy()
    rgb[gy[order], gx[order]] = col[order]
    return rgb


def kmeans_colours(px: np.ndarray, n: int, chroma_w: float, seed: int, iters: int = 25) -> np.ndarray:
    """k-means in Oklab with chroma weighted up, so small saturated groups (trees, red roofs) keep a colour."""
    x = oklab(px) * np.array([1, chroma_w, chroma_w], np.float32)
    rng = np.random.default_rng(seed)
    c = x[[rng.integers(len(x))]]
    for _ in range(n - 1):  # k-means++ init
        d = ((x[:, None] - c[None]) ** 2).sum(-1).min(1)
        c = np.vstack([c, x[rng.choice(len(x), p=d / d.sum())]])
    for _ in range(iters):
        lab = ((x[:, None] - c[None]) ** 2).sum(-1).argmin(1)
        c = np.array([x[lab == k].mean(0) if (lab == k).any() else c[k] for k in range(n)])
    lab = ((x[:, None] - c[None]) ** 2).sum(-1).argmin(1)
    # palette colour = median real pixel of each cluster (stays a colour that actually occurs)
    return np.array([np.median(px[lab == k], 0) for k in range(n) if (lab == k).any()]).round().astype(np.uint8)


def make_palette(img: Image.Image, mat: np.ndarray, sizes: dict[str, int], chroma_w: float, seed: int) -> list[str]:
    """Fixed palette = per surface class colours (so small classes like trees keep their own colours).

    Run once on a test square, then freeze the result in config (never per image).
    """
    rgb = np.asarray(img.convert("RGB"))
    rng = np.random.default_rng(seed)
    cols: set[tuple[int, ...]] = set()
    for name, cls in (("ground", GROUND), ("roof", ROOF), ("wall", WALL)):
        px = rgb[mat == cls]
        px = px[rng.choice(len(px), min(len(px), 20000), replace=False)]
        cols |= {tuple(int(v) for v in c) for c in kmeans_colours(px, sizes[name], chroma_w, seed)}
    return ["#%02x%02x%02x" % c for c in sorted(cols, key=lambda c: sum(c))]


# --- main -----------------------------------------------------------------------------------


def stylize(p: Passes, frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> Image.Image:
    st = cfg["style"]
    shape = p["depth"].shape
    f = v["pixel"]
    roofs_on = cfg.get("roofs", {}).get("enabled")
    if roofs_on and "ro" in p:  # T37: AA rim of rooftop objects joins the object (gets its outline, no light halo)
        mat = p["mat"].copy()
        mat[(mat == ROOF) & (p["ro"] > cfg["roofs"]["ro_min"])] = ROOFOBJ
        p = {**p, "mat": mat}
    sd = v.get("street") if (cfg.get("street", {}).get("enabled")) else None
    if sd and "so" in p:  # T39: 3D street objects (AA rim above so_min joins the object)
        mat = p["mat"].copy()
        mat[p["so"] > cfg["street"]["so_min"]] = STREET
        p = {**p, "mat": mat}
    if v.get("google"):  # T56: real per-building wall/roof colours (variant G)
        p = {**p, **google_override(p, frame, cfg, v["google"])}
    o = v["outline"]
    pal = st["palettes"][v["palette"]] if v["palette"] else []
    walls = v.get("walls") if (cfg.get("facades", {}).get("enabled") and "fh" in p) else None
    fdet = v.get("facade_detail") if (walls and "fk" in p) else None  # T38: walls redrawn at the end
    edge_full = outline_mask(p, o) if (o and (walls or f == 1)) else None
    if walls and not fdet:
        p = {**p, "albedo": facades(p, frame, cfg, edge_full if edge_full is not None else np.zeros(shape, bool))}
    if v.get("ground"):
        p = {**p, "albedo": vivid_albedo(p, frame, v, cfg)}
    og = v.get("osm_ground")
    ids = osm_ground_ids(frame, cfg, shape) if og else None
    photo = p["albedo"]
    if ids is not None:
        p = {**p, "albedo": osm_albedo(p, ids, cfg)}
    else:
        og = None
    q = downsample(p, frame, f)
    # own colour sets per class (T32 trees, T33 walls): (mask, match hexes, shown, outline colours, mode filter on)
    own: list[tuple[np.ndarray, list[str], np.ndarray, np.ndarray, bool]] = []
    if v.get("trees"):
        own.append((q["mat"] == TREE, *class_palette(tree_hexes(cfg), v, v["trees"]), True))
    if walls:
        own.append((q["mat"] == WALL, *class_palette(facade_hexes(cfg), v, walls), False))  # no filter: keeps windows
    if v.get("roof_objects") and roofs_on:
        own.append((q["mat"] == ROOFOBJ, *class_palette(roof_object_hexes(cfg), v, v["roof_objects"]), False))  # T37
    rgb = (srgb(shade(q, v, cfg["render"])) * 255 + 0.5).astype(np.uint8)
    if pal:
        show = np.reshape(display_colours(pal, v), (-1, 3)).astype(np.uint8)
        idx = palette_index(rgb, pal, st)
        for mask, match, shown, _, _ in own:
            idx[mask] = len(show) + palette_index(rgb[mask], match, st)
            show = np.concatenate([show, shown])
        img = Image.fromarray(idx, "P")
        img.putpalette(show.reshape(-1).tolist())
        if v["mode_filter"]:
            img = img.filter(ImageFilter.ModeFilter(v["mode_filter"]))  # majority of 3x3: removes photo speckle
            keep = np.zeros(idx.shape, bool)
            for mask, *_, filt in own:
                if not filt:
                    keep |= mask
            if keep.any():
                fi = np.array(img)
                fi[keep] = idx[keep]
                img = Image.fromarray(fi, "P")
                img.putpalette(show.reshape(-1).tolist())
        rgb = np.asarray(img.convert("RGB"))
    if o:
        rgb = rgb.copy()
        e = edge_full if (f == 1 and edge_full is not None) else outline_mask(q, o)
        k = np.full(e.shape, o["darken"], np.float32)
        for mask, *_ in own:
            k[mask] = 1.0  # own classes: own darker outline colours below
        rgb[e] = (rgb[e] * k[e][:, None]).astype(np.uint8)
        if pal:
            # outline colour snaps into the (displayed) palette; own-class pixels into their colours + outlines
            main = show[: len(pal)]
            out = main[palette_index(rgb, to_hex(main), st)]
            for mask, _, shown, line, _ in own:
                both = np.concatenate([shown, line])
                px = both[palette_index(rgb[mask], to_hex(both), st)]
                em = e[mask]
                px[em] = line[palette_index(rgb[mask][em], to_hex(shown), st)]  # outline = darker twin
                out[mask] = px
            rgb = out
    if og:  # T36: ground drawn straight from class id + light band (outside the 256-colour P image, no speckle filter)
        if f != 1:
            raise ValueError("osm_ground needs pixel: 1")
        _, shown, line = class_palette(osm_hexes(cfg), v, og)
        lv = band_levels(v)
        amb, sun = light_levels(cfg["render"])
        s = np.clip((q["light"] - amb) / sun, 0, v["light_max"])
        if v["bands"]:
            s = np.round(s * v["bands"]) / v["bands"]
        bi = np.abs(s[..., None] - lv).argmin(-1)
        g = q["mat"] == GROUND
        k = ids[g].astype(np.int64) * len(lv) + bi[g]
        e = edge_full[g] if (o and edge_full is not None) else np.zeros(len(k), bool)
        rgb = rgb.copy()
        rgb[g] = np.where(e[:, None], line[k], shown[k])
    if v.get("z2"):  # T59: walls, roofs, ground repainted with the cleaned Google look (google_clean.py)
        if f != 1 or edge_full is None:
            raise ValueError("z2 needs pixel: 1 and outline")
        from google_clean import z2_draw
        rgb = z2_draw(rgb, p, frame, cfg, v, edge_full)
    if v.get("z3"):  # T5A: Z's per-pixel Google colours snapped to our regions (google_sharp.py)
        if f != 1 or edge_full is None:
            raise ValueError("z3 needs pixel: 1 and outline")
        from google_sharp import z3_draw
        rgb = z3_draw(rgb, p, frame, cfg, v, edge_full)
    if fdet:  # T38: walls drawn from scratch, full res, outside the palette
        if f != 1 or edge_full is None:
            raise ValueError("facade_detail needs pixel: 1 and outline")
        rgb = facade_detail(rgb, p, frame, cfg, v, fdet, edge_full)
    rd = v.get("roof_detail") if roofs_on else None
    if rd:  # T37: roofs drawn last, full res, outside the palette
        if f != 1 or edge_full is None:
            raise ValueError("roof_detail needs pixel: 1 and outline")
        rgb = roof_detail(rgb, p, frame, cfg, v, rd, edge_full)
    if sd:  # T39: street objects (3D class) + 2D sprites, drawn last, full res, outside the palette
        if f != 1 or edge_full is None:
            raise ValueError("street needs pixel: 1 and outline")
        rgb = street_sprites(street_detail(rgb, p, frame, cfg, v, sd), p, frame, cfg, v, sd)
    rgb = upsample(rgb, frame, shape, f)
    if og and og.get("photo_hint"):  # optional faint photo texture on the ground (T36, default off)
        g = p["mat"] == GROUND
        lum = srgb(photo[g]) @ LUMA
        k = np.clip(1 + og["photo_hint"] * (lum - og["photo_hint_ref"]), 0, 2)[:, None]
        rgb = rgb.copy()
        rgb[g] = np.clip(rgb[g] * k, 0, 255).astype(np.uint8)
    return Image.fromarray(rgb)


def style_exr(exr: Path, frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> Image.Image:
    return stylize(load_passes(exr), frame, v, cfg)
