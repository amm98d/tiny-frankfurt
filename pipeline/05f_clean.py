"""Final clean-up of a drawn district (#24, DECISIONS T46 round 2), after 17_roads, on <d>_<city.style>.tif.

Owner 2026-11-19: no dark smudges where fake villages were removed, no faint house outlines on fields, no black streaks,
pylons as pylons. Per px (built_mask.py rules, config ai_recolour):
  Z4b (render crowns on tree px) in the AI's colours (ColourLut: learned per district on clean px, crisp texture): AI fakes
    (guard), open fields (field: the AI drew houses there in every colour, also field green), owner "fill" patches;
  copied from a nearby clean px (clone_map): black px where the AI has a drawing (old guard pasted empty Z4b: north streak),
    owner "mean" patches = smooth local mean of the cleaned px (pylons: Z4b draws them as pale ghosts);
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

from built_mask import (box_sum, built_mask, field_mask, clone_map, ColourLut, draw_pylon, field_house_alpha, open_field_alpha, guard_alpha, mean_fill,
                        oklab, rail_alpha, soil_alpha, to_rgb, water_px)
from common import base_args, load_config, path, photo_tif


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--crop", default="", help="QA: x,y,w,h in mosaic px -> out/qa/clean_<d>_crop.png (preclean | clean), no write")
    args = ap.parse_args()
    if not args.district:
        print("needs --district")
        return 1
    cfg = load_config()
    d, r, st = args.district, cfg["ai_recolour"], cfg["city"]["style"]
    mos = path(cfg, "mosaic")
    tif, js = mos / f"{d}_{st}.tif", mos / f"{d}_{st}.json"
    pre, pjs = mos / f"{d}_{st}_preclean.tif", mos / f"{d}_{st}_preclean.json"
    meta = json.loads(js.read_text("utf-8"))
    if d in r["clean"]["skip"]:  # owner-approved look (centre): never cleaned; undo an earlier clean
        if meta.get("clean") and pre.exists():
            shutil.copy(pre, tif)
            js.write_text(pjs.read_text("utf-8"), "utf-8")
            print(f"{d}: skipped (clean.skip), {tif.name} restored from {pre.name}")
        else:
            print(f"{d}: skipped (clean.skip)")
        return 0
    if args.crop and pre.exists():
        pass
    elif not meta.get("clean"):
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
    if cfg["ai_recolour"]["source_style"] == cfg["ai_map"]["source_style"]:
        files["src"] = photo_tif(cfg, d)   # #24 round 4: fills in the deslated photo's colours (05a), no dark slate
    ims = {k: pyvips.Image.new_from_file(str(f)) for k, f in files.items()}
    img = pyvips.Image.new_from_file(str(pre))
    w, h = img.width, img.height
    for k, im in ims.items():
        if (im.width, im.height) != (w, h):
            print(f"{files[k].name} {im.width}x{im.height} != {pre.name} {w}x{h}: re-cut first (05e)")
            return 1
    bm = built_mask(cfg, d)
    fm = field_mask(cfg, d) if cfg.get("field_mask", {}).get("enabled") else bm   # #24 round 4: field rules outside Frankfurt too
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    rcls = np.asarray(Image.open(mos / f"{d}_roadcls.png"))
    tree = (np.asarray(Image.open(mos / f"{d}_{cfg['roads_stamp']['v3']['mask_file']}.png")) & 1) > 0
    if rcls.shape != (h, w) or tree.shape != (h, w):
        print(f"{d}_roadcls / render mask size != {w}x{h}: run 17_roads --v5 / 05e first")
        return 1
    cov = np.zeros((h, w), bool)
    for a0, b0, c0, e0 in meta.get("cover_px") or [[0, 0, w, h]]:
        cov[b0:e0, a0:c0] = True
    if args.crop:
        cx, cy, cw, ch = (int(v) for v in args.crop.split(","))
        ims = {k: im.crop(cx, cy, cw, ch) for k, im in ims.items()}
        img = img.crop(cx, cy, cw, ch)
        bm, cov, fm = bm[cy:cy + ch, cx:cx + cw], cov[cy:cy + ch, cx:cx + cw], fm[cy:cy + ch, cx:cx + cw]
        rcls, tree = rcls[cy:cy + ch, cx:cx + cw], tree[cy:cy + ch, cx:cx + cw]
        ox, oy, w, h = ox + cx, oy + cy, cw, ch
    soil_hex = list(cfg["style"]["variants"]["Z4b"]["z4"]["soil"]["map"].values())
    cf = r["clone_fill"]
    sh, ov = r["clean"]["stripe_px"], max(cf["max_px"] + cf["feat_r"], r["field"]["near_px"]) + 64
    out_all = np.lib.format.open_memmap(mos.parent / "city" / f"_05f_{d}.npy", "w+", np.uint8, (h, w, 3)) \
        if h * w > r["stripe_above_px"] and not args.crop else np.empty((h, w, 3), np.uint8)
    stats = {"fill": 0, "z4b": 0, "black": 0}
    keep = r["clean"].get("keep_ai") or {}
    dbg = np.zeros((h, w, 3), np.uint8) if args.crop else None   # QA: R fill, G Z4b, B copied / mean

    def rows(im: pyvips.Image, a: int, b: int) -> np.ndarray:
        return np.ndarray(buffer=im.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, im.bands))[..., :3]

    pyl = (r.get("pylons") or {}).get(d) or []
    tree_b = r["lut"]["tree_source"] == cfg["ai_map"]["class_style"]

    def lsrc(src: np.ndarray, cls: np.ndarray, tr: np.ndarray) -> np.ndarray:
        """LUT input: Z4b, on rendered tree px the 3D render (B: tree crowns; Z4b forest is often flat dark slate)."""
        return np.where(tr[..., None] & (cls.max(-1, keepdims=True) > 0), cls, src) if tree_b else src

    lut = ColourLut(r["lut"])
    for fit in (True, False):  # pass 1 fits the Z4b -> AI colour map on clean px, pass 2 cleans
      for y0 in range(0, h, sh):
        if fit and (y0 // sh) % r["lut"]["fit_stride"]:
            continue
        y1 = min(h, y0 + sh)
        a, b = max(0, y0 - ov), min(h, y1 + ov)
        out = rows(img, a, b).astype(np.float32)
        ai, src, cls = rows(ims["ai"], a, b), rows(ims["src"], a, b), rows(ims["cls"], a, b)
        bma, cva, fma = bm[a:b], cov[a:b], fm[a:b]
        wat = water_px(cls, cfg["ai_map"]["checks"]["water_in"])
        ga = guard_alpha(ai, bma, r["guard"], wat)
        fh = field_house_alpha(ai, src, fma, soil_hex, r["field_house"], wat)
        of = open_field_alpha(rcls[a:b], tree[a:b], fma, (src.max(-1) > 0) & cva, r["field"], wat)
        ps = r["field_house"].get("photo_smooth")
        if ps:   # #24 round 4: field rules only where the photo is a smooth field; allotments / gardens are busy in the
            zl0 = oklab(src)[..., 0]   # photo (many small sheds + beds), the AI's sheds there are real -> never filled
            zhf = box_sum(np.abs(zl0 - box_sum(zl0, 2, "edge") / 25), ps["r"], "edge") / (2 * ps["r"] + 1) ** 2
            sm = box_sum((zhf < ps["hf_max"]).astype(np.float32), ps["feather_px"], "edge") / (2 * ps["feather_px"] + 1) ** 2
            fh, of = fh * sm, of * sm
            del zl0, zhf, sm
        near = box_sum((ga > 0.5) | (fh > 0.5), r["field"]["near_px"], "constant") > 0.5   # open land only where a fake is
        gt = np.maximum(np.maximum(ga, fh), of * near)
        pg = d in (r["clean"].get("photo_ground") or [])   # #24 round 4 airport: AI drew the runway grass as tree rows
        fh0 = fh
        del of, near
        black = (out.max(-1) < 8) & (ai.max(-1) > 0) & cva
        bk = r["clean"]["black_r"]  # only solid black areas (the north streak), never the AI's thin ink outlines
        black &= box_sum(black, bk, "edge") >= r["clean"]["black_share"] * (2 * bk + 1) ** 2
        black = (box_sum(black, bk, "constant") > 0.5) & (out.max(-1) < 8) & cva
        sg = r["soil_guard"]  # seeds: guard fakes or a dense patch of field houses (not the thin field-edge hits)
        seed = (ga > 0.5) | (box_sum(fh0 > 0.5, sg["seed_r"], "edge") >= sg["seed_share"] * (2 * sg["seed_r"] + 1) ** 2)
        snear = box_sum(seed, sg["near_px"], "constant") > 0.5
        del seed   # soil fields only near a fake:
        gz = np.maximum(rail_alpha(cls, bma, r["rail_guard"]),                                  # clean ones keep the AI furrows
                        soil_alpha(src, fma, soil_hex, r["soil_guard"], r["guard"], wat) * snear)
        if pg:   # open land (no rendered tree, no structure) shows the cleaned photo (05a: plain meadow) instead
            ofp = open_field_alpha(rcls[a:b], tree[a:b], bma, (src.max(-1) > 0) & cva, r["field"], wat)
            gz = np.maximum(gz, ofp)
            del ofp
        del snear, fh0, fh
        meanm = np.zeros((b - a, w), bool)
        for x0p, y0p, x1p, y1p, md in (r.get("patches") or {}).get(d) or []:
            pm = np.zeros((b - a, w), np.float32)
            pm[max(0, y0p - oy - a):max(0, y1p - oy - a), max(0, x0p - ox):max(0, x1p - ox)] = 1
            if not pm.any():
                continue
            f = r["clean"]["patch_feather_px"] if md == "fill" else r["guard"]["feather_px"] * 4
            pa = np.clip(box_sum(pm, f, "edge") / (2 * f + 1) ** 2, 0, 1)
            if md == "fill":
                gt = np.maximum(gt, pa)
            elif md == "mean":  # smooth local mean of the clean result around (Z4b there is a ghost too: pylons)
                meanm |= pm > 0
            else:
                gz = np.maximum(gz, pa)
        cl = r["clean"]["close"]  # leftover fake-house bits inside a mostly filled area -> filled too (never at a real building)
        hole = (box_sum(gt > 0.5, cl["r"], "edge") >= cl["share"] * (2 * cl["r"] + 1) ** 2)             & ~(box_sum(bma, cl["bld_px"], "constant") > 0.5)
        gt = np.maximum(gt, np.clip(box_sum(hole, 2, "constant") / 25, 0, 1))
        del hole
        zok = (src.max(-1) > 0) & cva
        gz *= zok
        gt *= zok
        gt[meanm] = 0
        gz[meanm] = 0
        if keep:   # #24 round 4 airport aprons: the AI's planes / piers are real (no 3D model): no Z4b fills (see-through)
            kz = keep_alpha(keep, ox, oy + a, w, b - a)
            gt *= 1 - kz
            gz *= 1 - kz
            del kz
        if fit:  # clean px: no fake, no fill / Z4b px (05c already pasted Z4b at fakes), not next to a real building
            lc = r["lut"]
            wref = ~(box_sum((ga > 0.02) | (gt > 0.02) | (gz > 0.02), lc["fake_grow_px"], "constant") > 0.5)                   & ~black & (out.max(-1) >= 8) & zok & ~(box_sum(bma, 2, "constant") > 0.5) & ~wat
            wref[:, (np.arange(w) % lc["fit_step"]) != 0] = False
            wref[(np.arange(b - a) % lc["fit_step"]) != 0] = False
            lut.fit(lsrc(src, cls, tree[a:b]), np.clip(out + 0.5, 0, 255).astype(np.uint8), wref, tree[a:b])
            del wref
            continue
        if (gt > 0.02).any():  # Z4b in the AI's colours (learned map: crisp Z4b texture, no local-mean blotches)
            m = gt > 0.02
            ls, tm = lsrc(src, cls, tree[a:b]), tree[a:b][m]
            fl = lut.apply(ls[m], tm)
            td = r["lut"]["tree_detail"]
            if td["gain"] != 1 and tm.any():  # crown texture back (the colour map flattens it): high-pass of the render's L
                ll = oklab(ls)[..., 0]
                hp = (ll - box_sum(ll, td["r"], "edge") / (2 * td["r"] + 1) ** 2)[m][tm]
                fo = oklab(fl[tm])
                fo[:, 0] += (td["gain"] - 1) * hp
                fl[tm] = to_rgb(fo)
                del ll, hp, fo
            out[m] = out[m] * (1 - gt[m][:, None]) + fl.astype(np.float32) * gt[m][:, None]
            del ls, tm, fl
            del m
        if black.any() and not fit:  # no Z4b there: copy from a nearby clean px
            bad = (box_sum(black, cf["grow_px"], "constant") > 0.5) | (ai.max(-1) == 0) | (out.max(-1) < 8) | ~cva
            feat = box_sum(oklab(src), cf["feat_r"], "edge") / (2 * cf["feat_r"] + 1) ** 2
            iy, ix, left = clone_map(black, bad, feat, cf)
            fy, fx = np.nonzero(black)
            fo = out[iy[fy, fx], ix[fy, fx]]
            lf = left[fy, fx]
            if lf.any():
                fo[lf] = mean_fill(out, ~black & (out.max(-1) >= 8) & cva, cf["mean_radii"])[fy[lf], fx[lf]]
            out[fy, fx] = fo
            del feat, bad, iy, ix, left, fo
        fill = gt > 0.5
        out = out * (1 - gz[..., None]) + src.astype(np.float32) * gz[..., None]
        if meanm.any() and not fit:
            out[meanm] = mean_fill(out, ~meanm & (out.max(-1) >= 8) & cva, cf["mean_radii"])[meanm]
        o8 = np.clip(out + 0.5, 0, 255).astype(np.uint8)
        for px, py, hh in pyl:
            draw_pylon(o8, px - ox, py - oy - a, hh, r["pylon_style"])
        s = slice(y0 - a, y1 - a)
        out_all[y0:y1] = o8[s]
        if args.crop:
            dbg[y0:y1, ..., 0] = (gt[s] * 255).astype(np.uint8)
            dbg[y0:y1, ..., 1] = (gz[s] * 255).astype(np.uint8)
            dbg[y0:y1, ..., 2] = (black[s] | meanm[s]) * 255
        stats["fill"] += int(fill[s].sum())
        stats["z4b"] += int((gz[s] > 0.5).sum())
        stats["black"] += int(black[s].sum())
        print(f"  rows {y0}-{y1}: fill {int(fill[s].sum())}, z4b {int((gz[s] > 0.5).sum())}", flush=True)
        del out, o8, ai, src, cls, gt, gz, fill, black
    if args.crop:
        before = np.ndarray(buffer=img[0:3].write_to_memory(), dtype=np.uint8, shape=(h, w, 3))
        q = path(cfg, "qa") / f"clean_{d}_crop.png"
        pyvips.Image.new_from_array(np.concatenate([before, np.asarray(out_all)], 1)).write_to_file(str(q))
        pyvips.Image.new_from_array(dbg).write_to_file(str(q.with_name(f"clean_{d}_mask.png")))
        print(q, stats)
        return 0
    t = cfg["stitch"]["tiff"]
    tmp = tif.with_suffix(".tmp.tif")
    pyvips.Image.new_from_memory(out_all, w, h, 3, "uchar").copy(interpretation="srgb").tiffsave(
        str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(tif)
    js.write_text(json.dumps({**meta, "clean": stats, "clean_sig": clean_sig(cfg)}, indent=1), "utf-8")
    print(f"{tif.name}: {w}x{h}, {stats}")
    return 0


def keep_alpha(keep: dict, x0: int, y0: int, w: int, h: int) -> np.ndarray:
    """0..1 alpha of the clean.keep_ai polygons (global px) over a w x h px window at global (x0, y0), feathered."""
    from PIL import Image, ImageDraw
    f = keep["feather_px"]
    im = Image.new("L", (w + 2 * f, h + 2 * f), 0)
    dr = ImageDraw.Draw(im)
    for poly in keep["polys"]:
        dr.polygon([(x - x0 + f, y - y0 + f) for x, y in poly], fill=1)
    m = np.asarray(im, np.float32)
    if not m.any():
        return np.zeros((h, w), np.float32)
    return np.clip(box_sum(m, f, "edge") / (2 * f + 1) ** 2, 0, 1)[f:f + h, f:f + w]


def clean_sig(cfg: dict) -> str:
    r = cfg["ai_recolour"]
    return json.dumps({k: r.get(k) for k in ("guard", "field_house", "soil_guard", "rail_guard", "clone_fill", "patches",
                                              "pylons", "pylon_style", "lut", "field", "clean")}, sort_keys=True)


if __name__ == "__main__":
    sys.exit(main())
