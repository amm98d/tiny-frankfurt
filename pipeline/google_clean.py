"""T59 style Z2: real Google look (Z) drawn on OUR clean structure (B: LoD2 + OSM + Baumkataster render passes).

03_render.py --restyle --style Z2 runs shader_style.stylize (B structure: our outlines, trees, OSM ground, street
objects), which calls z2_draw to repaint wall, roof and ground pixels:
  1. regions: walls / roofs per building (our building-id pass) and face direction (our normals); ground per OSM class
  2. region colour: walls / roofs = the building's GP colour (merged over squares, google_colour.vivid grade);
     none -> the face's own Google colour, same grade; ground = Google colour of the OSM class over the district,
     graded with z2.grade (de-hazed, cast removed, vivid)
  3. texture: de-hazed, Kuwahara-flattened Google colour minus the face's lit reference; baked shadows lifted
     (soft clamp of dark deviations), few L tones. Only where Google depth matches ours, else (tree, car,
     missing mesh) the flat region colour
  4. our toon light (as B), fixed palette, 3x3 majority inside each region, our outlines
Region references come from one district file (out/google/<z2.stats.file>, all squares with Google data), so
every square uses the same numbers (no seams); rebuilt when missing or when its parameters change.
CLI: --stats (rebuild the region file), --make-palette (k-means palette over the squares, printed, freeze in config).
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from typing import Any

import numpy as np

from common import ROOT, data_root, base_args, load_config, path, resolve_squares
from google_pixel import kuwahara, load_google
from shader_style import (GROUND, ROOF, WALL, building_id_image, display_colours, google_grade,
                          google_override, kmeans_colours, lab_hex, light_levels, linear, load_passes,
                          oklab, oklab_to_rgb8, osm_ground_ids, palette_index, srgb, to_hex)

NONE = -1


def stats_params(z: dict[str, Any]) -> str:
    keys = ("dehaze", "kuwahara_r", "depth_tol_m", "bins", "stats")
    return hashlib.sha1(json.dumps({k: z[k] for k in keys}, sort_keys=True).encode()).hexdigest()[:12]


def google_lab(cfg: dict[str, Any], square: str, z: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """(Oklab (H, W, 3) of the Google render, de-hazed + Kuwahara; Google depth (H, W) m)."""
    rgb, zg = load_google(cfg, square)
    lin = linear(rgb)
    hz = z["dehaze"]
    if hz["t"] < 1:  # veil: c = J t + A (1 - t)
        a = linear(np.array(hz["veil_rgb"], np.float32) / 255)
        lin = np.clip((lin - a * (1 - hz["t"])) / hz["t"], 0, 1)
    lab = oklab(srgb(lin) * 255).astype(np.float32)
    return kuwahara(lab, z["kuwahara_r"]), zg


def has_google(cfg: dict[str, Any], square: str) -> bool:
    d = data_root() / cfg["google_colour"]["dir"]
    return (d / f"{square}.png").exists() and (d / f"{square}_depth.exr").exists()


def region_codes(p: dict[str, np.ndarray], osm: np.ndarray | None, z: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Per pixel local region code (NONE = not ours) and building index image.

    Buildings: code = id * 64 + part * 32 + face bin (part 0 wall, 1 roof); wall bins = normal azimuth,
    roof bin 0 = flat, else 1 + azimuth bin. Ground: code = -2 - OSM class id.
    """
    ids = building_id_image(p) if "bid" in p else np.zeros(p["mat"].shape, np.int64)
    m, n = p["mat"], p["normal"]
    b = z["bins"]
    az = np.arctan2(n[..., 1], n[..., 0]) / (2 * math.pi)
    wb = np.floor(az * b["wall"] + 0.5).astype(np.int64) % b["wall"]
    rb = np.where(n[..., 2] > math.cos(math.radians(b["flat_deg"])), 0,
                  1 + np.floor(az * b["roof"] + 0.5).astype(np.int64) % b["roof"])
    code = np.full(m.shape, NONE, np.int64)
    wall, roof = (m == WALL) & (ids > 0), (m == ROOF) & (ids > 0)
    code[wall] = ids[wall] * 64 + wb[wall]
    code[roof] = ids[roof] * 64 + 32 + rb[roof]
    if osm is not None:
        g = m == GROUND
        code[g] = -2 - osm[g].astype(np.int64)
    return code, ids


def code_keys(codes: np.ndarray, gids: np.ndarray | None, classes: list[str]) -> list[str]:
    """Global region key per local code (same building face / OSM class = same key in every square)."""
    out = []
    for c in codes.tolist():
        if c <= -2:
            out.append(f"g|{classes[-2 - c]}")
        else:
            i, r = divmod(c, 64)
            part, fb = divmod(r, 32)
            g = gids[i] if gids is not None and i < len(gids) else f"#{i}"
            out.append(f"{g}|{'roof' if part else 'wall'}|{fb}")
    return out


def interior(code: np.ndarray) -> np.ndarray:
    """Pixels whose 4 neighbours have the same code (drops anti-aliased region edges)."""
    cp = np.pad(code, 1, mode="edge")
    h, w = code.shape
    ok = np.ones(code.shape, bool)
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        ok &= cp[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w] == code
    return ok


def square_inputs(cfg: dict[str, Any], square: str, z: dict[str, Any], p: dict[str, np.ndarray] | None = None,
                  frame: dict[str, Any] | None = None) -> dict[str, Any]:
    if p is None:
        p = load_passes(path(cfg, "render") / f"{square}.exr")
    if frame is None:
        frame = json.loads((path(cfg, "render") / f"{square}.json").read_text("utf-8"))["frame"]
    lab, zg = google_lab(cfg, square, z)
    osm = osm_ground_ids(frame, cfg, p["depth"].shape)
    code, ids = region_codes(p, osm, z)
    valid = np.abs(zg - p["depth"]) < z["depth_tol_m"]
    return {"p": p, "frame": frame, "lab": lab, "valid": valid, "code": code, "ids": ids, "osm": osm}


def build_stats(cfg: dict[str, Any], z: dict[str, Any], squares: list[str]) -> dict[str, Any]:
    """Region references over all squares with Google data: key -> [L_ref, a, b, n] (Oklab, de-hazed, ungraded)."""
    st = z["stats"]
    classes = list(cfg["osm_ground"]["classes"])
    keyid: dict[str, int] = {}
    kk, ll = [], []
    used = []
    for s in squares:
        if not has_google(cfg, s) or not (path(cfg, "render") / f"{s}.exr").exists():
            continue
        d = square_inputs(cfg, s, z)
        sel = d["valid"] & interior(d["code"]) & (d["code"] != NONE)
        loc, inv = np.unique(d["code"][sel], return_inverse=True)
        keys = code_keys(loc, d["p"].get("bid_gids"), classes)
        gl = np.array([keyid.setdefault(k, len(keyid)) for k in keys], np.int64)
        kk.append(gl[inv.reshape(-1)])
        ll.append(d["lab"][sel])
        used.append(s)
        print(f"z2 stats: {s} {sel.sum()} px, {len(loc)} regions")
    names = list(keyid)
    k = np.concatenate(kk)
    lab = np.concatenate(ll)
    order = np.argsort(k, kind="stable")
    k, lab = k[order], lab[order]
    cuts = np.flatnonzero(np.diff(k)) + 1
    regions = {}
    for kid, seg in zip(k[np.r_[0, cuts]].tolist(), np.split(lab, cuts)):
        if len(seg) < st["min_px"]:
            continue
        L = seg[:, 0]
        lo, hi = np.percentile(L, st["lit_pct"])
        m = (L >= lo) & (L <= hi)
        ab = np.median(seg[m, 1:] if m.sum() >= 3 else seg[:, 1:], 0)
        regions[names[kid]] = [round(float(np.percentile(L, st["ref_pct"])), 4), round(float(ab[0]), 4),
                               round(float(ab[1]), 4), int(len(seg))]
    return {"params": stats_params(z), "squares": used, "regions": regions}


def load_stats(cfg: dict[str, Any], z: dict[str, Any], squares: list[str] | None = None, force: bool = False) -> dict[str, Any]:
    f = data_root() / cfg["google_colour"]["dir"] / z["stats"]["file"]
    if f.exists() and not force:
        doc = json.loads(f.read_text("utf-8"))
        if doc.get("params") == stats_params(z):
            return doc
    if squares is None:
        squares = sorted(p.stem for p in (data_root() / cfg["google_colour"]["dir"]).glob("x*_y*_depth.exr"))
        squares = [s.removesuffix("_depth") for s in squares]
    doc = build_stats(cfg, z, squares)
    f.write_text(json.dumps(doc), "utf-8")
    print(f"z2 stats -> {f.relative_to(data_root()).as_posix()} ({len(doc['regions'])} regions)")
    return doc


def mode3(label: np.ndarray, mask: np.ndarray, passes: int) -> np.ndarray:
    """3x3 majority on integer labels for mask pixels (labels outside the mask never win). Centre wins ties."""
    h, w = label.shape
    lab = np.where(mask, label, NONE)
    for _ in range(passes):
        pad = np.pad(lab, 1, constant_values=NONE)
        sh = [pad[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
        order = [4] + [i for i in range(9) if i != 4]
        best, bc = lab.copy(), np.zeros((h, w), np.int8)
        for i in order:
            c = sum((sh[i] == sh[j]).astype(np.int8) for j in range(9))
            c[sh[i] == NONE] = 0
            take = c > bc
            best, bc = np.where(take, sh[i], best), np.where(take, c, bc)
        lab = np.where(mask, best, NONE)
    return np.where(mask, lab, label)


def albedo_lab(d: dict[str, Any], cfg: dict[str, Any], z: dict[str, Any], stats: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """(Oklab albedo (H, W, 3), mask of pixels Z2 draws)."""
    p, code = d["p"], d["code"]
    classes = list(cfg["osm_ground"]["classes"])
    reg = stats["regions"]
    h, w = code.shape
    loc, inv = np.unique(code, return_inverse=True)
    inv = inv.reshape(h, w)
    keys = code_keys(loc, p.get("bid_gids"), classes)
    ref = np.full((len(loc), 3), np.nan, np.float32)
    for i, k in enumerate(keys):
        if loc[i] != NONE and k in reg:
            ref[i] = reg[k][:3]
    # region colour R: GP colour per building part; else the face reference graded; ground: class reference graded
    gc = cfg["google_colour"]
    vivid = {**gc["vivid"], "towers": z["towers"]}
    cfg2 = {**cfg, "google_colour": {**gc, "vivid": vivid}}
    gp = google_override(p, d["frame"], cfg2, "vivid")
    R = np.full((h, w, 3), np.nan, np.float32)
    for part, key, cls in (("wall", "gwall", WALL), ("roof", "groof", ROOF)):
        if not z["parts"][part]:
            continue
        m = p["mat"] == cls
        if key in gp:
            R[m] = gp[key][m]
        miss = m & np.isnan(R[..., 0])
        # face reference graded with the same vivid grade (buildings without a merged GP colour)
        sel = np.zeros(len(loc), bool)
        sel[np.unique(inv[miss])] = True
        sel &= ~np.isnan(ref[:, 0])
        if sel.any():
            lut = np.full((len(loc), 3), np.nan, np.float32)
            lab = google_grade(ref[sel], vivid, part)
            lab[:, 0] = np.round(lab[:, 0] / vivid["l_step"]) * vivid["l_step"]
            lab[:, 1:] = np.round(lab[:, 1:] / vivid["ab_step"]) * vivid["ab_step"]
            lut[sel] = lab
            R[miss] = lut[inv[miss]]
    gr = (loc <= -2) & ~np.isnan(ref[:, 0])
    if gr.any() and z["parts"]["ground"]:
        lut = np.full((len(loc), 3), np.nan, np.float32)
        lut[gr] = google_grade(ref[gr], z["grade"], "ground")
        mix = z["ground_osm_mix"]  # share of B's OSM class colour (L, ab): clean, readable ground under real tints
        osm_lab = lab_hex(list(cfg["osm_ground"]["classes"].values()))[-2 - loc[gr]]
        lut[gr, :1] += mix["l"] * (osm_lab[:, :1] - lut[gr, :1])
        lut[gr, 1:] += mix["ab"] * (osm_lab[:, 1:] - lut[gr, 1:])
        for name, hx in z.get("ground_fixed", {}).items():  # classes with a fixed colour (e.g. water)
            if name in classes:
                lut[loc == -2 - classes.index(name)] = lab_hex([hx])[0]
        g = loc[inv] <= -2
        R[g] = lut[inv[g]]
    mask = ~np.isnan(R[..., 0])
    keep = [classes.index(c) for c in z["osm_keep"] if c in classes]
    if keep and d["osm"] is not None:  # crisp OSM classes stay as B (markings, rails)
        mask &= ~((p["mat"] == GROUND) & np.isin(d["osm"], keep))
    # texture: deviation from the face's lit reference, only where Google sees our surface
    t = z["texture"]
    refp = ref[inv]
    tex = mask & d["valid"] & ~np.isnan(refp[..., 0])
    flat = [classes.index(c) for c in t["flat_classes"] if c in classes]
    if flat and d["osm"] is not None:
        tex &= ~((p["mat"] == GROUND) & np.isin(d["osm"], flat))
    dev = np.where(tex[..., None], d["lab"] - np.nan_to_num(refp), 0).astype(np.float32)
    is_ground = (p["mat"] == GROUND)[..., None]
    ig = is_ground[..., 0]

    def pick(k: str) -> np.ndarray:  # per-pixel parameter: ground or building value
        return np.where(ig, t["ground"][k], t[k]).astype(np.float32)

    dl = dev[..., 0]
    sl = pick("shadow_l")
    shadow = dl < -sl
    dl = np.where(shadow, -sl + (dl + sl) * pick("shadow_keep"), dl)  # lift baked shadow
    dl = np.clip(dl * pick("l_gain"), *t["l_range"])
    step = pick("l_step")
    dl = np.round(dl / step) * step
    ab = dev[..., 1:] * pick("ab_gain")[..., None]
    ab[shadow] = 0  # shadow tint is sky blue, not surface colour
    c = np.linalg.norm(ab, axis=-1, keepdims=True)
    ab *= np.minimum(1, t["ab_max"] / np.maximum(c, 1e-6))
    ab = np.round(ab / t["ab_step"]) * t["ab_step"]
    out = np.nan_to_num(R)
    out[..., 0] = np.clip(out[..., 0] + dl, 0, 1)
    out[..., 1:] += ab
    return out, mask


def toon_mult(light: np.ndarray, v: dict[str, Any], render: dict[str, Any]) -> np.ndarray:
    """Linear light multiplier (..., 3) as shader_style.shade (same bands, ambient, shadow tint as B)."""
    amb, sun = light_levels(render)
    s = np.clip((light - amb) / sun, 0, v["light_max"])
    if v["bands"]:
        s = np.round(s * v["bands"]) / v["bands"]
    lit = v["ambient"] + (1 - v["ambient"]) * s
    tint = 1 + (np.array(v["shadow_tint"], np.float32) - 1) * np.clip(1 - s, 0, 1)[..., None]
    return lit[..., None] * tint


def lit_rgb8(d: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any], stats: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    z = v["z2"]
    alb, mask = albedo_lab(d, cfg, z, stats)
    lin = linear(oklab_to_rgb8(alb).astype(np.float32) / 255) * toon_mult(d["p"]["light"], v, cfg["render"])
    return (srgb(np.clip(lin, 0, 1)) * 255 + 0.5).astype(np.uint8), mask


def z2_draw(rgb: np.ndarray, p: dict[str, np.ndarray], frame: dict[str, Any], cfg: dict[str, Any], v: dict[str, Any],
            edge: np.ndarray) -> np.ndarray:
    """Repaint walls, roofs and ground of B's image with the cleaned Google look (see module doc)."""
    z = v["z2"]
    if not has_google(cfg, frame["square"]):
        print(f"z2: no Google render for {frame['square']}, B here")
        return rgb
    stats = load_stats(cfg, z)
    d = square_inputs(cfg, frame["square"], z, p, frame)
    col, mask = lit_rgb8(d, cfg, v, stats)
    st = cfg["style"]
    pal = st["palettes"][z["palette"]] if z["palette"] else []
    if pal:
        show = np.reshape(display_colours(pal, z), (-1, 3)).astype(np.uint8)
        idx = palette_index(col, pal, st).astype(np.int64)
    else:
        q = col.reshape(-1, 3).astype(np.int64)
        u, inv = np.unique((q[:, 0] << 16) | (q[:, 1] << 8) | q[:, 2], return_inverse=True)
        show = np.stack([(u >> 16) & 255, (u >> 8) & 255, u & 255], -1).astype(np.uint8)
        idx = inv.reshape(col.shape[:2])
    if z["mode_passes"]:  # majority inside each region (label = region + colour)
        code = d["code"] - NONE  # >= 0 ... shift so packing works for ground codes
        code = code - code.min()
        lab = (code << 24) | idx
        lab = mode3(lab, mask, z["mode_passes"])
        idx = lab & ((1 << 24) - 1)
    out = rgb.copy()
    px = show[idx[mask]]
    o = v["outline"]
    if o:
        e = edge[mask]
        k = np.where((p["mat"] == GROUND)[mask], z["ground_outline_darken"], o["darken"])
        px[e] = (px[e] * k[e][:, None]).astype(np.uint8)
        if pal:
            px[e] = show[palette_index(px[e], to_hex(show), st)]
    out[mask] = px
    return out


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--style", default="Z2")
    ap.add_argument("--stats", action="store_true", help="rebuild the district region file")
    ap.add_argument("--make-palette", action="store_true", help="k-means palette of Z2 colours, printed")
    ap.add_argument("--n", type=int, default=48, help="palette size")
    args = ap.parse_args()
    cfg = load_config()
    v = cfg["style"]["variants"][args.style]
    z = v["z2"]
    squares = resolve_squares(cfg, args)
    if args.stats:
        load_stats(cfg, z, squares, force=True)
    if args.make_palette:
        stats = load_stats(cfg, z)
        rng = np.random.default_rng(cfg["seed"])
        px = []
        for s in squares:
            if not has_google(cfg, s):
                continue
            d = square_inputs(cfg, s, z)
            col, mask = lit_rgb8(d, cfg, v, stats)
            c = col[mask]
            px.append(c[rng.choice(len(c), min(len(c), 40000), replace=False)])
        cols = kmeans_colours(np.concatenate(px), args.n, cfg["style"]["palette_chroma_weight"], cfg["seed"])
        cols = sorted({tuple(int(x) for x in c) for c in cols}, key=sum)
        print(json.dumps(["#%02x%02x%02x" % c for c in cols]))
    if not (args.stats or args.make_palette):
        print("use 03_render.py --restyle --style Z2 for images; this CLI has --stats and --make-palette")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
