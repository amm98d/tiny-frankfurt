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
"""
from __future__ import annotations

import json
import sys
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw

from common import base_args, load_config, path

Image.MAX_IMAGE_PIXELS = None

M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)


def box(m: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)^2 box (edge padded), any trailing channels."""
    if r <= 0:
        return m.astype(np.float32)
    p = np.pad(m.astype(np.float32), [(r + 1, r + 1), (r + 1, r + 1)] + [(0, 0)] * (m.ndim - 2), mode="edge")
    c = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return s[: m.shape[0], : m.shape[1]] / (k * k)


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


def preview(cfg: dict[str, Any], d: str, ims: list[tuple[str, np.ndarray]]) -> None:
    r = cfg["ai_recolour"]
    n, s = r["preview_px"], r["preview_scale"]
    spots = r["preview_spots"]
    side = n * s
    sheet = Image.new("RGB", (len(ims) * (side + 6), len(spots) * (side + 22)), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, (name, (x, y)) in enumerate(spots.items()):
        for j, (lbl, im) in enumerate(ims):
            px, py = j * (side + 6), i * (side + 22)
            dr.text((px + 4, py + 5), f"{name}: {lbl}", fill=(240, 240, 240))
            sheet.paste(Image.fromarray(im[y:y + n, x:x + n]).resize((side, side), Image.NEAREST), (px, py + 20))
    out = path(cfg, "qa") / f"aic_preview_{d}.png"
    sheet.save(out)
    print(out)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    if not args.district:
        print("needs --district (works on a stitched mosaic)")
        return 1
    cfg = load_config()
    r = cfg["ai_recolour"]
    mos = path(cfg, "mosaic")
    d = args.district
    src_tif, ai_tif = mos / f"{d}_{r['source_style']}.tif", mos / f"{d}_AI.tif"
    for p in (src_tif, ai_tif):
        if not p.exists():
            print(f"missing {p}: run 05_stitch.py / 05b_ai_redraw.py first")
            return 1
    newest = max(src_tif.stat().st_mtime, ai_tif.stat().st_mtime)
    todo = [k for k in r["variants"] if args.force or not (mos / f"{d}_{k}.tif").exists()
            or (mos / f"{d}_{k}.tif").stat().st_mtime < newest]
    if not todo:
        print("skip (up to date)")
        return 0
    src = np.asarray(Image.open(src_tif).convert("RGB"))
    ai = np.asarray(Image.open(ai_tif).convert("RGB"))
    h, w = ai.shape[:2]
    base, la, big = recolour(src, ai, cfg)
    wa = water_alpha(ai, cfg["ai_map"]["water_rgb"], r["water"])[..., None]
    meta = json.loads((mos / f"{d}_AI.json").read_text("utf-8"))
    ims = [(r["source_style"], src), ("AI", ai)]
    t = cfg["stitch"]["tiff"]
    for k, v in r["variants"].items():
        out = to_rgb(variant(base, la, big, v)).astype(np.float32)
        out = np.clip(out * (1 - wa) + ai * wa + 0.5, 0, 255).astype(np.uint8)
        ims.append((k, out))
        if k not in todo:
            continue
        tif = mos / f"{d}_{k}.tif"
        img = pyvips.Image.new_from_memory(np.ascontiguousarray(out).tobytes(), w, h, 3, "uchar")
        tmp = tif.with_suffix(".tmp.tif")
        img.copy(interpretation="srgb").tiffsave(str(tmp), compression=t["compression"], tile=True,
                                                  tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
        tmp.replace(tif)
        (mos / f"{d}_{k}.json").write_text(json.dumps(
            {"style": k, "source": ["AI", r["source_style"]], "squares": meta["squares"],
             "origin_px": meta["origin_px"], "size_px": [w, h], "big_region_share": round(float(big.mean()), 3)},
            indent=1), "utf-8")
        print(f"{tif.name}: {w}x{h}")
    preview(cfg, d, ims)
    return 0


if __name__ == "__main__":
    sys.exit(main())
