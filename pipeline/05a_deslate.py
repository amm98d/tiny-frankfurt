"""#24 round 4 root fix: photo layer without the flat dark slate (config deslate), before the AI drawing.

Z4b paints forests, orchards and some crop fields / nurseries flat dark grey (low Oklab chroma). The AI (05b) copied
that into dark rectangles with invented houses, and 05c / 05f took their colours from it (dull grey-blue trees, dark
fields). This step writes out/mosaic/<d>_<deslate.out_style>.tif (+ .json = Z4b's), the photo layer every later
colour step reads (05b input, 05c colours, 05f fills): grey px on plants / open land get the colours of the clean
plant / field px around them.
  zone   B mosaic (flat OSM / render classes): tree + lawn green -> "tree" zone (no real building within bld_px);
         base class (fields, = no OSM class) far from anything else (roads, rails, houses: open_far_px) -> "open" zone.
  slate  weight = low chroma (c_lo .. c_hi, soft) x lightness window (l_min .. l_max) x zone, feathered.
  colour target per zone: mean Oklab of the zone's clean px (chroma > good_c) in the smallest box around (radii, on a
         q px grid) that has enough of them; lightness: the slate area as a whole is lifted toward the target
         (l_gain), its own texture (rows, crowns, shadows) kept; a/b = target + a little of its own a/b texture.
Px outside both zones are never changed (roofs, roads, rails, water stay as Z4b). Idempotent (skips when newer than
its inputs, --force to redo).

Also: Z4b soil px still in the old salmon colours (z4.soil.map keys) -> their brown map colours.

  .venv/Scripts/python pipeline/05a_deslate.py --district northeast
"""
from __future__ import annotations

import json
import sys
from typing import Any

import numpy as np
import pyvips
from PIL import Image

from built_mask import oklab, real_mask, to_rgb
from common import base_args, box_sum, load_config, path

Image.MAX_IMAGE_PIXELS = None


def hexlab(h: str) -> np.ndarray:
    return oklab(np.array([[[int(h[i:i + 2], 16) for i in (1, 3, 5)]]], np.uint8))[0, 0]


def npy(im: pyvips.Image) -> np.ndarray:
    a = im.numpy()
    return a if a.ndim == 3 else a[..., None]


def grow(m: np.ndarray, r: int) -> np.ndarray:
    return box_sum(m.astype(np.float32), r, "constant") > 0.5


def zones(cfg: dict[str, Any], d: str, q: int, H: int, W: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Tree zone, open zone, open land without a real building near (open_map), on the q px grid (bool H x W)."""
    s = cfg["deslate"]
    mos = path(cfg, "mosaic")
    B = pyvips.Image.new_from_file(str(mos / f"{d}_{cfg['ai_map']['class_style']}.tif"))[:3]
    bl = oklab(npy(B.shrink(q, q).cast("uchar"))[:H, :W, :3])
    green = bl[..., 1] < s["b_green_a"]
    cl = cfg["osm_ground"]["classes"]
    near = lambda ns: np.any([np.linalg.norm(bl - hexlab(cl[n]), axis=-1) < s["b_base_tol"] for n in ns], 0)   # noqa: E731
    base = near(s["base_classes"])
    rm = real_mask(cfg, d)
    rq = rm[: H * q, : W * q].reshape(H, q, W, q).any((1, 3))
    del rm
    tree = green & ~grow(rq, max(1, s["bld_px"] // q))
    hard = ~green & ~base
    open_ = base & ~grow(hard | rq, max(1, s["open_far_px"] // q))
    return tree, open_, base & ~grow(rq, max(1, s["bld_px"] // q)), grow(rq, max(1, s["bld_px"] // q))


def targets(lab: np.ndarray, good: np.ndarray, radii: list[int]) -> np.ndarray:
    """Per cell: smooth mean of the good cells (normalised box filter applied twice = tent) at radii[0]; cells with too
    few good cells around take the next radius. 0 where none. Smooth on purpose: no box-shaped colour steps."""
    g = good.astype(np.float32)
    out = np.zeros(lab.shape, np.float32)
    done = np.zeros(good.shape, bool)
    for r in radii:
        n = box_sum(box_sum(g, r, "edge"), r, "edge")
        v = box_sum(box_sum(lab * g[..., None], r, "edge"), r, "edge")
        m = (n > 0.02 * (2 * r + 1) ** 4) & ~done
        out[m] = v[m] / n[m][:, None]
        done |= m
    r = radii[0]
    k = box_sum(done.astype(np.float32), r, "edge")
    sm = box_sum(out * done[..., None], r, "edge") / np.maximum(k, 1e-6)[..., None]
    return np.where(done[..., None], sm, 0)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    s = cfg["deslate"]
    d = args.district
    if d in s["skip"]:
        print(f"{d}: skipped (deslate.skip)")
        return 0
    mos = path(cfg, "mosaic")
    src, cls = mos / f"{d}_{cfg['ai_map']['source_style']}.tif", mos / f"{d}_{cfg['ai_map']['class_style']}.tif"
    out = mos / f"{d}_{s['out_style']}.tif"
    if out.exists() and not args.force and out.stat().st_mtime > max(src.stat().st_mtime, cls.stat().st_mtime):
        print(f"skip {out.name} (up to date)")
        return 0
    q = s["q"]
    Z = pyvips.Image.new_from_file(str(src))[:3]
    w, h = Z.width, Z.height
    H, W = h // q, w // q
    tree, open_, land, bldq = zones(cfg, d, q, H, W)
    if not s.get("extra_keep_bld", True):   # real_mask counts aprons / roads as structures: maroon grass there stayed
        bldq[:] = False
    if d in (s.get("no_open") or []):   # runways + aprons are B base colour too: only the tree zone there
        open_[:] = False
    if d in (s.get("no_slate") or []):   # airport: OSM grass covers the runways too -> grey asphalt became green
        tree[:] = False
        open_[:] = False
    rgb = lambda h_: np.array([int(h_[i:i + 2], 16) for i in (1, 3, 5)], np.uint8)   # noqa: E731
    soil = {tuple(rgb(k)): rgb(v) for k, v in cfg["style"]["variants"]["Z4b"]["z4"]["soil"]["map"].items()}
    near_map = [(oklab(rgb(k)[None, None])[0, 0], oklab(rgb(v)[None, None])[0, 0]) for k, v in ((s.get("extra_map") or {}).get(d) or {}).items()]

    def shift(lab: np.ndarray, nb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """extra_map colours + their shades (Oklab distance < extra_tol) moved by the same Oklab step, only off real
        buildings (nb = 1 - building weight: red brick roofs keep their colour); weight back."""
        wsum = np.zeros(lab.shape[:2], np.float32)
        for kl, tl in near_map:
            wm = np.clip((s["extra_tol"] - np.linalg.norm(lab - kl, axis=-1)) / (0.5 * s["extra_tol"]), 0, 1) * nb
            lab = lab + wm[..., None] * (tl - kl)
            wsum = np.maximum(wsum, wm)
        return lab, wsum

    zl = shift(oklab(npy(Z.shrink(q, q).cast("uchar"))[:H, :W, :3]), 1.0 - bldq.astype(np.float32))[0]   # colour targets from the fixed colours too
    L, C = zl[..., 0], np.hypot(zl[..., 1], zl[..., 2])
    drawn = zl[..., 0] > 0.05
    good = (C > s["good_c"]) & drawn
    slate = (C < s["c_hi"]) & (L > s["l_min"]) & (L < s["l_max"]) & drawn
    tgt = np.zeros_like(zl)
    sl_mean = np.zeros_like(L)
    for zn in (tree, open_):
        t = targets(zl, good & zn, [r // q for r in s["radii"]])
        tgt = np.where(zn[..., None], t, tgt)
        sm = targets(L[..., None], slate & zn, [r // q for r in s["slate_radii"]])[..., 0]
        sl_mean = np.where(zn, sm, sl_mean)
    zone = (tree | open_) & (tgt[..., 0] > 0)
    open_map = {tuple(rgb(k)): rgb(v) for k, v in (s.get("open_map") or {}).items()}
    open_f = land.astype(np.float32)
    zf = np.clip(box_sum(zone.astype(np.float32), s["feather_cells"], "edge") / (2 * s["feather_cells"] + 1) ** 2, 0, 1) * zone
    print(f"{d}: {w}x{h}, zone {zone.mean():.3f} (tree {tree.mean():.3f}, open {open_.mean():.3f}), "
          f"slate in zone {(slate & zone).sum() / max(zone.sum(), 1):.3f}", flush=True)

    def up(a: np.ndarray, y0: int, y1: int) -> np.ndarray:
        """Grid map -> full res rows y0..y1 (bilinear)."""
        a = np.ascontiguousarray(a.astype(np.float32))
        nb = a.shape[2] if a.ndim == 3 else 1
        im = pyvips.Image.new_from_memory(a.tobytes(), a.shape[1], a.shape[0], nb, "float")
        im = im.resize(q, kernel="linear").embed(0, 0, w, h, extend="copy")
        r = np.ndarray(buffer=im.crop(0, y0, w, y1 - y0).write_to_memory(), dtype=np.float32, shape=(y1 - y0, w, nb))
        return r if a.ndim == 3 else r[..., 0]

    res = np.lib.format.open_memmap(mos.parent / "city" / f"_05a_{d}.npy", "w+", np.uint8, (h, w, 3))
    sh, k = s["stripe_px"], s["tex_px"]
    n_px = 0
    for y0 in range(0, h, sh):
        y1 = min(h, y0 + sh)
        a, b = max(0, y0 - k), min(h, y1 + k)
        px = np.ndarray(buffer=Z.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, 3)).copy()
        for f_, t_ in soil.items():   # old salmon soil (batches drawn before the soil map) -> the brown soil colours
            px[(px == f_).all(-1)] = t_
        if open_map:   # roof red etc. on open fields (no house there): -> soil colour, only in the open zone
            oz = up(open_f, a, b) > 0.5
            for k_, v_ in open_map.items():
                hit = oz & (px == k_).all(-1)
                px[hit] = v_
        lab = oklab(px)
        if near_map:   # after the exact-colour maps (lab is not recomputed from px after this)
            lab, _ = shift(lab, 1.0 - np.clip(up(bldq.astype(np.float32), a, b), 0, 1))
        Lf, Cf = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
        wt = np.clip((s["c_hi"] - Cf) / (s["c_hi"] - s["c_lo"]), 0, 1)
        wt *= np.clip((Lf - s["l_min"]) / 0.05, 0, 1) * np.clip((s["l_max"] - Lf) / 0.05, 0, 1)
        wt *= up(zf, a, b)
        T, SM = up(tgt, a, b), up(sl_mean, a, b)
        new = np.empty_like(lab)
        new[..., 0] = Lf + s["l_gain"] * (T[..., 0] - SM)
        abm = box_sum(lab[..., 1:], k, "edge") / (2 * k + 1) ** 2
        new[..., 1:] = T[..., 1:] * s["chroma"] + s["ab_tex"] * (lab[..., 1:] - abm)
        o = lab + wt[..., None] * (new - lab)
        keep = (px.max(-1) == 0) | (px == np.array(cfg["ai_map"]["water_final"]["src_rgb"], np.uint8)).all(-1)
        o = np.where(keep[..., None], lab, o)   # black (outside the drawn area) + Z4b water (05c finds it by colour) stay
        r = to_rgb(o)
        res[y0:y1] = r[y0 - a:y1 - a]
        n_px += int((wt[y0 - a:y1 - a] > 0.5).sum())
        del px, lab, o, r, T, SM, new, abm, wt
    t = cfg["stitch"]["tiff"]
    tmp = out.with_suffix(".tmp.tif")
    pyvips.Image.new_from_memory(res, w, h, 3, "uchar").copy(interpretation="srgb").tiffsave(
        str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    del res
    tmp.replace(out)
    (mos.parent / "city" / f"_05a_{d}.npy").unlink(missing_ok=True)
    meta = json.loads(src.with_suffix(".json").read_text("utf-8"))
    out.with_suffix(".json").write_text(json.dumps({**meta, "style": s["out_style"], "deslate_px": n_px}, indent=1), "utf-8")
    print(f"{out.name}: {n_px} px recoloured ({n_px / (w * h):.3f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
