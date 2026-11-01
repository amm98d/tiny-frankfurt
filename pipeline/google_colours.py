"""T56: real wall + roof colour per building from the aligned Google 3D Tiles render (T55).

Reads out/render/<id>.exr (mat, depth, building id AOVs bh/bl, rooftop AOV ro) + <id>_bid.json, and the Google
image <dir>/<id>.png + <dir>/<id>_depth.exr (same camera, same pixel grid). Per building and part (wall = mat 3,
roof = mat 2) it keeps only trustworthy pixels: one building id around them (no AA edges), Google depth = ours
(no tree / car / missing mesh in front), not deep shadow or blowout; then the lit side (L percentile band) and
the Oklab median. Too few pixels -> no colour (shader keeps the invented one). Writes <dir>/<id>_colours.json.
All numbers: config google_colour.
--standin: build a fake Google image first (our render recoloured per building with known colours, baked light,
noise, blowouts, tree blobs in front, holes) in google_colour.standin_dir, sample it, and report the recovery
error against the planted colours. Output still goes to <dir>/<id>_colours.json (source = "standin") so variant G
can be tested end to end; the real run overwrites it.
T57: after sampling, every <dir>/x*_colours.json present is merged into <dir>/<google_colour.merge.file>: one colour
per building gid over all squares (pixel-weighted median in Oklab -> no seams where a building spans squares), raw
and white-balanced (per square + part: cast = pixel-weighted median ab of its low-chroma buildings, removed before
merging; used by variant GP). Squares without a Google image are skipped (shader keeps the invented colours there).
"""
from __future__ import annotations

import json
import sys
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import OpenEXR
from PIL import Image

from common import ROOT, base_args, load_config, path, resolve_squares
from shader_style import GROUND, ROOF, WALL, building_id_image, lab_hex, load_passes, neighbour, oklab, oklab_to_rgb8

PARTS = {"wall": WALL, "roof": ROOF}


def read_depth(f: Path) -> np.ndarray:
    """Depth channel of a (multi-part) EXR: '*Z' / 'Depth*' first, else the first channel."""
    with OpenEXR.File(str(f), separate_channels=True) as e:
        ch = {k: v.pixels for part in e.parts for k, v in part.channels.items()}
    for k in sorted(ch):
        if k.split(".")[-1] == "Z" or "depth" in k.lower():
            return ch[k].astype(np.float32)
    return next(iter(ch.values())).astype(np.float32)


def write_depth(f: Path, d: np.ndarray) -> None:
    hdr = {"compression": OpenEXR.ZIP_COMPRESSION, "type": OpenEXR.scanlineimage}
    with OpenEXR.File(hdr, {"Depth.Z": d.astype(np.float32)}) as e:
        e.write(str(f))


def hexs(rgb8: np.ndarray) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(int(c) for c in rgb8))


def sample(p: dict[str, np.ndarray], gimg: np.ndarray, gdepth: np.ndarray, gids: np.ndarray, gc: dict[str, Any],
           ro_min: float) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Per-gid {wall, roof: hex or None, wall_px, roof_px} + stats."""
    H, W = p["depth"].shape
    if gimg.shape[:2] != (H, W) or gdepth.shape != (H, W):
        raise ValueError(f"Google image {gimg.shape[:2]} / depth {gdepth.shape} != render {(H, W)}")
    f = p["bid"]
    exact = (np.abs(f - np.rint(f)) < 0.01) & (np.rint(f) > 0)
    ids = np.where(exact, np.rint(f).astype(np.int64), 0)
    ok = exact.copy()
    for _ in range(gc["erode_px"]):  # every 4-neighbour has the same id (and the same class)
        for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            ok &= (neighbour(ids, dy, dx) == ids) & (neighbour(p["mat"], dy, dx) == p["mat"])
        ids = np.where(ok, ids, 0)
    if "ro" in p:
        ok &= p["ro"] <= ro_min  # rooftop boxes are ours, not in Google
    alpha_ok = gimg[..., 3] >= 255 if gimg.shape[2] == 4 else np.ones((H, W), bool)
    dz = np.abs(gdepth - p["depth"])
    depth_ok = np.isfinite(gdepth) & (gdepth > 0) & (dz <= gc["depth_tol_m"])
    lab = oklab(gimg[..., :3].reshape(-1, 3)).reshape(H, W, 3)
    l_ok = (lab[..., 0] >= gc["l_min"]) & (lab[..., 0] <= gc["l_max"])

    gidx_of_id = np.unique(gids, return_inverse=True)[1]  # several objects can share one gid
    names = np.unique(gids)
    res: dict[str, dict[str, Any]] = {}
    stats: dict[str, Any] = {}
    lo, hi = gc["lit_pct"]
    for part, cls in PARTS.items():
        own = (p["mat"] == cls) & ok
        seen = np.unique(gidx_of_id[ids[own]])  # buildings with clean pixels of this part in our render
        good = own & alpha_ok & depth_ok & l_ok
        ys, xs = np.nonzero(good)
        g = gidx_of_id[ids[ys, xs]]
        L = lab[ys, xs]
        order = np.lexsort((L[:, 0], g))  # by building, then by lightness
        g, L = g[order], L[order]
        cut = np.flatnonzero(np.diff(g)) + 1
        n_col = 0
        for grp, ls in zip(np.split(g, cut), np.split(L, cut)):
            if not len(grp):
                continue
            n = len(ls)
            a, b = int(n * lo / 100), max(int(np.ceil(n * hi / 100)), int(n * lo / 100) + 1)
            name = str(names[grp[0]])
            e = res.setdefault(name, {"wall": None, "roof": None, "wall_px": 0, "roof_px": 0})
            e[f"{part}_px"] = n
            if n >= gc["min_px"][part]:
                e[part] = hexs(oklab_to_rgb8(np.median(ls[a:b], axis=0)[None].astype(np.float32))[0])
                n_col += 1
        n_seen = int(len(seen[names[seen] != ""]))
        stats[part] = {
            "buildings_visible": n_seen,
            "buildings_coloured": n_col,
            "share": round(n_col / max(n_seen, 1), 3),
            "px_clean": int(own.sum()),
            "px_used": int(good.sum()),
            "px_depth_reject": int((own & ~depth_ok).sum()),
            "px_light_reject": int((own & depth_ok & ~l_ok).sum()),
        }
    res.pop("", None)
    return res, stats


def planted(gid: str, part: str) -> np.ndarray:
    """Stand-in truth colour per building (sRGB 8 bit), hash of gid -> same in every run."""
    walls = ["#b8705a", "#e4d8bc", "#a3a29c", "#d8b46a", "#efece4", "#8c4c3c", "#c9c2a8", "#7d8a96"]
    roofs = ["#4b5059", "#a6553f", "#8f8b83", "#6b4a3a", "#5d7f6a"]
    pal = walls if part == "wall" else roofs
    h = pal[zlib.crc32(f"{gid}/{part}".encode("utf-8")) % len(pal)]
    return np.array([int(h[i : i + 2], 16) for i in (1, 3, 5)], np.float32)


def make_standin(p: dict[str, np.ndarray], render_png: Path, out_png: Path, out_depth: Path, seed: int) -> None:
    """Fake Google image: planted colour x baked light + noise on walls/roofs, our B render elsewhere;
    5 % tree blobs (green, 8 m in front), 2 % holes (no depth), 1 % white specular blowouts."""
    rng = np.random.default_rng(seed)
    H, W = p["depth"].shape
    img = np.asarray(Image.open(render_png).convert("RGB"), np.float32).copy()
    gids = p["bid_gids"]
    ids = np.clip(building_id_image(p), 0, len(gids) - 1)
    lt = p["light"]
    shade = 0.45 + 0.55 * np.clip(lt / max(np.percentile(lt[p["mat"] >= ROOF], 95), 1e-6), 0, 1)
    for part, cls in PARTS.items():
        m = (p["mat"] == cls) & (ids > 0)
        uniq, inv = np.unique(ids[m], return_inverse=True)
        cols = np.array([planted(str(gids[i]), part) for i in uniq])
        img[m] = cols[inv] * shade[m, None]
    img += rng.normal(0, 6, img.shape)
    depth = p["depth"] + rng.normal(0, 0.2, (H, W)).astype(np.float32)
    yy, xx = np.mgrid[0:H, 0:W]

    def blobs(share: float, rmin: int, rmax: int) -> np.ndarray:
        m = np.zeros((H, W), bool)
        while m.mean() < share:
            cy, cx, r = rng.integers(0, H), rng.integers(0, W), rng.integers(rmin, rmax)
            y0, y1, x0, x1 = max(cy - r, 0), min(cy + r + 1, H), max(cx - r, 0), min(cx + r + 1, W)
            m[y0:y1, x0:x1] |= (yy[y0:y1, x0:x1] - cy) ** 2 + (xx[y0:y1, x0:x1] - cx) ** 2 <= r * r
        return m

    tree = blobs(0.05, 4, 14)
    img[tree] = np.array([70, 105, 55]) + rng.normal(0, 10, (int(tree.sum()), 3))
    depth[tree] -= 8.0
    hole = blobs(0.02, 3, 10)
    depth[hole] = np.inf
    spec = rng.random((H, W)) < 0.01
    img[spec] = 255
    img[p["mat"] == GROUND] = np.asarray(Image.open(render_png).convert("RGB"))[p["mat"] == GROUND]
    out_png.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(out_png)
    write_depth(out_depth, depth)


def recovery_error(res: dict[str, dict[str, Any]]) -> dict[str, float]:
    """Stand-in check: Oklab distance between recovered and planted (lit) colour, median per part."""
    out = {}
    for part in PARTS:
        d = []
        for gid, e in res.items():
            if e[part]:
                got = lab_hex([e[part]])[0]
                want = oklab(planted(gid, part)[None])[0]
                d.append(float(np.linalg.norm((got - want)[1:])))  # hue/chroma only: L carries the baked light
        out[part] = round(float(np.median(d)), 4) if d else float("nan")
    return out


def wmedian(v: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Weighted median per column of v (n, k) with weights w (n,)."""
    out = np.empty(v.shape[1], np.float64)
    for j in range(v.shape[1]):
        o = np.argsort(v[:, j])
        cw = np.cumsum(w[o])
        out[j] = v[o[np.searchsorted(cw, cw[-1] / 2)], j]
    return out


def square_cast(doc: dict[str, Any], part: str, wb: dict[str, Any]) -> np.ndarray:
    """Colour cast (Oklab a, b) of one square's Google image for one part: pixel-weighted median ab of the
    buildings below the wb.neutral_pct chroma percentile (Google haze / sky light tints neutral surfaces)."""
    es = [(e[part], e[f"{part}_px"]) for e in doc["buildings"].values() if e.get(part)]
    if len(es) < wb["min_buildings"]:
        return np.zeros(2)
    lab = lab_hex([h for h, _ in es]).astype(np.float64)
    w = np.array([n for _, n in es], np.float64)
    c = np.hypot(lab[:, 1], lab[:, 2])
    m = c <= np.percentile(c, wb["neutral_pct"])
    return wmedian(lab[m, 1:], w[m])


def merge(cfg: dict[str, Any]) -> None:
    """T57: one colour per gid over all squares' <id>_colours.json -> <dir>/<merge.file> (raw + white-balanced)."""
    gc = cfg["google_colour"]
    d = ROOT / gc["dir"]
    files = sorted(d.glob("x*_colours.json"))
    out = d / gc["merge"]["file"]
    if not files:
        return
    docs = [json.loads(f.read_text("utf-8")) for f in files]
    docs = [x for x in docs if x.get("source") == "google"]  # never mix stand-in colours into the real map
    cast = {x["square"]: {part: square_cast(x, part, gc["wb"]) for part in PARTS} for x in docs}
    acc: dict[str, dict[str, list[tuple[np.ndarray, int]]]] = {}
    for x in docs:
        for gid, e in x["buildings"].items():
            for part in PARTS:
                if e.get(part):
                    acc.setdefault(gid, {}).setdefault(part, []).append((lab_hex([e[part]])[0].astype(np.float64), e[f"{part}_px"]))
    res: dict[str, dict[str, Any]] = {}
    for gid, parts in acc.items():
        r: dict[str, Any] = {}
        for part, ls in parts.items():
            lab = np.array([v for v, _ in ls])
            w = np.array([n for _, n in ls], np.float64)
            sq = [x["square"] for x in docs for g in [x["buildings"].get(gid)] if g and g.get(part)]
            wbl = lab.copy()
            wbl[:, 1:] -= np.array([cast[s][part] for s in sq])
            r[part] = [round(float(v), 5) for v in wmedian(lab, w)]
            r[f"{part}_wb"] = [round(float(v), 5) for v in wmedian(wbl, w)]
            r[f"{part}_px"] = int(w.sum())
            r[f"{part}_squares"] = len(ls)
        res[gid] = r
    multi = sum(1 for r in res.values() if max(r.get("wall_squares", 0), r.get("roof_squares", 0)) > 1)
    doc = {"squares": [x["square"] for x in docs],
           "cast_ab": {s: {p: [round(float(v), 4) for v in c] for p, c in cs.items()} for s, cs in cast.items()},
           "buildings": res}
    out.write_text(json.dumps(doc, indent=0), "utf-8")
    print(f"merged {len(docs)} squares ({', '.join(doc['squares'])}): {len(res)} buildings, {multi} in >1 square"
          f"\n  cast ab per square: {doc['cast_ab']}\n  -> {out.relative_to(ROOT).as_posix()}")


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--standin", action="store_true", help="test with a fake Google image (google_colour.standin_dir)")
    args = ap.parse_args()
    cfg = load_config()
    gc = cfg["google_colour"]
    out_dir = ROOT / gc["dir"]
    src_dir = ROOT / (gc["standin_dir"] if args.standin else gc["dir"])
    rdir = path(cfg, "render")
    for s in resolve_squares(cfg, args):
        exr, out = rdir / f"{s}.exr", out_dir / f"{s}_colours.json"
        gpng, gdep = src_dir / f"{s}.png", src_dir / f"{s}_depth.exr"
        if not args.standin and not (gpng.exists() and gdep.exists()):
            print(f"{s}: missing {gpng.name} / {gdep.name} in {src_dir} (T55), skipped")
            continue
        if not exr.exists():
            print(f"{s}: no render, run 03_render.py first")
            return 1
        p = load_passes(exr)
        if "bid" not in p or "bid_gids" not in p:
            print(f"{s}: render has no building id pass (T56), run 03_render.py --tiles {s} --force")
            return 1
        if args.standin and (args.force or not gpng.exists()):
            make_standin(p, rdir / f"{s}.png", gpng, gdep, cfg["seed"])
            print(f"{s}: stand-in Google image -> {gpng.relative_to(ROOT).as_posix()}")
        if not (gpng.exists() and gdep.exists()):
            print(f"{s}: missing {gpng.name} / {gdep.name} in {src_dir} (T55), skipped")
            continue
        src = "standin" if args.standin else "google"
        if out.exists() and not args.force:
            old = json.loads(out.read_text("utf-8"))
            if old.get("source") == src and out.stat().st_mtime > max(gpng.stat().st_mtime, exr.stat().st_mtime):
                print(f"skip {s} (exists)")
                continue
        gimg = np.asarray(Image.open(gpng))
        if gimg.ndim == 2:
            gimg = np.stack([gimg] * 3, -1)
        res, stats = sample(p, gimg, read_depth(gdep), p["bid_gids"], gc, cfg["roofs"]["ro_min"])
        doc: dict[str, Any] = {"square": s, "source": src, "image": gpng.relative_to(ROOT).as_posix(), "stats": stats}
        if args.standin:
            doc["standin_error_ab"] = recovery_error(res)
        doc["buildings"] = res
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=0), "utf-8")
        print(f"{s} ({src}): " + ", ".join(f"{k} {v['buildings_coloured']}/{v['buildings_visible']} ({v['share']:.0%})" for k, v in stats.items()))
        if args.standin:
            print(f"  stand-in recovery error (Oklab ab, median): {doc['standin_error_ab']}")
        print(f"  -> {out.relative_to(ROOT).as_posix()}")
    if gc["merge"]["enabled"]:
        merge(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
