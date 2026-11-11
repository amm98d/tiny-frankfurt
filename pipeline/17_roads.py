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
"""
from __future__ import annotations

import json
import sys
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw

from common import base_args, load_config, path, resolve_squares
from shader_style import GROUND, hex_rgb, load_passes, osm_ground_ids

Image.MAX_IMAGE_PIXELS = None
NONE = 255
M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)


def oklab(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float32) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.cbrt(lin @ M1.T) @ M2.T


def to_rgb(lab: np.ndarray) -> np.ndarray:
    lin = np.clip(((lab @ np.linalg.inv(M2).T.astype(np.float32)) ** 3) @ np.linalg.inv(M1).T.astype(np.float32), 0, 1)
    s = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    return np.clip(s * 255 + 0.5, 0, 255).astype(np.uint8)


def box(m: np.ndarray, r: int) -> np.ndarray:
    """Sum over a (2r+1)^2 box (zero padded), any trailing channels."""
    p = np.pad(m.astype(np.float32), [(r + 1, r), (r + 1, r)] + [(0, 0)] * (m.ndim - 2))
    c = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    return c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]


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
    args = ap.parse_args()
    if not args.district:
        print("needs --district (works on a stitched mosaic)")
        return 1
    cfg = load_config()
    resolve_squares(cfg, args)
    rs = cfg["roads_stamp"]
    mos = path(cfg, "mosaic")
    d = args.district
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
    if args.v2:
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
    h, w = out.shape[:2]
    t = cfg["stitch"]["tiff"]
    img = pyvips.Image.new_from_memory(np.ascontiguousarray(out).tobytes(), w, h, 3, "uchar")
    tmp = o_tif.with_suffix(".tmp.tif")
    img.copy(interpretation="srgb").tiffsave(str(tmp), compression=t["compression"], tile=True,
                                              tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(o_tif)
    meta = json.loads((mos / f"{d}_{rs['base_style']}.json").read_text("utf-8"))
    tag = "v2" if args.v2 else rs["use"]
    o_meta.write_text(json.dumps(
        {**meta, "style": out_style, "source": [rs["base_style"], rs["source_style"]], "strength": tag,
         "settings": settings},
        indent=1), "utf-8")
    print(f"{o_tif.name}: {w}x{h} ({tag})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
