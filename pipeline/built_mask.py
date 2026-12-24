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


def real_mask(cfg: dict[str, Any], d: str) -> np.ndarray:
    """#24 QC: px of real structures in the 3D render (building id, roof / wall, street surfaces incl. decks / rails),
    everywhere (built_mask adds all px outside Frankfurt). Cached as out/mosaic/<d>_realmask.png."""
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_realmask.png"
    meta = json.loads((mos / f"{d}_{cfg['ai_map']['source_style']}.json").read_text("utf-8"))
    sq = meta["squares"]
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in sq)
    if f.exists() and f.stat().st_mtime > newest:
        m = np.asarray(Image.open(f)) > 0
        if m.shape == (h, w):
            return m
    out = np.zeros((h, w), np.uint8)
    for s in sq:
        frame = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        rw = np.isin(p["mat"], [ROOF, WALL])
        st = p["mat"] == STREET
        b = (p["bid"] > 0.5) | (rw & (box_sum(rw, 3, "edge") >= 0.5 * 49)) | (st & (box_sum(st, 3, "edge") >= 0.5 * 49))
        x0, y0, sw, sh = frame["px_window"]
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        if xb > xa and yb > ya:
            out[ya:yb, xa:xb] |= (b.astype(np.uint8) * 255)[ya - Y0:yb - Y0, xa - X0:xb - X0]
    Image.fromarray(out).save(f)
    print(f"real mask {d}: {f.name}, {int((out > 0).sum())} px", flush=True)
    return out > 0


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
        if not cfg["districts"].get(d, {}).get("lod2_everywhere"):   # #38: LoD2 outside Frankfurt too -> guard everywhere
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


def field_mask(cfg: dict[str, Any], d: str) -> np.ndarray:
    """#24 round 4 (config field_mask): "real building near" mask for the FIELD rules (soil / field / open-field / field-house
    alphas in 05c + 05f). built_mask() counts every px outside Frankfurt as built (no 3D data there), so fake houses and
    fake orchards on farmland outside the city border were never cleaned (NE fields, NE village). Here: the 3D render's
    structures (real_mask) everywhere + outside Frankfurt only px near a house in the photo (Z4b light walls / red roofs,
    grown by grow_px). Cached as out/mosaic/<d>_fieldmask.png."""
    import pyvips
    fc, f = cfg["field_mask"], path(cfg, "mosaic") / f"{d}_fieldmask.png"
    bm = built_mask(cfg, d)
    if d in (fc.get("skip") or []):   # airport: runways / aprons are open base-class land too (field fills turned them green)
        return bm
    src = path(cfg, "mosaic") / f"{d}_{cfg['ai_map']['source_style']}.tif"
    if f.exists() and f.stat().st_mtime > max(src.stat().st_mtime, (path(cfg, "mosaic") / f"{d}_builtmask3.png").stat().st_mtime):
        m = np.asarray(Image.open(f)) > 0
        if m.shape == bm.shape:
            return m
    rm = real_mask(cfg, d)
    out = rm.copy()
    Z = pyvips.Image.new_from_file(str(src))[:3]
    h, w = bm.shape
    q, g = cfg["qc"]["field"], fc["grow_px"]
    for y0 in range(0, h, 2048):
        a, b = max(0, y0 - g), min(h, y0 + 2048 + g)
        zl = oklab(np.ndarray(buffer=Z.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, 3)))
        C = np.hypot(zl[..., 1], zl[..., 2])
        hp = ((zl[..., 0] > q["wall_l"]) & (C < q["wall_c"])) | ((zl[..., 1] > q["roof_a"]) & (C > q["roof_c"]))
        hp = box_sum(hp.astype(np.float32), fc["dense_r"], "edge") >= fc["dense"] * (2 * fc["dense_r"] + 1) ** 2
        near = box_sum(hp.astype(np.float32), g, "constant") > 0.5
        e = min(h, y0 + 2048)
        out[y0:e] |= (near & bm[a:b])[y0 - a:e - a]
    Image.fromarray(out.astype(np.uint8) * 255).save(f)
    print(f"field mask {d}: {f.name}, {int(out.sum())} px (built mask {int(bm.sum())})", flush=True)
    return out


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


def soil_alpha(src: np.ndarray, bm: np.ndarray, hexes: list[str], s: dict[str, Any], g: dict[str, Any],
               water: np.ndarray | None = None) -> np.ndarray:
    """0..1 per px: bare soil fields (Z4b drawn in the soil colours, field-sized, on open land, away from real buildings):
    the AI left faint house outlines there (owner 2026-11-19) -> 05c shows the Z4b field (clean soil)."""
    hx = np.array([[int(h[i:i + 2], 16) for i in (1, 3, 5)] for h in [*hexes, *s.get("extra_hex", [])]], np.uint8)
    zl, tl = oklab(src), oklab(hx)
    soil = np.zeros(src.shape[:2], bool)
    for t in tl:  # Oklab distance to any soil / sand colour (shading tolerant)
        soil |= np.sqrt(((zl - t) ** 2).sum(-1)) < s.get("tol", 0.0)
    soil |= (src[..., None, :] == hx).all(-1).any(-1)
    r = s["r"]
    m = soil | (box_sum(soil, r, "edge") >= s["share"] * (2 * r + 1) ** 2)
    m &= box_sum(soil, r, "edge") >= s["min_share"] * (2 * r + 1) ** 2
    m &= ~(box_sum(bm, s["far_px"], "constant") > 0.5)   # real sheds / farm buildings keep their AI drawing
    if water is not None:
        m &= ~(box_sum(water, g["water_px"], "constant") > 0.5)
    f = s["feather_px"]
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)


def clone_map(fill: np.ndarray, bad: np.ndarray, feat: np.ndarray, c: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each px to fill: a source px at a nearby shift (8 directions, step .. max_px) that is not bad and whose Z4b
    surroundings (feat: box-mean Oklab) look alike (field from field, forest from forest), nearest shift first.
    Returns (iy, ix) source index maps (identity elsewhere) and the px left unfilled. Tiled, so only areas to fill cost."""
    H, W = fill.shape
    iy, ix = np.mgrid[0:H, 0:W].astype(np.int32)
    left = fill.copy()
    t, M = c["tile_px"], c["max_px"]
    sh = sorted({(dy * d, dx * d) for d in range(c["step_px"], M + 1, c["step_px"])
                 for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx}, key=lambda s: s[0] ** 2 + s[1] ** 2)
    for fm in (c["feat_max"], c["feat_max"] * c["loose"], c["feat_max"] * c.get("loose2", c["loose"])):  # later passes: looser likeness
     for ty in range(0, H, t):
        for tx in range(0, W, t):
            sl = (slice(ty, min(H, ty + t)), slice(tx, min(W, tx + t)))
            todo = left[sl]
            if not todo.any():
                continue
            yy, xx = np.nonzero(todo)
            yy, xx = yy + ty, xx + tx
            for dy, dx in sh:
                sy, sx = yy + dy, xx + dx
                ok = (sy >= 0) & (sy < H) & (sx >= 0) & (sx < W)
                sy2, sx2 = np.clip(sy, 0, H - 1), np.clip(sx, 0, W - 1)
                ok &= ~bad[sy2, sx2] & (np.abs(feat[sy2, sx2] - feat[yy, xx]).sum(-1) < fm)
                if ok.any():
                    iy[yy[ok], xx[ok]], ix[yy[ok], xx[ok]] = sy2[ok], sx2[ok]
                    left[yy[ok], xx[ok]] = False
                    yy, xx = yy[~ok], xx[~ok]
                    if not len(yy):
                        break
    return iy, ix, left


def draw_pylon(img: np.ndarray, cx: int, by: int, h: int, p: dict[str, Any]) -> None:
    """Line-art lattice pylon (as the AI draws them) standing at (cx, by) (img px, base centre), h px tall, in place."""
    from PIL import Image, ImageDraw
    W = int(h * 0.6) + 8
    x0, y0 = cx - W // 2, by - h - 4
    lay = Image.new("RGBA", (W, h + 8 + int(h * 0.15)), (0, 0, 0, 0))
    dr = ImageDraw.Draw(lay)
    col, lw = tuple(int(p["hex"][i:i + 2], 16) for i in (1, 3, 5)), p["line_px"]
    c, top = W // 2, 4
    sh = (0, 0, 0, p["shadow_alpha"])  # soft ground shadow to the lower right
    dr.line([(c, h + 4), (c + int(h * 0.45), h + 4 + int(h * 0.12))], fill=sh, width=max(3, lw * 3))
    bw, tw = h * 0.16, h * 0.03
    def lx(f): return c - (bw + (tw - bw) * f)
    def rx(f): return c + (bw + (tw - bw) * f)
    def yy(f): return top + h * (1 - f)
    dr.line([(lx(0), yy(0)), (lx(1), yy(1))], fill=col + (255,), width=lw)
    dr.line([(rx(0), yy(0)), (rx(1), yy(1))], fill=col + (255,), width=lw)
    for f0, f1 in ((0, .2), (.2, .38), (.38, .55), (.55, .7), (.7, .85), (.85, 1)):
        dr.line([(lx(f0), yy(f0)), (rx(f1), yy(f1))], fill=col + (255,), width=max(1, lw - 1))
        dr.line([(rx(f0), yy(f0)), (lx(f1), yy(f1))], fill=col + (255,), width=max(1, lw - 1))
    for f, arm in ((.62, .5), (.8, .42), (.95, .3)):
        y = yy(f)
        dr.line([(c - h * arm, y), (c + h * arm, y)], fill=col + (255,), width=lw)
        for s in (-1, 1):  # insulators
            dr.line([(c + s * h * arm * .92, y), (c + s * h * arm * .92, y + h * .05)], fill=col + (255,), width=max(1, lw - 1))
    a = np.asarray(lay).astype(np.float32)
    H, Wimg = img.shape[:2]
    ya, xa = max(0, y0), max(0, x0)
    yb, xb = min(H, y0 + a.shape[0]), min(Wimg, x0 + a.shape[1])
    if yb <= ya or xb <= xa:
        return
    sub = a[ya - y0:yb - y0, xa - x0:xb - x0]
    al = sub[..., 3:] / 255
    img[ya:yb, xa:xb] = (img[ya:yb, xa:xb] * (1 - al) + sub[..., :3] * al + 0.5).astype(np.uint8)


def mean_fill(img: np.ndarray, ok: np.ndarray, radii: list[int]) -> np.ndarray:
    """Per px: mean of the ok px in the smallest box (radius from radii) that has any (for px clone_map left)."""
    out = np.zeros(img.shape, np.float32)
    done = np.zeros(ok.shape, bool)
    okf = ok.astype(np.float32)
    for rr in radii:
        n = box_sum(okf, rr, "edge")
        m = (n > 0.5) & ~done
        if m.any():
            out[m] = (box_sum(img * okf[..., None], rr, "edge")[m] / n[m][:, None])
            done |= m
        if done.all():
            break
    return out


def field_house_alpha(ai: np.ndarray, src: np.ndarray, bm: np.ndarray, soil_hex: list[str], h: dict[str, Any],
                      water: np.ndarray | None = None) -> np.ndarray:
    """0..1 per px: AI house shapes on fields (owner 2026-11-19: faint / soil-coloured houses left on farmland). Field = Z4b
    soil colour or open green (not dark tree green); house px = AI not green and far from the Z4b colour under it (walls,
    roofs, outlines); dense in a box, no real building near (bm + far_px)."""
    hx = np.array([[int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in soil_hex], np.uint8)
    zl, al = oklab(src), oklab(ai)
    zc = np.hypot(zl[..., 1], zl[..., 2])
    soil = (src[..., None, :] == hx).all(-1).any(-1)
    fgreen = (zl[..., 1] < -0.02) & (zl[..., 0] > h["green_l_min"])          # open field green, not dark canopy
    r = h["r"]
    field = box_sum(soil | fgreen, r, "edge") >= h["field_share"] * (2 * r + 1) ** 2
    agreen = (al[..., 1] < -0.02) & (np.hypot(al[..., 1], al[..., 2]) > 0.03)
    de = np.sqrt(((al - zl) ** 2).sum(-1))
    house = field & ~agreen & (de > h["de_min"])
    n = (2 * r + 1) ** 2  # houses = strong light / dark contrast (walls, roofs, ink); plain striped fields are calm
    lm = box_sum(al[..., 0], r, "edge") / n
    house &= np.sqrt(np.maximum(box_sum(al[..., 0] ** 2, r, "edge") / n - lm * lm, 0)) >= h["l_std_min"]
    seed = box_sum(house, r, "edge") >= h["share"] * (2 * r + 1) ** 2
    m = (box_sum(seed, h["grow_px"], "constant") > 0.5) & field & ~agreen
    m &= ~(box_sum(bm, h["far_px"], "constant") > 0.5)
    if water is not None:
        m &= ~(box_sum(water, 8, "constant") > 0.5)
    f = h["feather_px"]
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)


M1I = np.linalg.inv(M1)
M2I = np.linalg.inv(M2)


def to_rgb(lab: np.ndarray) -> np.ndarray:
    lin = np.clip((lab @ M2I.T) ** 3 @ M1I.T, 0, 1)
    c = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    return np.clip(c * 255 + 0.5, 0, 255).astype(np.uint8)


def field_alpha(ai: np.ndarray, src: np.ndarray, bm: np.ndarray, soil_hex: list[str], h: dict[str, Any],
                water: np.ndarray | None = None) -> np.ndarray:
    """0..1 per px: open fields (Z4b soil colour or light open green, dense, no real building near): the AI drew houses on
    them in every colour, also field-green ones (owner 2026-11-19) -> 05f shows Z4b recoloured to the AI's colours."""
    hx = np.array([[int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in soil_hex], np.uint8)
    zl = oklab(src)
    soil = (src[..., None, :] == hx).all(-1).any(-1)
    fgreen = (zl[..., 1] < -0.02) & (zl[..., 0] > h["green_l_min"])
    r = h["r"]
    m = box_sum(soil | fgreen, r, "edge") >= h["field_share"] * (2 * r + 1) ** 2
    m &= ~(box_sum(bm, h["far_px"], "constant") > 0.5)
    if water is not None:
        m &= ~(box_sum(water, 8, "constant") > 0.5)
    f = h["feather_px"]
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)


def transfer(src: np.ndarray, ref: np.ndarray, w: np.ndarray, radii: list[int], ratio: list[float]) -> np.ndarray:
    """Z4b (src) recoloured to the local colours of ref (the AI picture): per px Oklab mean / std over the w px in a box
    (smallest radius with enough w px), src normalised by its own stats over the same px."""
    zl, rl = oklab(src), oklab(ref)
    out = zl.copy()
    done = np.zeros(w.shape, bool)
    wf = w.astype(np.float32)
    for rr in radii:
        n = box_sum(wf, rr, "edge")
        m = (n > 0.2 * (2 * rr + 1) ** 2 * 0.05) & ~done
        if not m.any():
            continue
        def st(l: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
            s1 = box_sum(l * wf[..., None], rr, "edge")[m] / n[m][:, None]
            s2 = box_sum(l * l * wf[..., None], rr, "edge")[m] / n[m][:, None]
            return s1, np.sqrt(np.maximum(s2 - s1 * s1, 1e-6))
        mz, sz = st(zl)
        mr, sr = st(rl)
        k = np.clip(sr / sz, ratio[0], ratio[1])
        k[:, 1:] = np.minimum(k[:, 1:], 1.0)        # colour detail never above Z4b's own (no neon spots)
        o = (zl[m] - mz) * k + mr
        c0 = np.hypot(mr[:, 1], mr[:, 2]) + 0.03     # chroma at most the reference's local chroma + a little
        c1 = np.hypot(o[:, 1], o[:, 2])
        sc = np.minimum(1.0, c0 / np.maximum(c1, 1e-6))
        o[:, 1:] *= sc[:, None]
        out[m] = o
        done |= m
        if done.all():
            break
    return to_rgb(out)


def open_field_alpha(cls_ids: np.ndarray, tree: np.ndarray, bm: np.ndarray, valid: np.ndarray, h: dict[str, Any],
                     water: np.ndarray | None = None) -> np.ndarray:
    """0..1 per px: open land from the real data (OSM ground class base / grass / garden / construction in
    <d>_roadcls.png, no rendered tree, no real building near, no water): fields, meadows, lawns. The AI drew houses there
    in every colour (owner 2026-11-19) -> 05f shows Z4b in the AI's colours."""
    ok = np.isin(cls_ids, h["classes"]) & ~(box_sum(tree, h["tree_px"], "constant") > 0.5) & valid
    r = h["r"]
    m = ok & (box_sum(ok, r, "edge") >= h["share"] * (2 * r + 1) ** 2)
    m &= ~(box_sum(bm, h["far_px"], "constant") > 0.5)
    if water is not None:
        m &= ~(box_sum(water, 8, "constant") > 0.5)
    f = h["feather_px"]
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)


class ColourLut:
    """#24 T46 round 3: learned colour map Z4b -> AI look of one district (owner 2026-11-19: no dark smudges, no washed
    blotches). Fit: on clean px (no fake, not a fill) the mean Oklab shift (AI picture - Z4b) per Z4b colour bin, per class
    (tree / other), fine bins with a coarse-bin and class-mean fallback. Apply: Z4b + shift of its bin, so the fill keeps
    Z4b's crisp texture (real fields, trees, pylons) in the colours the AI gives those Z4b colours nearby."""

    def __init__(self, c: dict[str, Any]) -> None:
        self.c = c
        self.lv = [tuple(c["bins"]), tuple(c["coarse_bins"])]
        self.s = [np.zeros((2, int(np.prod(b)), 4), np.float64) for b in self.lv]   # sum dL da db, count

    def _idx(self, lab: np.ndarray, bins: tuple[int, int, int]) -> np.ndarray:
        lo, hi = np.array(self.c["lo"], np.float32), np.array(self.c["hi"], np.float32)
        q = np.clip(((lab - lo) / (hi - lo) * np.array(bins)).astype(np.int32), 0, np.array(bins) - 1)
        return (q[..., 0] * bins[1] + q[..., 1]) * bins[2] + q[..., 2]

    def fit(self, src: np.ndarray, ref: np.ndarray, w: np.ndarray, tree: np.ndarray) -> None:
        rl = oklab(ref[w])
        t = tree[w].astype(np.int64)
        k = (t == 0) | (np.hypot(rl[:, 1], rl[:, 2]) >= self.c["tree_min_chroma"])   # trees: learn the AI's green crowns only
        zl, rl, t = oklab(src[w][k]), rl[k], t[k]
        d = rl - zl
        for s, bins in zip(self.s, self.lv):
            i = self._idx(zl, bins)
            for k in range(3):
                np.add.at(s[..., k], (t, i), d[:, k])
            np.add.at(s[..., 3], (t, i), 1.0)

    def apply(self, src: np.ndarray, tree: np.ndarray) -> np.ndarray:
        zl = oklab(src)
        t = tree.astype(np.int64)
        n0 = self.c["min_n"]
        g = self.s[1].sum(1)                                  # class mean shift (last fallback)
        out = (g[:, :3] / np.maximum(g[:, 3:], 1)).astype(np.float32)[t]
        for s, bins in zip(self.s[::-1], self.lv[::-1]):    # coarse, then fine overwrites where it has enough px
            m = s[..., :3] / np.maximum(s[..., 3:], 1)
            i = self._idx(zl, bins)
            ok = s[..., 3][t, i] >= n0
            out[ok] = m[t[ok], i[ok]]
        lim = self.c["max_shift"]
        return to_rgb(zl + np.clip(out, -lim, lim))
