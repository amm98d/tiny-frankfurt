"""#24 real-building mask of a district mosaic (no-invented-buildings guard, DECISIONS T46).

built_mask(cfg, d) -> bool array (mosaic px of <d>_<ai_map.source_style>): px of a real building = LoD2 (render pass `bid`
> 0) or a dense patch of OSM-only building px (`mat` roof / wall in >= half of a 7 px box; thin roof / wall px alone are
tree trunks) or of 3D street objects (`mat` street: freight wagons, cars, shelters), plus everything outside the Frankfurt boundary (data/raw/osm/boundary_city.json) shrunk by
guard.boundary_margin_m: LoD2 covers Frankfurt only, so there (Offenbach, Maintal ...) Google's real towns must stay.
Cached as out/mosaic/<d>_builtmask.png (rebuilt when a square's EXR is newer).
guard_alpha(ai, bm, cfg ai_recolour.guard): 0..1 per px = an AI building where the real data has none (05c replaces those
px with Z4b ground; 05b counts them as a failed check: invented_bldg).
"""
from __future__ import annotations

import json
from typing import Any

import numpy as np
import shapely
from PIL import Image

from common import box_sum, path
from shader_style import ROOF, STREET, WALL, load_passes, world_pos

Image.MAX_IMAGE_PIXELS = None
M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)


def oklab(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float32) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.cbrt(lin @ M1.T) @ M2.T


def city_inner(cfg: dict[str, Any]) -> Any:
    """Frankfurt boundary (EPSG:25832, as 11_progress) shrunk by guard.boundary_margin_m, prepared for contains_xy."""
    poi = __import__("importlib").import_module("10_poi")
    els = [e for e in poi.load_elements(path(cfg, "raw") / "osm" / "boundary_city.json", cfg["crs"]) if e["type"] == "relation"]
    g = max((e["geom"] for e in els), key=lambda x: x.area).buffer(-cfg["ai_recolour"]["guard"]["boundary_margin_m"])
    shapely.prepare(g)
    return g


def built_mask(cfg: dict[str, Any], d: str, force: bool = False) -> np.ndarray:
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_builtmask3.png"
    meta = json.loads((mos / f"{d}_{cfg['ai_map']['source_style']}.json").read_text("utf-8"))
    sq = meta["squares"]
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in sq)
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    if f.exists() and f.stat().st_mtime > newest and not force:
        m = np.asarray(Image.open(f)) > 0
        if m.shape == (h, w):  # else the mosaic crop changed: build again
            return m
    out = np.zeros((h, w), np.uint8)
    inner = city_inner(cfg)
    k = 8  # boundary test on a k px grid
    for s in sq:
        frame = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        rw = np.isin(p["mat"], [ROOF, WALL])
        st = p["mat"] == STREET
        b = (p["bid"] > 0.5) | (rw & (box_sum(rw, 3, "edge") >= 0.5 * 49)) | (st & (box_sum(st, 3, "edge") >= 0.5 * 49))
        H, W = b.shape
        ys, xs = np.mgrid[k // 2:H:k, k // 2:W:k]
        P = world_pos(p["depth"], ys.ravel(), xs.ravel(), frame, cfg) + (cfg["grid"]["origin_x"], cfg["grid"]["origin_y"], 0.0)
        ins = shapely.contains_xy(inner, P[:, 0], P[:, 1]).reshape(ys.shape)
        ins = np.repeat(np.repeat(ins, k, 0), k, 1)[:H, :W]
        ins = np.pad(ins, ((0, H - ins.shape[0]), (0, W - ins.shape[1])), mode="edge")
        b |= ~ins
        m = b.astype(np.uint8) * 255
        x0, y0, sw, sh = frame["px_window"]
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        if xb > xa and yb > ya:
            out[ya:yb, xa:xb] |= m[ya - Y0:yb - Y0, xa - X0:xb - X0]
    Image.fromarray(out).save(f)
    print(f"built mask {d}: {f.name}, {int((out > 0).sum())} px", flush=True)
    return out > 0


def water_px(cls: np.ndarray, c: dict[str, Any]) -> np.ndarray:
    """OSM water in the class_style (B) mosaic: its flat blue colours, dense (as 05b water_mask)."""
    x = cls.astype(np.int16)
    w = ((x[..., 2] - x[..., 0]) >= c["b_minus_r"]) & ((x[..., 2] - x[..., 1]) >= c["b_minus_g"])
    r = c["density_r"]
    return w & (box_sum(w, r, "edge") >= c["density"] * (2 * r + 1) ** 2)


def guard_alpha(ai: np.ndarray, bm: np.ndarray, g: dict[str, Any], water: np.ndarray | None = None) -> np.ndarray:
    """0..1 per px: an AI building where the real data has none (see module doc). water (OSM water px, water_px) and
    g["water_px"] around it never count (the AI river is slate grey too)."""
    lab = oklab(ai)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    c = np.hypot(a, b)
    green = (a < g["green"]["a_max"]) & (c > g["green"]["c_min"])
    sl, te = g["slate"], g["terra"]
    slate = (b < sl["b_max"]) & (L > sl["l"][0]) & (L < sl["l"][1]) & (c < sl["c_max"]) & ~green
    terra = (a > te["a_min"]) & (b > te["b_min"]) & (L > te["l"][0]) & (L < te["l"][1]) & ~green

    def near(m: np.ndarray, r: int) -> np.ndarray:
        return box_sum(m, r, "constant") > 0.5

    far = ~near(bm, g["seed_far_px"])
    o = g["open"]  # only open land: dense real town around = the AI's own tall-building offsets, not invented houses
    far &= box_sum(bm, o["r"], "edge") < o["max_share"] * (2 * o["r"] + 1) ** 2
    if water is not None:
        far &= ~near(water, g["water_px"])
    n = (2 * g["seed_r"] + 1) ** 2
    seed = ((box_sum(slate & far, g["seed_r"], "edge") >= sl["share"] * n)
            | (box_sum(terra & far, g["seed_r"], "edge") >= te["share"] * n))
    m = near(seed, g["grow_px"]) & ~near(bm, g["margin_px"]) & ~green
    if water is not None:
        m &= ~near(water, g["water_px"])
    f = g["feather_px"]
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)


def rail_alpha(cls: np.ndarray, bm: np.ndarray, r: dict[str, Any]) -> np.ndarray:
    """0..1 per px: OSM railway land (track fields: B mosaic ballast / rail colours, dense in a box) without a real
    building (bm, + margin_px): the AI drew houses on the Hbf tracks (owner 2026-11-18) -> 05c shows Z4b's tracks there."""
    hexes = np.array([[int(h[i:i + 2], 16) for i in (1, 3, 5)] for h in r["hex"]], np.uint8)
    rail = (cls[..., None, :] == hexes).all(-1).any(-1)
    k = r["r"]
    yard = rail | (box_sum(rail, k, "edge") >= r["share"] * (2 * k + 1) ** 2)
    yard &= box_sum(rail, k, "edge") >= r["min_share"] * (2 * k + 1) ** 2
    m = yard & ~(box_sum(bm, r["margin_px"], "constant") > 0.5)
    f = r["feather_px"]
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)
