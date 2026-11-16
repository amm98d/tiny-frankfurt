"""Post-AI road + bike-lane stamps: Z4b's crisp road structure back onto AIC3 (config roads_stamp).

The AI redraw (05b) smooths roads into one flat grey; Z4b still has the crisp kerbs, lane markings, tram rails, red
cycle strips and the real road tone. This puts them back after the AI, like the tiny-detail stamps (05c `stamp`):
  - visible-ground class mosaic (cached, out/mosaic/<d>_<cls_file>.png): OSM ground class per mosaic px where our
    render shows ground (not buildings, bridges, trees, street objects) -> occlusion comes for free.
  - road mask = surface classes, minus tree green in base or source, shrunk guard_px away from non-ground px.
  - lines (line classes, bike-strip colour, road edge) -> base + lines * (Z4b - base): crisp.
  - rest of the road -> base + tone * (Z4b local colour - base local colour) + texture * (Z4b detail - base detail)
    (local colour = box mean over road px only), so the AI's painterly shading stays unless texture is high.
Writes out/mosaic/<d>_<out_style>.tif (+ .json) with strength `use`; then 06_tile.py --style <out_style>.
--mockup: out/qa/roads_stamp/sheet.png (spots in config, every strength). Skips work already done unless --force.

--v2 (config roads_stamp.v2, owner: v1 far too timid): bold. Every visible road / sidewalk / bike-lane px (same
class mosaic, so buildings, trees, bridges, cars still win) takes Z4b's px, plus only a little AI texture
(ai_texture x the AI's L detail around its local road mean). Pink/red AI smears (AIC3 reddish on ground where Z4b is
not red, near the roads) -> Z4b. A seam band of 1-2 px inside the stamp edge blends to the AI (seam alphas).
Writes out/mosaic/<d>_<v2.out_style>.tif; --mockup --v2: out/qa/roads_stamp/sheet_v2.png (Z4b | AIC3 | v1 | v2).

--v3 (config roads_stamp.v3, owner review at the Alte Bruecke): on top of the v2 mosaic.
  red: Z4b thin red strips (opening strip_r) stay, exact Z4b px; every other red near lane ground or a strip goes (v2
    missed bridge decks: not ground, and Z4b red was right next to the smear). Red near a Z4b red blob off the ground
    (roofs, Portikus) stays.
  water (switch water.enabled, off since 2026-11-11): v2 px that look like water (Oklab near the Z4b water colour) on Z4b water, or connected to it within halo_px
    -> one flat Z4b water colour (AIC3's +-ripple bands were the halo).
  trees: render tree px where the AI is grey / teal (low local chroma: the smudges) -> Z4b px + a little AI detail,
    grey lifted to tree green (chroma floor, hue clamped); blended by a soft weight. (A detail-vs-Z4b test was tried:
    it flags the AI's crisp flat-shaded crowns, not the smudges.)
Writes out/mosaic/<d>_<v3.out_style>.tif; --mockup --v3: out/qa/roads_stamp/sheet_v3_crops.png (Z4b | AIC3 | v2 | v3).

--v4 (config roads_stamp.v4, owner: bike lanes matter most; v3 strips were patchy): v3 (Z4b strips off unless
  keep_z4b_strips), then OUR bike lanes straight from OSM, post-AI, as continuous crisp red strips: painted lanes
  (cycleway[:side]=lane) at the carriageway edge, tracks just outside it, highway=cycleway + bicycle=designated paths
  along their centreline (bridges included). A mosaic px gets lane red where its visible render surface (world xy from
  the depth pass) lies inside a lane polygon: ground px for every lane, bridge-deck px only for lanes of bridge ways ->
  buildings, trees, bridges in front and cars (street objects) hide it for free. Lit / shade colour from the light
  pass, a darker edge where the lane meets other visible ground. Cached mask out/mosaic/<d>_<v4.mask_file>.png.
  Writes out/mosaic/<d>_<v4.out_style>.tif; --mockup --v4: out/qa/roads_stamp/sheet_v4.png (Z4b | v3 | v4).

--v5 (config roads_stamp.v5, owner: v4 lanes off the road edges, kinks at way joins): road lanes no longer trust the
  OSM centreline + width alone. Lane ways are joined end to end into chains (shared node, straightest continuation;
  bridge ways and the street after them too). Per side the carriageway / deck edge is fitted from the render: visible
  px near the chain (world xy) -> offset across it; carriageway classes + bridge decks inside, other visible stuff
  outside; best split per bin, median, gaps interpolated, clamped near the OSM width, smoothed over a few metres.
  The lane sits a fixed gap inside that edge (tracks outside). Lane pieces near a bridge also paint deck px (no gap at
  the bridge ends). Paths, occlusion and colours as v4. Cache out/mosaic/<d>_<v5.mask_file>.png.
  Writes out/mosaic/<d>_<v5.out_style>.tif; --mockup --v5 also writes out/qa/roads_stamp/sheet_v5.png (Z4b | v4 | v5).

--lora (#16): same steps on the LoRA chain: base_style and every out_style renamed by lora_train.redraw.styles
(AIC3 -> LORA1C3, AIC3roads2 -> LORA1roads2, AIC3roads5 -> LORA1roads5). Cached class / render / lane masks are shared.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
import shapely
from shapely.geometry import LineString, Polygon
from PIL import Image, ImageDraw

from common import box_sum, base_args, load_config, lora_styles, path, resolve_squares
from osm_ground import find_osm, load_osm, parse_m, road_width
from shader_style import GROUND, TREE, hex_rgb, light_levels, load_passes, osm_ground_ids, world_pos

Image.MAX_IMAGE_PIXELS = None
NONE = 255
M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)


CHUNK_ROWS = 512  # #24: per-pixel colour maths in row chunks (city-batch mosaics: 200+ Mpx, temporaries per chunk)


def _oklab(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float32) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.cbrt(lin @ M1.T) @ M2.T


def _to_rgb(lab: np.ndarray) -> np.ndarray:
    lin = np.clip(((lab @ np.linalg.inv(M2).T.astype(np.float32)) ** 3) @ np.linalg.inv(M1).T.astype(np.float32), 0, 1)
    s = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    return np.clip(s * 255 + 0.5, 0, 255).astype(np.uint8)


def _rows(f: Any, a: np.ndarray, dtype: Any) -> np.ndarray:
    if a.ndim < 3 or a.shape[0] <= CHUNK_ROWS:
        return f(a)
    out = np.empty(a.shape, dtype)
    for y in range(0, a.shape[0], CHUNK_ROWS):
        out[y:y + CHUNK_ROWS] = f(a[y:y + CHUNK_ROWS])
    return out


def oklab(rgb: np.ndarray) -> np.ndarray:
    return _rows(_oklab, rgb, np.float32)


def to_rgb(lab: np.ndarray) -> np.ndarray:
    return _rows(_to_rgb, lab, np.uint8)


def box(m: np.ndarray, r: int) -> np.ndarray:
    """Sum over a (2r+1)^2 box (zero padded), any trailing channels."""
    return box_sum(m, r)  # #20: float64 strips (city-size mosaics)


def grow(m: np.ndarray, r: int) -> np.ndarray:
    return box(m, r) > 0 if r > 0 else m


def class_mosaic(cfg: dict[str, Any], d: str, force: bool) -> np.ndarray:
    """OSM ground class id per mosaic px where our render shows bare ground, else NONE (cached PNG)."""
    rs = cfg["roads_stamp"]
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_{rs['cls_file']}.png"
    meta = json.loads((mos / f"{d}_{rs['source_style']}.json").read_text("utf-8"))
    sq = meta["squares"]
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in sq)
    if f.exists() and f.stat().st_mtime > newest and not force:
        return np.asarray(Image.open(f))
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    out = np.full((h, w), NONE, np.uint8)
    so_min = cfg["street"]["so_min"]
    for s in sq:
        frame = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        ids = osm_ground_ids(frame, cfg, p["depth"].shape)
        if ids is None:
            raise RuntimeError(f"{s}: no ground_osm.png (run 02_prepare_scene.py --osm-only)")
        ground = (p["mat"] == GROUND) & ~(p.get("so", np.zeros(1)) > so_min)
        a = np.where(ground, ids, NONE).astype(np.uint8)
        x0, y0, sw, sh = frame["px_window"]
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        src = a[ya - Y0:yb - Y0, xa - X0:xb - X0]
        dst = out[ya:yb, xa:xb]
        dst[src != NONE] = src[src != NONE]   # union (squares overlap; same world -> same class)
        print(f"  classes {s}")
    Image.fromarray(out).save(f)
    return out


def masks(cfg: dict[str, Any], cls: np.ndarray, base: np.ndarray, src: np.ndarray
          ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(road, line, side) masks in mosaic px. side = sidewalk-type px within side_px of the road (tone only)."""
    rs = cfg["roads_stamp"]
    names = list(cfg["osm_ground"]["classes"])
    ids = lambda ks: [names.index(k) for k in ks if k in names]  # noqa: E731
    road = np.isin(cls, ids(rs["surface"]))
    g = rs["green"]
    ok = ~grow(cls == NONE, rs["guard_px"])
    for im in (base, src):
        lab = oklab(im)
        ok &= ~((lab[..., 1] < g["a_max"]) & (np.hypot(lab[..., 1], lab[..., 2]) > g["c_min"]))
    road &= ok
    side = np.isin(cls, ids(rs["sides"])) & ok & grow(road, rs["side_px"])
    line = np.isin(cls, ids(rs["lines"]))
    for hx in rs["bike_hex"]:
        line |= (src == np.array(hex_rgb(hx), np.uint8)).all(-1)
    if rs["edge"]:
        other = (cls != NONE) & ~np.isin(cls, ids(rs["surface"]))   # sidewalk / paving / grass next to the road
        line |= grow(other, 1)
    return road, line & road, side


def tone(LA: np.ndarray, LZ: np.ndarray, m: np.ndarray, s: dict[str, float], r: int, dl: float) -> np.ndarray:
    """Oklab of the masked area: L = base L shifted to the source's local mean (tone) + source detail (texture) + dl,
    a/b -> source a/b (chroma: drops the AI's pink smears around the red strips)."""
    w = m.astype(np.float32)[..., None]
    n = np.maximum(box(w, r), 1e-6)
    mA, mZ = box(LA * w, r) / n, box(LZ * w, r) / n
    out = LA.copy()
    out[..., 0] += s["tone"] * (mZ[..., 0] - mA[..., 0]) + s["texture"] * ((LZ - mZ) - (LA - mA))[..., 0] + dl
    out[..., 1:] += s["chroma"] * (LZ[..., 1:] - LA[..., 1:])
    return out


def compose(base: np.ndarray, src: np.ndarray, road: np.ndarray, line: np.ndarray, side: np.ndarray,
            s: dict[str, float], r: int) -> np.ndarray:
    LA, LZ = oklab(base), oklab(src)
    surf = road & ~line
    out = LA.copy()
    out[surf] = tone(LA, LZ, surf, s, r, -s["contrast"])[surf]
    out[side] = tone(LA, LZ, side, {**s, "chroma": s["side_chroma"]}, r, s["contrast"])[side]
    rgb = to_rgb(out).astype(np.float32)
    rgb = np.where(line[..., None], base + s["lines"] * (src.astype(np.float32) - base), rgb)
    keep = ~(road | side)
    rgb[keep] = base[keep]   # untouched px stay bit-exact
    return np.clip(rgb + 0.5, 0, 255).astype(np.uint8)


def masks_v2(cfg: dict[str, Any], cls: np.ndarray, base: np.ndarray, src: np.ndarray
             ) -> tuple[np.ndarray, np.ndarray]:
    """v2 (stamp, smear) masks: stamp = visible road + sidewalk + bike-lane px (sidewalks only near roads), not tree
    green, shrunk guard_px from non-ground; smear = reddish AI px on ground near the stamp where Z4b is not red."""
    v = cfg["roads_stamp"]["v2"]
    names = list(cfg["osm_ground"]["classes"])
    ids = lambda ks: [names.index(k) for k in ks if k in names]  # noqa: E731
    road = np.isin(cls, ids(v["surface"]))
    m = road | (np.isin(cls, ids(v["sides"])) & grow(road, v["side_px"]))
    ok = ~grow(cls == NONE, v["guard_px"])
    g = v["green"]
    LA, LZ = oklab(base), oklab(src)
    for lab in (LA, LZ):
        ok &= ~((lab[..., 1] < g["a_max"]) & (np.hypot(lab[..., 1], lab[..., 2]) > g["c_min"]))
    m &= ok
    sm = v["smear"]
    hue = np.degrees(np.arctan2(LA[..., 2], LA[..., 1]))
    zred = LZ[..., 1] >= sm["z_a_max"]
    # ground px: Z4b not red here; non-ground px (AI drew the lane over our trees / building edges): no Z4b red near
    zok = np.where(cls != NONE, ~zred, ~grow(zred, sm["z_clear_px"]))
    near = grow(m, sm["px"]) & zok

    def red(a_min: float) -> np.ndarray:
        return (LA[..., 1] > a_min) & (hue > sm["hue"][0]) & (hue < sm["hue"][1]) & near

    core = red(sm["a_min"])
    smear = core | (red(sm["a_lo"]) & grow(core, sm["grow_px"]))
    return m, smear


def fill(img: np.ndarray, hole: np.ndarray, r: int, steps: int) -> np.ndarray:
    """Hole px <- mean of the non-hole px in a (2r+1)^2 box, grown inwards step by step (rest: left as is)."""
    out = img.astype(np.float32).copy()
    ok = ~hole
    for _ in range(steps):
        todo = ~ok
        if not todo.any():
            break
        w = ok.astype(np.float32)
        n = box(w, r)
        mean = box(out * w[..., None], r) / np.maximum(n, 1e-6)[..., None]
        new = todo & (n > 0)
        out[new] = mean[new]
        ok |= new
    return out


def compose_v2(base: np.ndarray, src: np.ndarray, m: np.ndarray, smear: np.ndarray, v: dict[str, Any],
               cls: np.ndarray) -> np.ndarray:
    """Z4b on the stamp mask (+ ai_texture x AI L detail), seam alphas on the 1-2 px edge band; smears: Z4b on
    ground, else filled from the AI's own non-smear px around (no Z4b trees / walls pasted into the painting)."""
    LA, LZ = oklab(base), oklab(src)
    w = m.astype(np.float32)
    r = v["texture_r"]
    meanA = box(LA[..., 0] * w, r) / np.maximum(box(w, r), 1e-6)
    out = LZ.copy()
    out[..., 0] += v["ai_texture"] * (LA[..., 0] - meanA)
    rgb = to_rgb(out).astype(np.float32)
    a = w.copy()
    inner = m
    for al in v["seam"]:   # band k px inside the stamp edge -> seam[k-1]
        nxt = ~grow(~inner, 1)
        a[inner & ~nxt] = al
        inner = nxt
    a[smear] = 1.0
    g = smear & ~m & (cls != NONE)
    rgb[g] = src[g]
    o = smear & (cls == NONE)
    if o.any():
        f = v["smear"]["fill"]
        rgb[o] = fill(base, smear, f["r"], f["steps"])[o]
    res = base.astype(np.float32) * (1 - a[..., None]) + rgb * a[..., None]
    keep = ~(m | smear)
    res[keep] = base[keep]
    return np.clip(res + 0.5, 0, 255).astype(np.uint8)


def mockup_v2(cfg: dict[str, Any], base: np.ndarray, src: np.ndarray, cls: np.ndarray, v1: tuple[np.ndarray, ...],
              m: np.ndarray, smear: np.ndarray) -> None:
    rs = cfg["roads_stamp"]
    mk = rs["mockup"]
    n, k = mk["px"], mk["scale"]
    cell = n * k
    cols = [rs["source_style"], f"{rs['base_style']} now", f"v1 {rs['use']}", "v2"]
    spots = mk["spots"]
    sheet = Image.new("RGB", (len(cols) * (cell + 6), len(spots) * (cell + 24)), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        sl = np.s_[y:y + n, x:x + n]
        ims = [src[sl], base[sl],
               compose(base[sl], src[sl], *(a[sl] for a in v1), rs["strengths"][rs["use"]], rs["tone_r"]),
               compose_v2(base[sl], src[sl], m[sl], smear[sl], rs["v2"], cls[sl])]
        for j, (lbl, im) in enumerate(zip(cols, ims)):
            px, py = j * (cell + 6), i * (cell + 24)
            dr.text((px + 4, py + 6), f"{name}: {lbl}", fill=(240, 240, 240))
            sheet.paste(Image.fromarray(im).resize((cell, cell), Image.NEAREST), (px, py + 22))
    out = path(cfg, "qa") / "roads_stamp" / "sheet_v2.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(out)


def render_masks(cfg: dict[str, Any], d: str, force: bool) -> tuple[np.ndarray, np.ndarray]:
    """(tree, deck) bool masks in mosaic px from the render (cached PNG out/mosaic/<d>_<v3.mask_file>.png, bit 1 = tree,
    bit 2 = deck). tree = mat TREE; deck = non-ground px facing up (normal z >= deck.nz) whose world xy lies in an OSM
    bridge (man_made=bridge outline, or a bridge=yes highway buffered deck.line_m)."""
    rs = cfg["roads_stamp"]
    dk = rs["v3"]["deck"]
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_{rs['v3']['mask_file']}.png"
    meta = json.loads((mos / f"{d}_{rs['source_style']}.json").read_text("utf-8"))
    sq = meta["squares"]
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in sq)
    if f.exists() and f.stat().st_mtime > newest and not force:
        a = np.asarray(Image.open(f))
        return (a & 1) > 0, (a & 2) > 0
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    out = np.zeros((h, w), np.uint8)
    g = cfg["grid"]
    for s in sq:
        frame = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        osm = load_osm(find_osm(path(cfg, "raw") / "osm", frame["ground_extent"]), cfg["crs"])
        polys = [Polygon(wy.xy) for wy in osm.ways if wy.tags.get("man_made") == "bridge" and len(wy.xy) >= 4]
        polys += [LineString(wy.xy).buffer(dk["line_m"]) for wy in osm.ways
                  if wy.tags.get("bridge") in dk["bridge_values"] and "highway" in wy.tags]
        m = (p["mat"] == TREE).astype(np.uint8)
        cand = (p["mat"] != GROUND) & (p["mat"] != TREE) & (p["normal"][..., 2] >= dk["nz"])
        if polys and cand.any():
            ys, xs = np.nonzero(cand)
            W = world_pos(p["depth"], ys, xs, frame, cfg) + (g["origin_x"], g["origin_y"], 0.0)
            ins = shapely.contains_xy(shapely.union_all([q.buffer(0) for q in polys]), W[:, 0], W[:, 1])
            m[ys[ins], xs[ins]] |= 2
        x0, y0, sw, sh = frame["px_window"]
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        out[ya:yb, xa:xb] |= m[ya - Y0:yb - Y0, xa - X0:xb - X0]
        print(f"  tree + deck {s}")
    Image.fromarray(out).save(f)
    return (out & 1) > 0, (out & 2) > 0


def erode(m: np.ndarray, r: int) -> np.ndarray:
    return ~grow(~m, r)


def hue_red(lab: np.ndarray, a_min: float, hue: list[float]) -> np.ndarray:
    h = np.degrees(np.arctan2(lab[..., 2], lab[..., 1]))
    return (lab[..., 1] > a_min) & (h > hue[0]) & (h < hue[1])


def v3_water(lab: np.ndarray, src: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """Px to paint flat Z4b water: water-like on Z4b water + water-like connected to it within halo_px."""
    c = cfg["roads_stamp"]["v3"]["water"]
    if not c.get("enabled", True):   # off: AIC3's rippled water stays as it is
        return np.zeros(lab.shape[:2], bool)
    wrgb = np.array(cfg["ai_map"]["water_final"]["src_rgb"], np.uint8)
    zw = (src == wrgb).all(-1)
    k = 2 * c["dense_r"] + 1
    zw &= box(zw, c["dense_r"]) >= c["dense"] * k * k   # the river, not dark shade px of the same palette colour
    lw = oklab(wrgb[None, None])[0, 0]
    like = (np.abs(lab[..., 0] - lw[0]) <= c["l_tol"]) & (np.hypot(lab[..., 1] - lw[1], lab[..., 2] - lw[2]) <= c["ab_tol"])
    cur = zw & like
    for _ in range(c["halo_px"]):   # geodesic grow through water-like px only (no jumps into dark tree crowns)
        cur = grow(cur, 1) & like
    return cur


def lap(L: np.ndarray) -> np.ndarray:
    g = np.zeros_like(L)
    g[1:-1, 1:-1] = np.abs(4 * L[1:-1, 1:-1] - L[:-2, 1:-1] - L[2:, 1:-1] - L[1:-1, :-2] - L[1:-1, 2:])
    return g


def compose_v3(v2: np.ndarray, src: np.ndarray, cls: np.ndarray, tree: np.ndarray, deck: np.ndarray,
               cfg: dict[str, Any], z_strips: bool = True) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """v3 on top of the v2 image (see module doc). Returns (image, debug masks). z_strips False (v4): no Z4b strip
    is kept or painted, every red on lanes / decks goes (the OSM lanes are drawn afterwards)."""
    v = cfg["roads_stamp"]["v3"]
    names = list(cfg["osm_ground"]["classes"])
    ids = lambda ks: [names.index(k) for k in ks if k in names]  # noqa: E731
    wrgb = np.array(cfg["ai_map"]["water_final"]["src_rgb"], np.uint8)
    LV, LZ = oklab(v2), oklab(src)
    out = v2.astype(np.float32).copy()
    # 1. red
    rc = v["red"]
    zred = hue_red(LZ, rc["z_a_min"], rc["hue"])
    zstrip = zred & ~grow(erode(zred, rc["strip_r"]), rc["strip_r"])
    blob = zred & ~zstrip
    zkeep = zstrip | (zred & np.isin(cls, ids(rc["keep_classes"])))
    road = np.isin(cls, ids(rc["lane_classes"]))
    lane = road | (np.isin(cls, ids(rc["side_classes"])) & grow(road, rc["side_px"]))
    lit = LV[..., 0] > rc["l_min"]   # dark outlines are not red
    vred = hue_red(LV, rc["a_lo"], rc["hue"]) & lit
    # decks: bridge stone is pinkish too -> only the smear hue (or strong red)
    dred = vred & (hue_red(LV, rc["a_lo"], [rc["hue"][0], rc["deck_hue_max"]]) | (LV[..., 1] > rc["deck_a_hi"]))
    dk = grow(deck, rc["deck_grow_px"]) & (cls == NONE)   # bridge decks (render + OSM bridges), AI 0-3 px shift
    zkeep |= zred & dk   # on decks every Z4b red is a lane strip
    if not z_strips:
        zkeep = np.zeros_like(zkeep)
    kill = ~zkeep & ((vred & lane) | (dred & dk))
    lane |= dk
    f = rc["fill"]
    filled = fill(v2, vred | kill | ~lit, f["r"], f["steps"])   # from lit non-red px only (no outline smudge)
    out[kill] = filled[kill]
    paint = zkeep & lane
    # 2. water (a strip px on water-like px = misaligned strip -> not painted)
    wat = v3_water(LV, src, cfg)
    paint &= ~wat
    out[paint] = src[paint]
    out[wat] = wrgb.astype(np.float32)
    # 3. trees
    tc = v["trees"]
    hv = np.degrees(np.arctan2(LV[..., 2], LV[..., 1])) % 360
    aitree = (hv >= tc["ai_hue"][0]) & (hv <= tc["ai_hue"][1]) & (np.hypot(LV[..., 1], LV[..., 2]) >= tc["ai_c_min"])
    T = tree & aitree & ~wat & ~(src == wrgb).all(-1) & ~vred & ~zred   # only where the AI drew a (grey-)green crown
    w = T.astype(np.float32)
    n = np.maximum(box(w, tc["r"]), 1e-6)
    ca = box(np.hypot(LV[..., 1], LV[..., 2]) * w, tc["r"]) / n
    ramp = lambda x, lo, hi: np.clip((hi - x) / (hi - lo), 0, 1)  # noqa: E731
    wt = ramp(ca, *tc["chroma"])
    wt = box(wt * w, tc["weight_r"]) / np.maximum(box(w, tc["weight_r"]), 1e-6) * w
    rm = tc["r"] // 2
    meanV = box(LV[..., 0] * w, rm) / np.maximum(box(w, rm), 1e-6)
    zs = tc["z_share"]   # 0 = the AI's own crisp flat crowns recoloured, 1 = Z4b px + ai_detail x AI L detail
    new = (1 - zs) * LV + zs * LZ
    new[..., 0] += zs * tc["ai_detail"] * (LV[..., 0] - meanV) + tc["l_lift"]
    c = np.hypot(new[..., 1], new[..., 2])
    h = np.radians(np.clip(np.degrees(np.arctan2(new[..., 2], new[..., 1])) % 360, *tc["green_hue"]))
    lift = c < tc["c_floor"]   # grey / teal smudge -> tree green: chroma c_floor, hue clamped into green_hue
    new[..., 1] = np.where(lift, tc["c_floor"] * np.cos(h), new[..., 1])
    new[..., 2] = np.where(lift, tc["c_floor"] * np.sin(h), new[..., 2])
    nrgb = to_rgb(new).astype(np.float32)
    out = out * (1 - wt[..., None]) + nrgb * wt[..., None]
    return np.clip(out + 0.5, 0, 255).astype(np.uint8), {"kill": kill, "paint": paint, "water": wat, "tree_w": wt}


def mockup_v3(cfg: dict[str, Any], src: np.ndarray, aic3: np.ndarray, v2: np.ndarray, v3: np.ndarray) -> None:
    mk = cfg["roads_stamp"]["v3"]["mockup"]
    n, k = mk["px"], mk["scale"]
    cell = n * k
    cols = [("Z4b", src), ("AIC3", aic3), ("v2", v2), ("v3", v3)]
    spots = mk["spots"]
    sheet = Image.new("RGB", (len(cols) * (cell + 6), len(spots) * (cell + 24)), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        for j, (lbl, im) in enumerate(cols):
            px, py = j * (cell + 6), i * (cell + 24)
            dr.text((px + 4, py + 6), f"{name} ({x},{y}): {lbl}", fill=(240, 240, 240))
            sheet.paste(Image.fromarray(im[y:y + n, x:x + n]).resize((cell, cell), Image.NEAREST), (px, py + 22))
    out = path(cfg, "qa") / "roads_stamp" / "sheet_v3_crops.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(out)


def mockup(cfg: dict[str, Any], base: np.ndarray, src: np.ndarray, road: np.ndarray, line: np.ndarray,
           side: np.ndarray) -> None:
    rs = cfg["roads_stamp"]
    mk = rs["mockup"]
    n, k = mk["px"], mk["scale"]
    cell = n * k
    cols = [(rs["source_style"], None), (f"{rs['base_style']} now", None)] + [(f"+ roads {x}", v) for x, v in rs["strengths"].items()]
    spots = mk["spots"]
    sheet = Image.new("RGB", (len(cols) * (cell + 6), len(spots) * (cell + 24)), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        sl = np.s_[y:y + n, x:x + n]
        for j, (lbl, st) in enumerate(cols):
            im = src[sl] if j == 0 else base[sl] if j == 1 else compose(base[sl], src[sl], road[sl], line[sl], side[sl], st, rs["tone_r"])
            px, py = j * (cell + 6), i * (cell + 24)
            dr.text((px + 4, py + 6), f"{name}: {lbl}", fill=(240, 240, 240))
            sheet.paste(Image.fromarray(im).resize((cell, cell), Image.NEAREST), (px, py + 22))
    out = path(cfg, "qa") / "roads_stamp" / "sheet.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(out)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--mockup", action="store_true", help="only the owner sheet (all strengths on the config spots)")
    ap.add_argument("--v2", action="store_true", help="bold v2 (config roads_stamp.v2) -> its own out_style")
    ap.add_argument("--v3", action="store_true", help="v3 on the v2 mosaic (config roads_stamp.v3) -> its own out_style")
    ap.add_argument("--v4", action="store_true", help="v3 + OSM bike lanes (config roads_stamp.v4) -> its own out_style")
    ap.add_argument("--v5", action="store_true", help="v4, lanes snapped to the rendered road edges (roads_stamp.v5)")
    ap.add_argument("--lora", action="store_true", help="#16: on the LoRA chain (lora_train.redraw.styles)")
    args = ap.parse_args()
    if not args.district:
        print("needs --district (works on a stitched mosaic)")
        return 1
    cfg = load_config()
    resolve_squares(cfg, args)
    rs = cfg["roads_stamp"]
    if args.lora:
        ls = lora_styles(cfg)
        rs["base_style"], rs["out_style"] = ls[rs["base_style"]], ls[rs["out_style"]]
        for k in ("v2", "v3", "v4", "v5"):
            rs[k]["out_style"] = ls[rs[k]["out_style"]]
    mos = path(cfg, "mosaic")
    d = args.district
    if args.v5:
        return run_v5(cfg, d, args)
    if args.v4:
        return run_v4(cfg, d, args)
    if args.v3:
        return run_v3(cfg, d, args)
    out_style = rs["v2"]["out_style"] if args.v2 else rs["out_style"]
    settings = rs["v2"] if args.v2 else rs["strengths"][rs["use"]]
    b_tif, s_tif = mos / f"{d}_{rs['base_style']}.tif", mos / f"{d}_{rs['source_style']}.tif"
    o_tif = mos / f"{d}_{out_style}.tif"
    o_meta = mos / f"{d}_{out_style}.json"
    same = o_meta.exists() and json.loads(o_meta.read_text("utf-8")).get("settings") == settings
    if not args.mockup and same and o_tif.exists() and not args.force and o_tif.stat().st_mtime > max(
            b_tif.stat().st_mtime, s_tif.stat().st_mtime):
        print("skip (up to date)")
        return 0
    base = np.asarray(Image.open(b_tif).convert("RGB"))
    src = np.asarray(Image.open(s_tif).convert("RGB"))
    if base.shape != src.shape:
        print(f"size mismatch {base.shape} != {src.shape}")
        return 1
    cls = class_mosaic(cfg, d, args.force)
    h, w = base.shape[:2]
    if args.v2 and not args.mockup and h * w > rs.get("stripe_above_px", 1 << 62):
        # #24 city-batch mosaics: v2 is local (small radii) -> row stripes with context rows, one stripe in RAM
        sh, ov = rs["stripe_px"], rs["stripe_overlap_px"]
        out = np.empty_like(base)
        n_m = n_s = 0
        for y0 in range(0, h, sh):
            y1 = min(h, y0 + sh)
            a, b = max(0, y0 - ov), min(h, y1 + ov)
            m, smear = masks_v2(cfg, cls[a:b], base[a:b], src[a:b])
            n_m += int(m[y0 - a:y1 - a].sum())
            n_s += int(smear[y0 - a:y1 - a].sum())
            out[y0:y1] = compose_v2(base[a:b], src[a:b], m, smear, settings, cls[a:b])[y0 - a:y1 - a]
            print(f"  stripe rows {y0}-{y1}", flush=True)
        print(f"stamp px {n_m}, smear px {n_s}")
    elif args.v2:
        m, smear = masks_v2(cfg, cls, base, src)
        print(f"stamp px {int(m.sum())}, smear px {int(smear.sum())}")
        if args.mockup:
            mockup_v2(cfg, base, src, cls, masks(cfg, cls, base, src), m, smear)
            return 0
        out = compose_v2(base, src, m, smear, settings, cls)
    else:
        road, line, side = masks(cfg, cls, base, src)
        print(f"road px {int(road.sum())}, line px {int(line.sum())}, side px {int(side.sum())}")
        if args.mockup:
            mockup(cfg, base, src, road, line, side)
            return 0
        out = compose(base, src, road, line, side, settings, rs["tone_r"])
    save_tif(cfg, out, o_tif)
    meta = json.loads((mos / f"{d}_{rs['base_style']}.json").read_text("utf-8"))
    tag = "v2" if args.v2 else rs["use"]
    o_meta.write_text(json.dumps(
        {**meta, "style": out_style, "source": [rs["base_style"], rs["source_style"]], "strength": tag,
         "settings": settings},
        indent=1), "utf-8")
    print(f"{o_tif.name}: {out.shape[1]}x{out.shape[0]} ({tag})")
    return 0


def save_tif(cfg: dict[str, Any], out: np.ndarray, o_tif: Any) -> None:
    h, w = out.shape[:2]
    t = cfg["stitch"]["tiff"]
    img = pyvips.Image.new_from_memory(out if isinstance(out, np.memmap) else np.ascontiguousarray(out).tobytes(),
                                       w, h, 3, "uchar")
    tmp = o_tif.with_suffix(".tmp.tif")
    img.copy(interpretation="srgb").tiffsave(str(tmp), compression=t["compression"], tile=True,
                                              tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(o_tif)


def run_v3(cfg: dict[str, Any], d: str, args: Any) -> int:
    rs = cfg["roads_stamp"]
    v = rs["v3"]
    mos = path(cfg, "mosaic")
    v2_tif, s_tif = mos / f"{d}_{rs['v2']['out_style']}.tif", mos / f"{d}_{rs['source_style']}.tif"
    o_tif, o_meta = mos / f"{d}_{v['out_style']}.tif", mos / f"{d}_{v['out_style']}.json"
    if not v2_tif.exists():
        print(f"missing {v2_tif}: run 17_roads.py --v2 first")
        return 1
    settings = {k: x for k, x in v.items() if k != "mockup"}
    same = o_meta.exists() and json.loads(o_meta.read_text("utf-8")).get("settings") == settings
    if not args.mockup and same and o_tif.exists() and not args.force and o_tif.stat().st_mtime > max(
            v2_tif.stat().st_mtime, s_tif.stat().st_mtime):
        print("skip (up to date)")
        return 0
    v2 = np.asarray(Image.open(v2_tif).convert("RGB"))
    src = np.asarray(Image.open(s_tif).convert("RGB"))
    cls = class_mosaic(cfg, d, args.force)
    tree, deck = render_masks(cfg, d, args.force)
    out, dbg = compose_v3(v2, src, cls, tree, deck, cfg)
    print(f"red removed {int(dbg['kill'].sum())}, strip px {int(dbg['paint'].sum())}, water px {int(dbg['water'].sum())},"
          f" tree px fixed (w>0.5) {int((dbg['tree_w'] > 0.5).sum())}")
    if args.mockup:
        aic3 = np.asarray(Image.open(mos / f"{d}_{rs['base_style']}.tif").convert("RGB"))
        mockup_v3(cfg, src, aic3, v2, out)
        return 0
    save_tif(cfg, out, o_tif)
    meta = json.loads((mos / f"{d}_{rs['base_style']}.json").read_text("utf-8"))
    o_meta.write_text(json.dumps({**meta, "style": v["out_style"], "source": [rs["v2"]["out_style"], rs["source_style"]],
                                  "strength": "v3", "settings": settings}, indent=1), "utf-8")
    print(f"{o_tif.name}: {out.shape[1]}x{out.shape[0]} (v3)")
    return 0


# --- v4: OSM bike lanes -----------------------------------------------------------------------------------------------
def lane_sides(cfg: dict[str, Any], t: dict[str, str], all_sides: bool = False
               ) -> list[tuple[str, float, str | None, float, float, float]]:
    """(side, sgn, kind lane / track, drawn width, v4 centre offset, half carriageway) per side of a road way with an
    OSM painted lane or track (rules: roads_stamp.v4.osm; sgn +1 = left of the way direction, shapely offset).
    all_sides: sides without a lane too (kind None), if the other side has one."""
    o = cfg["roads_stamp"]["v4"]["osm"]
    og = cfg["osm_ground"]
    types = og["roads"]["types"]
    hw = t.get("highway")
    if hw not in types:
        return []
    rw = road_width(t, types[hw], og)
    wsum = lambda k: sum(x for x in (parse_m(y) for y in t.get(k, "").split("|")) if x)  # noqa: E731
    rw = max(rw, wsum("width:lanes") + wsum("width:lanes:forward") + wsum("width:lanes:backward"))   # incl. bike lanes
    fw, bw = wsum("width:lanes:forward"), wsum("width:lanes:backward")
    half = {"left": bw, "right": fw} if o["split_directions"] and fw and bw else {"left": rw / 2, "right": rw / 2}
    out = []
    for side, sgn in (("left", 1.0), ("right", -1.0)):
        v = t.get(f"cycleway:{side}") or t.get("cycleway:both") or t.get("cycleway")
        wt = parse_m(t.get(f"cycleway:{side}:width") or t.get("cycleway:both:width") or t.get("cycleway:width"))
        if v in o["lane_values"]:
            lw = min(wt or o["lane_m"], o["max_width_m"])
            off = half[side] - o["kerb_gap_m"] - lw / 2
        elif v in o["track_values"]:
            lw = min(wt or o["track_m"], o["max_width_m"])
            off = half[side] + o["track_gap_m"] + lw / 2
        else:
            out.append((side, sgn, None, 0.0, 0.0, half[side]))
            continue
        lw *= o["exaggerate"]   # a bit wider than real (reads at the default zoom), same outer edge
        off += (lw / o["exaggerate"] - lw) / 2 * (1 if v in o["lane_values"] else -1)
        out.append((side, sgn, "lane" if v in o["lane_values"] else "track", lw, max(off, 0.0), half[side]))
    if not any(x[2] for x in out):
        return []
    return out if all_sides else [x for x in out if x[2]]


def skip_way(o: dict[str, Any], w: Any) -> bool:
    """True for ways that never get a strip: too short, areas, tunnels / indoor / covered, layer < 0 (v4.osm.skip)."""
    t = w.tags
    if len(w.xy) < 2 or t.get("area") == "yes" or any(t.get(k) in v for k, v in o["skip"].items()):
        return True
    try:
        return float(t.get("layer", "0").split(";")[0]) < 0
    except ValueError:
        return False


def bike_polys(cfg: dict[str, Any], osm: Any, roads: bool = True) -> tuple[list[Any], list[Any]]:
    """(ground, bridge) bike-lane polygons in world xy from one OSM file (rules: roads_stamp.v4.osm). roads False:
    only the path pieces (v5 draws the road lanes itself)."""
    o = cfg["roads_stamp"]["v4"]["osm"]
    bridge_vals = cfg["roads_stamp"]["v3"]["deck"]["bridge_values"]
    ground: list[Any] = []
    bridge: list[Any] = []
    for w in osm.ways:
        t = w.tags
        if skip_way(o, w):
            continue
        hw = t.get("highway")
        line = LineString(w.xy)
        out = bridge if t.get("bridge") in bridge_vals else ground
        if hw in o["path_highways"] or (hw in o["designated_highways"] and t.get("bicycle") == "designated"):
            wd = min(parse_m(t.get("width")) or o["path_m"], o["max_width_m"]) * o["exaggerate"]
            if t.get("cycleway") == "crossing" or t.get("footway") == "crossing" or "crossing" in t:
                wd = o["crossing_m"]   # across a road: thinner (red bars over junctions read heavy)
            out.append(line.buffer(wd / 2, cap_style="flat", quad_segs=2))
            continue
        if not roads:
            continue
        for _, sgn, _, lw, off, _ in lane_sides(cfg, t):
            c = line.offset_curve(sgn * off)
            for part in getattr(c, "geoms", [c]):
                if not part.is_empty and part.length > 0:
                    out.append(part.buffer(lw / 2, cap_style="flat", quad_segs=2))
    return ground, bridge


def lane_px(cfg: dict[str, Any], p: dict[str, np.ndarray], frame: dict[str, Any], gp: list[Any], bp: list[Any]
            ) -> np.ndarray:
    """uint8 render-square mask, 1 = visible surface inside a lane polygon: ground px for ground polygons, ground or
    bridge-deck px (up-facing, not tree / street object) for bridge polygons."""
    dk, g = cfg["roads_stamp"]["v3"]["deck"], cfg["grid"]
    so_min = cfg["street"]["so_min"]
    car = p["so"] > so_min if "so" in p else np.zeros(p["depth"].shape, bool)
    ground = (p["mat"] == GROUND) & ~car
    deckc = (p["mat"] != GROUND) & (p["mat"] != TREE) & (p["normal"][..., 2] >= dk["nz"]) & ~car
    m = np.zeros(p["depth"].shape, np.uint8)
    for polys, cand in ((gp, ground), (bp, ground | deckc)):
        if not polys or not cand.any():
            continue
        U = shapely.union_all([q.buffer(0) for q in polys])
        ys, xs = np.nonzero(cand)
        W = world_pos(p["depth"], ys, xs, frame, cfg) + (g["origin_x"], g["origin_y"], 0.0)
        bx = U.bounds
        pre = (W[:, 0] >= bx[0]) & (W[:, 0] <= bx[2]) & (W[:, 1] >= bx[1]) & (W[:, 1] <= bx[3])
        ys, xs, W = ys[pre], xs[pre], W[pre]
        shapely.prepare(U)
        ins = shapely.contains_xy(U, W[:, 0], W[:, 1])
        m[ys[ins], xs[ins]] = 1
    return m


def bike_mask(cfg: dict[str, Any], d: str, force: bool) -> np.ndarray:
    """uint8 mosaic: bit 1 = bike-lane px (visible ground; bridge lanes also on deck px), bit 2 = shade (cached PNG
    out/mosaic/<d>_<v4.mask_file>.png + .json key)."""
    rs = cfg["roads_stamp"]
    v4, dk = rs["v4"], rs["v3"]["deck"]
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_{v4['mask_file']}.png"
    kf = f.with_suffix(".json")
    meta = json.loads((mos / f"{d}_{rs['source_style']}.json").read_text("utf-8"))
    sq = meta["squares"]
    key = json.dumps([v4["osm"], dk, v4["shade_t"]], sort_keys=True)
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in sq)
    if f.exists() and kf.exists() and kf.read_text("utf-8") == key and f.stat().st_mtime > newest and not force:
        return np.asarray(Image.open(f))
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    out = np.zeros((h, w), np.uint8)
    g = cfg["grid"]
    amb, sun = light_levels(cfg["render"])
    so_min = cfg["street"]["so_min"]
    for s in sq:
        frame = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        osm = load_osm(find_osm(path(cfg, "raw") / "osm", frame["ground_extent"]), cfg["crs"])
        gp, bp = bike_polys(cfg, osm)
        m = lane_px(cfg, p, frame, gp, bp)
        m[(m > 0) & ((p["light"] - amb) / sun < v4["shade_t"])] |= 2
        x0, y0, sw, sh = frame["px_window"]
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        src = m[ya - Y0:yb - Y0, xa - X0:xb - X0]
        dst = out[ya:yb, xa:xb]
        dst[src > 0] = src[src > 0]   # union (squares overlap; same world -> same px)
        print(f"  bike lanes {s}: {len(gp)} ground + {len(bp)} bridge polygons, {int((m > 0).sum())} px")
    Image.fromarray(out).save(f)
    kf.write_text(key, "utf-8")
    return out


def compose_v4(v3: np.ndarray, bm: np.ndarray, cls: np.ndarray, deck: np.ndarray, cfg: dict[str, Any]
               ) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """OSM bike lanes on the v3 image: fill colour inside, edge colour on lane px next to other visible ground / deck
    (not next to occluders), lit / shade from the mask; px the AI drew as tree green stay."""
    v4 = cfg["roads_stamp"]["v4"]
    lane = (bm & 1) > 0
    gr = v4["green"]
    lab = oklab(v3)
    lane &= ~((lab[..., 1] < gr["a_max"]) & (np.hypot(lab[..., 1], lab[..., 2]) > gr["c_min"]))
    vis = (cls != NONE) | deck
    edge = lane & grow(vis & ~((bm & 1) > 0), v4["edge_px"])
    shade = (bm & 2) > 0
    out = v3.copy()
    col = v4["colour"]
    for m, key in ((lane & ~edge, "fill"), (edge, "edge")):
        lit, sh = (np.array(hex_rgb(x), np.uint8) for x in col[key])
        out[m & ~shade] = lit
        out[m & shade] = sh
    return out, {"lane": lane, "edge": edge}


def mockup_v4(cfg: dict[str, Any], src: np.ndarray, v3: np.ndarray, v4: np.ndarray) -> None:
    mk = cfg["roads_stamp"]["v4"]["mockup"]
    n, k = mk["px"], mk["scale"]
    cell = n * k
    cols = [("Z4b", src), ("v3", v3), ("v4", v4)]
    dz = mk["default_zoom"]
    x0, y0, dw, dh = dz["crop"]
    dcell = (dw * dz["enlarge"], dh * dz["enlarge"])
    cw = max(cell, dcell[0]) + 6
    spots = mk["spots"]
    sheet = Image.new("RGB", (len(cols) * cw, len(spots) * (cell + 24) + dcell[1] + 24), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        for j, (lbl, im) in enumerate(cols):
            px, py = j * cw, i * (cell + 24)
            dr.text((px + 4, py + 6), f"{name} (centre {x + n // 2},{y + n // 2}): {lbl}", fill=(240, 240, 240))
            sheet.paste(Image.fromarray(im[y:y + n, x:x + n]).resize((cell, cell), Image.NEAREST), (px, py + 22))
    py = len(spots) * (cell + 24)
    for j, (lbl, im) in enumerate(cols):
        sm = Image.fromarray(im).resize((round(im.shape[1] * dz["scale"]), round(im.shape[0] * dz["scale"])), Image.LANCZOS)
        dr.text((j * cw + 4, py + 6), f"default zoom ({dz['scale']} px/map px, x{dz['enlarge']}): {lbl}", fill=(240, 240, 240))
        sheet.paste(sm.crop((x0, y0, x0 + dw, y0 + dh)).resize(dcell, Image.NEAREST), (j * cw, py + 22))
    out = path(cfg, "qa") / "roads_stamp" / "sheet_v4.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(out)


def run_v4(cfg: dict[str, Any], d: str, args: Any) -> int:
    rs = cfg["roads_stamp"]
    v, v4 = rs["v3"], rs["v4"]
    mos = path(cfg, "mosaic")
    v2_tif, s_tif = mos / f"{d}_{rs['v2']['out_style']}.tif", mos / f"{d}_{rs['source_style']}.tif"
    o_tif, o_meta = mos / f"{d}_{v4['out_style']}.tif", mos / f"{d}_{v4['out_style']}.json"
    if not v2_tif.exists():
        print(f"missing {v2_tif}: run 17_roads.py --v2 first")
        return 1
    settings = {"v3": {k: x for k, x in v.items() if k != "mockup"}, "v4": {k: x for k, x in v4.items() if k != "mockup"}}
    same = o_meta.exists() and json.loads(o_meta.read_text("utf-8")).get("settings") == settings
    if not args.mockup and same and o_tif.exists() and not args.force and o_tif.stat().st_mtime > max(
            v2_tif.stat().st_mtime, s_tif.stat().st_mtime):
        print("skip (up to date)")
        return 0
    v2 = np.asarray(Image.open(v2_tif).convert("RGB"))
    src = np.asarray(Image.open(s_tif).convert("RGB"))
    cls = class_mosaic(cfg, d, args.force)
    tree, deck = render_masks(cfg, d, args.force)
    base, _ = compose_v3(v2, src, cls, tree, deck, cfg, z_strips=v4["keep_z4b_strips"])
    bm = bike_mask(cfg, d, args.force)
    out, dbg = compose_v4(base, bm, cls, deck, cfg)
    print(f"bike lane px {int(dbg['lane'].sum())} (edge {int(dbg['edge'].sum())})")
    if args.mockup:
        v3 = np.asarray(Image.open(mos / f"{d}_{v['out_style']}.tif").convert("RGB"))
        mockup_v4(cfg, src, v3, out)
        return 0
    save_tif(cfg, out, o_tif)
    meta = json.loads((mos / f"{d}_{rs['base_style']}.json").read_text("utf-8"))
    o_meta.write_text(json.dumps({**meta, "style": v4["out_style"], "source": [rs["v2"]["out_style"], rs["source_style"]],
                                  "strength": "v4", "settings": settings}, indent=1), "utf-8")
    print(f"{o_tif.name}: {out.shape[1]}x{out.shape[0]} (v4)")
    return 0


# --- v5: lanes snapped to the rendered carriageway / deck edge, smooth across way joins ---------------------------
def district_ways(cfg: dict[str, Any], frames: list[dict[str, Any]]) -> list[Any]:
    """All OSM ways of the district's squares, once each (OSM files overlap; longest copy wins)."""
    ways: dict[int, Any] = {}
    for fr in frames:
        for w in load_osm(find_osm(path(cfg, "raw") / "osm", fr["ground_extent"]), cfg["crs"]).ways:
            if w.id not in ways or len(w.xy) > len(ways[w.id].xy):
                ways[w.id] = w
    return list(ways.values())


def lane_chains(cfg: dict[str, Any], ways: list[Any]) -> list[dict[str, Any]]:
    """Road ways with a lane / track, joined end to end into chains (shared end node, straightest pair first, turn <=
    v5.join.max_turn_deg), oriented, ends extended by v5.end_extend_m (see build_chain)."""
    rs = cfg["roads_stamp"]
    v5, o = rs["v5"], rs["v4"]["osm"]
    bvals = rs["v3"]["deck"]["bridge_values"]
    segs: list[dict[str, Any]] = []
    for w in ways:
        if skip_way(o, w) or w.nodes[0] == w.nodes[-1]:
            continue
        sides = lane_sides(cfg, w.tags, all_sides=True)
        if sides:
            segs.append({"xy": np.asarray(w.xy, float), "n": (w.nodes[0], w.nodes[-1]),
                         "spec": {sgn: (kind, lw, half) for _, sgn, kind, lw, _, half in sides},
                         "bridge": w.tags.get("bridge") in bvals})
    ends: dict[int, list[tuple[int, int]]] = {}
    for i, sg in enumerate(segs):
        for e in (0, 1):
            ends.setdefault(sg["n"][e], []).append((i, e))

    def out_dir(i: int, e: int) -> np.ndarray:   # unit direction leaving the end node into the way (>= dir_m along)
        xy = segs[i]["xy"] if e == 0 else segs[i]["xy"][::-1]
        far = np.linalg.norm(xy[1:] - xy[0], axis=1) >= v5["join"]["dir_m"]
        dv = xy[1:][int(np.argmax(far)) if far.any() else -1] - xy[0]
        return dv / max(float(np.linalg.norm(dv)), 1e-9)

    link: dict[tuple[int, int], tuple[int, int]] = {}
    for lst in ends.values():
        pairs = []
        for ai in range(len(lst)):
            for bi in range(ai + 1, len(lst)):
                a, b = lst[ai], lst[bi]
                if a[0] != b[0]:
                    turn = float(np.degrees(np.arccos(np.clip(-out_dir(*a) @ out_dir(*b), -1, 1))))
                    pairs.append((turn, a, b))
        for turn, a, b in sorted(pairs):
            if turn <= v5["join"]["max_turn_deg"] and a not in link and b not in link:
                link[a], link[b] = b, a
    used: set[int] = set()
    chains = []
    starts = sorted(range(len(segs)), key=lambda i: ((i, 0) in link) and ((i, 1) in link))   # open ends first
    for i in starts:
        if i in used:
            continue
        e = 1 if (i, 0) in link and (i, 1) not in link else 0
        parts: list[tuple[dict[str, Any], bool]] = []
        cur: tuple[int, int] | None = (i, e)
        while cur is not None and cur[0] not in used:
            j, ein = cur
            used.add(j)
            parts.append((segs[j], ein == 0))
            cur = link.get((j, 1 - ein))
        chains.append(build_chain(cfg, parts))
    return chains


def build_chain(cfg: dict[str, Any], parts: list[tuple[dict[str, Any], bool]]) -> dict[str, Any]:
    """One merged, oriented lane line: stations every v5.step_m with point, left normal, bridge flag and per side
    (sgn +1 left / -1 right) lane kind ('' = none), drawn width and OSM half carriageway width."""
    v5 = cfg["roads_stamp"]["v5"]
    xys: list[np.ndarray] = []
    specs, bridges, last = [], [], []
    for sg, fwd in parts:
        a = sg["xy"] if fwd else sg["xy"][::-1]
        xys.append(a if not xys else a[1:])
        specs.append(sg["spec"] if fwd else {-k: v for k, v in sg["spec"].items()})
        bridges.append(sg["bridge"])
        last.append(sum(len(x) for x in xys) - 1)
    xy = np.concatenate(xys)
    ext = v5["end_extend_m"]
    u0, u1 = xy[0] - xy[1], xy[-1] - xy[-2]
    xy = np.vstack([xy[0] + u0 / max(float(np.linalg.norm(u0)), 1e-9) * ext, xy,
                    xy[-1] + u1 / max(float(np.linalg.norm(u1)), 1e-9) * ext])
    cum = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))])
    L = float(cum[-1])
    bounds = cum[np.array(last) + 1]
    bounds[-1] = L
    n = max(2, int(np.ceil(L / v5["step_m"])) + 1)
    t = np.linspace(0.0, L, n)
    k = np.clip(np.searchsorted(bounds, t, side="left"), 0, len(parts) - 1)
    line = LineString(xy)
    ip = lambda tt: shapely.get_coordinates(shapely.line_interpolate_point(line, tt))  # noqa: E731
    d = v5["step_m"]
    T = ip(np.clip(t + d, 0, L)) - ip(np.clip(t - d, 0, L))
    T /= np.maximum(np.linalg.norm(T, axis=1, keepdims=True), 1e-9)
    ch: dict[Any, Any] = {"line": line, "L": L, "t": t, "P": ip(t), "N": np.stack([-T[:, 1], T[:, 0]], 1),
                          "bridge": np.array(bridges)[k], "samples": []}
    for sgn in (1.0, -1.0):
        sp = [specs[i].get(sgn, (None, 0.0, None)) for i in k]
        halves = [s[2] for s in sp]
        fallback = next((h for h in halves if h), 3.0)
        ch[sgn] = {"kind": np.array([s[0] or "" for s in sp]), "lw": np.array([s[1] for s in sp], float),
                   "half": np.array([h if h else fallback for h in halves], float)}
    return ch


def box1(a: np.ndarray, r: int) -> np.ndarray:
    """1-D moving mean over 2r+1 samples, ends held."""
    if r <= 0 or len(a) < 2:
        return a.astype(float)
    p = np.pad(a.astype(float), r, mode="edge")
    c = np.concatenate([[0.0], np.cumsum(p)])
    return (c[2 * r + 1:] - c[:-2 * r - 1]) / (2 * r + 1)


def runs(m: np.ndarray) -> list[tuple[int, int]]:
    """[start, stop) index ranges of the True runs of a 1-D bool array."""
    d = np.diff(np.concatenate([[0], m.astype(np.int8), [0]]))
    return list(zip(np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]))


def fit_edge(u: np.ndarray, lab: np.ndarray, e: dict[str, Any], hi: float) -> float:
    """Split between carriageway px (lab > 0, inside) and other visible px (lab < 0, outside) along the outward
    offset u with the fewest px on the wrong side; NaN if too few px or too many wrong (v5.edge min_px, max_err).
    Far side of a deck / road (nothing visible just beyond it, hidden by the surface itself): the surface ends with no
    px after it -> edge = last surface px + open_pad_m, if that is open_margin_m before the window end hi."""
    if (lab > 0).sum() >= e["min_px"] and not (lab < 0).any():
        top = float(u[lab > 0].max())
        return top + e["open_pad_m"] if top < hi - e["open_margin_m"] else np.nan
    if len(u) < 2 * e["min_px"]:
        return np.nan
    o = np.argsort(u)
    u, surf = u[o], lab[o] > 0
    cs, cn = np.concatenate([[0], np.cumsum(surf)]), np.concatenate([[0], np.cumsum(~surf)])
    cost = cn + (cs[-1] - cs)
    k = int(np.argmin(cost))
    if k == 0 or k == len(u) or cs[k] < e["min_px"] or cn[-1] - cn[k] < e["min_px"] or cost[k] > e["max_err"] * len(u):
        return np.nan
    return float((u[k - 1] + u[k]) / 2)


def snap_chain(cfg: dict[str, Any], ch: dict[Any, Any]) -> tuple[list[Any], list[Any], dict[str, int]]:
    """Lane quads of one chain. Per side: carriageway / deck edge fitted per bin (v5.edge.bin_m), median over
    median_bins, gaps interpolated, clamped to the OSM half width +- max_shift_m, smoothed over smooth_m; lane outer
    edge a fixed gap inside it (lane_gap_m, deck_gap_m on bridges), tracks track_gap_m outside (on decks inside).
    deck_constant: one edge (median) per run of bridge stations.
    Returns (ground quads, bridge quads, stats); bridge = within bridge_reach_m of a bridge way (also paints decks)."""
    v5 = cfg["roads_stamp"]["v5"]
    e = v5["edge"]
    st = v5["step_m"]
    t = ch["t"]
    S = np.concatenate(ch["samples"], 1) if ch["samples"] else np.zeros((3, 0))
    nb = max(1, int(np.ceil(ch["L"] / e["bin_m"])))
    tb = (np.arange(nb) + 0.5) * ch["L"] / nb
    bi = np.clip((S[0] / ch["L"] * nb).astype(int), 0, nb - 1)
    order = np.argsort(bi, kind="stable")
    cuts = np.searchsorted(bi[order], np.arange(nb + 1))
    sm = max(0, int(round(e["smooth_m"] / st / 2)))
    br = box1(ch["bridge"].astype(float), int(round(v5["bridge_reach_m"] / st))) > 0
    gap = box1(np.where(ch["bridge"], v5["deck_gap_m"], v5["lane_gap_m"]), sm)
    ground: list[Any] = []
    bridge: list[Any] = []
    stats = {"fit": 0, "bins": 0}
    for sgn in (1.0, -1.0):
        sd = ch[sgn]
        on = sd["kind"] != ""
        if not on.any():
            continue
        nom = box1((ch[1.0]["half"] + ch[-1.0]["half"]) / 2, sm)   # symmetric (split_directions halves were off)
        nomb = np.interp(tb, t, nom)
        eb = np.full(nb, np.nan)
        for b in range(nb):
            idx = order[cuts[b]:cuts[b + 1]]
            u = sgn * S[1, idx]
            lo, hi = max(e["min_inner_m"], nomb[b] - e["window_m"]), nomb[b] + e["window_m"]
            keep = (u >= lo) & (u <= hi)
            eb[b] = fit_edge(u[keep], S[2, idx][keep], e, hi)
        r = e["median_bins"] // 2
        med = np.full(nb, np.nan)
        for b in range(nb):
            win = eb[max(0, b - r):b + r + 1]
            if np.isfinite(win).any():
                med[b] = np.nanmedian(win)
        ok = np.isfinite(med)
        stats["fit"] += int(np.isfinite(eb).sum())
        stats["bins"] += nb
        edge = np.interp(t, tb[ok], med[ok]) if ok.any() else nom.copy()
        if v5["deck_constant"]:   # bridges are straight + one width: one edge per bridge run (no bumps from patchy OSM sidewalks)
            for r0, r1 in runs(ch["bridge"]):
                vals = med[ok & (tb >= t[r0]) & (tb <= t[r1 - 1])]
                if len(vals):
                    edge[r0:r1] = float(np.median(vals))
        edge = box1(np.clip(edge, nom - e["max_shift_m"], nom + e["max_shift_m"]), sm)
        lw = box1(np.interp(t, t[on], sd["lw"][on]), sm)
        outside = (sd["kind"] == "track") & ~ch["bridge"]   # on decks the fitted edge is the deck / sidewalk edge: tracks inside it
        off = box1(np.where(outside, edge + v5["track_gap_m"] + lw / 2, edge - gap - lw / 2), sm)
        off = np.maximum(off, lw / 2)
        a = ch["P"] + ch["N"] * (sgn * (off - lw / 2))[:, None]
        b2 = ch["P"] + ch["N"] * (sgn * (off + lw / 2))[:, None]
        q = np.nonzero(on[:-1] & on[1:])[0]
        if not len(q):
            continue
        rings = np.stack([a[q], b2[q], b2[q + 1], a[q + 1], a[q]], 1)
        polys = shapely.make_valid(shapely.polygons(rings))
        isb = br[q] | br[q + 1]
        bridge += list(polys[isb])
        ground += list(polys[~isb])
    return ground, bridge, stats


def edge_samples(cfg: dict[str, Any], p: dict[str, np.ndarray], frame: dict[str, Any], chains: list[dict[Any, Any]],
                 tree: Any, decks: Any, walks: Any) -> None:
    """Visible px of one render square near a chain -> (t, s, label) samples on it: +1 = carriageway (ground classes
    v5.edge.surface) or bridge deck (up-facing, in an OSM bridge), -1 = other visible ground / walls / roofs;
    trees, street objects and v5.edge.neutral ground classes are skipped. Deck px on an OSM bridge sidewalk (walks)
    count as outside (the render deck has no sidewalk class; the AI draws them pale)."""
    v5 = cfg["roads_stamp"]["v5"]
    e = v5["edge"]
    dk, g = cfg["roads_stamp"]["v3"]["deck"], cfg["grid"]
    names = list(cfg["osm_ground"]["classes"])
    ids = osm_ground_ids(frame, cfg, p["depth"].shape)
    if ids is None:
        raise RuntimeError("no ground_osm.png (run 02_prepare_scene.py --osm-only)")
    car = p["so"] > cfg["street"]["so_min"] if "so" in p else np.zeros(p["depth"].shape, bool)
    ground = (p["mat"] == GROUND) & ~car
    other = (p["mat"] != GROUND) & (p["mat"] != TREE) & ~car & np.isfinite(p["depth"])
    surf_c = np.isin(ids, [names.index(k) for k in e["surface"] if k in names])
    neut_c = np.isin(ids, [names.index(k) for k in e["neutral"] if k in names])
    ys, xs = np.nonzero((ground & ~neut_c) | other)
    W = world_pos(p["depth"], ys, xs, frame, cfg)[:, :2] + (g["origin_x"], g["origin_y"])
    lab = np.where(ground[ys, xs] & surf_c[ys, xs], 1, -1).astype(np.int8)
    up = other[ys, xs] & (p["normal"][ys, xs, 2] >= dk["nz"])
    if up.any():
        dek = up & shapely.contains_xy(decks, W[:, 0], W[:, 1])
        lab[dek] = 1
        lab[dek & shapely.contains_xy(walks, W[:, 0], W[:, 1])] = -1
    pi, ci = tree.query(shapely.points(W), predicate="intersects")
    d = v5["step_m"]
    for c in np.unique(ci):
        sel = pi[ci == c]
        ch = chains[c]
        t = shapely.line_locate_point(ch["line"], shapely.points(W[sel]))
        inn = (t > 0) & (t < ch["L"])
        sel, t = sel[inn], t[inn]
        if not len(sel):
            continue
        ip = lambda tt: shapely.get_coordinates(shapely.line_interpolate_point(ch["line"], tt))  # noqa: E731
        q = ip(t)
        T = ip(np.minimum(t + d, ch["L"])) - ip(np.maximum(t - d, 0))
        v = W[sel] - q
        s = (T[:, 0] * v[:, 1] - T[:, 1] * v[:, 0]) / np.maximum(np.hypot(T[:, 0], T[:, 1]), 1e-9)
        ch["samples"].append(np.stack([t, s, lab[sel].astype(float)]))


def bike_mask5(cfg: dict[str, Any], d: str, force: bool) -> np.ndarray:
    """v5 lane mask (as bike_mask, own cache out/mosaic/<d>_<v5.mask_file>.png): road lanes snapped to the rendered
    edges along merged chains, path pieces as in v4."""
    rs = cfg["roads_stamp"]
    v4, v5, dk = rs["v4"], rs["v5"], rs["v3"]["deck"]
    mos = path(cfg, "mosaic")
    f = mos / f"{d}_{v5['mask_file']}.png"
    kf = f.with_suffix(".json")
    meta = json.loads((mos / f"{d}_{rs['source_style']}.json").read_text("utf-8"))
    sq = meta["squares"]
    key = json.dumps([v4["osm"], dk, v4["shade_t"], {k: x for k, x in v5.items() if k != "mockup"}], sort_keys=True)
    newest = max((path(cfg, "render") / f"{s}.exr").stat().st_mtime for s in sq)
    if f.exists() and kf.exists() and kf.read_text("utf-8") == key and f.stat().st_mtime > newest and not force:
        return np.asarray(Image.open(f))
    frames = [json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"] for s in sq]
    ways = district_ways(cfg, frames)
    chains = lane_chains(cfg, ways)
    print(f"  {len(chains)} lane chains")
    dpolys = [Polygon(w.xy) for w in ways if w.tags.get("man_made") == "bridge" and len(w.xy) >= 4]
    dpolys += [LineString(w.xy).buffer(dk["line_m"]) for w in ways if w.tags.get("bridge") in dk["bridge_values"]
               and "highway" in w.tags]
    decks = shapely.union_all([q.buffer(0) for q in dpolys]) if dpolys else Polygon()
    shapely.prepare(decks)
    ws = v5["edge"]["deck_sidewalks"]
    wpolys = [LineString(w.xy).buffer((parse_m(w.tags.get("width")) or ws["width_m"]) / 2, cap_style="flat")
              for w in ways if w.tags.get("bridge") in dk["bridge_values"] and w.tags.get("highway") in ws["highways"]
              and w.tags.get("footway") in ws["footway"]]
    walks = shapely.union_all(wpolys) if wpolys else Polygon()
    shapely.prepare(walks)
    win = v5["edge"]["window_m"]
    tree = shapely.STRtree([ch["line"].buffer(max(ch[1.0]["half"].max(), ch[-1.0]["half"].max()) + win + 1.0)
                            for ch in chains])
    for s, fr in zip(sq, frames):
        edge_samples(cfg, load_passes(path(cfg, "render") / f"{s}.exr"), fr, chains, tree, decks, walks)
        print(f"  edge samples {s}")
    gq: list[Any] = []
    bq: list[Any] = []
    tot = {"fit": 0, "bins": 0}
    for ch in chains:
        g1, b1, st = snap_chain(cfg, ch)
        gq += g1
        bq += b1
        tot = {k: tot[k] + st[k] for k in tot}
    print(f"  edges fitted in {tot['fit']}/{tot['bins']} side bins")
    pg, pb = bike_polys(cfg, type("O", (), {"ways": ways})(), roads=False)
    gp = [shapely.union_all(gq + pg)] if gq or pg else []
    bp = [shapely.union_all(bq + pb)] if bq or pb else []
    (ox, oy), (w, h) = meta["origin_px"], meta["size_px"]
    out = np.zeros((h, w), np.uint8)
    amb, sun = light_levels(cfg["render"])
    for s, frame in zip(sq, frames):
        p = load_passes(path(cfg, "render") / f"{s}.exr")
        m = lane_px(cfg, p, frame, gp, bp)
        m[(m > 0) & ((p["light"] - amb) / sun < v4["shade_t"])] |= 2
        x0, y0, sw, sh = frame["px_window"]
        X0, Y0 = x0 - ox, y0 - oy
        xa, ya, xb, yb = max(0, X0), max(0, Y0), min(w, X0 + sw), min(h, Y0 + sh)
        src = m[ya - Y0:yb - Y0, xa - X0:xb - X0]
        dst = out[ya:yb, xa:xb]
        dst[src > 0] = src[src > 0]   # union (squares overlap; same world -> same px)
        print(f"  bike lanes v5 {s}: {int((m > 0).sum())} px")
    Image.fromarray(out).save(f)
    kf.write_text(key, "utf-8")
    return out


def mockup_v5(cfg: dict[str, Any], src: np.ndarray, v4: np.ndarray, v5: np.ndarray) -> None:
    """out/qa/roads_stamp/sheet_v5.png: Z4b | v4 | v5 on the config spots (centres) + a default-zoom crop."""
    mk = cfg["roads_stamp"]["v5"]["mockup"]
    n, k = mk["px"], mk["scale"]
    cell = n * k
    cols = [("Z4b", src), ("v4", v4), ("v5", v5)]
    dz = mk["default_zoom"]
    x0, y0, dw, dh = dz["crop"]
    dcell = (dw * dz["enlarge"], dh * dz["enlarge"])
    cw = max(cell, dcell[0]) + 6
    spots = mk["spots"]
    sheet = Image.new("RGB", (len(cols) * cw, len(spots) * (cell + 24) + dcell[1] + 24), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        for j, (lbl, im) in enumerate(cols):
            px, py = j * cw, i * (cell + 24)
            dr.text((px + 4, py + 6), f"{name} (at={x},{y},1.5): {lbl}", fill=(240, 240, 240))
            crop = im[y - n // 2:y + n // 2, x - n // 2:x + n // 2]
            sheet.paste(Image.fromarray(crop).resize((cell, cell), Image.NEAREST), (px, py + 22))
    py = len(spots) * (cell + 24)
    for j, (lbl, im) in enumerate(cols):
        sm = Image.fromarray(im).resize((round(im.shape[1] * dz["scale"]), round(im.shape[0] * dz["scale"])), Image.LANCZOS)
        dr.text((j * cw + 4, py + 6), f"default zoom ({dz['scale']} px/map px, x{dz['enlarge']}): {lbl}", fill=(240, 240, 240))
        sheet.paste(sm.crop((x0, y0, x0 + dw, y0 + dh)).resize(dcell, Image.NEAREST), (j * cw, py + 22))
    out = path(cfg, "qa") / "roads_stamp" / "sheet_v5.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(out)


def run_v5(cfg: dict[str, Any], d: str, args: Any) -> int:
    rs = cfg["roads_stamp"]
    v, v4, v5 = rs["v3"], rs["v4"], rs["v5"]
    mos = path(cfg, "mosaic")
    v2_tif, s_tif = mos / f"{d}_{rs['v2']['out_style']}.tif", mos / f"{d}_{rs['source_style']}.tif"
    o_tif, o_meta = mos / f"{d}_{v5['out_style']}.tif", mos / f"{d}_{v5['out_style']}.json"
    if not v2_tif.exists():
        print(f"missing {v2_tif}: run 17_roads.py --v2 first")
        return 1
    settings = {"v3": {k: x for k, x in v.items() if k != "mockup"}, "v4": {k: x for k, x in v4.items() if k != "mockup"},
                "v5": {k: x for k, x in v5.items() if k != "mockup"}}
    same = o_meta.exists() and json.loads(o_meta.read_text("utf-8")).get("settings") == settings
    if not args.mockup and same and o_tif.exists() and not args.force and o_tif.stat().st_mtime > max(
            v2_tif.stat().st_mtime, s_tif.stat().st_mtime):
        print("skip (up to date)")
        return 0
    bm = bike_mask5(cfg, d, args.force)  # first: its lane geometry needs RAM before the big mosaics are loaded
    hdr = pyvips.Image.new_from_file(str(v2_tif))
    h, w = hdr.height, hdr.width
    del hdr
    striped = not args.mockup and h * w > rs.get("stripe_above_px", 1 << 62)
    if striped:  # #24: v2 / src rows read per stripe, output memory-mapped on the AI work drive (RAM)
        def rows(f: Any, a: int, b: int) -> np.ndarray:
            im = pyvips.Image.new_from_file(str(f))[0:3]
            return np.ndarray(buffer=im.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, 3))
    else:
        v2 = np.asarray(Image.open(v2_tif).convert("RGB"))
        src = np.asarray(Image.open(s_tif).convert("RGB"))
    cls = class_mosaic(cfg, d, False)
    tree, deck = render_masks(cfg, d, False)
    if striped:
        sh, ov = rs["stripe_px"], rs["stripe_overlap_px"]
        wd = Path(cfg["ai_map"]["workdir"]) / d
        wd.mkdir(parents=True, exist_ok=True)
        out = np.lib.format.open_memmap(wd / "_17_v5.npy", "w+", np.uint8, (h, w, 3))
        n_l = n_e = 0
        for y0 in range(0, h, sh):
            y1 = min(h, y0 + sh)
            a, b = max(0, y0 - ov), min(h, y1 + ov)
            base, _ = compose_v3(rows(v2_tif, a, b), rows(s_tif, a, b), cls[a:b], tree[a:b], deck[a:b], cfg,
                                 z_strips=v4["keep_z4b_strips"])
            o, dbg = compose_v4(base, bm[a:b], cls[a:b], deck[a:b], cfg)
            out[y0:y1] = o[y0 - a:y1 - a]
            n_l += int(dbg["lane"][y0 - a:y1 - a].sum())
            n_e += int(dbg["edge"][y0 - a:y1 - a].sum())
            print(f"  stripe rows {y0}-{y1}", flush=True)
        print(f"bike lane px {n_l} (edge {n_e})")
    else:
        base, _ = compose_v3(v2, src, cls, tree, deck, cfg, z_strips=v4["keep_z4b_strips"])
        out, dbg = compose_v4(base, bm, cls, deck, cfg)
        print(f"bike lane px {int(dbg['lane'].sum())} (edge {int(dbg['edge'].sum())})")
    if not (same and o_tif.exists()) or args.force or not args.mockup:
        save_tif(cfg, out, o_tif)
        meta = json.loads((mos / f"{d}_{rs['base_style']}.json").read_text("utf-8"))
        o_meta.write_text(json.dumps({**meta, "style": v5["out_style"], "source": [rs["v2"]["out_style"],
                                      rs["source_style"]], "strength": "v5", "settings": settings}, indent=1), "utf-8")
        print(f"{o_tif.name}: {out.shape[1]}x{out.shape[0]} (v5)")
    if args.mockup:
        v4i = np.asarray(Image.open(mos / f"{d}_{v4['out_style']}.tif").convert("RGB"))
        mockup_v5(cfg, src, v4i, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
