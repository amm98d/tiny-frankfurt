"""Pixel-art look from Blender render passes (T30). Pure numpy + PIL, no Blender.

Input: the multi-part EXR from blender/render_square.py (albedo, diffuse light, normal, depth,
surface class AOV). Output: styled sRGB image. Every step is per pixel or a small fixed window,
and pixel blocks are aligned to the GLOBAL image grid, so overlapping squares get identical pixels
(seams stay invisible). Variant settings live in config style.variants.
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import OpenEXR
from PIL import Image, ImageFilter

GROUND, ROOF, WALL = 1, 2, 3  # must match MAT_INDEX in blender/render_square.py
LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
Passes = dict[str, np.ndarray]


def load_passes(exr: Path) -> Passes:
    """albedo (H,W,3) linear, light (H,W) linear lum, normal (H,W,3) world, depth (H,W) m, mat (H,W) int."""
    ch: dict[str, np.ndarray] = {}
    with OpenEXR.File(str(exr), separate_channels=True) as f:
        for part in f.parts:  # Blender 5 writes one part per pass
            for k, v in part.channels.items():
                ch[k.split(".", 1)[1]] = v.pixels.astype(np.float32)

    def rgb(name: str, keys: str = "RGB") -> np.ndarray:
        return np.stack([ch[f"{name}.{c}"] for c in keys], -1)

    return {
        "albedo": rgb("Diffuse Color"),
        "light": rgb("Diffuse Direct") @ LUMA,
        "normal": rgb("Normal", "XYZ"),
        "depth": ch["Depth.Z"],
        "mat": np.rint(ch["mat.X"]).astype(np.int8),
    }


def srgb(c: np.ndarray) -> np.ndarray:
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def hex_rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


# --- pixelate (global grid) -----------------------------------------------------------------


def block_pad(frame: dict[str, Any], shape: tuple[int, int], f: int) -> tuple[int, int, int, int]:
    """Padding (top, left, bottom, right) so blocks of f px sit on the global grid (multiples of f)."""
    x0, y0, _, _ = frame["px_window"]
    h, w = shape
    top, left = y0 % f, x0 % f
    return top, left, (-(top + h)) % f, (-(left + w)) % f


def downsample(p: Passes, frame: dict[str, Any], f: int) -> Passes:
    if f == 1:
        return p
    t, l, b, r = block_pad(frame, p["depth"].shape, f)

    def blocks(a: np.ndarray) -> np.ndarray:
        pad = [(t, b), (l, r)] + [(0, 0)] * (a.ndim - 2)
        a = np.pad(a, pad, mode="edge")
        h, w = a.shape[0] // f, a.shape[1] // f
        return a.reshape(h, f, w, f, *a.shape[2:]).swapaxes(1, 2).reshape(h, w, f * f, *a.shape[2:])

    out = {k: blocks(p[k]).mean(2) for k in ("albedo", "light", "depth", "normal")}
    out["normal"] /= np.maximum(np.linalg.norm(out["normal"], axis=-1, keepdims=True), 1e-6)
    m = blocks(p["mat"])
    counts = np.stack([(m == c).sum(2) for c in (GROUND, ROOF, WALL)], -1)
    out["mat"] = (counts.argmax(-1) + 1).astype(np.int8)  # majority class per block
    return out


def upsample(img: np.ndarray, frame: dict[str, Any], shape: tuple[int, int], f: int) -> np.ndarray:
    if f == 1:
        return img
    t, l, _, _ = block_pad(frame, shape, f)
    big = img.repeat(f, 0).repeat(f, 1)
    return big[t : t + shape[0], l : l + shape[1]]


# --- shading --------------------------------------------------------------------------------


def light_levels(render: dict[str, Any]) -> tuple[float, float]:
    """(ambient, sun on flat ground) in the diffuse-light pass, from render config.

    EEVEE: world light = strength * luminance(world colour); sun on a surface = strength * cos / pi.
    Checked on x21_y16: shadowed ground 0.507, lit ground 1.407 (= 0.507 + 0.900).
    """
    amb = render["world_strength"] * float(np.array(render["world_rgb"], np.float32) @ LUMA)
    sun = render["sun_strength"] * math.sin(math.radians(render["sun_elevation_deg"])) / math.pi
    return amb, sun


def adjust(albedo_lin: np.ndarray, v: dict[str, Any]) -> np.ndarray:
    """White balance / saturation / contrast / brightness on the photo albedo, in sRGB; returns linear."""
    c = srgb(albedo_lin) * np.array(v["photo_gain"], np.float32)  # white balance: DOP20 is hazy blue
    grey = (c @ LUMA)[..., None]
    c = grey + (c - grey) * v["saturation"]
    c = (c - 0.5) * v["contrast"] + 0.5
    return linear(np.clip(c * v["brightness"], 0, 1))


def snap_roofs(albedo_lin: np.ndarray, mat: np.ndarray, roof_hex: list[str]) -> np.ndarray:
    """Replace each roof colour by the nearest of a few stylized roof colours (sRGB distance)."""
    if not roof_hex:
        return albedo_lin
    pal = np.array([hex_rgb(h) for h in roof_hex], np.float32) / 255
    roof = mat == ROOF
    c = srgb(albedo_lin[roof])
    idx = ((c[:, None, :] - pal[None]) ** 2).sum(-1).argmin(1)
    out = albedo_lin.copy()
    out[roof] = linear(pal[idx])
    return out


def shade(p: Passes, v: dict[str, Any], render: dict[str, Any]) -> np.ndarray:
    """Toon-shaded colour, linear RGB."""
    amb, sun = light_levels(render)
    s = np.clip((p["light"] - amb) / sun, 0, v["light_max"])  # 0 = shadow, 1 = sunlit flat ground
    if v["bands"]:
        s = np.round(s * v["bands"]) / v["bands"]
    lit = v["ambient"] + (1 - v["ambient"]) * s
    shadow = np.clip(1 - s, 0, 1)[..., None]
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * shadow  # cool shadows
    wall = (p["mat"] == WALL)[..., None]  # walls keep their config colour, only photo colours are boosted
    alb = snap_roofs(np.where(wall, p["albedo"], adjust(p["albedo"], v)), p["mat"], v["roof_palette"])
    return alb * lit[..., None] * tint


# --- outlines -------------------------------------------------------------------------------


def outline_mask(p: Passes, o: dict[str, Any]) -> np.ndarray:
    """1-px geometry edges: depth jumps, normal creases, surface-class changes. Drawn on the near / building side."""
    z, n, m = p["depth"], p["normal"], p["mat"]
    zp = np.pad(z, 1, mode="edge")
    # Laplacian: ~0 on any plane (ortho), large where a nearer object meets a farther one.
    lap = zp[:-2, 1:-1] + zp[2:, 1:-1] + zp[1:-1, :-2] + zp[1:-1, 2:] - 4 * z
    edge = lap > o["depth_m"]
    np_ = np.pad(n, ((1, 1), (1, 1), (0, 0)), mode="edge")
    mp = np.pad(m, 1, mode="edge")
    cos_t = math.cos(math.radians(o["normal_deg"]))
    for dy, dx in ((0, 1), (1, 0)):  # right + down neighbour: crease line on this pixel
        nb = np_[1 + dy : 1 + dy + n.shape[0], 1 + dx : 1 + dx + n.shape[1]]
        edge |= ((n * nb).sum(-1) < cos_t) & (m != GROUND)
    if o["material"]:
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = mp[1 + dy : 1 + dy + m.shape[0], 1 + dx : 1 + dx + m.shape[1]]
            edge |= m > nb  # building side of ground/building, wall side of roof/wall
    return edge


# --- palette --------------------------------------------------------------------------------


def oklab(rgb8: np.ndarray) -> np.ndarray:
    lin = linear(rgb8.astype(np.float32) / 255)
    lms = lin @ np.array([[0.4122, 0.2119, 0.0883], [0.5363, 0.6807, 0.2817], [0.0514, 0.1074, 0.6300]], np.float32)
    lms = np.cbrt(lms)
    return lms @ np.array([[0.2105, 1.9780, 0.0259], [0.7936, -2.4286, 0.7828], [-0.0041, 0.4506, -0.8087]], np.float32)


def oklab_to_rgb8(lab: np.ndarray) -> np.ndarray:
    lms = lab @ np.array([[1.0, 1.0, 1.0], [0.3963, -0.1056, -0.0895], [0.2158, -0.0639, -1.2915]], np.float32)
    lin = (lms**3) @ np.array([[4.0767, -1.2685, -0.0042], [-3.3077, 2.6098, -0.7034], [0.2310, -0.3413, 1.7076]], np.float32)
    return (srgb(lin) * 255 + 0.5).astype(np.uint8)


def display_colours(hexes: list[str], v: dict[str, Any]) -> list[int]:
    """Palette colours as drawn: matched against the photo-like originals, drawn with boosted chroma/lightness.

    This is what makes a dull photo palette look bright and clean, and it is still one fixed palette.
    """
    lab = oklab(np.array([hex_rgb(h) for h in hexes]))
    lab[:, 0] = np.clip(lab[:, 0] * v["palette_light"], 0, 1)
    c = np.linalg.norm(lab[:, 1:], axis=1, keepdims=True)
    t = np.clip((c - v["palette_neutral_c"]) / v["palette_neutral_c"], 0, 1)  # 0 = near-grey, 1 = coloured
    lab[:, 1:] *= t * v["palette_chroma"] + (1 - t) * v["palette_neutral_k"]  # clean greys, vivid colours
    return oklab_to_rgb8(lab).reshape(-1).tolist()


@lru_cache(maxsize=8)
def palette_lut(hexes: tuple[str, ...], chroma_w: float, bits: int) -> np.ndarray:
    """Nearest palette index for every RGB cell of a (2^bits)^3 grid, distance in Oklab with chroma weighted.

    Fixed per palette, so the mapping is the same in every square. Chroma weight keeps dull photo
    greens/blues from all falling onto the greys.
    """
    n = 1 << bits
    g = (np.arange(n) * 255 / (n - 1)).round()
    grid = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)
    w = np.array([1, chroma_w, chroma_w], np.float32)
    x, pal = oklab(grid) * w, oklab(np.array([hex_rgb(h) for h in hexes])) * w
    return ((x[:, None] - pal[None]) ** 2).sum(-1).argmin(1).astype(np.uint8)


def to_palette(rgb: np.ndarray, hexes: list[str], st: dict[str, Any], show: list[int]) -> Image.Image:
    """Nearest palette colour per pixel, no dithering ('P' image, so ModeFilter works on indices)."""
    bits = st["lut_bits"]
    lut = palette_lut(tuple(hexes), st["palette_chroma_weight"], bits)
    i = (rgb.astype(np.uint32) * ((1 << bits) - 1) + 127) // 255
    img = Image.fromarray(lut[(i[..., 0] << (2 * bits)) | (i[..., 1] << bits) | i[..., 2]], "P")
    img.putpalette(show)
    return img


def kmeans_colours(px: np.ndarray, n: int, chroma_w: float, seed: int, iters: int = 25) -> np.ndarray:
    """k-means in Oklab with chroma weighted up, so small saturated groups (trees, red roofs) keep a colour."""
    x = oklab(px) * np.array([1, chroma_w, chroma_w], np.float32)
    rng = np.random.default_rng(seed)
    c = x[[rng.integers(len(x))]]
    for _ in range(n - 1):  # k-means++ init
        d = ((x[:, None] - c[None]) ** 2).sum(-1).min(1)
        c = np.vstack([c, x[rng.choice(len(x), p=d / d.sum())]])
    for _ in range(iters):
        lab = ((x[:, None] - c[None]) ** 2).sum(-1).argmin(1)
        c = np.array([x[lab == k].mean(0) if (lab == k).any() else c[k] for k in range(n)])
    lab = ((x[:, None] - c[None]) ** 2).sum(-1).argmin(1)
    # palette colour = median real pixel of each cluster (stays a colour that actually occurs)
    return np.array([np.median(px[lab == k], 0) for k in range(n) if (lab == k).any()]).round().astype(np.uint8)


def make_palette(img: Image.Image, mat: np.ndarray, sizes: dict[str, int], chroma_w: float, seed: int) -> list[str]:
    """Fixed palette = per surface class colours (so small classes like trees keep their own colours).

    Run once on a test square, then freeze the result in config (never per image).
    """
    rgb = np.asarray(img.convert("RGB"))
    rng = np.random.default_rng(seed)
    cols: set[tuple[int, ...]] = set()
    for name, cls in (("ground", GROUND), ("roof", ROOF), ("wall", WALL)):
        px = rgb[mat == cls]
        px = px[rng.choice(len(px), min(len(px), 20000), replace=False)]
        cols |= {tuple(int(v) for v in c) for c in kmeans_colours(px, sizes[name], chroma_w, seed)}
    return ["#%02x%02x%02x" % c for c in sorted(cols, key=lambda c: sum(c))]


# --- main -----------------------------------------------------------------------------------


def stylize(p: Passes, frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> Image.Image:
    st = cfg["style"]
    shape = p["depth"].shape
    f = v["pixel"]
    pal = st["palettes"][v["palette"]] if v["palette"] else []
    q = downsample(p, frame, f)
    rgb = (srgb(shade(q, v, cfg["render"])) * 255 + 0.5).astype(np.uint8)
    if pal:
        show = display_colours(pal, v)
        img = to_palette(rgb, pal, st, show)
        if v["mode_filter"]:
            img = img.filter(ImageFilter.ModeFilter(v["mode_filter"]))  # majority of 3x3: removes photo speckle
        rgb = np.asarray(img.convert("RGB"))
    o = v["outline"]
    if o:
        rgb = rgb.copy()
        e = outline_mask(q, o)
        rgb[e] = (rgb[e] * o["darken"]).astype(np.uint8)
        if pal:
            # outline colour snaps into the (displayed) palette
            rgb = np.asarray(to_palette(rgb, [f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}" for c in np.reshape(show, (-1, 3))], st, show).convert("RGB"))
    return Image.fromarray(upsample(rgb, frame, shape, f))


def style_exr(exr: Path, frame: dict[str, Any], v: dict[str, Any], cfg: dict[str, Any]) -> Image.Image:
    return stylize(load_passes(exr), frame, v, cfg)
