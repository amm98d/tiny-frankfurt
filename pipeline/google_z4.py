"""T5B styles Z4a / Z4b: Z's final pixels, only sharper. Never adds a colour Z does not draw.

Called from google_pixel.style_google when the variant has `z4` (03_render.py --restyle --style Z4a|Z4b).
  1. Z exactly as T58 (same de-haze, grade, Kuwahara, google32 palette, majority filter), but WITHOUT Z's
     outlines from Google depth (wobbly mesh edges)
  2. Z4b only (z4.tidy), per region from OUR render passes (building x wall/roof x face direction, OSM ground
     class incl. water; our trees are left as Z):
     a. colour bleed (Z's tree greens never count as bleed): a pixel near its region border whose Z colour is rare in its own region nearby but common
        in a neighbour region nearby (Google's mesh wobbling past our silhouette) takes the most common Z colour
        of nearby pixels of its own region
     b. speckle: 3x3 majority (mode) filter that only counts pixels of the same region
     Only palette indices move, so every colour is still one of Z's.
  3. OUR outlines (shader_style.outline_mask, B's numbers; not on our trees / street objects / rooftop objects,
     Z shows Google's; not on Z's green pixels = Google trees in front), darkened and snapped to the drawn
     palette exactly as Z does.
  3b. #24 (z4.soil, DECISIONS T46): bare soil in Z's palette is salmon pink (ploughed fields, nurseries); the AI read it as
     roofs and drew whole villages on farmland. Soil colours on open ground (mat ground / tree, OSM class in soil.classes)
     inside a field-sized patch (>= soil.min_share of a (2 soil.r + 1)^2 box) are drawn as soil browns (soil.map, drawn hex
     -> new hex; the one place Z4b draws a colour Z does not).
  4. #3 (z4.details): crisp details drawn in (OSM lines, B's street / roof objects, small 3D models, landmark
     colours) + a stamp layer for after the AI (pipeline/z4_details.py).
Fixed small windows, same parameters everywhere -> overlaps match.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

from common import box_sum, path
from google_clean import NONE, interior, region_codes
from google_pixel import z_index
from google_sharp import shift
from shader_style import GROUND, ROOF, ROOFOBJ, TREE, WALL, load_passes, oklab, osm_ground_ids, outline_mask, palette_index, to_hex


def our_edges(p: dict[str, np.ndarray], o: dict[str, Any], cfg: dict[str, Any], skip: list[str]) -> np.ndarray:
    """B's outline mask, minus pixels of things Z draws from Google instead of us (trees, street/roof objects)."""
    e = outline_mask(p, o)
    if "tree" in skip:
        e &= p["mat"] != TREE
    if "street" in skip and "so" in p:
        e &= p["so"] <= cfg["street"]["so_min"]
    if "roofobj" in skip and "ro" in p:
        e &= p["ro"] <= cfg["roofs"]["ro_min"]
    return e


def drop_ghosts(p: dict[str, np.ndarray], zb: np.ndarray, g: dict[str, Any]) -> int:
    """#24 round 4 (see-through airport): LoD2 buildings Google's mesh sees straight through (Google depth more than
    g.behind_m behind ours on >= g.share of the building's px, >= g.min_px px; Terminal 1 + Pier A are ~100 m glass walls
    in LoD2) become ground in the passes: no outlines, no wall / roof tidy regions, no roof objects -> Z4b = the photo
    there (the real, solid, low buildings). Only in g.squares when given (the stadium's open roof centre passes the test
    too). Returns the number of px."""
    bld = np.isin(p["mat"], [ROOF, WALL, ROOFOBJ]) & ("bid" in p)
    if not bld.any():
        return 0
    bid = p["bid"].astype(np.int64)
    ids, inv = np.unique(bid[bld], return_inverse=True)
    tot = np.bincount(inv)
    behind = np.bincount(inv, weights=(zb - p["depth"])[bld] > g["behind_m"])
    bad = ids[(behind >= g["share"] * tot) & (tot >= g["min_px"])]
    m = bld & np.isin(bid, bad)
    if m.any():
        up = np.median(p["normal"][p["mat"] == GROUND], 0) if (p["mat"] == GROUND).any() else np.array([0, 0, 1])
        p["mat"][m], p["depth"][m], p["normal"][m] = GROUND, zb[m], up
        for k in ("ro", "so", "bid", "fh", "ft", "fk", "fs"):
            if k in p:
                p[k][m] = 0
    return int(m.sum())


def bleed_fix(idx: np.ndarray, code: np.ndarray, t: dict[str, Any], k: int, keep: np.ndarray) -> tuple[np.ndarray, int]:
    """Step 2a. Candidates = region pixels within band_px of another region (not keep[colour]). Window = disc r."""
    ok = code != NONE
    inn = ok.copy()
    c = code
    for _ in range(t["band_px"]):
        inn &= interior(c)
        c = np.where(inn, code, NONE - 3)
    ys, xs = np.nonzero(ok & ~inn & ~keep[idx])
    cb, ib = code[ys, xs], idx[ys, xs]
    h, w = code.shape
    r = t["r"]
    offs = [(dy, dx) for dy in range(-r, r + 1) for dx in range(-r, r + 1) if (dy or dx) and dy * dy + dx * dx <= r * r + r]
    own_c, own_n, oth_c, oth_n = (np.zeros(len(ys), np.int32) for _ in range(4))
    for dy, dx in offs:
        y, x = ys + dy, xs + dx
        v = (y >= 0) & (y < h) & (x >= 0) & (x < w)
        y, x = np.clip(y, 0, h - 1), np.clip(x, 0, w - 1)
        cs, isame = code[y, x], idx[y, x] == ib
        own = v & (cs == cb) & inn[y, x]  # own region, away from its border (trusted)
        oth = v & (cs != cb) & (cs != NONE)
        own_c += own & isame
        own_n += own
        oth_c += oth & isame
        oth_n += oth
    own_s = own_c / np.maximum(own_n, 1)
    oth_s = oth_c / np.maximum(oth_n, 1)
    bad = (own_n >= t["min_own"]) & (oth_n > 0) & (own_s <= t["own_max"]) & (oth_s >= t["other_min"])
    sel = np.flatnonzero(bad)
    if not len(sel):
        return idx, 0
    hist = np.zeros((len(sel), k), np.int32)
    rows = np.arange(len(sel))
    ys, xs, cb = ys[sel], xs[sel], cb[sel]
    for dy, dx in offs:
        y, x = ys + dy, xs + dx
        v = (y >= 0) & (y < h) & (x >= 0) & (x < w)
        y, x = np.clip(y, 0, h - 1), np.clip(x, 0, w - 1)
        own = v & (code[y, x] == cb) & inn[y, x]
        hist[rows[own], idx[y, x][own]] += 1  # one hit per row per offset -> no duplicate indices
    out = idx.copy()
    out[ys, xs] = hist.argmax(1)  # ties -> lower palette index (fixed)
    return out, len(sel)


def region_mode(idx: np.ndarray, code: np.ndarray, passes: int) -> np.ndarray:
    """Step 2b. 3x3 majority over same-region pixels only (centre wins ties); NONE pixels untouched."""
    ok = code != NONE
    code = np.unique(code, return_inverse=True)[1].reshape(code.shape).astype(np.int32)  # compact (memory)
    idx = idx.astype(np.uint8)
    nb = [(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
    order = [4] + [i for i in range(9) if i != 4]
    cs = [shift(code, dy, dx, -1) for dy, dx in nb]
    same = [c == code for c in cs]  # neighbour is in the pixel's own region (outside image: never)
    for _ in range(passes):
        ix = [shift(idx, dy, dx, 0) for dy, dx in nb]
        best, bc = idx.copy(), np.zeros(idx.shape, np.int8)
        for i in order:
            cnt = sum(((ix[j] == ix[i]) & same[j]).astype(np.int8) for j in range(9))
            cnt[~same[i]] = 0
            take = cnt > bc
            best, bc = np.where(take, ix[i], best), np.where(take, cnt, bc)
        idx = np.where(ok, best, idx)
    return idx.astype(np.int64)


def soil(out: np.ndarray, pi: np.ndarray, show: np.ndarray, mat: np.ndarray, osm: np.ndarray | None,
         s: dict[str, Any], cfg: dict[str, Any]) -> tuple[np.ndarray, int]:
    """Salmon soil -> soil browns on whole fields (see 3b). pi = drawn palette index per px."""
    hexes = to_hex(show)
    src = [hexes.index(h) for h in s["map"] if h in hexes]
    if not src:
        return out, 0
    m = np.isin(pi, src) & np.isin(mat, [GROUND, TREE])
    if osm is not None:
        names = list(cfg["osm_ground"]["classes"])
        m &= np.isin(osm, [names.index(c) for c in s["classes"]])
    r = s["r"]
    seed = box_sum(m, r, "edge") >= s["min_share"] * (2 * r + 1) ** 2
    m &= box_sum(seed, r, "edge") > 0.5
    tgt = np.array([[int(h[i:i + 2], 16) for i in (1, 3, 5)] for h in s["map"].values()], np.uint8)
    lut = np.full(len(show), -1)
    for k, h in enumerate(s["map"]):
        if h in hexes:
            lut[hexes.index(h)] = k
    out = out.copy()
    out[m] = tgt[lut[pi[m]]]
    return out, int(m.sum())


def style_z4(frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> Image.Image:
    st = cfg["style"]
    z = v["z4"]
    zv = {**st["variants"][z["from"]], "outline": None}
    if zv["pixel"] != 1:
        raise ValueError("z4 needs Z at pixel: 1")
    square = frame["square"]
    idx, show, zb = z_index(frame, zv, cfg)
    idx = idx.astype(np.int64)
    p = load_passes(path(cfg, "render") / f"{square}.exr")
    if p["depth"].shape != idx.shape:
        raise RuntimeError(f"{square}: render {p['depth'].shape} != Google {idx.shape}")
    if z.get("ghost") and square in z["ghost"].get("squares", [square]):
        print(f"z4 {square}: {drop_ghosts(p, zb, z['ghost'])} px of see-through LoD2 buildings -> ground", flush=True)
    g = z.get("green")  # Z palette colours of Google trees: kept by the tidy, no outlines on them
    lab = oklab(show)
    green = (lab[:, 1] < g["a_max"]) & (np.linalg.norm(lab[:, 1:], axis=1) > g["c_min"]) if g else np.zeros(len(show), bool)
    t = z.get("tidy")
    osm = osm_ground_ids(frame, cfg, idx.shape) if (t or z.get("details") or z.get("soil")) else None
    if t:
        code, _ = region_codes(p, osm, {"bins": t["bins"]})
        if "tree" in t["skip"]:
            code[p["mat"] == TREE] = NONE
        idx, n = bleed_fix(idx, code, t["bleed"], len(show), green)
        idx = region_mode(idx, code, t["mode_passes"])
        print(f"z4 {square}: {n} bleed px fixed")
    out = show[idx]
    e = our_edges(p, st["variants"][z["outline_from"]]["outline"], cfg, z["outline_skip"])
    e &= ~green[idx]  # Google tree canopy in front of our building edge: no line through the tree
    out[e] = (out[e] * st["variants"][z["from"]]["outline"]["darken"]).astype(np.uint8)  # Z's darken
    pi = palette_index(out, to_hex(show), st)
    out = show[pi]  # as Z: outline colours snap into the drawn palette
    if z.get("soil"):
        out, n = soil(out, pi, show, p["mat"], osm, z["soil"], cfg)
        print(f"z4 {square}: {n} soil px", flush=True)
    if z.get("details"):  # #3: crisp OSM / 3D details before the AI + stamp layer for after it (z4_details.py)
        from z4_details import z4_details
        out = z4_details(out, p, frame, cfg, show, green[idx], e, osm)
    return Image.fromarray(np.ascontiguousarray(out))
