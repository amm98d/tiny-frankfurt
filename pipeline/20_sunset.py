"""#19 sunset button (owner 2026-11-16, DECISIONS T40): the #26 living-sunset look baked into its own tile pyramid.

Reads the live mosaic out/mosaic/<d>_<style>.tif + the 15_light layers (out/tiles/<d>_light/: tower overlay, ss_cool,
ss_shadow_*, sun2 warm + river sheen) and composites them exactly as the viewer drew ?sunset=1 (web/light.js +
web/sunset.js: GL blends normal / multiply / screen, soft-light = half-strength normal, dusk = multiply fill) at ONE
moment of the sunset timeline (config time.toggles.sunset.at_min, minutes vs sunset; timeline = light.sunset).
Writes out/tiles/<d>_sunset/<d>_sunset.dzi + _files/ (same DZI grid + WebP settings as 06_tile). The viewer draws it
as a map look (web/sunset.js): a second tile per map tile, only while the button is on (no extra GPU memory when off,
memory per view like the map tiles, DECISIONS T38). Tower sprites + their sun2 light stay live layers.
Idempotent: skips when the pyramid is newer than all inputs + config values (--force redoes it).
Usage: python pipeline/20_sunset.py --district centre [--force]
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips

from common import base_args, load_config, path


def timeline_at(TL: list[dict[str, float]], m: float) -> dict[str, float]:
    """= web/sunset.js at(m): linear between the keys, clamped at both ends."""
    keys = ("warm", "sun", "shade", "dusk")
    if m <= TL[0]["t"]:
        return {k: TL[0][k] for k in keys}
    for a, b in zip(TL, TL[1:]):
        if m <= b["t"]:
            f = (m - a["t"]) / (b["t"] - a["t"])
            return {k: a[k] + (b[k] - a[k]) * f for k in keys}
    return {k: TL[-1][k] for k in keys}


def layer_alphas(S: dict[str, Any], st: dict[str, float]) -> dict[str, float]:
    """= web/sunset.js setAlphas: shadow states cross-faded by st['sun'], cool = shade, warm + water = warm."""
    n = len(S["shadows"]) - 1
    s = max(0.0, min(float(n), st["sun"]))
    i = min(n - 1, int(s))
    f = s - i
    a = {k: st["shade"] * ((1 - f) if j == i else f if j == i + 1 else 0.0) for j, k in enumerate(S["shadows"])}
    a[S["cool"]] = st["shade"]
    a[S["warm"]] = st["warm"]
    a[S["water"]] = st["warm"]
    return a


def strip_of(im: pyvips.Image, L: dict[str, Any], y0: int, y1: int, W: int) -> tuple[np.ndarray, np.ndarray] | None:
    """Layer px over map rows y0..y1 (all W columns): straight rgb (float 0..1) + alpha, nearest (as the viewer's
    mip-0 cells). None = the layer has nothing in these rows."""
    bx0, by0, bx1, by1 = L["box"]
    s = int(L.get("scale", 1))
    a, b = max(y0, by0), min(y1, by1)
    if a >= b:
        return None
    iy0, iy1 = (a - by0) // s, min(im.height, -(-(b - by0) // s))
    if iy1 <= iy0:
        return None
    px = np.asarray(im.crop(0, iy0, im.width, iy1 - iy0).numpy(), np.float32) / 255
    if s > 1:
        px = px.repeat(s, 0).repeat(s, 1)
    off = a - (by0 + iy0 * s)
    px = px[off:off + (b - a)]
    out = np.zeros((y1 - y0, W, 4), np.float32)
    x1 = min(W, bx0 + px.shape[1])
    out[a - y0:a - y0 + px.shape[0], bx0:x1] = px[:, :x1 - bx0]
    return out[..., :3], out[..., 3:4]


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    if not args.district:
        print("20_sunset needs --district")
        return 1
    cfg = load_config()
    d, T = args.district, cfg["tiles"]
    TS = cfg["time"]["toggles"]["sunset"]
    style = TS.get("style") or cfg["deploy"]["styles"][0]
    tif = path(cfg, "mosaic") / f"{d}_{style}.tif"
    lb = path(cfg, "tiles") / f"{d}_light"
    lj = lb / "light.json"
    if not tif.exists() or not lj.exists():
        print(f"missing {tif} or {lj} (05_stitch / 15_light first)")
        return 1
    data = json.loads(lj.read_text(encoding="utf-8"))
    S, lay = data["sunset"], data["layers"]
    st = timeline_at(S["timeline"], TS["at_min"])
    al = layer_alphas(S, st)
    tower = f"towers_{TS['towers']}"
    # draw order = the viewer's: tower overlay (light.js, z 11), then sunset base (z 11.5): cool, shadows, warm, water
    order = [(tower, 1.0)] + [(n, al[n]) for n in [S["cool"], *S["shadows"], S["warm"], S["water"]]]
    order = [(n, a) for n, a in order if n in lay and a >= 0.004]
    out = path(cfg, "tiles") / f"{d}_sunset"
    name = f"{d}_sunset"
    dzi = out / f"{name}.dzi"
    key = hashlib.sha1(json.dumps([style, TS, S["dusk"], order, T]).encode()).hexdigest()[:12]
    srcs = [tif, lj] + [lb / lay[n]["file"] for n, _ in order]
    stamp = out / "sunset.json"
    if (dzi.exists() and stamp.exists() and not args.force and json.loads(stamp.read_text())["key"] == key
            and dzi.stat().st_mtime > max(p.stat().st_mtime for p in srcs)):
        print(f"{dzi}: up to date (--force to redo)")
        return 0
    print(f"sunset at {TS['at_min']} min vs sunset: " + ", ".join(f"{k} {v:.2f}" for k, v in st.items()))
    print("  layers: " + ", ".join(f"{n} x{a:.2f} ({lay[n].get('blend', 'normal')})" for n, a in order))

    mos = pyvips.Image.new_from_file(str(tif), access="random")
    W, H, nb = mos.width, mos.height, mos.bands
    ims = {n: pyvips.Image.new_from_file(str(lb / lay[n]["file"]), access="random") for n, _ in order}
    dk = S["dusk"]
    dc = np.array([int(dk["hex"][i:i + 2], 16) / 255 for i in (1, 3, 5)], np.float32)
    da = dk["a"] * st["dusk"]
    res = np.zeros((H, W, nb), np.uint8)
    step = int(TS.get("strip_px", 512))
    for y0 in range(0, H, step):
        y1 = min(H, y0 + step)
        m = np.asarray(mos.crop(0, y0, W, y1 - y0).numpy(), np.float32) / 255
        if m.ndim == 2:
            m = m[..., None]
        dst = m[..., :3].copy() if nb >= 3 else np.repeat(m[..., :1], 3, -1)
        for n, la in order:
            L = lay[n]
            got = strip_of(ims[n], L, y0, y1, W)
            if got is None:
                continue
            c, a = got
            blend = L.get("blend", "normal")
            if blend == "soft-light":   # viewer: half-strength normal blend (web/light.js drawMap)
                blend, la = "normal", la * 0.5
            a = a * la
            if blend == "multiply":
                dst *= 1 - a + a * c
            elif blend == "screen":
                sp = c * a
                dst = sp + dst * (1 - sp)
            else:
                dst = c * a + dst * (1 - a)
        if da > 0:   # dusk grade: multiply fill over the whole map
            dst *= 1 - da + da * dc
        o = np.clip(np.round(dst * 255), 0, 255).astype(np.uint8)
        res[y0:y1, :, :3] = o if nb >= 3 else o[..., :1]
        if nb == 4:
            res[y0:y1, :, 3] = np.round(m[..., 3] * 255).astype(np.uint8)
        print(f"  rows {y0}-{y1} of {H}", end="\r", flush=True)
    print()
    if out.exists():
        shutil.rmtree(out)   # dzsave does not remove stale tiles
    out.mkdir(parents=True)
    img = pyvips.Image.new_from_memory(res.tobytes(), W, H, nb, "uchar")
    if nb == 4:
        img = img.copy(interpretation="srgb")
    img.dzsave(str(out / name), tile_size=T["tile_size"], overlap=T["overlap_px"], layout="dz",
               suffix=f".{T['format']}[Q={T['quality']}]")
    stamp.write_text(json.dumps({"key": key, "at_min": TS["at_min"], "state": st, "layers": order}, indent=1))
    n = sum(1 for _ in (out / f"{name}_files").rglob(f"*.{T['format']}"))
    mb = sum(p.stat().st_size for p in out.rglob("*") if p.is_file()) / 1e6
    print(f"{dzi}: {n} tiles, {mb:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
