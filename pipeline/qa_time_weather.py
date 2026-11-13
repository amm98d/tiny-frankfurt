"""#19 plan mockups: night / sun cycle / rain / snow as cheap numpy relights of the live mosaic.

Not the real feature: a look test for the owner. Reads the stitched style mosaic, the render AOV cache of 15_light
(out/mosaic/<d>_light_aov.npz: building id, material, normal, sun share, height, facade u), the ground class mosaic
(<d>_roadcls.png) and the tower light points (tiles/<d>_light/light.json). Writes one sheet per phase:
out/qa/time_weather/<phase>.png = 4 variants at the default (home) zoom + the same 4 zoomed in (spot crop, nearest).
Particles (rain, snow) and mast lights are screen-space, drawn after the shrink (as the viewer would).
--root = checkout whose out/ holds the data (default: this one). Numbers: config qa.time_weather.
"""
from __future__ import annotations

import argparse
import json
import math
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw, ImageFont

from common import ROOT, load_config, m_per_px, view_axes
from shader_style import ROOF, ROOFOBJ, WALL

Image.MAX_IMAGE_PIXELS = None
F = np.float32


# --- data ------------------------------------------------------------------------------------------------------------
def npz_memmap(f: Path) -> dict[str, np.ndarray]:
    """Uncompressed .npz members as read-only memmaps (the centre cache is 1.8 GB)."""
    out = {}
    with zipfile.ZipFile(f) as z, f.open("rb") as fh:
        for i in z.infolist():
            fh.seek(i.header_offset + 26)
            nl, el = (int(x) for x in np.frombuffer(fh.read(4), "<u2"))
            fh.seek(i.header_offset + 30 + nl + el)
            np.lib.format.read_magic(fh)
            shape, fo, dt = np.lib.format.read_array_header_1_0(fh)
            if shape:
                out[i.filename[:-4]] = np.memmap(f, dt, "r", fh.tell(), shape, "F" if fo else "C")
    return out


def hexrgb(h: str) -> np.ndarray:
    return np.array([int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)], F)


def hash2(a: np.ndarray, b: np.ndarray, c: np.ndarray | int = 0) -> np.ndarray:
    """Deterministic 0..1 per integer triple."""
    h = (a.astype(np.uint64) * 73856093) ^ (np.asarray(b).astype(np.uint64) * 19349663) ^ (np.asarray(c).astype(np.uint64) * 83492791)
    h = (h ^ (h >> 13)) * 1274126177
    return ((h ^ (h >> 16)) & 0xFFFFFF).astype(F) / 0xFFFFFF


def box(a: np.ndarray, r: int) -> np.ndarray:
    """Box mean, radius r (edge-clamped), 2D."""
    if r <= 0:
        return a.astype(F)
    p = np.pad(a.astype(np.float64), r, mode="edge")
    c = p.cumsum(0)
    c = np.vstack([np.zeros((1, c.shape[1])), c])
    v = c[2 * r + 1:] - c[:-2 * r - 1]
    c = v.cumsum(1)
    c = np.hstack([np.zeros((c.shape[0], 1)), c])
    return ((c[:, 2 * r + 1:] - c[:, :-2 * r - 1]) / (2 * r + 1) ** 2).astype(F)


def oklab_ab(c: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    l = np.cbrt(lin @ np.array([[0.4122, 0.2119, 0.0883], [0.5363, 0.6807, 0.2817], [0.0514, 0.1074, 0.6300]], F))
    a = 1.978 * l[..., 0] - 2.4286 * l[..., 1] + 0.4506 * l[..., 2]
    b = 0.0259 * l[..., 0] + 0.7828 * l[..., 1] - 0.8087 * l[..., 2]
    return a, b


def features(q: dict[str, Any], col: np.ndarray, A: dict[str, np.ndarray], cls: np.ndarray, y0: int, y1: int,
             x0: int, x1: int) -> dict[str, np.ndarray]:
    """Full-res weight maps for the box (margin added for the window / lamp filters, cut off again)."""
    H, W = cls.shape
    m = max(q["window"]["r"], 1) + 1
    Y0, Y1, X0, X1 = max(0, y0 - m), min(H, y1 + m), max(0, x0 - m), min(W, x1 + m)
    sl = (slice(Y0, Y1), slice(X0, X1))
    c = col[sl].astype(F) / 255
    g, mat = np.asarray(A["g"][sl]), np.asarray(A["mat"][sl])
    bld = g >= 0
    wall, roof = bld & (mat == WALL), bld & ((mat == ROOF) | (mat == ROOFOBJ))
    n = np.asarray(A["n"][sl]).astype(F)
    n[~bld] = (0, 0, 1)
    s = np.clip(np.asarray(A["s"][sl]).astype(F), 0, 1)
    z, u = np.asarray(A["z"][sl]), np.asarray(A["u"][sl])
    k = np.asarray(cls[sl])
    L = c @ np.array([0.2126, 0.7152, 0.0722], F)
    w = q["window"]
    mean = box(L * wall, w["r"]) / np.maximum(box(wall.astype(F), w["r"]), 1e-3)
    win = wall & (L < mean - w["dark"])
    cell = hash2(g.clip(0), np.floor(z / w["storey_m"]).astype(np.int64) + 1000, np.floor(u / w["bay_m"]).astype(np.int64) + 100000)
    gr = q["ground"]
    isin = lambda ids: np.isin(k, ids)
    road, walk = isin(gr["road"]), isin(gr["walk"])
    yy, xx = np.mgrid[Y0:Y1, X0:X1]
    edge = walk & (box(road.astype(F), 1) > 0)   # footpath px next to the road = lamp line
    lamp = edge & (hash2(xx, yy, 7) < q["lamp"]["share"])
    a, b = oklab_ab(c)
    tg = q["tree_green"]
    tree = ~bld & (k == 255) & (a < tg["a_max"]) & (np.hypot(a, b) > tg["c_min"])
    flat = np.clip((n[..., 2] - 0.45) / 0.35, 0, 1)
    out = {"c": c, "n": n, "s": np.where(bld, s, 1).astype(F), "bld": bld.astype(F), "wall": wall.astype(F),
           "roof": roof.astype(F), "roofsnow": (roof * flat).astype(F), "win": win.astype(F), "cell": cell,
           "road": road.astype(F), "walk": walk.astype(F), "green": isin(gr["green"]).astype(F),
           "water": isin(gr["water"]).astype(F), "tree": tree.astype(F), "lamp": lamp.astype(F),
           "noise": hash2(xx // 3, yy // 2, 11), "L": L}
    cy, cx = slice(y0 - Y0, y1 - Y0), slice(x0 - X0, x1 - X0)
    return {kk: v[cy, cx] for kk, v in out.items()}


def reduce(d: dict[str, np.ndarray], f: int) -> dict[str, np.ndarray]:
    def r(v: np.ndarray) -> np.ndarray:
        h, w = v.shape[0] // f * f, v.shape[1] // f * f
        v = v[:h, :w]
        return v.reshape(h // f, f, w // f, f, *v.shape[2:]).mean(axis=(1, 3)).astype(F)
    return {k: r(v) for k, v in d.items()}


# --- looks -----------------------------------------------------------------------------------------------------------
def sundir(az: float, el: float) -> np.ndarray:
    a, e = math.radians(az), math.radians(el)
    return np.array([math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), math.sin(e)], F)


def lam(P: dict[str, np.ndarray], d: np.ndarray) -> np.ndarray:
    nn = P["n"] / np.maximum(np.linalg.norm(P["n"], axis=-1, keepdims=True), 1e-3)
    return np.clip(nn @ d, 0, 1)


def glow(m: np.ndarray, r: int) -> np.ndarray:
    return box(box(m, r), r) * (2 * r + 1) ** 0.5   # soft spot, bright enough to read


def lit_windows(P: dict[str, np.ndarray], share: float) -> np.ndarray:
    return P["win"] * (P["cell"] < share) if share > 0 else np.zeros_like(P["L"])


def night(P: dict[str, np.ndarray], v: dict[str, Any], q: dict[str, Any], f: int) -> np.ndarray:
    c, bld = P["c"], P["bld"][..., None]
    c0 = c / (1 + v["unbake"] * (P["s"][..., None] - 0.5) * bld)   # flatten the baked afternoon sun on buildings
    ml = lam(P, sundir(v["moon_az"], v["moon_el"]))[..., None]
    gray = (c0 @ np.array([0.2126, 0.7152, 0.0722], F))[..., None]
    c0 = c0 * (1 - q["night_desat"]) + gray * q["night_desat"]
    out = c0 * hexrgb(v["tint"]) * (v["amb"] + v["moon"] * ml)
    far = v.get("far_gain", 1) if f > 1 else 1   # far zoom: lights scaled up so they read (as life sprites, T22)
    out = out * (1 - 0.5 * P["water"][..., None]) + P["water"][..., None] * np.array([0.02, 0.04, 0.09], F)
    warm, cool = hexrgb("#ffcf70"), hexrgb("#cfe2ff")
    if v.get("win"):
        w = lit_windows(P, v["win"])
        wc = np.where((P["cell"] < v["win"] * 0.25)[..., None], cool, warm)
        out = out * (1 - w[..., None]) + wc * w[..., None]
        out += warm * (v.get("win_glow", 0) * 0.35 * far * glow(w, max(1, 3 // f) + (far > 1)))[..., None]
    if v.get("lamp"):
        r = max(1, q["lamp"]["r"] // f)
        out += hexrgb(q["lamp"]["hex"]) * (v["lamp"] * 0.9 * far * np.clip(glow(P["lamp"], r + (far > 1)), 0, 1.4))[..., None] * (1 - 0.7 * bld)
    return np.clip(out, 0, 1)


def sun(P: dict[str, np.ndarray], v: dict[str, Any], q: dict[str, Any], f: int) -> np.ndarray:
    c, bld = P["c"], P["bld"][..., None]
    ln = lam(P, sundir(v["az"], max(v["el"], 0)))[..., None] * (v["el"] > 0)
    lo = lam(P, sundir(240, 40))[..., None]
    ratio = np.clip((0.45 + ln) / (0.45 + lo), 0.55, 1.6)
    out = c * (1 + (ratio - 1) * bld) * v["bright"]
    out = out * (1 - v["warm_a"] * ln * bld) + out * hexrgb(v["warm"]) * 1.25 * v["warm_a"] * ln * bld
    out = out * (1 - v["cool_a"] * (1 - ln) * bld + hexrgb(v["cool"]) * v["cool_a"] * (1 - ln) * bld)
    out = out * (1 - v["grade_a"]) + out * hexrgb(v["grade"]) * v["grade_a"]
    far = v.get("far_gain", 1) if f > 1 else 1
    if v.get("win"):
        w = lit_windows(P, v["win"])
        out = out * (1 - w[..., None]) + hexrgb("#ffcf70") * w[..., None]
        out += hexrgb("#ffcf70") * (0.2 * far * glow(w, max(1, 3 // f) + (far > 1)))[..., None]
    if v.get("lamp"):
        r = max(1, q["lamp"]["r"] // f)
        out += hexrgb(q["lamp"]["hex"]) * (v["lamp"] * 0.8 * far * np.clip(glow(P["lamp"], r + (far > 1)), 0, 1.4))[..., None] * (1 - 0.7 * bld)
    return np.clip(out, 0, 1)


def rain(P: dict[str, np.ndarray], v: dict[str, Any], q: dict[str, Any], f: int) -> np.ndarray:
    base = night(P, q["phases"]["night"][v["night"]], q, f) if v.get("night") else P["c"]
    gray = (base @ np.array([0.2126, 0.7152, 0.0722], F))[..., None]
    out = (base * (1 - v["desat"]) + gray * v["desat"]) * v["dark"]
    if not v.get("night"):
        out = out * hexrgb("#c9d1df") / 0.83
    wet = np.clip(P["road"] + P["walk"], 0, 1)[..., None]
    out = out * (1 - (1 - v["wet"]) * wet)
    sky = hexrgb("#b9c6d8") if not v.get("night") else hexrgb("#ffb35a")
    sheen = (0.5 + 0.5 * P["noise"])[..., None] * wet
    pud = (P["walk"] * (hash2(*np.indices(P["L"].shape)[::-1] // max(1, 24 // f), 3) < 0.25 * v["puddle"]))[..., None]
    out += sky * (v["sheen"] * sheen + 0.35 * pud * (1 if not v.get("night") else 0.2))
    if v.get("reflect"):   # lamp light mirrored + stretched down on wet ground
        r = max(1, q["lamp"]["r"] // f)
        gl = np.clip(glow(P["lamp"], r), 0, 1.4)
        st = np.zeros_like(gl)
        for dy in range(1, max(2, 14 // f)):
            st[dy:] = np.maximum(st[dy:], gl[:-dy] * (1 - dy / max(2, 14 // f)))
        out += hexrgb(q["lamp"]["hex"]) * (v["reflect"] * 0.6 * st)[..., None] * wet
    out = out * (1 - 0.3 * P["water"][..., None])
    return np.clip(out, 0, 1)


def snow(P: dict[str, np.ndarray], v: dict[str, Any], q: dict[str, Any], f: int) -> np.ndarray:
    c = P["c"]
    if v.get("leafless"):   # winter trees: bare grey-brown crowns
        t = (v["leafless"] * P["tree"])[..., None]
        c = c * (1 - t) + (c @ np.array([0.2126, 0.7152, 0.0722], F))[..., None] * hexrgb("#a89a88") * 1.3 * t
    lit = lam(P, sundir(240, 40))[..., None]
    sn = hexrgb("#f4f7ff") * (0.72 + 0.28 * lit)   # snow keeps the baked sun side / shade side
    gsh = np.clip(P["L"] / 0.75, 0.55, 1)[..., None]   # ground: baked shadows stay
    cover = (v["roof"] * P["roofsnow"] + gsh[..., 0] * 0 + v["green"] * P["green"] + v["walk"] * P["walk"]
             + v["tree"] * P["tree"] * (P["noise"] < 0.6))
    road = v["road"] * P["road"]
    snc = np.where(P["bld"][..., None] > 0.5, sn, hexrgb("#f1f4fb") * gsh)
    out = c * (1 - cover[..., None]) + snc * cover[..., None]
    out = out * (1 - road[..., None]) + (out * 0.6 + hexrgb("#c3c6cc") * 0.4) * road[..., None]
    out = out * (1 - v["cool"]) + out * hexrgb("#c8d6ff") * v["cool"] / 0.85
    if v.get("desat"):
        gray = (out @ np.array([0.2126, 0.7152, 0.0722], F))[..., None]
        out = (out * (1 - v["desat"]) + gray * v["desat"]) * v["dark"]
    if v.get("night"):
        P2 = dict(P, c=np.clip(out, 0, 1))
        out = night(P2, q["phases"]["night"][v["night"]], q, f)
    return np.clip(out, 0, 1)


LOOKS = {"night": night, "sun": sun, "rain": rain, "snow": snow}


# --- screen-space extras -----------------------------------------------------------------------------------------------
def particles(im: Image.Image, q: dict[str, Any], phase: str, v: dict[str, Any], seed: int) -> None:
    n = v.get("drops") if phase == "rain" else v.get("flakes") if phase == "snow" else 0
    if not n:
        return
    d = ImageDraw.Draw(im, "RGBA")
    rng = np.random.default_rng(seed)
    k = n * im.width * im.height / 1e6
    if phase == "rain":
        p = q["rain_px"]
        col = tuple(int(x * 255) for x in hexrgb(p["hex"])) + (int(p["a"] * 255),)
        for x, y in rng.random((int(k), 2)) * (im.width, im.height):
            d.line([(x, y), (x - p["len"] * p["slope"], y + p["len"])], fill=col, width=1)
    else:
        p = q["snow_px"]
        col = tuple(int(x * 255) for x in hexrgb(p["hex"])) + (int(p["a"] * 255),)
        for (x, y), s in zip(rng.random((int(k), 2)) * (im.width, im.height), rng.random(int(k))):
            r = 1 if s < 0.7 else 2
            d.rectangle([int(x), int(y), int(x) + r - 1, int(y) + r - 1], fill=col)


def mast_lights(im: Image.Image, pts: list[list[float]], scale: float, ox: float, oy: float, on: bool) -> None:
    if not on:
        return
    d = ImageDraw.Draw(im)
    for mx, my in pts:
        x, y = round((mx - ox) * scale), round((my - oy) * scale)
        if 0 <= x < im.width and 0 <= y < im.height:
            d.rectangle([x - 1, y - 3, x + 1, y - 1], fill=(255, 59, 47))


def label(im: Image.Image, text: str) -> Image.Image:
    out = Image.new("RGB", (im.width, im.height + 26), (24, 24, 28))
    out.paste(im, (0, 26))
    try:
        fnt = ImageFont.truetype("arial.ttf", 18)
    except OSError:
        fnt = ImageFont.load_default()
    ImageDraw.Draw(out).text((8, 3), text, fill=(240, 240, 240), font=fnt)
    return out


# --- main ------------------------------------------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(ROOT), help="checkout whose out/ holds the mosaic + caches")
    ap.add_argument("--phases", default="night,sun,rain,snow")
    ap.add_argument("--force", action="store_true", help="rebuild the reduced home-view cache")
    args = ap.parse_args()
    cfg = load_config()
    q = cfg["qa"]["time_weather"]
    root = Path(args.root)
    mos, d = root / cfg["paths"]["mosaic"], q["district"]
    out = root / cfg["paths"]["qa"] / "time_weather"
    out.mkdir(parents=True, exist_ok=True)

    col = np.asarray(pyvips.Image.new_from_file(str(mos / f"{d}_{q['style']}.tif"))[0:3].numpy())
    A = npz_memmap(mos / f"{d}_light_aov.npz")
    cls = np.asarray(Image.open(mos / f"{d}_roadcls.png"))
    H, W = cls.shape
    origin = json.loads((mos / f"{d}_{q['style']}.json").read_text("utf-8"))["origin_px"]
    light = json.loads((root / cfg["paths"]["tiles"] / f"{d}_light" / "light.json").read_text("utf-8"))
    pts = [p[:2] for p in light["lights"]]

    # home view: features in strips, area-reduced (cached)
    f = q["reduce"]
    cache = out / f"_home_r{f}.npz"
    if cache.exists() and not args.force:
        z = np.load(cache)
        P = {k: z[k] for k in z.files}
    else:
        parts: list[dict[str, np.ndarray]] = []
        step = 64 * f
        for y in range(0, H // f * f, step):
            parts.append(reduce(features(q, col, A, cls, y, min(y + step, H // f * f), 0, W // f * f), f))
            print(f"home features {y}/{H}", end="\r")
        P = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
        np.savez(cache, **P)
    sw, sh = q["screen"]
    hs = min(sw / W, sh / H)
    hw, hh = round(W * hs), round(H * hs)

    # zoom crop around the spot
    right, up, _ = view_axes(cfg)
    g, mp = cfg["grid"], m_per_px(cfg)
    px, py = q["spot"][0] - g["origin_x"], q["spot"][1] - g["origin_y"]
    cx = round((px * right[0] + py * right[1]) / mp) - origin[0]
    cy = round(-(px * up[0] + py * up[1]) / mp) - origin[1]
    cw, ch = q["crop_px"]
    x0, y0 = min(max(cx - cw // 2, 0), W - cw), min(max(cy - ch // 2, 0), H - ch)
    Z = features(q, col, A, cls, y0, y0 + ch, x0, x0 + cw)
    zm = q["zoom"]

    for phase in args.phases.split(","):
        homes, zooms = [], []
        for i, (key, v) in enumerate(q["phases"][phase].items()):
            look = LOOKS[phase]
            hi = Image.fromarray((look(P, v, q, f) * 255 + 0.5).astype(np.uint8)).resize((hw, hh), Image.BOX)
            zi = Image.fromarray((look(Z, v, q, 1) * 255 + 0.5).astype(np.uint8)).resize((cw * zm, ch * zm), Image.NEAREST)
            dark = phase == "night" or v.get("night") or v.get("el", 1) < 0
            mast_lights(hi, pts, hs, 0, 0, bool(dark))
            mast_lights(zi, pts, zm, x0, y0, bool(dark))
            particles(hi, q, phase, v, 1 + i)
            particles(zi, q, phase, v, 11 + i)
            homes.append(label(hi, f"{v['label']}  -  default zoom"))
            zooms.append(label(zi, f"{v['label']}  -  zoomed {zm}x"))
        tw = homes[0].width
        zw = zooms[0].width
        sheet = Image.new("RGB", (max(2 * tw, 4 * zw) + 30, 2 * homes[0].height + zooms[0].height + 40), (24, 24, 28))
        for i, h in enumerate(homes):
            sheet.paste(h, (10 + (i % 2) * (tw + 10), 10 + (i // 2) * (h.height + 10)))
        for i, zi in enumerate(zooms):
            sheet.paste(zi, (10 + i * (zw + 5), 30 + 2 * homes[0].height))
        sheet.save(out / f"{phase}.png")
        print(out / f"{phase}.png", sheet.size)


if __name__ == "__main__":
    main()
