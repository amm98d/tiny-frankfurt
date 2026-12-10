"""AI-C map (T5L): AI map's crisp linework + Z4b's colours. No new AI generation.

Reads out/mosaic/<district>_AI.tif + <district>_<source>.tif (aligned, 0-3 px). Writes
out/mosaic/<district>_<style>.tif (+ .json) per variant in config ai_recolour.variants, for 06_tile.py,
and out/qa/aic_preview_<district>.png (source | AI | variants, nearest-upscaled spots).

Method (config ai_recolour), all in Oklab:
- regions = connected areas of the AI image after quantizing L / a / b (AI is flat-shaded with dark
  outlines, so regions = faces, roofs, tree blobs, ground patches).
- each region >= min_px gets the median colour of the source (Z4b) inside it (source water excluded),
  so a face is one clean Z4b colour instead of AI white. Smaller regions (lines, windows, specks) take
  the nearby big regions' values (normalized box fill, fill_r).
- AI's shading kept on top: L = Z4b region L + (AI L - AI region L); a/b detail only k_ab, clamped.
  Small regions: L detail clamped to [detail_lo, detail_hi] (dark lines stay dark, no white specks).
- water: AI pixels close to ai_map.water_rgb (dense) keep the AI pixels (ripples, one river colour).
- variants with `src_water` (AIC3): water -> the source's (Z4b) water colour + AI ripples as lightness
  (config ai_recolour.src_water). Mask = 05b's OSM water mask (same alpha), applied as a colour shift so
  bank anti-aliasing stays clean; AI's white rims next to Z4b water (bridges) are painted as water too.
- guard (#24, DECISIONS T46, ai_recolour.guard): AI buildings where the real data has none (no LoD2 building px near,
  built_mask.py) are replaced by the Z4b ground before stamps and roads; px count -> mosaic JSON guard_px.
- variants with `stamp` (#3): tiny crisp details from z4_details (lamps, benches, U-Bahn / stop signs, love locks,
  truss ...) put on top: out/mosaic/<district>_<stamp>.png RGBA; alpha 255 always, 128 (ground marks) not where the
  result shows tree green (ai_recolour.stamp_green). Alpha ai_recolour.stamp_recolour.alpha (landmarks with post_ai, e.g.
  the IG Metall tower) = recolour: stamp colour + AI lightness detail, so a landmark gets its real colour without a new AI run.
--lora (#16): input <district>_<styles.AI>.tif (05b --lora), only the variants named in lora_train.redraw.styles, written
under their LoRA names (AIC3 -> LORA1C3); previews get a _<styles.AI> suffix.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw

from built_mask import built_mask, field_mask, clone_map, draw_pylon, mean_fill, guard_alpha, rail_alpha, soil_alpha, water_px
from common import box_sum, base_args, load_config, lora_styles, path, photo_tif

Image.MAX_IMAGE_PIXELS = None

M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)


def box(m: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)^2 box (edge padded), any trailing channels."""
    if r <= 0:
        return m.astype(np.float32)
    return box_sum(m, r, "edge") / ((2 * r + 1) ** 2)


def oklab(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float32) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.cbrt(lin @ M1.T) @ M2.T


def to_rgb(lab: np.ndarray) -> np.ndarray:
    lin = np.clip(((lab @ np.linalg.inv(M2).T.astype(np.float32)) ** 3) @ np.linalg.inv(M1).T.astype(np.float32), 0, 1)
    s = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    return np.clip(s * 255 + 0.5, 0, 255).astype(np.uint8)


def regions(lab: np.ndarray, q: dict[str, float]) -> np.ndarray:
    """Label connected areas of equal quantized Oklab (pyvips labelregions)."""
    k = np.floor(lab / np.array([q["L"], q["ab"], q["ab"]], np.float32)).astype(np.int32)
    v = np.ascontiguousarray((k[..., 0] + 64) * 65536 + (k[..., 1] + 128) * 256 + (k[..., 2] + 128))
    im = pyvips.Image.new_from_memory(v.tobytes(), v.shape[1], v.shape[0], 1, "int")
    return np.ndarray(buffer=im.labelregions().write_to_memory(), dtype=np.int32, shape=v.shape)


def region_median(lab: np.ndarray, vals: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Per-label median of each channel (labels >= n ignored) + pixel count per label."""
    flat = lab.ravel()
    cnt = np.bincount(flat, minlength=n + 1)
    start = np.concatenate([[0], np.cumsum(cnt)[:-1]])
    out = np.zeros((n, vals.shape[-1]), np.float32)
    for c in range(vals.shape[-1]):
        v = vals[..., c].ravel()
        sv = v[np.lexsort((v, flat))]
        out[:, c] = sv[np.minimum(start + cnt // 2, len(sv) - 1)][:n]
    return out, cnt[:n]


def water_alpha(ai: np.ndarray, rgb: list[int], c: dict[str, Any]) -> np.ndarray:
    d = np.abs(ai.astype(np.int16) - np.array(rgb, np.int16)).max(-1)
    m = d <= c["tol"]
    m &= box(m, c["density_r"]) >= c["density"]
    return box(box(m, c["grow_px"]) > 0, c["feather_px"])


def water_mask(img: np.ndarray, c: dict[str, Any]) -> np.ndarray:
    """Same as 05b_ai_redraw.water_mask (blue-ish dense areas of the class mosaic)."""
    a = img.astype(np.int16)
    m = (a[..., 2] - a[..., 0] >= c["b_minus_r"]) & (a[..., 2] - a[..., 1] >= c["b_minus_g"])
    return m & (box(m, c["density_r"]) >= c["density"])


def src_water(out: np.ndarray, ai: np.ndarray, wa: np.ndarray, src: np.ndarray, cls: np.ndarray,
              cfg: dict[str, Any]) -> np.ndarray:
    """Water -> source water colour + AI ripple lightness. `out` float RGB (a variant after the AI-water blend),
    wa = AI-water alpha (water_alpha)."""
    m, c = cfg["ai_map"], cfg["ai_recolour"]["src_water"]
    w = m["water_final"]
    # alpha 05b used to paint water_rgb (05b_ai_redraw.osm_water), so AI = land * (1 - a) + water * a
    osm = water_mask(cls, m["checks"]["water_in"])
    zw_raw = (src == np.array(w["src_rgb"], np.uint8)).all(-1)
    zw = zw_raw & (box(zw_raw, 7) >= 0.6) & (box(osm, w["near_px"]) > 0)
    a = box(box(osm | zw, w["erode_px"]) >= 0.999, w["feather_px"])[..., None]
    wrgb, zrgb = np.array(m["water_rgb"], np.float32), np.array(w["src_rgb"], np.float32)
    t = np.clip(ai.astype(np.float32) - wrgb, -w["texture_max"], w["texture_max"])
    ripple = c["texture"] * t.mean(-1, keepdims=True)  # lightness only, no AI blue tint
    out = np.where(a >= 0.999, ai.astype(np.float32), out)  # AIC2 core px the AI-water blend missed
    o = out + a * (zrgb - wrgb + ripple - t)  # shift: rim px (mix of land + water) keep their land part
    # AI water outside the OSM mask (Google's bridge / bank geometry) on Z4b water -> painted too
    near = (box(a[..., 0] > 0.5, c["extra_r"]) > 0) & (box(zw_raw, 1) > 0)
    e = wa * near[..., None] * (1 - a)
    o = o * (1 - e) + (zrgb + ripple) * e
    # AI white rims (bridge piers / banks where our geometry differs from Google's) on Z4b water
    # = px on the line water_rgb -> white (AI's soft white rim), a bit lighter than water
    dv = 255.0 - wrgb
    f = ai.astype(np.float32) - wrgb
    sv = (f @ dv) / (dv @ dv)
    white = (sv >= c["halo_s"]) & (np.linalg.norm(f - sv[..., None] * dv, axis=-1) <= c["halo_tol"])
    halo = white & (box(np.maximum(a, e)[..., 0] > 0.5, c["halo_r"]) > 0) & (box(zw_raw, 1) > 0)
    h = box(box(halo, c["halo_grow"]) > 0, c["halo_feather"])[..., None]
    return o * (1 - h) + (zrgb + ripple) * h


def stamp(out: np.ndarray, st: np.ndarray, g: dict[str, float], rc: dict[str, Any]) -> np.ndarray:
    """RGBA stamp mosaic on top of a uint8 RGB image (see module doc). Alpha rc.alpha = recolour (landmarks post_ai):
    the stamp colour, plus the image's lightness detail around each stamp colour's median (clamped), first."""
    a = st[..., 3]
    out = out.copy()
    r = a == rc["alpha"]
    if r.any():
        lo, sr = oklab(out[r]), oklab(st[..., :3][r])
        _, inv = np.unique(st[..., :3][r], axis=0, return_inverse=True)
        inv = inv.ravel()
        res = sr.copy()
        for k in range(int(inv.max()) + 1):
            j = inv == k
            dl = rc["k_l"] * (lo[j, 0] - np.median(lo[j, 0]))
            res[j, 0] += np.clip(dl, rc["detail"][0], rc["detail"][1])
            dab = rc["k_ab"] * (lo[j, 1:] - np.median(lo[j, 1:], axis=0))
            res[j, 1:] += np.clip(dab, -rc["ab_max"], rc["ab_max"])
        out[r] = to_rgb(res)
    lab = oklab(out)
    green = (lab[..., 1] < g["a_max"]) & (np.hypot(lab[..., 1], lab[..., 2]) > g["c_min"])
    m = (a == 255) | ((a > 0) & (a < 255) & (a != rc["alpha"]) & ~green)
    out[m] = st[..., :3][m]
    return out


def recolour(src: np.ndarray, ai: np.ndarray, cfg: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Variant-independent part: per-pixel Z4b / AI base colours (Oklab), AI Oklab, big-region mask."""
    r = cfg["ai_recolour"]
    lz, la = oklab(src), oklab(ai)
    lab = regions(la, r["quant"])
    n = int(lab.max()) + 1
    zwater = (src == np.array(cfg["ai_map"]["water_final"]["src_rgb"], np.uint8)).all(-1)
    mz, cz = region_median(np.where(zwater, n, lab), lz, n)
    ma, ca = region_median(lab, la, n)
    big = ((ca >= r["min_px"]) & (cz >= r["min_land"] * ca))[lab]
    fz, fa = mz[lab], ma[lab]
    w = big.astype(np.float32)
    den = box(w, r["fill_r"])[..., None]
    for f in (fz, fa):
        filled = box(f * w[..., None], r["fill_r"]) / np.maximum(den, 1e-6)
        f[:] = np.where(big[..., None], f, np.where(den > 0, filled, la))
    return np.stack([fz, fa]), la, big


def variant(base: np.ndarray, la: np.ndarray, big: np.ndarray, v: dict[str, Any]) -> np.ndarray:
    fz, fa = base
    dl = la[..., 0] - fa[..., 0]
    dl = np.where(big, dl, np.clip(dl, v["detail_lo"], v["detail_hi"]))
    out = np.empty_like(la)
    out[..., 0] = np.clip(fz[..., 0] + v["lift"] + dl, 0, v["l_max"])
    out[..., 1:] = fz[..., 1:] * v["chroma"] + np.clip(v["k_ab"] * (la[..., 1:] - fa[..., 1:]), -v["ab_max"], v["ab_max"])
    return out


def preview(cfg: dict[str, Any], d: str, ims: list[tuple[str, np.ndarray]], spots: dict[str, list[int]],
            stem: str) -> None:
    r = cfg["ai_recolour"]
    n, s = r["preview_px"], r["preview_scale"]
    side = n * s
    sheet = Image.new("RGB", (len(ims) * (side + 6), len(spots) * (side + 22)), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        for j, (lbl, im) in enumerate(ims):
            px, py = j * (side + 6), i * (side + 22)
            dr.text((px + 4, py + 5), f"{name}: {lbl}", fill=(240, 240, 240))
            sheet.paste(Image.fromarray(im[y:y + n, x:x + n]).resize((side, side), Image.NEAREST), (px, py + 20))
    out = path(cfg, "qa") / f"{stem}_{d}.png"
    sheet.save(out)
    print(out)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--lora", action="store_true", help="#16: recolour the LoRA redraw (lora_train.redraw.styles)")
    args = ap.parse_args()
    if not args.district:
        print("needs --district (works on a stitched mosaic)")
        return 1
    cfg = load_config()
    r = cfg["ai_recolour"]
    ai_name, suffix = "AI", ""
    if args.lora:
        ls = lora_styles(cfg)
        ai_name, suffix = ls["AI"], f"_{ls['AI']}"
        r["variants"] = {ls[k]: v for k, v in r["variants"].items() if k in ls}
    mos = path(cfg, "mosaic")
    d = args.district
    src_tif, ai_tif = mos / f"{d}_{r['source_style']}.tif", mos / f"{d}_{ai_name}.tif"
    if r["source_style"] == cfg["ai_map"]["source_style"]:
        src_tif = photo_tif(cfg, d)   # #24 round 4: colours from the deslated photo (05a) when there is one
    cls_tif = mos / f"{d}_{cfg['ai_map']['class_style']}.tif"  # OSM water mask for src_water variants
    need_cls = any(v.get("src_water") for v in r["variants"].values())
    for p in (src_tif, ai_tif, *([cls_tif] if need_cls else [])):
        if not p.exists():
            print(f"missing {p}: run 05_stitch.py / 05b_ai_redraw.py first")
            return 1
    newest = max(src_tif.stat().st_mtime, ai_tif.stat().st_mtime)
    todo = [k for k in r["variants"] if args.force or not (mos / f"{d}_{k}.tif").exists()
            or (mos / f"{d}_{k}.tif").stat().st_mtime < newest]
    if not todo:
        print("skip (up to date)")
        return 0
    meta = json.loads((mos / f"{d}_{ai_name}.json").read_text("utf-8"))
    stamps = {}
    for k, v in r["variants"].items():
        if v.get("stamp"):
            sp = mos / f"{d}_{v['stamp']}.png"
            if not sp.exists():
                print(f"missing {sp}: run z4_details.py --district {d}")
                return 1
            stamps[k] = sp
    srcv = pyvips.Image.new_from_file(str(src_tif))
    w, h = srcv.width, srcv.height
    # #24 big city-batch mosaics (200+ Mpx): row stripes with overlap (regions + box filters see stripe_overlap_px of
    # context), outputs in memory-mapped files on the AI work drive. Small mosaics: one stripe = the old whole-image run.
    sh = r.get("stripe_px", 0) if h * w > r.get("stripe_above_px", 1 << 62) else h
    ov = r.get("stripe_overlap_px", 0) if sh < h else 0
    outs: dict[str, np.ndarray] = {}
    tmpdir = Path(cfg["ai_map"]["workdir"]) / d
    tmpdir.mkdir(parents=True, exist_ok=True)
    for k in r["variants"]:
        outs[k] = (np.lib.format.open_memmap(tmpdir / f"_05c_{k}.npy", "w+", np.uint8, (h, w, 3)) if sh < h
                   else np.empty((h, w, 3), np.uint8))
    big_px = guard_px = 0
    bmask = built_mask(cfg, d) if r.get("guard") else None
    fmask = field_mask(cfg, d) if r.get("soil_guard") and cfg.get("field_mask", {}).get("enabled") else bmask   # #24 round 4

    def rows(f: Path, a: int, b: int) -> np.ndarray:
        im = pyvips.Image.new_from_file(str(f))
        im = (im.flatten() if im.hasalpha() and im.bands == 4 and f.suffix != ".png" else im)
        return np.ndarray(buffer=im.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8,
                          shape=(b - a, w, im.bands))

    for y0 in range(0, h, sh):
        y1 = min(h, y0 + sh)
        a, b = max(0, y0 - ov), min(h, y1 + ov)
        if sh < h:
            print(f"  stripe rows {y0}-{y1} (+context {a}-{b})", flush=True)
        src = rows(src_tif, a, b)[..., :3]
        ai = rows(ai_tif, a, b)[..., :3]
        base, la, big = recolour(src, ai, cfg)
        big_px += int(big[y0 - a:y1 - a].sum())
        wa = water_alpha(ai, cfg["ai_map"]["water_rgb"], r["water"])[..., None]
        cls = rows(cls_tif, a, b)[..., :3] if need_cls else None
        wat = water_px(cls, cfg["ai_map"]["checks"]["water_in"]) if cls is not None else None
        # #24 T46: two kinds of replaced px. gc = AI fakes (guard: invented houses; owner patches) -> filled from the AI's own
        # surroundings (clone_map: field from field, forest from forest; Z4b there was often dark = smudges, owner 2026-11-19).
        # gz = Z4b on purpose (rail: track fields; soil: bare fields with faint house outlines) -- never where Z4b is black.
        gc = guard_alpha(ai, bmask[a:b], r["guard"], wat) if r.get("guard") else None
        ox, oy = meta["origin_px"]
        gz = None
        pr = (r.get("patches") or {}).get(d)
        if pr:  # owner patches (global px rects + mode): fill = AI surroundings (pylon towers), z4b = Z4b (solid real building)
            for mode in ("fill", "z4b"):
                pm = np.zeros((b - a, w), np.float32)
                for px0, py0, px1, py1, md in pr:
                    if md == mode:
                        pm[max(0, py0 - oy - a):max(0, py1 - oy - a), max(0, px0 - ox):max(0, px1 - ox)] = 1
                if not pm.any():
                    continue
                f = r["guard"]["feather_px"] * 4
                pa = np.clip(box_sum(pm, f, "edge") / (2 * f + 1) ** 2, 0, 1)
                if mode == "fill":
                    gc = pa if gc is None else np.maximum(gc, pa)
                else:
                    gz = pa if gz is None else np.maximum(gz, pa)
        if r.get("rail_guard") and cls is not None:
            ra = rail_alpha(cls, bmask[a:b], r["rail_guard"])
            gz = ra if gz is None else np.maximum(gz, ra)
        if r.get("soil_guard"):
            sa = soil_alpha(src, fmask[a:b], list(cfg["style"]["variants"]["Z4b"]["z4"]["soil"]["map"].values()),
                            r["soil_guard"], r["guard"], wat)
            gz = sa if gz is None else np.maximum(gz, sa)
        if gz is not None:
            gz = gz * (src.max(-1) > 0)  # Z4b black (outside its drawn area) never shows (the north / south streaks)
        cmap = None
        if gc is not None and (gc > 0.02).any():
            cf = r["clone_fill"]
            fill = gc > 0.02
            bad = (box_sum(fill, cf["grow_px"], "constant") > 0.5) | (box_sum(bmask[a:b], cf["bld_px"], "constant") > 0.5) | (ai.max(-1) == 0)
            if gz is not None:
                bad |= gz > 0.02
            feat = box_sum(oklab(src), cf["feat_r"], "edge") / (2 * cf["feat_r"] + 1) ** 2
            iy, ix, left = clone_map(fill, bad, feat, cf)
            cmap = (iy, ix, left)
            del feat, bad
        if gc is not None:
            guard_px += int((gc[y0 - a:y1 - a] > 0.5).sum())
        if gz is not None:
            guard_px += int((gz[y0 - a:y1 - a] > 0.5).sum())
        for k, v in r["variants"].items():
            out = to_rgb(variant(base, la, big, v)).astype(np.float32)
            out = out * (1 - wa) + ai * wa
            if v.get("src_water"):
                out = src_water(out, ai, wa, src, cls, cfg)
            if cmap is not None:
                iy, ix, left = cmap
                fy, fx = np.nonzero(gc > 0.02)
                fo = out[iy[fy, fx], ix[fy, fx]]
                lf = left[fy, fx]
                if lf.any():  # nothing alike within reach: mean of the clean (not black) px around, growing boxes
                    mean = mean_fill(out, (gc <= 0.02) & (out.max(-1) > 0), r["clone_fill"]["mean_radii"])
                    fo[lf] = mean[fy[lf], fx[lf]]
                    del mean
                g1 = gc[fy, fx][:, None]
                out[fy, fx] = out[fy, fx] * (1 - g1) + fo * g1
                del fo
            if gz is not None:
                out = out * (1 - gz[..., None]) + src.astype(np.float32) * gz[..., None]
            out = np.clip(out + 0.5, 0, 255).astype(np.uint8)
            if k in stamps:
                out = stamp(out, rows(stamps[k], a, b), r["stamp_green"], r["stamp_recolour"])
            outs[k][y0:y1] = out[y0 - a:y1 - a]
        del src, ai, base, la, big, wa, cls, out
    t = cfg["stitch"]["tiff"]
    for k in todo:
        tif = mos / f"{d}_{k}.tif"
        img = pyvips.Image.new_from_memory(outs[k].data if sh == h else outs[k], w, h, 3, "uchar")
        tmp = tif.with_suffix(".tmp.tif")
        img.copy(interpretation="srgb").tiffsave(str(tmp), compression=t["compression"], tile=True,
                                                  tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
        del img
        tmp.replace(tif)
        (mos / f"{d}_{k}.json").write_text(json.dumps(
            {"style": k, "source": [ai_name, r["source_style"]], "squares": meta["squares"],
             "origin_px": meta["origin_px"], "size_px": [w, h], "big_region_share": round(big_px / (w * h), 3),
             "guard_px": guard_px,
             **({"cover_px": meta["cover_px"]} if "cover_px" in meta else {})},
            indent=1), "utf-8")
        print(f"{tif.name}: {w}x{h}, guard {guard_px} px", flush=True)

    class Lazy:  # preview spots read from the tifs (no whole mosaic in RAM)
        def __init__(self, f: Path) -> None:
            self.f = f

        def __getitem__(self, sl: tuple[slice, slice]) -> np.ndarray:
            ys, xs = sl
            im = pyvips.Image.new_from_file(str(self.f))[0:3]
            x0, y0 = xs.start, ys.start
            cw, ch = min(xs.stop, im.width) - x0, min(ys.stop, im.height) - y0
            return np.ndarray(buffer=im.crop(x0, y0, cw, ch).write_to_memory(), dtype=np.uint8, shape=(ch, cw, 3))

    ims = [(r["source_style"], Lazy(src_tif)), (ai_name, Lazy(ai_tif)), *[(k, outs[k]) for k in r["variants"]]]
    preview(cfg, d, ims, r["preview_spots"], "aic_preview" + suffix)
    sw = [k for k, v in r["variants"].items() if v.get("src_water")]
    if sw:  # water check: source | the variant before it | src_water variants, river spots only
        keep = {r["source_style"], *r["src_water"]["preview_base"], *sw}
        preview(cfg, d, [im for im in ims if im[0] in keep], r["src_water"]["preview_spots"], "aic3_preview" + suffix)
    if sh < h:
        del ims, outs
        for f in tmpdir.glob("_05c_*.npy"):
            f.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
