"""T5A style Z3: Z's colours (per-pixel Google, Z's de-haze + grade + palette) snapped to OUR clean regions.

03_render.py --restyle --style Z3 runs shader_style.stylize (B structure: our outlines, street objects, markings),
which calls z3_draw to repaint walls, roofs, ground and trees:
  1. Z colour per pixel (full res, no Kuwahara): de-haze + Z grade (variant Z's numbers, config z3.from)
  2. regions from our passes: building id x wall/roof x face direction, ground per OSM class, trees
  3. samples: Google pixels whose depth matches ours, eroded away from region edges (no bleed, no wobble)
  4. region-limited denoise (mean of same-region samples in a small window), holes (trees in front, missing
     mesh, Google poking outside our silhouette) filled from the nearest samples of the SAME region; regions
     without samples -> district region reference (z2 region file, Z grade), so never B / G+ colours
  5. Z's palette (google32, drawn as Z), each region kept to its few most used tones, majority filter per region
  6. trees: Z canopy green per tree region (Google samples, heavy smoothing) x our toon light bands
  7. our outlines (B), darkened + snapped to the palette like Z
Same parameters everywhere, only small fixed windows -> overlaps match.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from google_clean import NONE, code_keys, has_google, interior, load_stats, mode3, region_codes
from google_pixel import load_google
from shader_style import (GROUND, TREE, display_colours, google_grade, linear, oklab, oklab_to_rgb8,
                          osm_ground_ids, palette_index, srgb, to_hex)
from google_clean import toon_mult

TREE_CODE = -1000  # ground codes are -2 - class id (> -1000)


def z_lab(cfg: dict[str, Any], square: str, zv: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """(Oklab (H, W, 3) = Z's colour before palette, full res; Google depth (H, W))."""
    rgb, zg = load_google(cfg, square)
    lin = linear(rgb)
    hz = zv["dehaze"]
    if hz["t"] < 1:  # veil: c = J t + A (1 - t)
        a = linear(np.array(hz["veil_rgb"], np.float32) / 255)
        lin = np.clip((lin - a * (1 - hz["t"])) / hz["t"], 0, 1)
    lab = oklab(srgb(lin) * 255)
    h, w = lab.shape[:2]
    return google_grade(lab.reshape(-1, 3), zv["grade"], "all").reshape(h, w, 3).astype(np.float32), zg


def shift(a: np.ndarray, dy: int, dx: int, fill: Any) -> np.ndarray:
    """a moved so out[y, x] = a[y + dy, x + dx] (outside = fill)."""
    h, w = a.shape[:2]
    out = np.full_like(a, fill)
    ys, yd = (slice(dy, h), slice(0, h - dy)) if dy >= 0 else (slice(0, h + dy), slice(-dy, h))
    xs, xd = (slice(dx, w), slice(0, w - dx)) if dx >= 0 else (slice(0, w + dx), slice(-dx, w))
    out[yd, xd] = a[ys, xs]
    return out


def region_mean(lab: np.ndarray, ok: np.ndarray, code: np.ndarray, r: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean of ok pixels with the same code in a (2r+1)^2 window (disc). (mean, count)."""
    s = np.zeros_like(lab)
    n = np.zeros(code.shape, np.float32)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dy * dy + dx * dx > r * r + r:
                continue
            m = shift(ok, dy, dx, False) & (shift(code, dy, dx, NONE - 7) == code)
            s += np.where(m[..., None], shift(lab, dy, dx, 0), 0)
            n += m
    return s / np.maximum(n, 1)[..., None], n


def fill_region(lab: np.ndarray, ok: np.ndarray, code: np.ndarray, iters: int) -> tuple[np.ndarray, np.ndarray]:
    """Grow ok pixels into same-code holes (mean of filled 8-neighbours per step), at most iters steps."""
    lab, ok = lab.copy(), ok.copy()
    nbs = [(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx]
    for _ in range(iters):
        todo = ~ok & (code != NONE)
        if not todo.any():
            break
        s = np.zeros_like(lab)
        n = np.zeros(code.shape, np.float32)
        for dy, dx in nbs:
            m = shift(ok, dy, dx, False) & (shift(code, dy, dx, NONE - 7) == code) & todo
            s += np.where(m[..., None], shift(lab, dy, dx, 0), 0)
            n += m
        new = n > 0
        if not new.any():
            break
        lab[new] = s[new] / n[new][:, None]
        ok |= new
    return lab, ok


def topk(idx: np.ndarray, code: np.ndarray, mask: np.ndarray, k: int, share: float, pal_lab: np.ndarray) -> np.ndarray:
    """Per region keep its k most used palette indices (each >= share of the region); others -> nearest kept."""
    out = idx.copy()
    sel = mask & (code != NONE)
    c, i = code[sel], idx[sel].astype(np.int64)
    rk, rinv = np.unique(c, return_inverse=True)
    lab = rinv * 256 + i
    u, cnt = np.unique(lab, return_counts=True)
    reg, col = u // 256, u % 256
    tot = np.bincount(reg, weights=cnt, minlength=len(rk))
    order = np.lexsort((col, -cnt, reg))  # per region: most used first (ties: lower index)
    reg_o, col_o, cnt_o = reg[order], col[order], cnt[order]
    first = np.r_[0, np.flatnonzero(np.diff(reg_o)) + 1]
    rank = np.arange(len(reg_o)) - np.repeat(first, np.diff(np.r_[first, len(reg_o)]))
    keep = (rank < k) & ((cnt_o >= share * tot[reg_o]) | (rank == 0))
    kept = np.zeros((len(rk), 256), bool)
    kept[reg_o[keep], col_o[keep]] = True
    bad = ~kept[rinv, i]
    if bad.any():
        d = ((pal_lab[i[bad]][:, None] - pal_lab[None]) ** 2).sum(-1)
        d[~kept[rinv[bad]][:, : len(pal_lab)]] = np.inf
        i = i.copy()
        i[bad] = d.argmin(1)
        out[sel] = i
    return out


def z3_draw(rgb: np.ndarray, p: dict[str, np.ndarray], frame: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any],
            edge: np.ndarray) -> np.ndarray:
    z = v["z3"]
    square = frame["square"]
    if not has_google(cfg, square):
        print(f"z3: no Google render for {square}, B here")
        return rgb
    st = cfg["style"]
    zv = st["variants"][z["from"]]  # Z: de-haze, grade, palette, drawn palette
    lab, zg = z_lab(cfg, square, zv)
    classes = list(cfg["osm_ground"]["classes"])
    osm = osm_ground_ids(frame, cfg, p["depth"].shape)
    z2 = st["variants"][z["stats_from"]]["z2"]
    code, _ = region_codes(p, osm, {"bins": z["bins"]})
    mat = p["mat"]
    tree = mat == TREE
    code[tree] = TREE_CODE
    keep = [classes.index(c) for c in z["osm_keep"] if c in classes]
    draw = code != NONE
    if keep and osm is not None:  # crisp OSM lines stay as B (markings, rails)
        draw &= ~((mat == GROUND) & np.isin(osm, keep))
    code = np.where(draw, code, NONE)

    # district reference per region (z2 region file, Z grade): lit level for shadow test, colour for unseen regions
    stats = load_stats(cfg, z2)
    reg = stats["regions"]
    loc, inv = np.unique(code, return_inverse=True)
    inv = inv.reshape(code.shape)
    keys = code_keys(np.where(loc < -1 - len(classes), 0, loc), p.get("bid_gids"), classes)
    ref = np.full((len(loc), 3), np.nan, np.float32)
    for i, k in enumerate(keys):
        if loc[i] in (NONE, TREE_CODE):
            continue
        if k in reg:
            ref[i] = reg[k][:3]
        elif not k.startswith("g|"):  # other faces of the same building part
            g, part, _ = k.split("|")
            same = [reg[x][:3] for x in (f"{g}|{part}|{b}" for b in range(32)) if x in reg]
            if same:
                ref[i] = np.median(np.array(same), 0)
    okr = ~np.isnan(ref[:, 0])
    if okr.any():
        ref[okr] = google_grade(ref[okr], zv["grade"], "all")

    # 3. samples: Google sees our surface, away from region edges; trees: Google canopy (green) pixels
    t = z["trees"]
    ok = draw & ~tree & (np.abs(zg - p["depth"]) < z["depth_tol_m"])
    ok |= draw & tree & (lab[..., 1] < t["sample_a_max"]) & (lab[..., 0] > t["sample_l_min"])
    inn = np.ones(code.shape, bool)
    c = code
    for _ in range(z["erode_px"]):
        inn &= interior(c)
        c = np.where(inn, code, NONE - 3)
    ok_in = ok & inn
    has_in = np.isin(loc, np.unique(code[ok_in]))  # regions with no interior samples use their edge samples
    ok_in |= ok & ~has_in[inv]

    # 4. denoise inside regions + fill holes from the same region's nearest lit samples
    col, n = region_mean(lab, ok_in, code, z["smooth_r"])
    if z["tree_smooth_r"] != z["smooth_r"]:
        ct, nt = region_mean(lab, ok_in & tree, code, z["tree_smooth_r"])
        col[tree], n[tree] = ct[tree], nt[tree]
    good = (n > 0) & draw
    refl = ref[inv, 0]
    shade = good & ~np.isnan(refl) & (col[..., 0] < refl - z["shadow_l"])  # baked shadow: kept, never spread
    filled, fgood = fill_region(col, good & ~shade, code, z["fill_iters"])
    col = np.where(good[..., None], col, filled)
    good |= fgood
    miss = draw & ~good
    if miss.any():  # region without (lit) samples: its district reference
        got = miss & okr[inv]
        col[got] = ref[inv[got]]
        good |= got
        # still nothing (building never seen by Google): any filled neighbour region, else stays B
        filled, fgood = fill_region(col, good, np.where(draw, 0, NONE), 4 * z["fill_iters"])
        col = np.where(good[..., None], col, filled)
        good |= fgood
    print(f"z3 {square}: {int(ok_in.sum())} samples, {int(miss.sum())} px without region samples, "
          f"{int((draw & ~good).sum())} left as B")
    draw &= good
    for name in z.get("flat_classes", []):  # e.g. water: one Z colour = the class's district reference
        if name in classes:
            m = draw & (code == -2 - classes.index(name)) & okr[inv]
            col[m] = ref[inv[m]]

    # 6. trees: Z canopy colour x our light bands (crisp 3D shading on our tree shapes)
    if tree.any():
        mult = toon_mult(p["light"], v, cfg["render"])
        lum = (mult @ np.array([0.2126, 0.7152, 0.0722], np.float32))
        ref = t["light_ref"]  # fixed (same in every square)
        cl = col[tree]
        cl[:, 0] = np.clip(cl[:, 0] + t["l_gain"] * (np.cbrt(lum[tree] / ref) - 1) * cl[:, 0] + t["l_add"], 0, 1)
        cl[:, 1:] *= t["chroma"]
        col[tree] = cl

    # 5. Z palette, few tones per region, majority per region
    pal = st["palettes"][zv["palette"]]
    show = np.reshape(display_colours(pal, zv), (-1, 3)).astype(np.uint8)
    pal_lab = oklab(np.array([[int(h[i : i + 2], 16) for i in (1, 3, 5)] for h in pal]))
    idx = palette_index(oklab_to_rgb8(col), pal, st).astype(np.int64)
    if z["tones"]:
        idx = topk(idx, code, draw & (code > -2), z["tones"], z["tone_share"], pal_lab)  # building faces
        if z["ground_tones"]:  # ground classes span squares: per-square tones can seam
            idx = topk(idx, code, draw & ((code <= -2) & (code != TREE_CODE)), z["ground_tones"], z["tone_share"], pal_lab)
        if z["tree_tones"]:
            idx = topk(idx, code, draw & tree, z["tree_tones"], z["tone_share"], pal_lab)
    if z["mode_passes"]:
        cc = np.where(draw, code - code.min() + 1, 0)
        lb = mode3((cc << 16) | idx, draw, z["mode_passes"])
        idx = lb & 0xFFFF
    out = rgb.copy()
    px = show[idx[draw]]
    o = v["outline"]
    if o:
        e = edge[draw]
        k = np.where(tree[draw], z["tree_outline_darken"], np.where((mat == GROUND)[draw], z["ground_outline_darken"],
                                                                      o["darken"]))
        px[e] = (px[e] * k[e][:, None]).astype(np.uint8)
        px[e] = show[palette_index(px[e], to_hex(show), st)]
    out[draw] = px
    return out
