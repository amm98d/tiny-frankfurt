"""#19 PROTOTYPE: light-data ("aux") tile set + height grid for time of day / weather in the viewer (web/time.js).

Plan: docs/plans/19_time_weather.md. Reads the stitched style mosaic (config time.style), the render AOV cache of
15_light (out/mosaic/<d>_light_aov.npz: building id, material, normal, height) and the ground classes (<d>_roadcls.png).
Writes out/tiles/<d>_aux/:
  <d>_aux.dzi + <d>_aux_files/<level>/<x>_<y>.webp   same DZI grid as the colour tiles, lossless WebP RGBA:
      R, G = surface normal (octahedral), B = height above ground (m, 1 m steps),
      A = class (bits 0-2: 0 other, 1 road, 2 walk, 3 green, 4 water, 5 roof, 6 wall, 7 tree) | light (bits 3-7, L):
        full-res level: L 1..15 = window px, lit rank (L-1)/15 (lit when below the runtime share); L 16..31 = lamp glow
        coarse levels:  L = sqrt(glow density / e_max) * 31 (lit windows at ref_share + lamps, area mean, pre-blurred)
      coarse levels sample the block centre px (normal, height, class stay one real px).
  heights.png   top-down max building height per ground cell (m, 8 bit), for the sun shadow pass
  aux.json      size, levels, map px -> height-grid matrix, render sun, runtime settings (config time.runtime), mast lights
Idempotent: tiles skipped when aux.json exists (only its runtime settings are refreshed; --force = redo). Numbers: config time.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image

from common import base_args, box_sum, load_config, m_per_px, path, view_axes
from qa_time_weather import features, npz_memmap

Image.MAX_IMAGE_PIXELS = None
F = np.float32
CLS = {"other": 0, "road": 1, "walk": 2, "green": 3, "water": 4, "roof": 5, "wall": 6, "tree": 7}


def octa(n: np.ndarray) -> np.ndarray:
    """Unit normals (..., 3) -> octahedral 2 x uint8."""
    n = n / np.maximum(np.abs(n).sum(-1, keepdims=True), 1e-6)
    p = n[..., :2].copy()
    neg = n[..., 2] < 0
    q = (1 - np.abs(p[..., ::-1])) * np.where(p >= 0, 1, -1)
    p[neg] = q[neg]
    return np.clip(np.round((p * 0.5 + 0.5) * 255), 0, 255).astype(np.uint8)


def ground_map(cfg: dict[str, Any], origin: list[int]) -> tuple[np.ndarray, Any]:
    """Affine map (mosaic px x, y, height m, 1) -> ground (px, py) in m relative to the grid origin."""
    right, up, _ = view_axes(cfg)
    m = m_per_px(cfg)
    Mi = np.linalg.inv(np.array([[right[0], right[1]], [up[0], up[1]]]))
    # u = (mx + o0) m = Mi row..; v = -(my + o1) m - z up2
    A = np.zeros((2, 4))
    for i in range(2):
        A[i] = [Mi[i, 0] * m, -Mi[i, 1] * m, -Mi[i, 1] * up[2], Mi[i, 0] * m * origin[0] - Mi[i, 1] * m * origin[1]]
    return A, up


def strips(cfg: dict[str, Any], q: dict[str, Any], col: Any, A: dict[str, np.ndarray], cls: np.ndarray,
           T: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Full-res aux RGBA (H, W, 4) uint8 + glow density (H, W) float32."""
    H, W = cls.shape
    aux = np.zeros((H, W, 4), np.uint8)
    dens = np.zeros((H, W), F)
    r = T["lamp"]["r"]
    M = 2 * r + 2
    step = T["strip_px"]
    gw = T["glow"]
    for y0 in range(0, H, step):
        y1 = min(H, y0 + step)
        Y0, Y1 = max(0, y0 - M), min(H, y1 + M)
        P = features(q, col, A, cls, Y0, Y1, 0, W)
        lamp = P["lamp"]
        lg = np.clip(box_sum(box_sum(lamp, r), r) / (2 * r + 1) ** 4 * (2 * r + 1) ** 2.5, 0, 1.4) / 1.4   # = qa glow(), 0..1
        cut = slice(y0 - Y0, y0 - Y0 + (y1 - y0))
        P = {k: v[cut] for k, v in P.items()}
        lg = lg[cut]
        bld, wall, roof = P["bld"] > 0.5, P["wall"] > 0.5, P["roof"] > 0.5
        n = P["n"].astype(F)
        c = np.zeros(bld.shape, np.uint8)
        for k in ("walk", "road", "green", "water"):
            c[P[k] > 0.5] = CLS[k]
        c[(P["tree"] > 0.5)] = CLS["tree"]
        c[bld] = np.where(n[bld][:, 2] > 0.5, CLS["roof"], CLS["wall"])
        c[roof] = CLS["roof"]
        c[wall] = CLS["wall"]
        win = P["win"] > 0.5
        L = np.zeros(bld.shape, np.uint8)
        gl = np.round(lg * 15).astype(np.uint8)
        L[gl > 0] = 16 + gl[gl > 0]
        L[win] = 1 + np.minimum(14, (P["cell"][win] * 15).astype(np.uint8))
        z = np.asarray(A["z"][y0:y1])
        h = np.where(bld, np.clip(np.round(z), 0, T["height_max_m"]), 0).astype(np.uint8)
        aux[y0:y1, :, :2] = octa(n)
        aux[y0:y1, :, 2] = h
        aux[y0:y1, :, 3] = c | (L << 3)
        dens[y0:y1] = gw["w_window"] * (win & (P["cell"] < gw["ref_share"])) + gw["w_lamp"] * P["lamp"]
        print(f"  aux rows {y1}/{H}", end="\r")
    print()
    return aux, dens


def height_grid(cfg: dict[str, Any], A: dict[str, np.ndarray], G: np.ndarray, T: dict[str, Any], W: int, H: int
                ) -> tuple[np.ndarray, dict[str, Any]]:
    """Top-down max height per ground cell (cell_m) from every building px (its ground point from px + height)."""
    cm = T["heights"]["cell_m"]
    cs = np.array([[0, 0], [W, 0], [0, H], [W, H]], F)
    gp = np.stack([G[i, 0] * cs[:, 0] + G[i, 1] * cs[:, 1] + G[i, 3] for i in range(2)], 1)
    x0, y0 = gp.min(0) - 50
    x1, y1 = gp.max(0) + 50
    gw, gh = int(math.ceil((x1 - x0) / cm)), int(math.ceil((y1 - y0) / cm))
    hg = np.zeros(gh * gw, np.uint8)
    for r0 in range(0, H, 512):
        r1 = min(H, r0 + 512)
        g = np.asarray(A["g"][r0:r1])
        ys, xs = np.nonzero(g >= 0)
        z = np.asarray(A["z"][r0:r1])[ys, xs].astype(np.float64)
        ys = ys + r0
        px = G[0, 0] * xs + G[0, 1] * ys + G[0, 2] * z + G[0, 3]
        py = G[1, 0] * xs + G[1, 1] * ys + G[1, 2] * z + G[1, 3]
        cx = ((px - x0) / cm).astype(np.int64)
        cy = ((y1 - py) / cm).astype(np.int64)
        k = (cx >= 0) & (cx < gw) & (cy >= 0) & (cy < gh)
        np.maximum.at(hg, cy[k] * gw + cx[k], np.clip(np.round(z[k]), 0, T["height_max_m"]).astype(np.uint8))
        print(f"  heights rows {r1}/{H}", end="\r")
    print()
    hg = hg.reshape(gh, gw)
    rc = T["heights"]["close_cells"]
    if rc > 0:   # grey closing: fills the 1-cell holes between the projected px (max then min)
        sh = [(dy, dx) for dy in range(-rc, rc + 1) for dx in range(-rc, rc + 1)]

        def shift_op(a: np.ndarray, op: Any, fill: int) -> np.ndarray:
            p = np.pad(a, rc, constant_values=fill)
            out = a.copy()
            for dy, dx in sh:
                out = op(out, p[rc + dy:rc + dy + a.shape[0], rc + dx:rc + dx + a.shape[1]])
            return out
        hg = shift_op(shift_op(hg, np.maximum, 0), np.minimum, 255)
    # (mx, my, h) -> height-grid cell coords (u right, v down = south)
    to = [[G[0, 0] / cm, G[0, 1] / cm, G[0, 2] / cm, (G[0, 3] - x0) / cm],
          [-G[1, 0] / cm, -G[1, 1] / cm, -G[1, 2] / cm, (y1 - G[1, 3]) / cm]]
    return hg, {"w": gw, "h": gh, "cell_m": cm, "to_cell": to}


def pyramid(aux: np.ndarray, dens: np.ndarray, T: dict[str, Any], out: Path, name: str, tile: int) -> int:
    H, W = aux.shape[:2]
    maxl = int(math.ceil(math.log2(max(W, H))))
    gw = T["glow"]
    files = out / f"{name}_files"
    e = dens
    n = 0
    for lvl in range(maxl, -1, -1):
        f = 2 ** (maxl - lvl)
        lw, lh = max(1, math.ceil(W / f)), max(1, math.ceil(H / f))
        if lvl == maxl:
            im = aux
        else:
            yi = np.minimum(np.arange(lh) * f + f // 2, H - 1)
            xi = np.minimum(np.arange(lw) * f + f // 2, W - 1)
            im = aux[yi][:, xi].copy()
            # glow density: area mean of the previous level (2x2, edge-padded), then a small blur at this level
            p = np.pad(e, ((0, e.shape[0] % 2), (0, e.shape[1] % 2)), mode="edge")
            e = p.reshape(p.shape[0] // 2, 2, p.shape[1] // 2, 2).mean((1, 3)).astype(F)[:lh, :lw]
            br = gw["blur_px"]
            eb = box_sum(box_sum(e, br, "edge"), br, "edge") / (2 * br + 1) ** 4 if br > 0 else e
            L = np.round(31 * np.sqrt(np.clip(eb / gw["e_max"], 0, 1))).astype(np.uint8)
            im[..., 3] = (im[..., 3] & 7) | (L << 3)
        d = files / str(lvl)
        d.mkdir(parents=True, exist_ok=True)
        for ty in range(0, lh, tile):
            for tx in range(0, lw, tile):
                Image.fromarray(np.ascontiguousarray(im[ty:ty + tile, tx:tx + tile]), "RGBA").save(
                    d / f"{tx // tile}_{ty // tile}.webp", lossless=True, exact=True, quality=40, method=2)
                n += 1
        print(f"  level {lvl}: {lw}x{lh}", end="\r")
    print()
    (out / f"{name}.dzi").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<Image xmlns="http://schemas.microsoft.com/deepzoom/2008"\n'
        f'  Format="webp"\n  Overlap="0"\n  TileSize="{tile}"\n  >\n  <Size \n    Height="{H}"\n    Width="{W}"\n  />\n</Image>\n',
        "utf-8")
    return maxl


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    T = cfg["time"]
    d = args.district or T["district"]
    if args.tiles:
        print("19_aux works per district (mosaic px); use --district")
        return 1
    mos = path(cfg, "mosaic")
    name = f"{d}_aux"
    out = path(cfg, "tiles") / name
    aj = out / "aux.json"
    if aj.exists() and not args.force:   # tiles + heights done: only the runtime settings are refreshed from config
        meta = json.loads(aj.read_text("utf-8"))
        meta["runtime"] = T["runtime"]
        aj.write_text(json.dumps(meta, indent=1), "utf-8")
        print(f"{out} exists: runtime settings refreshed (--force = redo all)")
        return 0
    out.mkdir(parents=True, exist_ok=True)
    qt = cfg["qa"]["time_weather"]
    q = {"window": T["window"], "lamp": T["lamp"], "ground": qt["ground"], "tree_green": qt["tree_green"]}
    col = np.asarray(pyvips.Image.new_from_file(str(mos / f"{d}_{T['style']}.tif"))[0:3].numpy())
    A = npz_memmap(mos / f"{d}_light_aov.npz")
    cls = np.asarray(Image.open(mos / f"{d}_roadcls.png"))
    H, W = cls.shape
    origin = json.loads((mos / f"{d}_{T['style']}.json").read_text("utf-8"))["origin_px"]
    G, up = ground_map(cfg, origin)
    print(f"{d}: {W}x{H}")
    hg, grid = height_grid(cfg, A, G, T, W, H)
    Image.fromarray(hg, "L").save(out / "heights.png", optimize=True)
    print(f"  heights.png {grid['w']}x{grid['h']} ({grid['cell_m']} m)")
    aux, dens = strips(cfg, q, col, A, cls, T)
    maxl = pyramid(aux, dens, T, out, name, cfg["tiles"]["tile_size"])
    lj = path(cfg, "tiles") / f"{d}_light" / "light.json"
    lights = [p[:2] for p in json.loads(lj.read_text("utf-8"))["lights"]] if lj.exists() else []
    r = cfg["render"]
    meta = {"district": d, "style": T["style"], "size": [W, H], "maxl": maxl, "tile": cfg["tiles"]["tile_size"],
            "grid": grid, "render_sun": {"az": r["sun_azimuth_deg"], "el": r["sun_elevation_deg"]},
            "screen_up_px_per_m": up[2] / m_per_px(cfg), "glow_e_max": T["glow"]["e_max"],
            "glow_ref_share": T["glow"]["ref_share"], "classes": CLS, "lights": lights, "runtime": T["runtime"]}
    (out / "aux.json").write_text(json.dumps(meta, indent=1), "utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
