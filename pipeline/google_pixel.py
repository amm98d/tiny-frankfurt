"""T58 style Z: pixel-art made DIRECTLY from the aligned Google render (out/google/<id>.png + _depth.exr, T55).

No LoD2 / OSM scene. Per square (03_render.py --restyle --style Z calls style_google):
  1. pixel blocks on the global grid (variant pixel), Google colour averaged per block
  2. de-haze (fixed veil colour + transmission) and Oklab grade (shader_style.google_grade: cast, cool damp,
     mauve -> brick, L contrast, chroma lift) -> vivid
  3. Kuwahara filter (edge-keeping flatten: blurry photo texture -> flat patches)
  4. fixed palette (config style.palettes, made once with --make-palette over a district, k-means in Oklab),
     drawn brighter like B (display_colours), then a majority (mode) filter against speckle
  5. outlines from Google depth: depth jumps (Laplacian) + creases of normals derived from the depth,
     darkened and snapped to the palette
Every step uses the same parameters everywhere and only small fixed windows -> overlaps match (seamless).
CLI: --make-palette --district <d>: prints a palette (hex list) to freeze in config, never used per image.
"""
from __future__ import annotations

import json
import math
import sys
from typing import Any

import numpy as np
import OpenEXR
from PIL import Image, ImageFilter

from common import ROOT, data_root, base_args, load_config, path, resolve_squares, view_axes
from shader_style import (block_pad, display_colours, google_grade, kmeans_colours, linear, oklab, oklab_to_rgb8,
                          palette_index, srgb, to_hex)


def load_google(cfg: dict[str, Any], square: str) -> tuple[np.ndarray, np.ndarray]:
    """(sRGB 0..1 (H, W, 3) over a neutral grey where alpha < 1, depth (H, W) m; no geometry = far)."""
    d = data_root() / cfg["google_colour"]["dir"]
    rgba = np.asarray(Image.open(d / f"{square}.png").convert("RGBA")).astype(np.float32) / 255
    a = rgba[..., 3:]
    rgb = rgba[..., :3] * a + 0.5 * (1 - a)
    with OpenEXR.File(str(d / f"{square}_depth.exr"), separate_channels=True) as f:
        z = next(v.pixels for p in f.parts for k, v in p.channels.items() if k.endswith("Depth.Z")).astype(np.float32)
    far = z > 1e9
    if far.any():
        z = np.where(far, z[~far].max(), z)
    return rgb, z


def blocks(a: np.ndarray, frame: dict[str, Any], f: int) -> np.ndarray:
    """Mean per f x f block, blocks on the global pixel grid (as shader_style.downsample)."""
    if f == 1:
        return a
    t, l, b, r = block_pad(frame, a.shape[:2], f)
    a = np.pad(a, [(t, b), (l, r)] + [(0, 0)] * (a.ndim - 2), mode="edge")
    h, w = a.shape[0] // f, a.shape[1] // f
    return a.reshape(h, f, w, f, *a.shape[2:]).mean((1, 3))


def box(a: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)^2 window (edge padded), any trailing channels; integral image."""
    k = 2 * r + 1
    p = np.pad(a, [(r + 1, r), (r + 1, r)] + [(0, 0)] * (a.ndim - 2), mode="edge").astype(np.float64)
    p[0], p[:, 0] = 0, 0
    s = p.cumsum(0).cumsum(1)
    return ((s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]) / (k * k)).astype(np.float32)


def kuwahara(lab: np.ndarray, r: int) -> np.ndarray:
    """Classic Kuwahara: each pixel takes the mean of the (r+1)^2 quadrant (of 4) with the lowest L variance."""
    if r <= 0:
        return lab
    h, w = lab.shape[:2]
    q = r + 1
    m = box_q(lab, q)  # mean of the q x q window whose top-left is each pixel (padded)
    m2 = box_q(lab[..., :1] ** 2, q)[..., 0]
    var = m2 - m[..., 0] ** 2
    best = np.full((h, w), np.inf, np.float32)
    out = np.empty_like(lab)
    for dy in (0, r):  # quadrant top-left = pixel - (dy, dx); windows of size q
        for dx in (0, r):
            v = var[r - dy : r - dy + h, r - dx : r - dx + w]
            mm = m[r - dy : r - dy + h, r - dx : r - dx + w]
            sel = v < best
            best = np.where(sel, v, best)
            out[sel] = mm[sel]
    return out


def box_q(a: np.ndarray, q: int) -> np.ndarray:
    """Mean of q x q windows, output index (y, x) = window with top-left (y - (q-1), x - (q-1)) of the input,
    i.e. image padded by q-1 on each side; shape (H + q - 1, W + q - 1, ...)."""
    pad = q - 1
    p = np.pad(a, [(pad, pad), (pad, pad)] + [(0, 0)] * (a.ndim - 2), mode="edge").astype(np.float64)
    s = np.zeros((p.shape[0] + 1, p.shape[1] + 1, *p.shape[2:]))
    s[1:, 1:] = p.cumsum(0).cumsum(1)
    out = (s[q:, q:] - s[:-q, q:] - s[q:, :-q] + s[:-q, :-q]) / (q * q)
    return out.astype(np.float32)


def normals(z: np.ndarray, m: float, cfg: dict[str, Any]) -> np.ndarray:
    """World normals (H, W, 3) from an ortho depth map (m per px), central differences."""
    right, up, back = (np.array(v, np.float32) for v in view_axes(cfg))
    zp = np.pad(z, 1, mode="edge")
    zx = (zp[1:-1, 2:] - zp[1:-1, :-2]) / 2
    zy = (zp[2:, 1:-1] - zp[:-2, 1:-1]) / 2
    dx = m * right - zx[..., None] * back  # one px right
    dy = -m * up - zy[..., None] * back  # one px down
    n = np.cross(dy, dx)
    return n / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-6)


def outline(z: np.ndarray, m: float, o: dict[str, Any], cfg: dict[str, Any]) -> np.ndarray:
    """Depth jumps (Laplacian > depth_m, near side) + normal creases (> normal_deg) of the box-smoothed depth."""
    zp = np.pad(z, 1, mode="edge")
    lap = zp[:-2, 1:-1] + zp[2:, 1:-1] + zp[1:-1, :-2] + zp[1:-1, 2:] - 4 * z
    edge = lap > o["depth_m"]
    if o.get("normal_deg"):
        n = normals(box(z, o["smooth_px"]), m, cfg)
        cos_t = math.cos(math.radians(o["normal_deg"]))
        npd = np.pad(n, ((0, 1), (0, 1), (0, 0)), mode="edge")
        crease = ((n * npd[1:, :-1]).sum(-1) < cos_t) | ((n * npd[:-1, 1:]).sum(-1) < cos_t)
        edge |= crease
    if o.get("min_run"):  # drop isolated edge pixels (lumpy mesh noise): keep pixels with >= min_run edge neighbours
        e = np.pad(edge, 1)
        nb = sum(e[1 + dy : 1 + dy + edge.shape[0], 1 + dx : 1 + dx + edge.shape[1]].astype(np.int8)
                 for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx)
        edge &= nb >= o["min_run"]
    return edge


def graded(cfg: dict[str, Any], square: str, frame: dict[str, Any], v: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """(Oklab after block mean, de-haze, grade, Kuwahara (h, w, 3); block depth (h, w))."""
    rgb, z = load_google(cfg, square)
    f = v["pixel"]
    lin = blocks(linear(rgb), frame, f)
    zb = blocks(z, frame, f)
    hz = v["dehaze"]
    if hz["t"] < 1:  # veil: c = J t + A (1 - t)  ->  J = (c - A (1 - t)) / t, in linear light
        a = linear(np.array(hz["veil_rgb"], np.float32) / 255)
        lin = np.clip((lin - a * (1 - hz["t"])) / hz["t"], 0, 1)
    lab = oklab(srgb(lin) * 255)
    h, w = lab.shape[:2]
    lab = google_grade(lab.reshape(-1, 3), v["grade"], "all").reshape(h, w, 3).astype(np.float32)
    return kuwahara(lab, v["kuwahara_r"]), zb


def z_index(frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Steps 1-4: (palette index per block (h, w) uint8, drawn palette (n, 3) uint8, block depth (h, w))."""
    st = cfg["style"]
    lab, zb = graded(cfg, frame["square"], frame, v)
    rgb = oklab_to_rgb8(lab)
    pal = st["palettes"][v["palette"]]
    show = np.reshape(display_colours(pal, v), (-1, 3)).astype(np.uint8)
    img = Image.fromarray(palette_index(rgb, pal, st), "P")
    for _ in range(v["mode_passes"]):
        img = img.filter(ImageFilter.ModeFilter(v["mode_filter"]))
    return np.asarray(img), show, zb


def style_google(frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> Image.Image:
    if v.get("z4"):  # T5B: Z's pixels + our outlines (+ region tidy), google_z4.py
        from google_z4 import style_z4
        return style_z4(frame, v, cfg)
    st = cfg["style"]
    f = v["pixel"]
    idx, show, zb = z_index(frame, v, cfg)
    out = show[idx]
    o = v["outline"]
    if o:
        e = outline(zb, frame["m_per_px"] * f, o, cfg)
        out[e] = (out[e] * o["darken"]).astype(np.uint8)
        out = show[palette_index(out, to_hex(show), st)]  # outline colours snap into the drawn palette
    if f > 1:  # back to full size, blocks on the global grid
        h, w = frame["px_window"][3], frame["px_window"][2]
        t, l, _, _ = block_pad(frame, (h, w), f)
        out = out.repeat(f, 0).repeat(f, 1)[t : t + h, l : l + w]
    return Image.fromarray(np.ascontiguousarray(out))


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--make-palette", action="store_true", help="k-means palette over the squares, printed")
    ap.add_argument("--style", default="Z")
    ap.add_argument("--n", type=int, default=40, help="palette size")
    args = ap.parse_args()
    cfg = load_config()
    if not args.make_palette:
        print("use 03_render.py --restyle --style Z for images; this CLI only has --make-palette")
        return 1
    v = cfg["style"]["variants"][args.style]
    rng = np.random.default_rng(cfg["seed"])
    px = []
    for s in resolve_squares(cfg, args):
        frame = json.loads((path(cfg, "render") / f"{s}.json").read_text("utf-8"))["frame"]
        lab, _ = graded(cfg, s, frame, v)
        rgb = oklab_to_rgb8(lab).reshape(-1, 3)
        px.append(rgb[rng.choice(len(rgb), 15000, replace=False)])
    cols = kmeans_colours(np.concatenate(px), args.n, cfg["style"]["palette_chroma_weight"], cfg["seed"])
    cols = sorted({tuple(int(x) for x in c) for c in cols}, key=sum)
    print(json.dumps(["#%02x%02x%02x" % c for c in cols]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
