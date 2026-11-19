"""Final clean-up of a drawn district (#24, DECISIONS T46 round 2), after 17_roads, on <d>_<city.style>.tif.

Owner 2026-11-19: no dark smudges where fake villages were removed, no faint house outlines on fields, no black streaks,
pylons as pylons. Per px (built_mask.py rules, config ai_recolour):
  fill (copied from a nearby clean px of the same picture with alike Z4b surroundings, clone_map): AI fakes (guard),
    AI houses on fields of any colour (field_house), owner "fill" patches, black px where the AI has a drawing (old
    guard pasted empty Z4b there: the north streak);
  Z4b (where Z4b has a drawing): bare soil fields (soil_guard), track fields (rail_guard), owner "z4b" patches;
  then drawn pylons (ai_recolour.pylons).
The input is kept once as <d>_<style>_preclean.tif (re-runs read it, so the step is idempotent); a newer 17_roads output
(JSON without "clean") becomes the new preclean. Row stripes (clone reach + box filters as context).

  .venv/Scripts/python pipeline/05f_clean.py --district northeast [--force]
"""
from __future__ import annotations

import json
import shutil
import sys

import numpy as np
import pyvips

from built_mask import (box_sum, built_mask, clone_map, draw_pylon, field_house_alpha, guard_alpha, mean_fill, oklab,
                        rail_alpha, soil_alpha, water_px)
from common import base_args, load_config, path


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    if not args.district:
        print("needs --district")
        return 1
    cfg = load_config()
    d, r, st = args.district, cfg["ai_recolour"], cfg["city"]["style"]
    mos = path(cfg, "mosaic")
    tif, js = mos / f"{d}_{st}.tif", mos / f"{d}_{st}.json"
    pre, pjs = mos / f"{d}_{st}_preclean.tif", mos / f"{d}_{st}_preclean.json"
    meta = json.loads(js.read_text("utf-8"))
    if not meta.get("clean"):
        shutil.copy(tif, pre)
        pjs.write_text(json.dumps(meta, indent=1), "utf-8")
    elif not pre.exists():
        print(f"{tif.name} is marked clean but {pre.name} is missing")
        return 1
    elif not args.force and tif.stat().st_mtime > pre.stat().st_mtime and meta.get("clean_sig") == clean_sig(cfg):
        print("skip (up to date)")
        return 0
    meta = json.loads(pjs.read_text("utf-8"))
    ox, oy = meta["origin_px"]
    files = {k: mos / f"{d}_{s}.tif" for k, s in (("ai", "AI"), ("src", cfg["ai_recolour"]["source_style"]),
                                                   ("cls", cfg["ai_map"]["class_style"]))}
    ims = {k: pyvips.Image.new_from_file(str(f)) for k, f in files.items()}
    img = pyvips.Image.new_from_file(str(pre))
    w, h = img.width, img.height
    for k, im in ims.items():
        if (im.width, im.height) != (w, h):
            print(f"{files[k].name} {im.width}x{im.height} != {pre.name} {w}x{h}: re-cut first (05e)")
            return 1
    bm = built_mask(cfg, d)
    cov = np.zeros((h, w), bool)
    for a0, b0, c0, e0 in meta.get("cover_px") or [[0, 0, w, h]]:
        cov[b0:e0, a0:c0] = True
    soil_hex = list(cfg["style"]["variants"]["Z4b"]["z4"]["soil"]["map"].values())
    cf = r["clone_fill"]
    sh, ov = r["clean"]["stripe_px"], cf["max_px"] + cf["feat_r"] + 64
    out_all = np.lib.format.open_memmap(mos.parent / "city" / f"_05f_{d}.npy", "w+", np.uint8, (h, w, 3)) \
        if h * w > r["stripe_above_px"] else np.empty((h, w, 3), np.uint8)
    stats = {"fill": 0, "z4b": 0, "black": 0}

    def rows(im: pyvips.Image, a: int, b: int) -> np.ndarray:
        return np.ndarray(buffer=im.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, im.bands))[..., :3]

    pyl = (r.get("pylons") or {}).get(d) or []
    for y0 in range(0, h, sh):
        y1 = min(h, y0 + sh)
        a, b = max(0, y0 - ov), min(h, y1 + ov)
        out = rows(img, a, b).astype(np.float32)
        ai, src, cls = rows(ims["ai"], a, b), rows(ims["src"], a, b), rows(ims["cls"], a, b)
        bma, cva = bm[a:b], cov[a:b]
        wat = water_px(cls, cfg["ai_map"]["checks"]["water_in"])
        gc = np.maximum(guard_alpha(ai, bma, r["guard"], wat), field_house_alpha(ai, src, bma, soil_hex, r["field_house"], wat))
        black = (out.max(-1) < 8) & (ai.max(-1) > 0) & cva
        gc = np.maximum(gc, black.astype(np.float32))
        gz = np.maximum(rail_alpha(cls, bma, r["rail_guard"]), soil_alpha(src, bma, soil_hex, r["soil_guard"], r["guard"], wat))
        for x0p, y0p, x1p, y1p, md in (r.get("patches") or {}).get(d) or []:
            pm = np.zeros((b - a, w), np.float32)
            pm[max(0, y0p - oy - a):max(0, y1p - oy - a), max(0, x0p - ox):max(0, x1p - ox)] = 1
            if not pm.any():
                continue
            f = r["guard"]["feather_px"] * 4
            pa = np.clip(box_sum(pm, f, "edge") / (2 * f + 1) ** 2, 0, 1)
            if md == "fill":
                gc = np.maximum(gc, pa)
            else:
                gz = np.maximum(gz, pa)
        gz *= (src.max(-1) > 0) & cva
        gc *= cva
        fill = gc > 0.02
        if fill.any():
            bad = (box_sum(fill, cf["grow_px"], "constant") > 0.5) | (box_sum(bma, cf["bld_px"], "constant") > 0.5) \
                | (ai.max(-1) == 0) | (out.max(-1) < 8) | ~cva
            feat = box_sum(oklab(src), cf["feat_r"], "edge") / (2 * cf["feat_r"] + 1) ** 2
            iy, ix, left = clone_map(fill, bad, feat, cf)
            del feat, bad
            fy, fx = np.nonzero(fill)
            fo = out[iy[fy, fx], ix[fy, fx]]
            lf = left[fy, fx]
            if lf.any():
                mean = mean_fill(out, ~fill & (out.max(-1) >= 8) & cva, cf["mean_radii"])
                fo[lf] = mean[fy[lf], fx[lf]]
                del mean
            g1 = gc[fy, fx][:, None]
            out[fy, fx] = out[fy, fx] * (1 - g1) + fo * g1
            del iy, ix, left, fo
        out = out * (1 - gz[..., None]) + src.astype(np.float32) * gz[..., None]
        o8 = np.clip(out + 0.5, 0, 255).astype(np.uint8)
        for px, py, hh in pyl:
            draw_pylon(o8, px - ox, py - oy - a, hh, r["pylon_style"])
        s = slice(y0 - a, y1 - a)
        out_all[y0:y1] = o8[s]
        stats["fill"] += int(fill[s].sum())
        stats["z4b"] += int((gz[s] > 0.5).sum())
        stats["black"] += int(black[s].sum())
        print(f"  rows {y0}-{y1}: fill {int(fill[s].sum())}, z4b {int((gz[s] > 0.5).sum())}", flush=True)
        del out, o8, ai, src, cls, gc, gz, fill, black
    t = cfg["stitch"]["tiff"]
    tmp = tif.with_suffix(".tmp.tif")
    pyvips.Image.new_from_memory(out_all, w, h, 3, "uchar").copy(interpretation="srgb").tiffsave(
        str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(tif)
    js.write_text(json.dumps({**meta, "clean": stats, "clean_sig": clean_sig(cfg)}, indent=1), "utf-8")
    print(f"{tif.name}: {w}x{h}, {stats}")
    return 0


def clean_sig(cfg: dict) -> str:
    r = cfg["ai_recolour"]
    return json.dumps({k: r.get(k) for k in ("guard", "field_house", "soil_guard", "rail_guard", "clone_fill", "patches",
                                              "pylons", "pylon_style")}, sort_keys=True)


if __name__ == "__main__":
    sys.exit(main())
